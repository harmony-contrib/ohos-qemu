# QEMU musl default thread stack size

Tracks GitHub Issue #44.

## Root Cause

OpenHarmony's `third_party/musl` build template (`musl_template.gni`) reads
`device_stack_size` from the product `config.json` when compiling musl to
override the default thread stack size defined in `pthread_impl.h`. The QEMU
product configurations under `vendor/ohemu` omit `device_stack_size`, causing
musl to fall back to its small internal default thread stack size rather than
the expected platform defaults.

## Configured Values

- `arm64_virt` (`vendor/ohemu/qemu_arm64_linux_full/config.json`): `8388608` (8 MiB, 64-bit)
- `x86_64_virt` (`vendor/ohemu/qemu_x86_64_linux_full/config.json`): `8388608` (8 MiB, 64-bit)
- `armv7a_virt` (`vendor/ohemu/qemu_armv7a_linux_full/config.json`): `2097152` (2 MiB, 32-bit)

## Usage

Apply to all existing QEMU product `config.json` files under an OpenHarmony
checkout (or restrict with repeatable `--product PRODUCT` flags):

```sh
bash patches/common/vendor/ohemu/musl_stack_size/apply.sh --source-root /path/to/openharmony
bash patches/common/vendor/ohemu/musl_stack_size/apply.sh --source-root /path/to/openharmony --product arm64_virt
```

Verify that selected products are already patched without modifying files:

```sh
bash patches/common/vendor/ohemu/musl_stack_size/apply.sh --source-root /path/to/openharmony --require-patched
```

Rewind back to the byte-exact pre-patch `config.json` state:

```sh
bash patches/common/vendor/ohemu/musl_stack_size/apply.sh --source-root /path/to/openharmony --rewind
```

## Byte-Preserving Design & Validation Scope

`apply.py` inserts `"  \"device_stack_size\": <N>,\n"` immediately after the
`"  \"api_version\": ...,\n"` line and removes only that line on `--rewind`,
parsing with `json.loads()` before and after each edit while preserving file
permissions and line endings. Because the surrounding bytes are untouched,
`--rewind` restores the exact original SHA-256 across upstream, `phone`, and
`2in1` `config.json` variants without causing hash drift in downstream
exact-state components such as `usb_midi_shared_device`.

Static configuration checks (`--require-patched`) verify only the JSON source
inputs; confirming the compiled musl `DEFAULT_STACK_SIZE` and runtime thread
behavior requires a representative build and QEMU boot validation.
