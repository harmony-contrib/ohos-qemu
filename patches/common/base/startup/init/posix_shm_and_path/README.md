# POSIX `/dev/shm` directory and `init` `PATH` export

Fixes GitHub Issue #45 in the pinned OpenHarmony 7.0 `base/startup/init/services/etc/init.cfg`:

1. **POSIX `shm_open` / `sem_open` (`/dev/shm` missing):** OpenHarmony's musl
   `shm_open()` and `sem_open()` operate on backing files under `/dev/shm`. The
   pinned 7.0 `init.cfg` never creates `/dev/shm`, causing POSIX shared memory
   and named semaphore creation to fail. Adding `"mkdir /dev/shm 01777 root root"`
   right after `"mkdir /dev/fscklogs 0770 root system"` in the `"init"` job
   creates `/dev/shm` with sticky world-writable permissions before services and
   applications start.
2. **`appspawn` `${PATH}` expansion (`PATH` unexported):** The pinned 7.0
   `init.cfg` does not export `PATH` in the `"init"` job, leaving `${PATH}`
   expansion in `appspawn` and inherited service environments without a default
   executable search path. Adding `"export PATH /sbin:/system/bin:/vendor/bin:/bin"`
   right before `"export TMPDIR /data/local/tmp"` exports the standard system
   `PATH` while keeping valid JSON formatting.

## Guard and application

- `check.py` verifies `base/startup/init` `HEAD` (`475fcc1e48db623ea4a9ee03b5408a21a19b99c4`),
  rejects symlinks along the path to `services/etc/init.cfg`, checks exact
  original (`8689c1b1aa4d7d90f262d3ed2920f2943c2332a39b6087665833def217898cf5`)
  or exact patched (`bf90ba02505c06c82d27883ee7fd2f5b8a23539a8b43dfe266e748ea32d37171`)
  bytes, and parses the patched file with `json.loads()` to verify both
  commands appear in the `"init"` job's `"cmds"` array.
- `apply.sh` runs `check.py`, `patches/lib/apply_component_dir.sh`, and
  `check.py --require-patched`, supporting idempotent repeat execution across
  products and ABIs.
- New-package runtime validation must confirm `/dev/shm` (`01777`, `root:root`),
  working `shm_open`/`sem_open`, and expanded `PATH` inside `appspawn`-spawned
  processes on a freshly built QEMU image.
