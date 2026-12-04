#!/usr/bin/env python3
"""Allow same-bundle foreground/continuation startAbility calls in libabilityms.z.so (Issue #43)."""
import argparse
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[5] / 'lib'))
from exact_source_states import validate_component

PROJECT = 'foundation/ability/ability_runtime'
REVISION = '6c18fdc9bdef6cfcf5888517cd8ed9448584f6e8'
FILES = (
    ('services/abilitymgr/src/ability_manager_service.cpp',
     '5c79649860dabce5b1ef3a6902a38f9aea4b5370b71aa8e06ccfdc9049c4eeb0',
     '474741f3c90cae3580779954788ec7b6b027e34310a5b580277981eec0464ee1'),
)


def validate(root, require_patched=False):
    """Validate pinned HEAD (when .git exists) and exact before/after SHA-256 states."""
    return validate_component(root, PROJECT, REVISION, FILES, require_patched)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--require-patched', action='store_true')
    args = parser.parse_args()
    try:
        patched = validate(args.source_root, require_patched=args.require_patched)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 1
    state = 'patched' if patched else 'pristine'
    print(f'{state}: {PROJECT} ({len(FILES)} file verified)')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
