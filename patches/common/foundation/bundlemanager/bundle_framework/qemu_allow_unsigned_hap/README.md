# Boot-Time Unsigned HAP Installation (`qemu_allow_unsigned_hap`)

Enables installing unsigned HAP/HSP packages and bypassing debug-profile UDID checks
when explicitly booted with `ohos.boot.qemu.allow_unsigned_hap=1` (via launcher
`--allow-unsigned-hap`, Windows `-AllowUnsignedHap`, `QEMU_ALLOW_UNSIGNED_HAP=1`,
or `OHOS_QEMU_ALLOW_UNSIGNED_HAP=1`), while keeping standard signature enforcement ON
by default across `arm64_virt`, `armv7a_virt`, and `x86_64_virt`.

Modified upstream targets:
- `foundation/bundlemanager/bundle_framework/services/bundlemgr/src/bundle_install_checker.cpp` (`libbms.z.so`):
  gates `X86_EMULATOR_MODE` signature/bundleName/provision fallbacks behind `OHOS::system::GetBoolParameter("ohos.boot.qemu.allow_unsigned_hap", false)` and populates fallback `apl="normal"`, `appFeature="hos_normal_app"`, `type=DEBUG` so `installd` SELinux labeling and `appspawn` succeed.
- `foundation/bundlemanager/bundle_framework/services/bundlemgr/src/base_bundle_installer.cpp` (`libbms.z.so`):
  skips code-signature enforcement only when `profileBlockLength == 0` and `ohos.boot.qemu.allow_unsigned_hap=1`.
- `base/security/appverify/interfaces/innerkits/appverify/src/provision/provision_verify.cpp` (`libhapverify.z.so`):
  gates debug-profile device UDID checks behind `ohos.boot.qemu.allow_unsigned_hap`.
