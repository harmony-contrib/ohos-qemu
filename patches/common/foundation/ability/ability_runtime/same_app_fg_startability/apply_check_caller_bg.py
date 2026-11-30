#!/usr/bin/env python3
"""Byte-preserving CheckCallerFromBackground same-bundle PAGE edit (Issue #43)."""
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
    "    bool hasPermission =\n"
    "        permission->VerifyCallingPermission(PermissionConstants::PERMISSION_START_ABILITIES_FROM_BACKGROUND) ||\n"
    "        permission->VerifyCallingPermission(PermissionConstants::PERMISSION_START_ABILIIES_FROM_BACKGROUND);\n"
)

INSERT_TEXT = (
    "    if (!hasPermission &&\n"
    "        callerAbility->GetAbilityInfo().type == AppExecFwk::AbilityType::PAGE &&\n"
    "        callerAbility->GetAbilityState() != AbilityState::TERMINATING &&\n"
    "        !callerAbility->GetBundleName().empty() &&\n"
    "        callerAbility->GetBundleName() == sessionInfo->want.GetBundleNameRef()) {\n"
    "        hasPermission = true;\n"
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
        raise ValueError(f"expected exactly 1 CheckCallerFromBackground anchor in {target}, found {anchor_count}")
    if combined_count > 1:
        raise ValueError(f"duplicate CheckCallerFromBackground patch in {target}")

    if mode == "require-patched":
        if combined_count != 1:
            raise ValueError(f"missing Issue #43 CheckCallerFromBackground patch in {target}")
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
    fd, tmp_name = tempfile.mkstemp(prefix=".check-caller-bg-", dir=path.parent)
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
        marker_dir / "ams-check-caller-bg.lock",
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
                    verify_mode = "rewind" if mode == "rewind" else "require-patched"
                    if mode == "rewind":
                        st, _ = plan_edit(target, "apply")
                        if st != "applied" and target.read_bytes() == original:
                            raise ValueError(f"post-rewind check failed: {target}")
                    else:
                        plan_edit(target, "require-patched")
    except (OSError, ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f"error: {exc}") from exc

    print(f"same_app_fg_startability(CheckCallerFromBackground): {status}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
