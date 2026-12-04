#!/usr/bin/env python3
"""Manage const.filemanager.full_mount.enable=true in product_virt.para for 2in1."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import stat
import sys
import tempfile

TARGET_REL = Path("vendor/ohemu/virt/etc/param/product_virt.para")
KEY = "const.filemanager.full_mount.enable"
PARAM_LINE = f"{KEY}=true"


def _no_symlinks(root: Path, target: Path) -> None:
    cursor = target
    while True:
        if cursor.is_symlink():
            raise SystemExit(f"refusing symlinked path: {cursor}")
        if cursor == root or cursor.parent == cursor:
            break
        cursor = cursor.parent


def _resolve_target(root: Path, *, allow_missing_on_disable: bool = False) -> Path | None:
    resolved_root = root.resolve()
    target = resolved_root / TARGET_REL
    _no_symlinks(resolved_root, target)
    if not target.exists():
        if allow_missing_on_disable:
            return None
        raise SystemExit(f"missing required parameter file: {target}")
    info = target.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise SystemExit(f"expected regular file: {target}")
    return target


@contextmanager
def _lock(root: Path):
    marker_dir = root.resolve() / ".ohos-qemu-patches"
    if marker_dir.is_symlink():
        raise SystemExit(f"lock directory must not be a symlink: {marker_dir}")
    marker_dir.mkdir(exist_ok=True)
    lock_path = marker_dir / "filemanager-full-mount.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield
    finally:
        pass


def _atomic_write_preserving_mode(target: Path, text: str) -> None:
    mode = stat.S_IMODE(target.lstat().st_mode)
    fd, tmp_name = tempfile.mkstemp(prefix=".full-mount-", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def _check_conflicts(lines: list[str]) -> None:
    conflicts = [
        line.strip()
        for line in lines
        if line.strip().startswith(f"{KEY}=") and line.strip() != PARAM_LINE
    ]
    if conflicts:
        raise SystemExit(
            f"conflicting {KEY} value(s) in {TARGET_REL}: " + ", ".join(conflicts)
        )


def _apply_enable(root: Path) -> int:
    target = _resolve_target(root)
    with _lock(root):
        text = target.read_text(encoding="utf-8")
        lines = text.splitlines()
        _check_conflicts(lines)
        if lines.count(PARAM_LINE) == 1 and text.endswith("\n"):
            print("filemanager_full_mount: already enabled")
            return 0
        filtered = [line for line in lines if line != PARAM_LINE]
        filtered.append(PARAM_LINE)
        updated = "\n".join(filtered) + "\n"
        if updated != text:
            _atomic_write_preserving_mode(target, updated)
        print("filemanager_full_mount: enabled")
    return 0


def _apply_disable(root: Path, mode_name: str) -> int:
    target = _resolve_target(root, allow_missing_on_disable=True)
    if target is None:
        print(f"filemanager_full_mount: target missing on {mode_name}; nothing to remove")
        return 0
    with _lock(root):
        text = target.read_text(encoding="utf-8")
        lines = text.splitlines()
        filtered = [
            line for line in lines if not line.strip().startswith(f"{KEY}=")
        ]
        if len(filtered) == len(lines):
            print(f"filemanager_full_mount: already absent ({mode_name})")
            return 0
        updated = ("\n".join(filtered) + "\n") if filtered else ""
        _atomic_write_preserving_mode(target, updated)
        print(f"filemanager_full_mount: removed ({mode_name})")
    return 0


def _require_patched(root: Path) -> int:
    target = _resolve_target(root)
    text = target.read_text(encoding="utf-8")
    lines = text.splitlines()
    _check_conflicts(lines)
    if PARAM_LINE not in lines:
        raise SystemExit(f"missing {PARAM_LINE} in {target}")
    print("filemanager_full_mount: verified")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument("--enable", action="store_true")
    parser.add_argument("--disable", action="store_true")
    parser.add_argument("--rewind", action="store_true")
    parser.add_argument("--require-patched", action="store_true")
    args = parser.parse_args()

    selected = sum(
        bool(flag)
        for flag in (args.enable, args.disable, args.rewind, args.require_patched)
    )
    if selected > 1:
        raise SystemExit("pass at most one of --enable, --disable, --rewind, --require-patched")

    if args.require_patched:
        return _require_patched(args.source_root)
    if args.disable:
        return _apply_disable(args.source_root, "disable")
    if args.rewind:
        return _apply_disable(args.source_root, "rewind")
    return _apply_enable(args.source_root)


if __name__ == "__main__":
    raise SystemExit(main())
