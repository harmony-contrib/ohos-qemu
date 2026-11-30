#!/usr/bin/env python3
"""Configure byte-preserving musl device_stack_size in QEMU product config.json."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import stat
import tempfile

PRODUCT_SPECS: dict[str, tuple[str, int]] = {
    "arm64_virt": ("vendor/ohemu/qemu_arm64_linux_full/config.json", 8388608),
    "x86_64_virt": ("vendor/ohemu/qemu_x86_64_linux_full/config.json", 8388608),
    "armv7a_virt": ("vendor/ohemu/qemu_armv7a_linux_full/config.json", 2097152),
}

API_VERSION_LINE_RE = re.compile(r'^([ \t]*)"api_version"\s*:\s*[^,\r\n]+,(\r?\n)$')
FALLBACK_SCALAR_LINE_RE = re.compile(
    r'^([ \t]*)"(?:[^"\\]|\\.)+"\s*:\s*(?:true|false|null|-?\d+(?:\.\d+)?|"(?:[^"\\]|\\.)*"),(\r?\n)$'
)
STACK_SIZE_LINE_RE = re.compile(r'^[ \t]*"device_stack_size"\s*:\s*[^,\r\n]+,\r?\n$')


def is_exact_int(value: object, expected: int) -> bool:
    return type(value) is int and value == expected


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key {key!r}")
        result[key] = value
    return result


def parse_json_object(text: str, path: Path) -> dict[str, object]:
    try:
        doc = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"invalid JSON in {path}: {exc}") from exc
    if not isinstance(doc, dict):
        raise ValueError(f"expected JSON object in {path}")
    return doc


def top_level_indices(lines: list[str]) -> list[int]:
    """Return 0-based line indices that begin at JSON root-object depth."""
    indices: list[int] = []
    depth = 0
    in_string = False
    escaped = False
    for idx, line in enumerate(lines):
        if depth == 1 and not in_string:
            indices.append(idx)
        for ch in line:
            if in_string:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == '"':
                    in_string = False
            elif ch == '"':
                in_string = True
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
    return indices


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
    if target.exists() and not target.is_file():
        raise ValueError(f"expected regular file: {target}")
    return target


def select_targets(root: Path, selected_products: list[str], mode: str) -> list[tuple[str, Path, int]]:
    names = list(dict.fromkeys(selected_products)) if selected_products else list(PRODUCT_SPECS)
    explicit = bool(selected_products)
    targets: list[tuple[str, Path, int]] = []
    for product in names:
        relative, expected = PRODUCT_SPECS[product]
        path = safe_target(root, relative)
        if not path.exists():
            if mode == "rewind" or not explicit:
                continue
            raise ValueError(f"missing required {product} config.json: {path}")
        targets.append((product, path, expected))
    if mode != "rewind" and not targets:
        raise ValueError(f"no QEMU product config.json found under {root}")
    return targets


def read_config(path: Path) -> tuple[bytes, int, str, dict[str, object]]:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f"expected regular file: {path}")
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"non-UTF-8 JSON in {path}: {exc}") from exc
    doc = parse_json_object(text, path)
    return raw, stat.S_IMODE(info.st_mode), text, doc


def verify_patched(path: Path, expected: int) -> None:
    _, _, _, doc = read_config(path)
    if "device_stack_size" not in doc:
        raise ValueError(f"missing device_stack_size in {path}")
    actual = doc["device_stack_size"]
    if not is_exact_int(actual, expected):
        raise ValueError(
            f"device_stack_size mismatch in {path}: expected {expected}, found {actual!r}"
        )


def plan_apply(path: Path, expected: int) -> tuple[bytes, bytes, int] | None:
    raw, mode, text, doc = read_config(path)
    if "device_stack_size" in doc:
        actual = doc["device_stack_size"]
        if is_exact_int(actual, expected):
            return None
        raise ValueError(
            f"conflicting device_stack_size in {path}: expected {expected}, found {actual!r}"
        )
    lines = text.splitlines(keepends=True)
    top_level = top_level_indices(lines)
    api_matches = [
        (idx, match)
        for idx in top_level
        if (match := API_VERSION_LINE_RE.fullmatch(lines[idx])) is not None
    ]
    if len(api_matches) == 1:
        anchor_idx, match = api_matches[0]
    elif len(api_matches) > 1:
        raise ValueError(f"multiple api_version lines in {path}")
    else:
        fallback = [
            (idx, match)
            for idx in top_level
            if (match := FALLBACK_SCALAR_LINE_RE.fullmatch(lines[idx])) is not None
        ]
        if not fallback:
            raise ValueError(f"unable to locate byte-preserving insertion anchor in {path}")
        anchor_idx, match = fallback[0]

    indent, eol = match.groups()
    inserted = f'{indent}"device_stack_size": {expected},{eol}'
    updated_text = "".join([*lines[: anchor_idx + 1], inserted, *lines[anchor_idx + 1 :]])
    updated_doc = parse_json_object(updated_text, path)
    if not is_exact_int(updated_doc.get("device_stack_size"), expected):
        raise ValueError(f"post-edit JSON verification failed for {path}")
    return raw, updated_text.encode("utf-8"), mode


def plan_rewind(path: Path) -> tuple[bytes, bytes, int] | None:
    raw, mode, text, doc = read_config(path)
    if "device_stack_size" not in doc:
        return None
    lines = text.splitlines(keepends=True)
    top_level = top_level_indices(lines)
    matches = [
        idx
        for idx in top_level
        if STACK_SIZE_LINE_RE.fullmatch(lines[idx]) is not None
    ]
    if len(matches) != 1:
        raise ValueError(f"unable to byte-preservingly remove device_stack_size in {path}")
    remove_idx = matches[0]
    updated_text = "".join(line for idx, line in enumerate(lines) if idx != remove_idx)
    updated_doc = parse_json_object(updated_text, path)
    if "device_stack_size" in updated_doc:
        raise ValueError(f"device_stack_size remained after rewind in {path}")
    updated_bytes = updated_text.encode("utf-8")
    if updated_bytes == raw:
        return None
    return raw, updated_bytes, mode


def atomic_write(path: Path, data: bytes, mode: int) -> None:
    descriptor, temp_name = tempfile.mkstemp(prefix=".musl-stack-size-", dir=path.parent)
    temporary = Path(temp_name)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


@contextmanager
def component_lock(root: Path):
    marker_dir = root / ".ohos-qemu-patches"
    if marker_dir.is_symlink():
        raise ValueError(f"component lock directory must not be a symlink: {marker_dir}")
    marker_dir.mkdir(exist_ok=True)
    descriptor = os.open(
        marker_dir / "musl-stack-size.lock",
        os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW,
        0o600,
    )
    with os.fdopen(descriptor, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def build_plans(
    targets: list[tuple[str, Path, int]], mode: str
) -> list[tuple[str, Path, int, tuple[bytes, bytes, int] | None]]:
    plans = []
    for product, path, expected in targets:
        plan = plan_rewind(path) if mode == "rewind" else plan_apply(path, expected)
        plans.append((product, path, expected, plan))
    return plans


def apply_transaction(root: Path, selected_products: list[str], mode: str) -> dict[str, str]:
    targets = select_targets(root, selected_products, mode)
    if mode == "require-patched":
        for _, path, expected in targets:
            verify_patched(path, expected)
        return {product: "verified" for product, _, _ in targets}

    initial_plans = build_plans(targets, mode)
    if not any(plan is not None for _, _, _, plan in initial_plans):
        status = "absent" if mode == "rewind" else "already_patched"
        return {product: status for product, _, _, _ in initial_plans}

    results: dict[str, str] = {}
    with component_lock(root):
        targets = select_targets(root, selected_products, mode)
        plans = build_plans(targets, mode)
        written: list[tuple[Path, bytes, int]] = []
        try:
            for product, path, _, plan in plans:
                if plan is None:
                    results[product] = "absent" if mode == "rewind" else "already_patched"
                    continue
                original, updated, file_mode = plan
                if path.read_bytes() != original:
                    raise ValueError(f"source changed before replacement: {path}")
                written.append((path, original, file_mode))
                atomic_write(path, updated, file_mode)
                results[product] = "rewound" if mode == "rewind" else "applied"
            for _, path, expected in targets:
                if mode == "rewind":
                    if plan_rewind(path) is not None:
                        raise ValueError(f"post-rewind verification failed for {path}")
                else:
                    verify_patched(path, expected)
        except BaseException:
            for path, original, file_mode in reversed(written):
                atomic_write(path, original, file_mode)
            raise
    return results


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, required=True)
    parser.add_argument(
        "--product",
        action="append",
        choices=tuple(PRODUCT_SPECS),
        default=[],
    )
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--require-patched", action="store_true")
    mode_group.add_argument("--rewind", action="store_true")
    args = parser.parse_args()

    mode = "require-patched" if args.require_patched else "rewind" if args.rewind else "apply"
    try:
        root = resolve_source_root(args.source_root)
        results = apply_transaction(root, args.product, mode)
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc

    print(json.dumps({"component": "musl_stack_size", "mode": mode, "products": results}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
