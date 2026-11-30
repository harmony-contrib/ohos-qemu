# Same-App Foreground & Sibling-Continuation `startAbility` Compatibility (`libabilityms.z.so`)

Tracks GitHub Issue #43 (`https://github.com/harmony-contrib/ohos-qemu/issues/43`).

## Root Cause

1. In `AbilityManagerService::IsCallFromBackground` (`foundation/ability/ability_runtime/services/abilitymgr/src/ability_manager_service.cpp`), `isBackgroundCall` starts as `true`. When a backgrounded `baseQAbility` (`AbilityState::BACKGROUND` / `BACKGROUNDING`) launched sibling `QAbility` windows while the same app process was actively foreground (`APP_STATE_FOREGROUND`, `isFocused`, or `isAbilityForegrounding`), `IsCallFromBackground` fell through to the `abilityState == BACKGROUND` early return without clearing `isBackgroundCall = false`.
2. Furthermore, in single-foreground-window mode (`persist.sceneboard.ispcmode=false`, used on both `2in1` Pad mode and `phone`), when a child `SPECIFIED` `QAbility` closes via `context.terminateSelf()` (`CloseUIAbilityBySCB(..., isUserRequestedExit=false)`), SceneBoard transitions the app momentarily to `APP_STATE_BACKGROUND` (`isFocused=false`) instead of re-foregrounding `baseQAbility`, causing subsequent sibling `startAbility()` calls from `baseQAbility` to fail with `code='201'` (`START_ABILITIES_FROM_BACKGROUND`).
3. On `phone` (`SceneSession::IsPcOrPadEnableActivation() == false`), `SceneSession::DisallowActivationFromPendingBackground` additionally rejects `PendingSessionActivation` unless `sessionInfo->canStartAbilityFromBackground == true` from `UIAbilityLifecycleManager::CheckCallerFromBackground()`.

## Adaptation (`v2`)

- `0001-allow-same-app-foreground-process-startability.patch` (`ability_manager_service.cpp`):
  - Tracks per-process `SPECIFIED` foreground / background / non-user `CloseUIAbilityBySCB` continuation state (revoked immediately if another non-launcher, non-SceneBoard user app foregrounds or if `isUserRequestedExit == true`, and time-bounded to 1500 ms outside non-user sibling self-termination).
  - Allows non-`TERMINATING` `PAGE`->`PAGE` same-bundle (`!empty()` + matching `accessTokenId`) calls in `IsCallFromBackground()` when the process is foreground OR `SPECIFIED`->`SPECIFIED` continuation matches (`OHOS_QEMU_AMS_SAME_APP_FG_CALL_V2`).
- `apply_check_caller_bg.py` (`services/abilitymgr/src/scene_board/ui_ability_lifecycle_manager.cpp`):
  - Sets `hasPermission = true` (`sessionInfo->canStartAbilityFromBackground = true`) inside `CheckCallerFromBackground()` for non-`TERMINATING` same-bundle `PAGE` callers (composable with Issue #48).
