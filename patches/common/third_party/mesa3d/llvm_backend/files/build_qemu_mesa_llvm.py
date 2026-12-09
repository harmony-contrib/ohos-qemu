#!/usr/bin/env python3
"""Build the complete QEMU GL stack with its checked, private LLVM dependency."""
from __future__ import annotations

import hashlib
import importlib.util
import json
import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
import sys

from qemu_mesa_llvm_artifacts import PRODUCTS, digest, validate

BASE_BUILDERS = {
    "armv7a_virt": (
        "device/qemu/arm_virt/linux_full_armv7a/build_armv7a_mesa.py",
        "22116ddc5d03bb440596e02c1336541761614c790b4a12bca67ce63eb5d10169",
    ),
    "arm64_virt": (
        "device/qemu/common/virt_full/hardware/gpu/build_qemu_mesa.py",
        "03e45a069e5aa14d4b710478971771d174fc4e7bd367a22376b1051cf210ed11",
    ),
    "x86_64_virt": (
        "device/qemu/common/virt_full/hardware/gpu/build_qemu_mesa.py",
        "03e45a069e5aa14d4b710478971771d174fc4e7bd367a22376b1051cf210ed11",
    ),
}


def meson_string(value: object) -> str:
    return "'" + str(value).replace("\\", "\\\\").replace("'", "\\'") + "'"


def import_base(path: Path, expected: str):
    if digest(path) != expected:
        raise ValueError("unexpected QEMU Mesa base builder; preserving source")
    spec = importlib.util.spec_from_file_location("qemu_mesa_base", path)
    if spec is None or spec.loader is None:
        raise ValueError("cannot import the fixed QEMU Mesa builder")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def check_cached_objects(output: Path, machine: int) -> int:
    """Do not let Ninja reuse empty/non-target objects after an I/O failure."""
    count = 0
    for path in (output / "src").rglob("*.o"):
        with path.open("rb") as stream:
            header = stream.read(20)
        if (path.is_symlink() or len(header) < 20 or header[:4] != b"\x7fELF" or
                header[5] != 1 or int.from_bytes(header[16:18], "little") != 1 or
                int.from_bytes(header[18:20], "little") != machine):
            raise ValueError("invalid cached Mesa object; use a fresh owned build directory: " + str(path))
        count += 1
    return count


