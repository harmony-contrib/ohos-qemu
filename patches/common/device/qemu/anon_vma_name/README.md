# QEMU Kernel `CONFIG_ANON_VMA_NAME=y`

Enables `CONFIG_ANON_VMA_NAME=y` across all three QEMU virt kernel defconfigs
(`arm64_virt_defconfig`, `arm_virt_defconfig`, and `x86_64_virt_defconfig`) so
`prctl(PR_SET_VMA, PR_SET_VMA_ANON_NAME, ...)` succeeds inside QEMU guests and
`/proc/<pid>/maps`, `/proc/<pid>/smaps`, and `hidumper --mem <pid>` expose
`[anon:<name>]` VMA annotations (Issue #56).

Prerequisite Kconfig options verified by `apply.py`:
- `CONFIG_PROC_FS=y`
- `CONFIG_ADVISE_SYSCALLS=y`
- `CONFIG_MMU=y`

Lifecycle ordering:
- `--rewind` runs before `usb_midi_shared_device --rewind` so the upstream 24-file
  source vector check sees exact unpatched defconfig checksums.
- Apply and `--require-patched` run after `usb_midi_shared_device` completes.
