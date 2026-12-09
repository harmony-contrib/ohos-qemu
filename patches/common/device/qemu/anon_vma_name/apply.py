#!/usr/bin/env python3
"""Enable CONFIG_ANON_VMA_NAME=y in QEMU virt kernel defconfigs cleanly and reversibly."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
import tempfile

DEFCONFIG_PATHS: tuple[str, ...] = (
    "device/qemu/common/virt_full/kernel/arm64_virt_defconfig",
    "device/qemu/common/virt_full/kernel/arm_virt_defconfig",
    "device/qemu/common/virt_full/kernel/x86_64_virt_defconfig",
)

UNPATCHED_LINE = b"# CONFIG_ANON_VMA_NAME is not set"
PATCHED_LINE = b"CONFIG_ANON_VMA_NAME=y"
PREREQ_LINES: tuple[bytes, ...] = (
    b"CONFIG_PROC_FS=y",
    b"CONFIG_ADVISE_SYSCALLS=y",
    b"CONFIG_MMU=y",
)


def resolve_source_root(raw_root: Path) -> Path:
    if raw_root.is_symlink():
        raise ValueError(f"source root must not be a symlink: {raw_root}")
    root = raw_root.resolve()
    if not root.is_dir():
        raise ValueError(f"source root directory not found: {raw_root}")
    return root


def safe_target(root: Path, relative: str) -> Path:
    target = root / relative
    cursor = target
    while cursor != root:
        if cursor.is_symlink():
            raise ValueError(f"symlink not allowed in path: {cursor}")
        cursor = cursor.parent
    if target.exists():
        info = target.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"expected regular file: {target}")
    return target


def _split_line_eol(line: bytes) -> tuple[bytes, bytes]:
    if line.endswith(b"\r\n"):
        return line[:-2], b"\r\n"
    if line.endswith(b"\n"):
        return line[:-1], b"\n"
    return line, b""


def _atomic_write(path: Path, content: bytes, mode: int) -> None:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".anon-vma-", delete=False) as stream:
            tmp_path = Path(stream.name)
            stream.write(content)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _inspect_lines(raw: bytes, path: Path) -> tuple[list[bytes], list[int], list[int], set[bytes]]:
    lines = raw.splitlines(keepends=True)
    unpatched_idxs: list[int] = []
    patched_idxs: list[int] = []
    bodies: set[bytes] = set()
    for idx, line in enumerate(lines):
        body, _ = _split_line_eol(line)
        bodies.add(body)
        if body == UNPATCHED_LINE:
            unpatched_idxs.append(idx)
        elif body == PATCHED_LINE:
            patched_idxs.append(idx)
    if len(unpatched_idxs) > 1 or len(patched_idxs) > 1:
        raise ValueError(f"duplicate ANON_VMA_NAME entries in {path}")
    if unpatched_idxs and patched_idxs:
        raise ValueError(f"conflicting ANON_VMA_NAME entries in {path}")
    if not unpatched_idxs and not patched_idxs:
        raise ValueError(f"missing ANON_VMA_NAME entry in {path}")
    return lines, unpatched_idxs, patched_idxs, bodies


def _check_prereqs(bodies: set[bytes], path: Path) -> None:
    missing = [req.decode("ascii") for req in PREREQ_LINES if req not in bodies]
    if missing:
        raise ValueError(f"missing kernel prerequisite(s) {', '.join(missing)} in {path}")


def process_file(path: Path, *, rewind: bool, require_patched: bool) -> str:
    if not path.exists():
        if rewind:
            return "skipped-missing"
        raise ValueError(f"missing kernel defconfig: {path}")

    info = path.lstat()
    raw = path.read_bytes()
    lines, unpatched_idxs, patched_idxs, bodies = _inspect_lines(raw, path)

    if require_patched:
        _check_prereqs(bodies, path)
        if len(patched_idxs) != 1 or unpatched_idxs:
            raise ValueError(f"CONFIG_ANON_VMA_NAME=y not enabled in {path}")
        return "verified"

    if rewind:
        if not patched_idxs:
            return "already-rewound"
        idx = patched_idxs[0]
        _, eol = _split_line_eol(lines[idx])
        lines[idx] = UNPATCHED_LINE + eol
        _atomic_write(path, b"".join(lines), stat.S_IMODE(info.st_mode))
        return "rewound"

    _check_prereqs(bodies, path)
    if patched_idxs:
        return "already-patched"
    idx = unpatched_idxs[0]
    _, eol = _split_line_eol(lines[idx])
    lines[idx] = PATCHED_LINE + eol
    _atomic_write(path, b"".join(lines), stat.S_IMODE(info.st_mode))
    return "patched"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--rewind", action="store_true")
    mode_group.add_argument("--require-patched", action="store_true")
    args = parser.parse_args(argv)

    root = resolve_source_root(args.source_root)
    results = []
    for rel in DEFCONFIG_PATHS:
        target = safe_target(root, rel)
        status = process_file(target, rewind=args.rewind, require_patched=args.require_patched)
        results.append(f"{Path(rel).name}={status}")
    print("anon_vma_name:", ", ".join(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
