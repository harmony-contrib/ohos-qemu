# `third_party/vulkan-loader` OHOS Surface Dispatch & Null-Surface Guards

Fixes OHOS `VkSurfaceKHR` ICD tracking and null-surface dereferences in `third_party/vulkan-loader/loader/wsi.{h,c}`:

1. `0001-dispatch-and-track-ohos-surfaces-per-icd.patch`: Adds `VkIcdSurfaceOHOS ohos_surf` to `VkIcdSurface` in `wsi.h` and updates `terminator_CreateSurfaceOHOS` in `wsi.c` to allocate an indexed `VkIcdSurface` (`allocate_icd_surface_struct`) and populate per-ICD `surface_list` entries, matching other WSI platforms.
2. `0002-guard-null-surface-in-wsi-terminators.patch`: Guards against `VK_NULL_HANDLE` surface handles before casting to `VkIcdSurface *` and reading `surface_index` in `terminator_GetPhysicalDeviceSurfaceSupportKHR`, `terminator_GetPhysicalDeviceSurfaceCapabilitiesKHR`, and `terminator_CreateSwapchainKHR`, logging an error and returning `VK_ERROR_SURFACE_LOST_KHR` (with zeroed `pSurfaceCapabilities` for capabilities queries). Prevents `SIGSEGV` at `VkIcdSurface::surface_index` offset `0x40` seen when `QBasicPlatformVulkanInstance::supportsPresent` passes `VK_NULL_HANDLE` before `QOhosSurface` creation (Issue #47).
