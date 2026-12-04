#!/usr/bin/env bash
set -euo pipefail
COMPONENT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PATCH_ROOT="$(cd "${COMPONENT_DIR}/../../../../.." && pwd)"

SOURCE_ROOT=""
REQUIRE_PATCHED=0
REWIND=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --source-root)
      [ "$#" -ge 2 ] || { echo "missing value for --source-root" >&2; exit 2; }
      SOURCE_ROOT="$2"
      shift 2
      ;;
    --source-root=*)
      SOURCE_ROOT="${1#*=}"
      shift
      ;;
    --require-patched)
      REQUIRE_PATCHED=1
      shift
      ;;
    --rewind)
      REWIND=1
      shift
      ;;
    -h|--help)
      echo "usage: apply.sh --source-root ROOT [--require-patched | --rewind]"
      exit 0
      ;;
    *)
      echo "unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

if [ -z "${SOURCE_ROOT}" ]; then
  echo "--source-root is required" >&2
  exit 2
fi
if [ "${REQUIRE_PATCHED}" -eq 1 ] && [ "${REWIND}" -eq 1 ]; then
  echo "--require-patched and --rewind cannot be used together" >&2
  exit 2
fi
if [ "${REQUIRE_PATCHED}" -eq 1 ]; then
  python3 "${COMPONENT_DIR}/verify_source.py" --source-root "${SOURCE_ROOT}" --require-patched
  exec python3 "${COMPONENT_DIR}/apply_check_caller_bg.py" --source-root "${SOURCE_ROOT}" --require-patched
fi
if [ "${REWIND}" -eq 0 ]; then
  python3 "${PATCH_ROOT}/lib/apply_exact_component.py" --component-dir "${COMPONENT_DIR}" --source-root "${SOURCE_ROOT}"
  exec python3 "${COMPONENT_DIR}/apply_check_caller_bg.py" --source-root "${SOURCE_ROOT}"
fi

python3 "${COMPONENT_DIR}/apply_check_caller_bg.py" --source-root "${SOURCE_ROOT}" --rewind
exec python3 - "${COMPONENT_DIR}" "${SOURCE_ROOT}" <<'PY'
import fcntl
import hashlib
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


def reverse_stack(root, patches):
    for patch in patches:
        subprocess.run(['git', '-C', str(root), 'apply', '--reverse', '--check', str(patch)], check=True)
        subprocess.run(['git', '-C', str(root), 'apply', '--reverse', '--whitespace=nowarn', str(patch)], check=True)


def prepare_rewind(root, patches, baseline, temporary):
    staged = temporary / 'source'
    allowed = {str(Path(baseline.PROJECT) / entry[0]) for entry in baseline.FILES}
    for relative in allowed:
        target = staged / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(root / relative, target)
    if not baseline.validate(staged, require_patched=True):
        raise ValueError('expected patched state in staged rewind snapshot')
    reverse_stack(staged, patches)
    if baseline.validate(staged):
        raise ValueError('expected pre-state after staged rewind')


def check_project_head(root, baseline):
    project_root = root / baseline.PROJECT
    if (project_root / '.git').exists():
        head = subprocess.check_output(['git', '-C', str(project_root), 'rev-parse', 'HEAD'], text=True).strip()
        if head != baseline.REVISION:
            raise ValueError(f'component requires the pinned OpenHarmony 7.0 project commit {baseline.REVISION}')


def safe_target_digest(root, baseline):
    rel = Path(baseline.PROJECT) / baseline.FILES[0][0]
    target = root / rel
    cursor = target
    while cursor != root:
        if cursor.is_symlink():
            raise ValueError(f'source path must not traverse a symlink: {target}')
        cursor = cursor.parent
    if not target.is_file():
        raise ValueError(f'missing target source file: {target}')
    return hashlib.sha256(target.read_bytes()).hexdigest()


def main():
    component = Path(sys.argv[1]).resolve()
    root = Path(sys.argv[2]).resolve()
    spec = importlib.util.spec_from_file_location('exact_component_baseline', component / 'verify_source.py')
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)

    check_project_head(root, baseline)
    expected_patched = baseline.FILES[0][2]
    if safe_target_digest(root, baseline) != expected_patched:
        print('not at patched state; leaving for forward guards: ' + component.name)
        return 0

    if not baseline.validate(root):
        print('already at pre-state: ' + component.name)
        return 0

    patches = sorted(component.glob('[0-9][0-9][0-9][0-9]-*.patch'), reverse=True)
    if not patches:
        raise ValueError('exact component has no numbered patch stack')

    marker_dir = root / '.ohos-qemu-patches'
    if marker_dir.is_symlink():
        raise ValueError('component lock directory must not be a symlink')
    marker_dir.mkdir(exist_ok=True)
    lock_name = hashlib.sha256((baseline.PROJECT + '/' + component.name).encode()).hexdigest() + '.lock'
    descriptor = os.open(marker_dir / lock_name, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, 'a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if safe_target_digest(root, baseline) != expected_patched or not baseline.validate(root):
            print('already at pre-state: ' + component.name)
            return 0
        with tempfile.TemporaryDirectory(prefix='ohos-exact-rewind-') as scratch:
            prepare_rewind(root, patches, baseline, Path(scratch))
            if not baseline.validate(root, require_patched=True):
                raise ValueError('source changed before verified component rewind')
            reverse_stack(root, patches)
    if baseline.validate(root):
        raise ValueError('expected pre-state after component rewind')
    print('rewound exact component: ' + component.name)
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        raise SystemExit(1)
PY
