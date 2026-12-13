#!/usr/bin/env python3
"""Allow boot-time unsigned HAP installation via ohos.boot.qemu.allow_unsigned_hap."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
from pathlib import Path
import stat
import tempfile


@dataclass(frozen=True)
class HunkSpec:
    name: str
    orig: str
    patched: str


@dataclass(frozen=True)
class FilePatchSpec:
    rel_path: str
    hunks: tuple[HunkSpec, ...]


FILE_PATCHES: tuple[FilePatchSpec, ...] = (
    FilePatchSpec(
        rel_path="foundation/bundlemanager/bundle_framework/services/bundlemgr/src/bundle_install_checker.cpp",
        hunks=(
            HunkSpec(
                name="allow_unsigned_hap_helper",
                orig=(
                    'constexpr const char* USER_DATA_DIR = "/data";\n'
                    "constexpr double INODE_SAFETY_FACTOR = 1.5;\n"
                ),
                patched=(
                    'constexpr const char* USER_DATA_DIR = "/data";\n'
                    'constexpr const char* QEMU_ALLOW_UNSIGNED_HAP_PARAM = "ohos.boot.qemu.allow_unsigned_hap";\n'
                    'constexpr const char* QEMU_ALLOW_UNSIGNED_HAP_BMS_MARKER = "OHOS_QEMU_ALLOW_UNSIGNED_HAP_BMS_V1";\n'
                    "\n"
                    "bool IsQemuAllowUnsignedHap()\n"
                    "{\n"
                    "    return OHOS::system::GetBoolParameter(QEMU_ALLOW_UNSIGNED_HAP_PARAM, false);\n"
                    "}\n"
                    "constexpr double INODE_SAFETY_FACTOR = 1.5;\n"
                ),
            ),
            HunkSpec(
                name="check_multiple_haps_sign_info_fallback",
                orig=(
                    "#ifndef X86_EMULATOR_MODE\n"
                    "        if (verifyRes != ERR_OK) {\n"
                    '            LOG_E(BMS_TAG_INSTALLER, "hap file verify failed, bundlePath: %{public}s", bundlePath.c_str());\n'
                    "            return verifyRes;\n"
                    "        }\n"
                    "#endif\n"
                ),
                patched=(
                    "        if (verifyRes != ERR_OK) {\n"
                    "            if (!IsQemuAllowUnsignedHap()) {\n"
                    '                LOG_E(BMS_TAG_INSTALLER, "hap file verify failed, bundlePath: %{public}s", bundlePath.c_str());\n'
                    "                return verifyRes;\n"
                    "            }\n"
                    "            LOG_W(BMS_TAG_INSTALLER,\n"
                    '                "%{public}s: allowing unverified hap %{public}s (res=%{public}d)",\n'
                    "                QEMU_ALLOW_UNSIGNED_HAP_BMS_MARKER, bundlePath.c_str(), verifyRes);\n"
                    "            Security::Verify::ProvisionInfo fallbackProvision = hapVerifyResult.GetProvisionInfo();\n"
                    "            if (fallbackProvision.bundleInfo.apl.empty()) {\n"
                    '                fallbackProvision.bundleInfo.apl = "normal";\n'
                    "            }\n"
                    "            if (fallbackProvision.bundleInfo.appFeature.empty()) {\n"
                    '                fallbackProvision.bundleInfo.appFeature = "hos_normal_app";\n'
                    "            }\n"
                    "            fallbackProvision.type = Security::Verify::ProvisionType::DEBUG;\n"
                    "            hapVerifyResult.SetProvisionInfo(fallbackProvision);\n"
                    "        }\n"
                ),
            ),
            HunkSpec(
                name="check_provision_info_is_valid_fallback",
                orig=(
                    "    if (!CheckProvisionInfoIsValid(hapVerifyRes)) {\n"
                    "#ifndef X86_EMULATOR_MODE\n"
                    "        return ERR_APPEXECFWK_INSTALL_FAILED_INCOMPATIBLE_SIGNATURE;\n"
                    "#else\n"
                    "        // on emulator if check signature failed clear appid\n"
                    "        for (auto &verifyRes : hapVerifyRes) {\n"
                    "            Security::Verify::ProvisionInfo provisionInfo = verifyRes.GetProvisionInfo();\n"
                    "            provisionInfo.appId = Constants::EMPTY_STRING;\n"
                    "            verifyRes.SetProvisionInfo(provisionInfo);\n"
                    "        }\n"
                    "#endif\n"
                    "    }\n"
                ),
                patched=(
                    "    if (!CheckProvisionInfoIsValid(hapVerifyRes)) {\n"
                    "        if (!IsQemuAllowUnsignedHap()) {\n"
                    "            return ERR_APPEXECFWK_INSTALL_FAILED_INCOMPATIBLE_SIGNATURE;\n"
                    "        }\n"
                    "        for (auto &verifyRes : hapVerifyRes) {\n"
                    "            Security::Verify::ProvisionInfo provisionInfo = verifyRes.GetProvisionInfo();\n"
                    "            provisionInfo.appId = Constants::EMPTY_STRING;\n"
                    "            verifyRes.SetProvisionInfo(provisionInfo);\n"
                    "        }\n"
                    "    }\n"
                ),
            ),
            HunkSpec(
                name="parse_hap_files_bundle_name_fallback",
                orig=(
                    "#ifndef X86_EMULATOR_MODE\n"
                    "        result = CheckBundleName(provisionInfo.bundleInfo.bundleName, newInfo.GetBundleName());\n"
                    "        if (result != ERR_OK) {\n"
                    '            LOG_E(BMS_TAG_INSTALLER, "check provision bundleName failed");\n'
                    "            return result;\n"
                    "        }\n"
                    "#endif\n"
                ),
                patched=(
                    "        if (!IsQemuAllowUnsignedHap()) {\n"
                    "            result = CheckBundleName(provisionInfo.bundleInfo.bundleName, newInfo.GetBundleName());\n"
                    "            if (result != ERR_OK) {\n"
                    '                LOG_E(BMS_TAG_INSTALLER, "check provision bundleName failed");\n'
                    "                return result;\n"
                    "            }\n"
                    "        }\n"
                ),
            ),
        ),
    ),
    FilePatchSpec(
        rel_path="foundation/bundlemanager/bundle_framework/services/bundlemgr/src/base_bundle_installer.cpp",
        hunks=(
            HunkSpec(
                name="verify_code_signature_for_native_files_skip_unsigned",
                orig=(
                    "    if (copyHapToInstallPath_) {\n"
                    '        LOG_D(BMS_TAG_INSTALLER, "hap will be copied to install path, verified code signature later");\n'
                    "        return ERR_OK;\n"
                    "    }\n"
                    '    LOG_D(BMS_TAG_INSTALLER, "begin to verify code signature for native files");\n'
                ),
                patched=(
                    "    if (copyHapToInstallPath_) {\n"
                    '        LOG_D(BMS_TAG_INSTALLER, "hap will be copied to install path, verified code signature later");\n'
                    "        return ERR_OK;\n"
                    "    }\n"
                    "    if (verifyRes_.GetProvisionInfo().profileBlockLength == 0 &&\n"
                    '        OHOS::system::GetBoolParameter("ohos.boot.qemu.allow_unsigned_hap", false)) {\n'
                    '        LOG_W(BMS_TAG_INSTALLER, "OHOS_QEMU_ALLOW_UNSIGNED_HAP_CODESIGN_V1: skipping code signature for unsigned hap");\n'
                    "        return ERR_OK;\n"
                    "    }\n"
                    '    LOG_D(BMS_TAG_INSTALLER, "begin to verify code signature for native files");\n'
                ),
            ),
            HunkSpec(
                name="verify_code_signature_for_hap_skip_unsigned",
                orig=(
                    "ErrCode BaseBundleInstaller::VerifyCodeSignatureForHap(const std::unordered_map<std::string, InnerBundleInfo> &infos,\n"
                    "    const std::string &srcHapPath, const std::string &realHapPath)\n"
                    "{\n"
                    '    LOG_D(BMS_TAG_INSTALLER, "begin to verify code signature for hap or internal hsp");\n'
                    "    auto iter = infos.find(srcHapPath);\n"
                    "    if (iter == infos.end()) {\n"
                    "        return ERR_OK;\n"
                    "    }\n"
                    "    const auto &info = iter->second;\n"
                ),
                patched=(
                    "ErrCode BaseBundleInstaller::VerifyCodeSignatureForHap(const std::unordered_map<std::string, InnerBundleInfo> &infos,\n"
                    "    const std::string &srcHapPath, const std::string &realHapPath)\n"
                    "{\n"
                    '    LOG_D(BMS_TAG_INSTALLER, "begin to verify code signature for hap or internal hsp");\n'
                    "    auto iter = infos.find(srcHapPath);\n"
                    "    if (iter == infos.end()) {\n"
                    "        return ERR_OK;\n"
                    "    }\n"
                    "    if (verifyRes_.GetProvisionInfo().profileBlockLength == 0 &&\n"
                    '        OHOS::system::GetBoolParameter("ohos.boot.qemu.allow_unsigned_hap", false)) {\n'
                    '        LOG_W(BMS_TAG_INSTALLER, "OHOS_QEMU_ALLOW_UNSIGNED_HAP_CODESIGN_V1: skipping code signature for unsigned hap");\n'
                    "        return ERR_OK;\n"
                    "    }\n"
                    "    const auto &info = iter->second;\n"
                ),
            ),
        ),
    ),
    FilePatchSpec(
        rel_path="base/security/appverify/interfaces/innerkits/appverify/src/provision/provision_verify.cpp",
        hunks=(
            HunkSpec(
                name="appverify_allow_unsigned_hap_helper",
                orig=(
                    "void GetJsonObjectIfExist(const cJSON* obj, const std::string& key, cJSON** out)\n"
                    "{\n"
                    "    if (obj == nullptr || !cJSON_IsObject(obj)) {\n"
                    "        return;\n"
                    "    }\n"
                    "    *out = cJSON_GetObjectItemCaseSensitive(obj, key.c_str());\n"
                    "}\n"
                    "} // namespace\n"
                ),
                patched=(
                    "void GetJsonObjectIfExist(const cJSON* obj, const std::string& key, cJSON** out)\n"
                    "{\n"
                    "    if (obj == nullptr || !cJSON_IsObject(obj)) {\n"
                    "        return;\n"
                    "    }\n"
                    "    *out = cJSON_GetObjectItemCaseSensitive(obj, key.c_str());\n"
                    "}\n"
                    "\n"
                    "bool IsQemuAllowUnsignedHap()\n"
                    "{\n"
                    "#ifdef STANDARD_SYSTEM\n"
                    "    char value[16] = {0};\n"
                    '    int ret = GetParameter("ohos.boot.qemu.allow_unsigned_hap", "0", value, sizeof(value));\n'
                    "    if (ret > 0) {\n"
                    "        std::string str(value);\n"
                    '        if (str == "1" || str == "true" || str == "TRUE" || str == "yes" || str == "YES" ||\n'
                    '            str == "on" || str == "ON") {\n'
                    '            HAPVERIFY_LOG_INFO("OHOS_QEMU_ALLOW_UNSIGNED_HAP_APPVERIFY_V1: bypassing debug device UDID check");\n'
                    "            return true;\n"
                    "        }\n"
                    "    }\n"
                    "#endif\n"
                    "    return false;\n"
                    "}\n"
                    "} // namespace\n"
                ),
            ),
            HunkSpec(
                name="parse_and_verify_bypass_udid_when_enabled",
                orig=(
                    "#ifndef X86_EMULATOR_MODE\n"
                    '    HAPVERIFY_LOG_DEBUG("rd device status is %{public}d", g_isRdDevice);\n'
                    "    if ((info.type == ProvisionType::DEBUG && !g_isRdDevice)\n"
                    "        || info.distributionType == Security::Verify::AppDistType::INTERNALTESTING) {\n"
                    "        ret = CheckDeviceID(info);\n"
                    "        if (ret != PROVISION_OK) {\n"
                    "            return ret;\n"
                    "        }\n"
                    "    }\n"
                    "#endif\n"
                ),
                patched=(
                    '    HAPVERIFY_LOG_DEBUG("rd device status is %{public}d", g_isRdDevice);\n'
                    "    if (!IsQemuAllowUnsignedHap() &&\n"
                    "        ((info.type == ProvisionType::DEBUG && !g_isRdDevice)\n"
                    "            || info.distributionType == Security::Verify::AppDistType::INTERNALTESTING)) {\n"
                    "        ret = CheckDeviceID(info);\n"
                    "        if (ret != PROVISION_OK) {\n"
                    "            return ret;\n"
                    "        }\n"
                    "    }\n"
                ),
            ),
        ),
    ),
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


def _atomic_write(path: Path, content: bytes, mode: int) -> None:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".unsigned-hap-", delete=False) as stream:
            tmp_path = Path(stream.name)
            stream.write(content)
            os.fchmod(stream.fileno(), mode)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _adapt_eol(snippet: str, nl: bytes) -> bytes:
    return snippet.encode("ascii").replace(b"\n", nl)


def process_spec(root: Path, spec: FilePatchSpec, *, rewind: bool, require_patched: bool) -> str:
    target = safe_target(root, spec.rel_path)
    if not target.exists():
        if rewind:
            return "skipped-missing"
        raise ValueError(f"missing source file: {target}")

    info = target.lstat()
    raw = target.read_bytes()
    nl = b"\r\n" if b"\r\n" in raw else b"\n"

    updated = raw
    patched_hits = 0
    orig_hits = 0

    for hunk in spec.hunks:
        orig_bytes = _adapt_eol(hunk.orig, nl)
        patched_bytes = _adapt_eol(hunk.patched, nl)
        o_count = updated.count(orig_bytes)
        p_count = updated.count(patched_bytes)
        if o_count == 1 and p_count == 0:
            orig_hits += 1
            if not rewind and not require_patched:
                updated = updated.replace(orig_bytes, patched_bytes, 1)
        elif p_count == 1 and o_count == 0:
            patched_hits += 1
            if rewind:
                updated = updated.replace(patched_bytes, orig_bytes, 1)
        else:
            raise ValueError(
                f"{spec.rel_path} hunk '{hunk.name}' unexpected counts (orig={o_count}, patched={p_count})"
            )

    if require_patched:
        if patched_hits != len(spec.hunks) or orig_hits != 0:
            raise ValueError(f"{spec.rel_path} not completely patched ({patched_hits}/{len(spec.hunks)})")
        return "verified"

    if rewind:
        if patched_hits == 0:
            return "already-rewound"
        _atomic_write(target, updated, stat.S_IMODE(info.st_mode))
        return "rewound"

    if orig_hits == 0:
        return "already-patched"
    _atomic_write(target, updated, stat.S_IMODE(info.st_mode))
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
    for spec in FILE_PATCHES:
        status = process_spec(root, spec, rewind=args.rewind, require_patched=args.require_patched)
        results.append(f"{Path(spec.rel_path).name}={status}")
    print("qemu_allow_unsigned_hap:", ", ".join(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
