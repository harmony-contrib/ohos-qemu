# Stale SCB Cold Relaunch Guard for Terminated `SPECIFIED` Sessions (`libabilityms.z.so`)

Tracks GitHub Issue #48 (`https://github.com/harmony-contrib/ohos-qemu/issues/48`).

## Root Cause

When a `SPECIFIED` `UIAbility` self-terminates via `CloseUIAbilityBySCB`, `AMS` removes it from `UIAbilityLifecycleManager::sessionAbilityMap_`, while `SceneSessionManager::RequestSceneSessionDestructionInner` (`needRemoveSession=false`) keeps the `SceneBoard` session and calls `ResetWantInfo()`, stripping all custom `Want.parameters` (`io.qt.private.abilityInstanceId`, `ohos.aafwk.param.callerBundleName`, etc.) while preserving `specifiedFlag`.

When a child `UIAbility` later exits and `SceneBoard` traverses `callerPersistentId_` back to the terminated session via `StartUIAbilityBySCB(isCallBySCB=1, scbRequestId!=0)`, `UIAbilityLifecycleManager::StartUIAbility` cold-relaunches the bare `Want` directly into the still-running app process without invoking `onAcceptWant()`.

## Adaptation

In `UIAbilityLifecycleManager::StartUIAbility` (`foundation/ability/ability_runtime/services/abilitymgr/src/scene_board/ui_ability_lifecycle_manager.cpp`), when an SCB-initiated (`isCallBySCB && !params.isRestart && !preloadStartCheck && sessionInfo->scbRequestId != 0`) `LaunchMode::SPECIFIED` cold start targets a missing or low-mem-killed `sessionAbilityMap_` slot (`isStaleScbColdTarget = (iter == sessionAbilityMap_.end()) || (iter->second != nullptr && iter->second->IsKillPrecedeStart())`, covering both non-empty and empty `specifiedFlag` sessions left behind by `aa start` + `ResetWantInfo()`), has `!abilityRequest.want.GetBoolParam(IS_SHELL_CALL, false)` and no `Want::PARAM_RESV_CALLER_BUNDLE_NAME`, and a non-terminating sibling matching `(bundleName, moduleName, name, accessTokenId, appIndex, instanceKey)` already exists in `sessionAbilityMap_`, return `ERR_INVALID_VALUE` (`OHOS_QEMU_SCB_STALE_SPECIFIED_GUARD_V2`) so `SceneSessionManager` tears down the stale session via `NotifySessionExceptionInner(..., needRemoveSession=true, startFail=true)`.

## Usage

```sh
bash patches/common/foundation/ability/ability_runtime/scb_stale_specified_guard/apply.sh --source-root /path/to/openharmony
bash patches/common/foundation/ability/ability_runtime/scb_stale_specified_guard/apply.sh --source-root /path/to/openharmony --require-patched
bash patches/common/foundation/ability/ability_runtime/scb_stale_specified_guard/apply.sh --source-root /path/to/openharmony --rewind
```