def patch_qemu_mesa_runtime_fixes(source: Path) -> None:
    """Unblock OpenHarmony DFX signals, bound x86 TCG JIT cost, and drop primary DRM master."""
    u_thread = source / "src/util/u_thread.h"
    u_thread_text = u_thread.read_text()
    old_sigmask = (
        "#ifdef HAVE_PTHREAD\n"
        "   sigset_t saved_set, new_set;\n"
        "   int ret;\n\n"
        "   sigfillset(&new_set);\n"
        "   sigdelset(&new_set, SIGSYS);\n"
        "   pthread_sigmask(SIG_BLOCK, &new_set, &saved_set);\n"
    )
    new_sigmask = (
        "#ifdef HAVE_PTHREAD\n"
        "   sigset_t saved_set, new_set;\n"
        "   int ret, sig;\n\n"
        "   sigfillset(&new_set);\n"
        "   sigdelset(&new_set, SIGSYS);\n"
        "   sigdelset(&new_set, SIGABRT);\n"
        "   sigdelset(&new_set, SIGBUS);\n"
        "   sigdelset(&new_set, SIGFPE);\n"
        "   sigdelset(&new_set, SIGILL);\n"
        "   sigdelset(&new_set, SIGSEGV);\n"
        "   sigdelset(&new_set, SIGTRAP);\n"
        "#ifdef SIGRTMAX\n"
        "   for (sig = 35; sig <= SIGRTMAX; ++sig)\n"
        "      sigdelset(&new_set, sig);\n"
        "#endif\n"
        "   pthread_sigmask(SIG_BLOCK, &new_set, &saved_set);\n"
    )
    if new_sigmask not in u_thread_text:
        if u_thread_text.count(old_sigmask) != 1:
            raise ValueError("unexpected Mesa u_thread_create signal mask block")
        u_thread.write_text(u_thread_text.replace(old_sigmask, new_sigmask, 1))

    lp_init = source / "src/gallium/auxiliary/gallivm/lp_bld_init.c"
    lp_init_text = lp_init.read_text()
    opt_decl = (
        "#include <pthread.h>\n"
        "#include <stdlib.h>\n"
        "#define GALLIVM_JIT_THREAD_STACK_SIZE (8u * 1024u * 1024u)\n\n"
        'DEBUG_GET_ONCE_BOOL_OPTION(lp_full_jit_opt, "LP_FULL_JIT_OPT", false)\n\n'
        "static boolean gallivm_initialized = FALSE;\n"
    )
    old_decl = "static boolean gallivm_initialized = FALSE;\n"
    if opt_decl not in lp_init_text:
        if lp_init_text.count(old_decl) != 1:
            raise ValueError("unexpected Mesa gallivm_initialized declaration")
        lp_init_text = lp_init_text.replace(old_decl, opt_decl, 1)

    old_passes = (
        "      LLVMAddInstructionCombiningPass(gallivm->passmgr);\n"
        "      LLVMAddGVNPass(gallivm->passmgr);\n"
    )
    new_passes = (
        "      if (debug_get_option_lp_full_jit_opt()) {\n"
        "         LLVMAddInstructionCombiningPass(gallivm->passmgr);\n"
        "         LLVMAddGVNPass(gallivm->passmgr);\n"
        "      }\n"
    )
    if new_passes not in lp_init_text:
        if lp_init_text.count(old_passes) != 1:
            raise ValueError("unexpected Mesa gallivm InstCombine/GVN pass setup")
        lp_init_text = lp_init_text.replace(old_passes, new_passes, 1)

    old_noopt_level = (
        "      if (gallivm_perf & GALLIVM_PERF_NO_OPT) {\n"
        "         optlevel = None;\n"
        "      }\n"
    )
    new_noopt_level = (
        "      if (gallivm_perf & GALLIVM_PERF_NO_OPT) {\n"
        "#if defined(PIPE_ARCH_AARCH64) || defined(__aarch64__)\n"
        '         (void)getenv("LP_QEMU_AARCH64_NO_O0_GISEL_V1");\n'
        "         optlevel = Less;\n"
        "#else\n"
        "         optlevel = None;\n"
        "#endif\n"
        "      }\n"
    )
    if new_noopt_level not in lp_init_text:
        if lp_init_text.count(old_noopt_level) != 1:
            raise ValueError("unexpected Mesa gallivm no-opt optlevel block")
        lp_init_text = lp_init_text.replace(old_noopt_level, new_noopt_level, 1)

    old_optlevel = (
        "      else {\n"
        "         optlevel = Default;\n"
        "      }\n"
    )
    new_optlevel = (
        "      else {\n"
        "#if defined(PIPE_ARCH_AARCH64) || defined(__aarch64__)\n"
        '         (void)getenv("LP_QEMU_AARCH64_NO_O0_GISEL_V1");\n'
        "         optlevel = debug_get_option_lp_full_jit_opt() ? Default : Less;\n"
        "#else\n"
        "         optlevel = debug_get_option_lp_full_jit_opt() ? Default : None;\n"
        "#endif\n"
        "      }\n"
    )
    if new_optlevel not in lp_init_text:
        if lp_init_text.count(old_optlevel) != 1:
            raise ValueError("unexpected Mesa gallivm optlevel block")
        lp_init_text = lp_init_text.replace(old_optlevel, new_optlevel, 1)

    old_perf = '   gallivm_perf = debug_get_flags_option("GALLIVM_PERF", lp_bld_perf_flags, 0 );\n'
    new_perf = (
        '   gallivm_perf = debug_get_flags_option("GALLIVM_PERF", lp_bld_perf_flags,\n'
        "                                         debug_get_option_lp_full_jit_opt() ? 0 : GALLIVM_PERF_NO_OPT);\n"
    )
    if new_perf not in lp_init_text:
        if lp_init_text.count(old_perf) != 1:
            raise ValueError("unexpected Mesa gallivm_perf initialization")
        lp_init_text = lp_init_text.replace(old_perf, new_perf, 1)

    old_compile_sig = "void\ngallivm_compile_module(struct gallivm_state *gallivm)\n"
    new_compile_sig = "static void\ngallivm_compile_module_impl(struct gallivm_state *gallivm)\n"
    if new_compile_sig not in lp_init_text:
        if lp_init_text.count(old_compile_sig) != 1:
            raise ValueError("unexpected Mesa gallivm_compile_module signature")
        lp_init_text = lp_init_text.replace(old_compile_sig, new_compile_sig, 1)

    old_jit_sig = (
        "func_pointer\n"
        "gallivm_jit_function(struct gallivm_state *gallivm,\n"
        "                     LLVMValueRef func)\n"
    )
    new_jit_sig = (
        "static void *\n"
        "gallivm_compile_module_thread(void *arg)\n"
        "{\n"
        "   gallivm_compile_module_impl((struct gallivm_state *)arg);\n"
        "   return NULL;\n"
        "}\n\n"
        "void\n"
        "gallivm_compile_module(struct gallivm_state *gallivm)\n"
        "{\n"
        "   pthread_attr_t attr;\n"
        "   pthread_t thread;\n"
        "   if (pthread_attr_init(&attr) == 0) {\n"
        "      if (pthread_attr_setstacksize(&attr, GALLIVM_JIT_THREAD_STACK_SIZE) == 0 &&\n"
        "          pthread_create(&thread, &attr, gallivm_compile_module_thread, gallivm) == 0) {\n"
        "         pthread_attr_destroy(&attr);\n"
        "         pthread_join(thread, NULL);\n"
        "         return;\n"
        "      }\n"
        "      pthread_attr_destroy(&attr);\n"
        "   }\n"
        "   gallivm_compile_module_impl(gallivm);\n"
        "}\n\n"
        "static func_pointer\n"
        "gallivm_jit_function_impl(struct gallivm_state *gallivm,\n"
        "                          LLVMValueRef func)\n"
    )
    if new_jit_sig not in lp_init_text:
        if lp_init_text.count(old_jit_sig) != 1:
            raise ValueError("unexpected Mesa gallivm_jit_function signature")
        lp_init_text = lp_init_text.replace(old_jit_sig, new_jit_sig, 1)

    old_perf_flags_sig = "unsigned gallivm_get_perf_flags(void)\n"
    new_perf_flags_sig = (
        "struct gallivm_jit_function_call {\n"
        "   struct gallivm_state *gallivm;\n"
        "   LLVMValueRef func;\n"
        "   func_pointer result;\n"
        "};\n\n"
        "static void *\n"
        "gallivm_jit_function_thread(void *arg)\n"
        "{\n"
        "   struct gallivm_jit_function_call *call =\n"
        "      (struct gallivm_jit_function_call *)arg;\n"
        "   call->result = gallivm_jit_function_impl(call->gallivm, call->func);\n"
        "   return NULL;\n"
        "}\n\n"
        "func_pointer\n"
        "gallivm_jit_function(struct gallivm_state *gallivm,\n"
        "                     LLVMValueRef func)\n"
        "{\n"
        "   struct gallivm_jit_function_call call = { gallivm, func, NULL };\n"
        "   pthread_attr_t attr;\n"
        "   pthread_t thread;\n"
        "   if (pthread_attr_init(&attr) == 0) {\n"
        "      if (pthread_attr_setstacksize(&attr, GALLIVM_JIT_THREAD_STACK_SIZE) == 0 &&\n"
        "          pthread_create(&thread, &attr, gallivm_jit_function_thread, &call) == 0) {\n"
        "         pthread_attr_destroy(&attr);\n"
        "         pthread_join(thread, NULL);\n"
        "         return call.result;\n"
        "      }\n"
        "      pthread_attr_destroy(&attr);\n"
        "   }\n"
        "   return gallivm_jit_function_impl(gallivm, func);\n"
        "}\n\n"
        "unsigned gallivm_get_perf_flags(void)\n"
    )
    if new_perf_flags_sig not in lp_init_text:
        if lp_init_text.count(old_perf_flags_sig) != 1:
            raise ValueError("unexpected Mesa gallivm_get_perf_flags signature")
        lp_init_text = lp_init_text.replace(old_perf_flags_sig, new_perf_flags_sig, 1)
    lp_init.write_text(lp_init_text)

    platform_ohos = source / "src/egl/drivers/dri2/platform_ohos.c"
    platform_ohos_text = platform_ohos.read_text()
    old_open_primary = (
        "        dri2_dpy->fd = loader_open_device(device->nodes[node_type]);\n"
        "        if (dri2_dpy->fd < 0) {\n"
        "            DISPLAY_LOGI();\n"
        '            _eglLog(_EGL_WARNING, "%s() Failed to open DRM device %s",\n'
        "                    __func__, device->nodes[node_type]);\n"
        "            continue;\n"
        "        }\n"
    )
    new_open_primary = (
        "        dri2_dpy->fd = loader_open_device(device->nodes[node_type]);\n"
        "        if (dri2_dpy->fd < 0) {\n"
        "            DISPLAY_LOGI();\n"
        '            _eglLog(_EGL_WARNING, "%s() Failed to open DRM device %s",\n'
        "                    __func__, device->nodes[node_type]);\n"
        "            continue;\n"
        "        }\n"
        "        if (node_type == DRM_NODE_PRIMARY) {\n"
        "            drmDropMaster(dri2_dpy->fd);\n"
        "        }\n"
    )
    if new_open_primary not in platform_ohos_text:
        if platform_ohos_text.count(old_open_primary) != 1:
            raise ValueError("unexpected Mesa platform_ohos primary DRM open block")
        platform_ohos.write_text(
            platform_ohos_text.replace(old_open_primary, new_open_primary, 1)
        )

    lp_misc = source / "src/gallium/auxiliary/gallivm/lp_bld_misc.cpp"
    lp_misc_text = lp_misc.read_text()
    old_misc_includes = (
        "#include <llvm/ExecutionEngine/SectionMemoryManager.h>\n"
        "#include <llvm/Support/CommandLine.h>\n"
    )
    new_misc_includes = (
        "#include <algorithm>\n"
        "#include <cstdint>\n"
        "#include <cstdlib>\n"
        "#include <limits>\n"
        "#include <vector>\n"
        "#include <llvm/ExecutionEngine/SectionMemoryManager.h>\n"
        "#include <llvm/Support/CommandLine.h>\n"
        "#include <llvm/Support/Memory.h>\n"
        "#include <llvm/Support/Process.h>\n"
    )
    if new_misc_includes not in lp_misc_text:
        if lp_misc_text.count(old_misc_includes) != 1:
            raise ValueError("unexpected Mesa lp_bld_misc SectionMemoryManager includes")
        lp_misc_text = lp_misc_text.replace(old_misc_includes, new_misc_includes, 1)

    old_delegate_end = (
        "      virtual bool finalizeMemory(std::string *ErrMsg = 0) {\n"
        "         return mgr()->finalizeMemory(ErrMsg);\n"
        "      }\n"
        "};\n"
    )
    new_delegate_end = (
        "      virtual bool finalizeMemory(std::string *ErrMsg = 0) {\n"
        "         return mgr()->finalizeMemory(ErrMsg);\n"
        "      }\n"
        "      virtual bool needsToReserveAllocationSpace() {\n"
        "         return mgr()->needsToReserveAllocationSpace();\n"
        "      }\n"
        "      virtual void reserveAllocationSpace(uintptr_t CodeSize,\n"
        "                                          uint32_t CodeAlign,\n"
        "                                          uintptr_t RODataSize,\n"
        "                                          uint32_t RODataAlign,\n"
        "                                          uintptr_t RWDataSize,\n"
        "                                          uint32_t RWDataAlign) {\n"
        "         mgr()->reserveAllocationSpace(CodeSize, CodeAlign,\n"
        "                                       RODataSize, RODataAlign,\n"
        "                                       RWDataSize, RWDataAlign);\n"
        "      }\n"
        "};\n"
    )
    if new_delegate_end not in lp_misc_text:
        if lp_misc_text.count(old_delegate_end) != 1:
            raise ValueError("unexpected Mesa DelegatingJITMemoryManager finalizeMemory block")
        lp_misc_text = lp_misc_text.replace(old_delegate_end, new_delegate_end, 1)

    old_default_mm = (
        'extern "C"\n'
        "LLVMMCJITMemoryManagerRef\n"
        "lp_get_default_memory_manager()\n"
        "{\n"
        "   BaseMemoryManager *mm;\n"
        "   mm = new llvm::SectionMemoryManager();\n"
        "   return reinterpret_cast<LLVMMCJITMemoryManagerRef>(mm);\n"
        "}\n"
    )
    new_default_mm = (
        "namespace {\n\n"
        "class ContiguousMemoryMapper final : public llvm::SectionMemoryManager::MemoryMapper {\n"
        "public:\n"
        "   ContiguousMemoryMapper() = default;\n"
        "   ~ContiguousMemoryMapper() override {\n"
        "      for (llvm::sys::MemoryBlock &slab : Slabs) {\n"
        "         llvm::sys::Memory::releaseMappedMemory(slab);\n"
        "      }\n"
        "   }\n\n"
        "   void reserve(uintptr_t CodeSize, uint32_t CodeAlign,\n"
        "                uintptr_t RODataSize, uint32_t RODataAlign,\n"
        "                uintptr_t RWDataSize, uint32_t RWDataAlign) {\n"
        "      size_t ps = pageSize();\n"
        "      uintptr_t total = 0;\n"
        "      if (!addGroupSize(CodeSize, CodeAlign, ps, total) ||\n"
        "          !addGroupSize(RODataSize, RODataAlign, ps, total) ||\n"
        "          !addGroupSize(RWDataSize, RWDataAlign, ps, total)) {\n"
        "         return;\n"
        "      }\n"
        "      if (total == 0) {\n"
        "         return;\n"
        "      }\n"
        "      uintptr_t slack = static_cast<uintptr_t>(2u) * ps;\n"
        "      if (total > std::numeric_limits<uintptr_t>::max() - slack) {\n"
        "         return;\n"
        "      }\n"
        "      total += slack;\n"
        "      uintptr_t minSlab = static_cast<uintptr_t>(16u) * ps;\n"
        "      if (total < minSlab) {\n"
        "         total = minSlab;\n"
        "      }\n"
        "      if (SlabPos && SlabEnd && static_cast<uintptr_t>(SlabEnd - SlabPos) >= total) {\n"
        "         return;\n"
        "      }\n"
        "      std::error_code ec;\n"
        "      const llvm::sys::MemoryBlock *nearHint = Slabs.empty() ? nullptr : &Slabs.back();\n"
        "      llvm::sys::MemoryBlock slab = llvm::sys::Memory::allocateMappedMemory(\n"
        "         static_cast<size_t>(total), nearHint,\n"
        "         llvm::sys::Memory::MF_READ | llvm::sys::Memory::MF_WRITE, ec);\n"
        "      if (ec || slab.base() == nullptr || slab.allocatedSize() == 0) {\n"
        "         return;\n"
        "      }\n"
        "      Slabs.push_back(slab);\n"
        "      SlabPos = reinterpret_cast<uintptr_t>(slab.base());\n"
        "      SlabEnd = SlabPos + static_cast<uintptr_t>(slab.allocatedSize());\n"
        "   }\n\n"
        "   llvm::sys::MemoryBlock allocateMappedMemory(\n"
        "      llvm::SectionMemoryManager::AllocationPurpose Purpose,\n"
        "      size_t NumBytes,\n"
        "      const llvm::sys::MemoryBlock *const NearBlock,\n"
        "      unsigned Flags,\n"
        "      std::error_code &EC) override {\n"
        "      (void)Purpose;\n"
        "      size_t ps = pageSize();\n"
        "      size_t req = NumBytes ? NumBytes : 1u;\n"
        "      size_t need = (req <= std::numeric_limits<size_t>::max() - (ps - 1u))\n"
        "         ? ((req + ps - 1u) & ~(ps - 1u)) : req;\n"
        "      if (SlabPos && SlabEnd && need <= static_cast<size_t>(SlabEnd - SlabPos)) {\n"
        "         uintptr_t aligned = (SlabPos + ps - 1u) & ~(static_cast<uintptr_t>(ps) - 1u);\n"
        "         if (aligned <= SlabEnd && need <= static_cast<size_t>(SlabEnd - aligned)) {\n"
        "            llvm::sys::MemoryBlock block(reinterpret_cast<void *>(aligned), need);\n"
        "            if (Flags != (llvm::sys::Memory::MF_READ | llvm::sys::Memory::MF_WRITE)) {\n"
        "               EC = llvm::sys::Memory::protectMappedMemory(block, Flags);\n"
        "               if (EC) {\n"
        "                  return llvm::sys::MemoryBlock();\n"
        "               }\n"
        "            }\n"
        "            SlabPos = aligned + need;\n"
        "            EC = std::error_code();\n"
        "            return block;\n"
        "         }\n"
        "      }\n"
        "      const llvm::sys::MemoryBlock *hint = Slabs.empty() ? NearBlock : &Slabs.back();\n"
        "      return llvm::sys::Memory::allocateMappedMemory(NumBytes, hint, Flags, EC);\n"
        "   }\n\n"
        "   std::error_code protectMappedMemory(const llvm::sys::MemoryBlock &Block,\n"
        "                                         unsigned Flags) override {\n"
        "      return llvm::sys::Memory::protectMappedMemory(Block, Flags);\n"
        "   }\n\n"
        "   std::error_code releaseMappedMemory(llvm::sys::MemoryBlock &M) override {\n"
        "      uintptr_t addr = reinterpret_cast<uintptr_t>(M.base());\n"
        "      if (addr != 0) {\n"
        "         for (const llvm::sys::MemoryBlock &slab : Slabs) {\n"
        "            uintptr_t s = reinterpret_cast<uintptr_t>(slab.base());\n"
        "            uintptr_t e = s + static_cast<uintptr_t>(slab.allocatedSize());\n"
        "            if (addr >= s && addr < e) {\n"
        "               M = llvm::sys::MemoryBlock();\n"
        "               return std::error_code();\n"
        "            }\n"
        "         }\n"
        "      }\n"
        "      return llvm::sys::Memory::releaseMappedMemory(M);\n"
        "   }\n\n"
        "private:\n"
        "   static size_t pageSize() {\n"
        "      size_t ps = static_cast<size_t>(llvm::sys::Process::getPageSizeEstimate());\n"
        "      return (ps && (ps & (ps - 1u)) == 0) ? ps : 4096u;\n"
        "   }\n\n"
        "   static bool addGroupSize(uint64_t size, uint32_t align, size_t ps, uintptr_t &total) {\n"
        "      if (size == 0) {\n"
        "         return true;\n"
        "      }\n"
        "      uint64_t a = std::max<uint64_t>(align ? align : 16u, 16u);\n"
        "      if (size > std::numeric_limits<uint64_t>::max() - a - a) {\n"
        "         return false;\n"
        "      }\n"
        "      uint64_t padded = size + a + a;\n"
        "      uint64_t rem = padded % ps;\n"
        "      uint64_t up = rem ? (ps - rem) : 0u;\n"
        "      if (padded > std::numeric_limits<uint64_t>::max() - up - ps) {\n"
        "         return false;\n"
        "      }\n"
        "      uint64_t pageAligned = padded + up + ps;\n"
        "      if (pageAligned > std::numeric_limits<uintptr_t>::max() - total) {\n"
        "         return false;\n"
        "      }\n"
        "      total += static_cast<uintptr_t>(pageAligned);\n"
        "      return true;\n"
        "   }\n\n"
        "   std::vector<llvm::sys::MemoryBlock> Slabs;\n"
        "   uintptr_t SlabPos = 0;\n"
        "   uintptr_t SlabEnd = 0;\n"
        "};\n\n"
        "struct ContiguousMemoryMapperHolder {\n"
        "   ContiguousMemoryMapper Mapper;\n"
        "};\n\n"
        "class ContiguousSectionMemoryManager final\n"
        "   : private ContiguousMemoryMapperHolder,\n"
        "     public llvm::SectionMemoryManager {\n"
        "public:\n"
        "   ContiguousSectionMemoryManager()\n"
        "      : ContiguousMemoryMapperHolder(),\n"
        "        llvm::SectionMemoryManager(&Mapper) {}\n\n"
        "   bool needsToReserveAllocationSpace() override {\n"
        "      return true;\n"
        "   }\n\n"
        "   void reserveAllocationSpace(uintptr_t CodeSize, uint32_t CodeAlign,\n"
        "                               uintptr_t RODataSize, uint32_t RODataAlign,\n"
        "                               uintptr_t RWDataSize, uint32_t RWDataAlign) override {\n"
        "      Mapper.reserve(CodeSize, CodeAlign, RODataSize, RODataAlign,\n"
        "                     RWDataSize, RWDataAlign);\n"
        "   }\n"
        "};\n\n"
        "} // namespace\n\n"
        'extern "C"\n'
        "LLVMMCJITMemoryManagerRef\n"
        "lp_get_default_memory_manager()\n"
        "{\n"
        '   (void)std::getenv("LP_QEMU_CONTIGUOUS_JIT_SLAB_V1");\n'
        "   BaseMemoryManager *mm = new ContiguousSectionMemoryManager();\n"
        "   return reinterpret_cast<LLVMMCJITMemoryManagerRef>(mm);\n"
        "}\n"
    )
    if new_default_mm not in lp_misc_text:
        if lp_misc_text.count(old_default_mm) != 1:
            raise ValueError("unexpected Mesa lp_get_default_memory_manager block")
        lp_misc_text = lp_misc_text.replace(old_default_mm, new_default_mm, 1)
    lp_misc.write_text(lp_misc_text)


