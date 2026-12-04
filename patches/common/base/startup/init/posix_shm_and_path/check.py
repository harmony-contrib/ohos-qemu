#!/usr/bin/env python3
"""Guard the exact 7.0 init.cfg /dev/shm creation and PATH export."""
import argparse
import hashlib
import json
from pathlib import Path
import subprocess

INIT_REVISION = '475fcc1e48db623ea4a9ee03b5408a21a19b99c4'
ORIGINAL_SHA256 = '8689c1b1aa4d7d90f262d3ed2920f2943c2332a39b6087665833def217898cf5'
PATCHED_SHA256 = 'bf90ba02505c06c82d27883ee7fd2f5b8a23539a8b43dfe266e748ea32d37171'
SHM_CMD = 'mkdir /dev/shm 01777 root root'
PATH_CMD = 'export PATH /sbin:/system/bin:/vendor/bin:/bin'


def digest(data):
    """Return the lowercase SHA-256 hex digest of data."""
    return hashlib.sha256(data).hexdigest()


def repaired(original):
    """Apply the exact /dev/shm and PATH insertions to pinned init.cfg bytes."""
    shm_anchor = b'                "mkdir /dev/fscklogs 0770 root system",\n'
    shm_insert = f'                "{SHM_CMD}",\n'.encode('utf-8')
    path_anchor = b'                "export TMPDIR /data/local/tmp"\n'
    path_insert = f'                "{PATH_CMD}",\n'.encode('utf-8')
    if original.count(shm_anchor) != 1 or original.count(path_anchor) != 1:
        raise ValueError('unknown fixed init.cfg anchor')
    return original.replace(shm_anchor, shm_anchor + shm_insert, 1).replace(
        path_anchor, path_insert + path_anchor, 1
    )


def validate_patched(data):
    """Parse patched init.cfg JSON and verify required init job commands."""
    parsed = json.loads(data.decode('utf-8'))
    init_jobs = [job for job in parsed.get('jobs', []) if job.get('name') == 'init']
    if len(init_jobs) != 1:
        raise ValueError('expected exactly one init job in init.cfg')
    cmds = init_jobs[0].get('cmds', [])
    if not isinstance(cmds, list) or SHM_CMD not in cmds or PATH_CMD not in cmds:
        raise ValueError('patched init.cfg missing /dev/shm or PATH command')


def check_no_symlinks(root, target):
    """Reject any symlink component from root down to target."""
    cursor = target
    while cursor != root:
        if cursor.is_symlink():
            raise SystemExit('init.cfg target contains a source symlink')
        cursor = cursor.parent


def run_git(repo, args):
    """Run git in repo and surface failures as SystemExit."""
    try:
        return subprocess.check_output(['git', '-C', str(repo), *args])
    except (OSError, subprocess.CalledProcessError) as exc:
        raise SystemExit(f'git check failed for {repo}: {exc}') from exc


def main():
    """Verify pinned init HEAD, symlink safety, exact init.cfg bytes, and JSON."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--require-patched', action='store_true')
    parser.add_argument('--product', action='append', default=[])
    args = parser.parse_args()

    root = args.source_root.resolve()
    init = root / 'base/startup/init'
    target = init / 'services/etc/init.cfg'
    check_no_symlinks(root, target)

    head = run_git(init, ['rev-parse', 'HEAD']).decode('utf-8').strip()
    if head != INIT_REVISION:
        raise SystemExit('posix_shm_and_path requires the fixed 7.0 init revision')
    if not target.is_file():
        raise SystemExit('missing init.cfg target')

    original = run_git(init, ['show', 'HEAD:services/etc/init.cfg'])
    if digest(original) != ORIGINAL_SHA256:
        raise SystemExit('unexpected HEAD init.cfg digest; preserving source')

    expected = repaired(original)
    if digest(expected) != PATCHED_SHA256:
        raise SystemExit('unexpected patched init.cfg digest')

    actual = target.read_bytes()
    accepted = (expected,) if args.require_patched else (original, expected)
    if actual not in accepted:
        raise SystemExit('unknown init.cfg edit; preserving source')

    validate_patched(actual if (args.require_patched or actual == expected) else expected)
    print('posix /dev/shm and init PATH checked')


if __name__ == '__main__':
    main()
