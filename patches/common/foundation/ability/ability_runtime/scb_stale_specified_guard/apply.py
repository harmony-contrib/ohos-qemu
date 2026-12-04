#!/usr/bin/env python3
"""Guard against stale SCB cold relaunch of terminated SPECIFIED sessions (Issue #48)."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat
import subprocess
import tempfile

PROJECT_REL = Path("foundation/ability/ability_runtime")
EXPECTED_HEAD = "6c18fdc9bdef6cfcf5888517cd8ed9448584f6e8"
TARGET_REL = PROJECT_REL / "services/abilitymgr/src/scene_board/ui_ability_lifecycle_manager.cpp"

ANCHOR_TEXT = (
    "    TAG_LOGI(AAFwkTag::ABILITYMGR, \"StartUIAbility session:%{public}d. bundle:%{public}s, ability:%{public}s, \"\n"
    "        \"instanceKey:%{public}s, requestId: %{public}d, scbRequestId: %{public}d, isCallBySCB: %{public}d, \"\n"
    "        \"reuseDelegator: %{public}d, scenarios:%{public}d, requestCode:%{public}d\", sessionInfo->persistentId,\n"
    "        abilityRequest.abilityInfo.bundleName.c_str(), abilityRequest.abilityInfo.name.c_str(),\n"
    "        sessionInfo->instanceKey.c_str(), sessionInfo->requestId, sessionInfo->scbRequestId, isCallBySCB,\n"
    "        sessionInfo->reuseDelegatorWindow, sessionInfo->scenarios, abilityRequest.requestCode);\n"
    "    abilityRequest.sessionInfo = sessionInfo;\n"
)

INSERT_TEXT = (
    "    bool isStaleScbColdTarget = (iter == sessionAbilityMap_.end()) ||\n"
    "        (iter->second != nullptr && iter->second->IsKillPrecedeStart());\n"
    "    if (isCallBySCB && !params.isRestart && !preloadStartCheck && sessionInfo->scbRequestId != 0 &&\n"
    "        abilityRequest.abilityInfo.launchMode == AppExecFwk::LaunchMode::SPECIFIED &&\n"
    "        isStaleScbColdTarget &&\n"
    "        !abilityRequest.want.GetBoolParam(IS_SHELL_CALL, false) &&\n"
    "        !abilityRequest.want.HasParameter(Want::PARAM_RESV_CALLER_BUNDLE_NAME)) {\n"
    "        int32_t targetAppIndex = abilityRequest.want.HasParameter(ServerConstant::DLP_INDEX)\n"
    "            ? abilityRequest.want.GetIntParam(ServerConstant::DLP_INDEX, 0)\n"
    "            : abilityRequest.abilityInfo.appIndex;\n"
    "        auto targetInstanceKey = abilityRequest.want.GetStringParam(Want::APP_INSTANCE_KEY);\n"
    "        for (const auto &[existingSessionId, existingRecord] : sessionAbilityMap_) {\n"
    "            (void)existingSessionId;\n"
    "            if (!existingRecord || existingRecord->IsTerminating()) {\n"
    "                continue;\n"
    "            }\n"
    "            const auto &existingInfo = existingRecord->GetAbilityInfo();\n"
    "            if (existingInfo.bundleName == abilityRequest.abilityInfo.bundleName &&\n"
    "                existingInfo.moduleName == abilityRequest.abilityInfo.moduleName &&\n"
    "                existingInfo.name == abilityRequest.abilityInfo.name &&\n"
    "                existingRecord->GetApplicationInfo().accessTokenId == abilityRequest.appInfo.accessTokenId &&\n"
    "                existingRecord->GetAppIndex() == targetAppIndex &&\n"
    "                existingRecord->GetInstanceKey() == targetInstanceKey) {\n"
    "#if defined(__has_attribute) && __has_attribute(retain)\n"
    "                __attribute__((used, retain))\n"
    "#elif defined(__GNUC__)\n"
    "                __attribute__((used))\n"
    "#endif\n"
    "                static const char kQemuScbStaleSpecifiedGuardMarker[] = \"OHOS_QEMU_SCB_STALE_SPECIFIED_GUARD_V2\";\n"
    "                TAG_LOGW(AAFwkTag::ABILITYMGR,\n"
    "                    \"%{public}s: reject stale SCB SPECIFIED cold relaunch session=%{public}d flag=%{public}s\",\n"
    "                    kQemuScbStaleSpecifiedGuardMarker, sessionInfo->persistentId, sessionInfo->specifiedFlag.c_str());\n"
    "                return ERR_INVALID_VALUE;\n"
    "            }\n"
    "        }\n"
    "    }\n"
)


def resolve_root(raw_root: Path) -> Path:
    if raw_root.is_symlink():
        raise ValueError(f"source root must not be a symlink: {raw_root}")
    root = raw_root.resolve()
    if not root.is_dir():
        raise ValueError(f"source root directory not found: {raw_root}")
    return root


def safe_target(root: Path) -> Path:
    target = root / TARGET_REL
    cursor = target
    while cursor != root:
        if cursor.is_symlink():
            raise ValueError(f"symlink not allowed in path: {cursor}")
        cursor = cursor.parent
    if not target.is_file():
        raise ValueError(f"missing target source file: {target}")
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"expected regular file: {target}")
    return target


def verify_head(root: Path) -> None:
    project_root = root / PROJECT_REL
    if (project_root / ".git").exists():
        head = subprocess.check_output(
            ["git", "-C", str(project_root), "rev-parse", "HEAD"],
            text=True,
        ).strip()
        if head != EXPECTED_HEAD:
            raise ValueError(
                f"{PROJECT_REL} requires pinned HEAD {EXPECTED_HEAD}, found {head}"
            )


def _anchors(raw: bytes) -> tuple[bytes, bytes, bytes]:
    nl = b"\r\n" if b"\r\n" in raw else b"\n"
    anchor = ANCHOR_TEXT.encode("utf-8").replace(b"\n", nl)
    insert = INSERT_TEXT.encode("utf-8").replace(b"\n", nl)
    return anchor, insert, anchor + insert


def plan_edit(target: Path, mode: str) -> tuple[str, tuple[bytes, bytes, int] | None]:
    raw = target.read_bytes()
    file_mode = stat.S_IMODE(target.lstat().st_mode)
    anchor, insert, combined = _anchors(raw)
    anchor_count = raw.count(anchor)
    combined_count = raw.count(combined)

    if anchor_count != 1:
        raise ValueError(f"expected exactly 1 StartUIAbility anchor in {target}, found {anchor_count}")
    if combined_count > 1:
        raise ValueError(f"duplicate scb_stale_specified_guard patch in {target}")

    if mode == "require-patched":
        if combined_count != 1:
            raise ValueError(f"missing Issue #48 scb_stale_specified_guard patch in {target}")
        return "verified", None

    if mode == "rewind":
        if combined_count == 0:
            return "absent", None
        updated = raw.replace(combined, anchor, 1)
        if updated.count(combined) != 0 or updated.count(anchor) != 1:
            raise ValueError(f"rewind verification failed for {target}")
        return "rewound", (raw, updated, file_mode)

    if combined_count == 1:
        return "already_patched", None
    updated = raw.replace(anchor, combined, 1)
    if updated.count(combined) != 1:
        raise ValueError(f"apply verification failed for {target}")
    return "applied", (raw, updated, file_mode)


def atomic_write(path: Path, data: bytes, file_mode: int) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=".scb-stale-specified-", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp, file_mode)
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp is not None and tmp.exists():
            tmp.unlink()


@contextmanager
def component_lock(root: Path):
    marker_dir = root / ".ohos-qemu-patches"
    if marker_dir.is_symlink():
        raise ValueError(f"lock directory must not be a symlink: {marker_dir}")
    marker_dir.mkdir(exist_ok=True)
    fd = os.open(
        marker_dir / "scb-stale-specified-guard.lock",
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )
    with os.fdopen(fd, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--require-patched", action="store_true")
    group.add_argument("--rewind", action="store_true")
    args = parser.parse_args()

    mode = "require-patched" if args.require_patched else "rewind" if args.rewind else "apply"
    try:
        root = resolve_root(args.source_root)
        verify_head(root)
        target = safe_target(root)
        status, edit = plan_edit(target, mode)
        if edit is not None:
            with component_lock(root):
                target = safe_target(root)
                status, edit = plan_edit(target, mode)
                if edit is not None:
                    original, updated, file_mode = edit
                    if target.read_bytes() != original:
                        raise ValueError(f"source changed before write: {target}")
                    atomic_write(target, updated, file_mode)
                    if mode == "rewind":
                        st, _ = plan_edit(target, "rewind")
                        if st != "absent":
                            raise ValueError(f"post-rewind check failed: {target}")
                    else:
                        plan_edit(target, "require-patched")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"error: {exc}") from exc

    print(f"scb_stale_specified_guard: {status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