def build(out_dir: Path) -> None:
    out_dir = out_dir.resolve()
    product = out_dir.name
    if product not in BASE_BUILDERS:
        raise ValueError("unsupported QEMU Mesa product")
    root = out_dir.parents[1]
    here = Path(__file__).resolve().parent
    identity = json.loads((here / "qemu_llvm_build_identity.json").read_text())
    dependency = Path(os.environ.get(
        "QEMU_MESA_LLVM_DEPENDENCY",
        here / "qemu_llvm" / identity["recipe_sha256"] / product,
    )).resolve()
    artifact = validate(dependency, product, identity)
    base_path, base_sha = BASE_BUILDERS[product]
    base = import_base(root / base_path, base_sha)
    mapping = root / "device/qemu/common/virt_full/hardware/gpu/mesa_kms_mapping/apply_mesa_kms_mapping.py"
    build_id = here / "qemu_build_id"
    build_id_inputs = {name: digest(build_id / name) for name in (
        "apply_mesa_build_id.py",
        "0001-bound-ELF-note-payloads-before-reading-or-advancing.patch",
    )}
    bounds_and_guard = here / "qemu_bounds_and_guard"
    bounds_and_guard_inputs = {name: digest(bounds_and_guard / name) for name in (
        "apply_mesa_bounds_and_guard.py",
        "0001-clip-llvmpipe-partial-4x4-edge-stamps.patch",
        "0002-reserve-kms-dumb-bo-tail-guard-vma.patch",
    )}
    cache_identity = {
        "root": str(root), "product": product, "builder": digest(Path(__file__)),
        "base_builder": base_sha, "mapping": digest(mapping),
        "llvm_manifest": digest(dependency / "manifest.json"),
        "build_id_backport": build_id_inputs,
        "bounds_and_guard_backport": bounds_and_guard_inputs,
    }
    cache_key = hashlib.sha256(json.dumps(cache_identity, sort_keys=True).encode()).hexdigest()
    mesa_repo = root / "third_party/mesa3d"
    work_root = Path(os.environ.get("QEMU_MESA_BUILD_ROOT", mesa_repo / "qemu_llvm_build"))
    work = work_root / product / cache_key[:24]
    source = work / "source"
    output = work / "build"
    install = work / "install"
    package = Path(os.environ.get(
        "MESA_PACKAGE_DIR",
        out_dir / "packages/phone" / ("mesa3d" if product == "armv7a_virt" else "qemu_mesa"),
    )).resolve()
    work.mkdir(parents=True, exist_ok=True)
    stamp = work / "build-inputs.json"
    if stamp.exists():
        if json.loads(stamp.read_text()) != cache_identity:
            raise ValueError("Mesa build cache identity changed")
    elif output.exists():
        raise ValueError("unrecognized Mesa output directory; preserving it")
    stamp.write_text(json.dumps(cache_identity, indent=2) + "\n")
    base.prepare_qemu_mesa_source(mesa_repo, source)
    base.backport_ohos_logger_fixes(source)
    lp_misc = source / "src/gallium/auxiliary/gallivm/lp_bld_misc.cpp"
    lp_misc_text = lp_misc.read_text()
    disasm_call = "   llvm::InitializeNativeTargetDisassembler();\n"
    guarded_disasm_call = (
        "#if defined(__aarch64__)\n"
        "   llvm::InitializeNativeTargetDisassembler();\n"
        "#endif\n"
    )
    if guarded_disasm_call not in lp_misc_text:
        if lp_misc_text.count(disasm_call) != 1:
            raise ValueError("unexpected Mesa gallivm native disassembler initialization")
        lp_misc.write_text(lp_misc_text.replace(disasm_call, guarded_disasm_call, 1))
    patch_qemu_mesa_runtime_fixes(source)
    subprocess.run([sys.executable, str(bounds_and_guard / "apply_mesa_bounds_and_guard.py"),
                    "--source-root", str(source), "--rewind"], check=True)
    subprocess.run([sys.executable, str(mapping), "--source-root", str(source)], check=True)
    subprocess.run([sys.executable, str(build_id / "apply_mesa_build_id.py"),
                    "--source-root", str(source)], check=True)
    subprocess.run([sys.executable, str(bounds_and_guard / "apply_mesa_bounds_and_guard.py"),
                    "--source-root", str(source)], check=True)
    cross = work / "cross.txt"
    sysroot = out_dir / "obj/third_party/musl"
    if product == "armv7a_virt":
        base.write_cross_file(cross, root, sysroot)
    else:
        base.write_cross_file(cross, root, sysroot, base.TARGETS[product])
    pkgconfig = work / "pkgconfig"
    base.write_pkg_config_files(mesa_repo, root, product, pkgconfig)
    subproject = source / "subprojects/llvm"
    subproject.mkdir(parents=True, exist_ok=True)
    meson = (
        "project('ohos_qemu_private_llvm10', 'cpp', version : '10.0.0')\n"
        "has_rtti = false\n"
        "cpp = meson.get_compiler('cpp')\n"
        "private_llvm = cpp.find_library('llvm', dirs : ["
        + meson_string(dependency / "lib") + "], static : true, required : true)\n"
        "dep_llvm = declare_dependency(\n"
        "  include_directories : include_directories("
        + meson_string(dependency / "include") + "),\n"
        "  dependencies : private_llvm,\n"
        "  link_args : ['-ldl', '-lm', '-pthread'],\n"
        "  version : '10.0.0',\n)\n"
    )
    generated = subproject / "meson.build"
    if generated.exists() and generated.read_text() != meson:
        raise ValueError("unexpected private LLVM Meson subproject")
    generated.write_text(meson)
    env = dict(os.environ, PKG_CONFIG_PATH=str(pkgconfig))
    executable = shutil.which("meson")
    if executable is None:
        raise ValueError("Meson is required")
    setup = [
        executable, "setup", str(output), str(source),
        "--force-fallback-for=llvm", "--wrap-mode=nofallback",
        "-Dplatforms=ohos", "-Degl-native-platform=ohos", "-Ddri-drivers=",
        "-Dgallium-drivers=swrast,virgl", "-Dvulkan-drivers=", "-Dgbm=enabled",
        "-Degl=enabled", "-Dgles1=enabled", "-Dgles2=enabled", "-Dopengl=true",
        "-Dglx=disabled", "-Dtools=", "-Dllvm=enabled", "-Ddraw-use-llvm=true",
        "-Dshared-llvm=disabled", "-Dcpp_std=c++17", "-Dcpp_rtti=false",
        "-Dglvnd=false", "-Dshared-glapi=enabled", "-Dshader-cache=disabled",
        "-Ddri-search-path=/system/" + ("lib" if product == "armv7a_virt" else "lib64"),
        "-Dlibdir=lib", "--cross-file=" + str(cross), "--prefix=" + str(install),
    ]
    if (output / "meson-private/coredata.dat").is_file():
        setup.append("--reconfigure")
    subprocess.run(setup, check=True, cwd=source, env=env)
    options = json.loads((output / "meson-info/intro-buildoptions.json").read_text())
    selected = {v["name"]: v["value"] for v in options if v["name"] in (
        "llvm", "draw-use-llvm", "shared-llvm", "cpp_std")}
    if selected != {"llvm": "enabled", "draw-use-llvm": True,
                    "shared-llvm": "disabled", "cpp_std": "c++17"}:
        raise ValueError("Mesa did not select the required LLVM backend")
    jobs = min(int(os.environ.get("BUILD_JOBS", multiprocessing.cpu_count())), 16)
    if jobs < 1:
        raise ValueError("BUILD_JOBS must be positive")
    check_cached_objects(output, PRODUCTS[product][1])
    subprocess.run(["ninja", "-C", str(output), f"-j{jobs}"], check=True, env=env)
    check_cached_objects(output, PRODUCTS[product][1])
    subprocess.run(["ninja", "-C", str(output), "install"], check=True, env=env)
    if product == "armv7a_virt":
        def arm_plt_got_slot_with_ror(call_target: int, plt_disassembly: str) -> int | None:
            import re
            immediates = []
            for pattern in (
                r"\badd\s+r12,\s*pc,\s*#(0x[0-9a-f]+|[0-9]+)(?:,\s*#(0x[0-9a-f]+|[0-9]+))?",
                r"\badd\s+r12,\s*r12,\s*#(0x[0-9a-f]+|[0-9]+)(?:,\s*#(0x[0-9a-f]+|[0-9]+))?",
                r"\bldr\s+pc,\s*\[r12,\s*#(0x[0-9a-f]+|[0-9]+)\]!",
            ):
                match = re.search(pattern, plt_disassembly, re.IGNORECASE)
                if match is None:
                    return None
                imm = int(match.group(1), 0)
                if match.lastindex and match.lastindex >= 2 and match.group(2) is not None:
                    rot = int(match.group(2), 0) % 32
                    if rot:
                        imm = ((imm >> rot) | (imm << (32 - rot))) & 0xFFFFFFFF
                immediates.append(imm)
            return (call_target + 8 + sum(immediates)) & 0xFFFFFFFF

        base.arm_plt_got_slot = arm_plt_got_slot_with_ror
        base.copy_outputs(install, package, root)
    else:
        base.copy_outputs(install, package, root, base.TARGETS[product])
    driver = package / "kms_swrast_dri.so"
    machine = int.from_bytes(driver.read_bytes()[18:20], "little")
    if machine != PRODUCTS[product][1]:
        raise ValueError("Mesa driver target architecture mismatch")
    nm = root / "prebuilts/clang/ohos/linux-x86_64/llvm/bin/llvm-nm"
    symbols = subprocess.check_output([str(nm), "--defined-only", str(driver)], text=True)
    if "llvmpipe_create_screen" not in symbols or "tgsi_exec_machine_run" not in symbols:
        raise ValueError("Mesa is missing llvmpipe or the software fallback")
    exported = subprocess.check_output([str(nm), "-D", "--defined-only", str(driver)], text=True)
    if any("llvm" in row.lower() for row in exported.splitlines()):
        raise ValueError("private LLVM symbols escaped the DRI library")
    # Bind the inner build outputs to the exact immutable dependency.
    validate(dependency, product, identity)
    (package / "mesa-llvm-build-provenance.json").write_text(json.dumps({
        "schema_version": 1, "product": product, "dependency": artifact["recipe_sha256"],
        "llvm_archive_sha256": artifact["files"]["lib/libllvm.a"]["sha256"],
        "driver_sha256": digest(driver), "actual_options": selected,
        "build_inputs": cache_identity, "runtime_gate_passed": False,
    }, indent=2) + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: build_qemu_mesa_llvm.py OUT_DIR")
    build(Path(sys.argv[1]))
