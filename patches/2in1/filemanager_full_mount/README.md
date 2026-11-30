# `2in1` File Manager Full Mount Enable (`const.filemanager.full_mount.enable`)

Tracks GitHub Issue #46 (`https://github.com/harmony-contrib/ohos-qemu/issues/46`).

## Root Cause
`foundation/filemanagement/file_api/interfaces/kits/native/environment/environment_native.cpp` (`GetUserDir`) returns `-DEVICE_NOT_SUPPORTED` (`-801`) unless `const.filemanager.full_mount.enable == "true"`. On `2in1`, `/mnt/user/100/currentUser/filemgr/{Desktop,Documents,Download}` exist and `SystemCapability.FileManagement.File.Environment.FolderObtain` is declared, yet `const.filemanager.full_mount.enable` was unset in `vendor/ohemu/virt/etc/param/product_virt.para`, breaking `OH_Environment_GetUser*` and `tst_qfilesystemmodel` (`rootPath`, `iconProvider`, `nullIconProvider`).

## Why Separate From `product_profile`
`patches/common/device/qemu/usb_midi_shared_device/source_states.json` cryptographically pins `patches/2in1/product_profile/apply.py` and `patches/phone/product_profile/apply.py` via `profile_source_guards`. Managing `const.filemanager.full_mount.enable=true` in this standalone component keeps the `product_profile` scripts byte-identical while applying/rewinding cleanly around `product_profile`, `usb_midi_shared_device`, and `settings_select`.

## Usage
- Enable for `2in1`: `apply.sh --source-root ROOT [--enable]`
- Verify present without writes: `apply.sh --source-root ROOT --require-patched`
- Strip for `phone` or rewind before predecessor guards: `apply.sh --source-root ROOT --disable` (or `--rewind`)
