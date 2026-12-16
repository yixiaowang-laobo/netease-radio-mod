# ViceHook & ScriptHook-VI Compatibility Layer

VISE includes an official, clean-room MIT compatibility layer so existing **ViceHook** and **ScriptHook-VI** `.asi` plugins can load and run inside VISE without rewriting them, alongside clean-room C/C++ compatibility SDK headers (`sdk/compat/`) for mod authors who want to recompile directly against VISE.

> **Scope note:** Standalone no-loader `xinput1_4.dll` proxy chaining is out of scope. This compatibility layer targets `.asi` plugins loaded by VISE's runtime (`vise_core.dll` and offline hosts).

---

## Quick Start for Players

### Running ScriptHook-VI `.asi` plugins
1. Drop the ScriptHook-VI `.asi` plugin into VISE's `plugins/` folder (no extra DLLs required).
2. VISE's `PluginManager` detects the `shvi_plugin_load` export automatically, creates an isolated VISE ABI 1.4 session for the plugin, passes a complete ABI `1.14` `shvi_api` function table, and invokes `shvi_plugin_unload` on reload or shutdown.
3. Hot-reload (shadow copy) and VISE fault isolation work automatically for ScriptHook-VI plugins.

### Running ViceHook `.asi` plugins
1. Place VISE's clean-room **`ViceHook.dll`** (built by target `vise_compat_vicehook`) in one of:
   - the VISE root folder (next to `vise_core.dll`),
   - `<vise_root>/compat/ViceHook.dll`, or
   - `<vise_root>/plugins/ViceHook.dll`.
2. Drop your ViceHook `.asi` plugin into VISE's `plugins/` folder.
3. On startup, `vise_core.dll` preloads and binds `ViceHook.dll` to VISE Core ABI 1.4 before scanning `plugins/`, so Windows resolves every `.asi`'s `ViceHook.dll` import table directly to VISE's bridge.

---

## Architecture Overview

Both bridges are implemented from scratch in MIT-licensed C++20 on top of **VISE Core ABI 1.4** (`vise.h`):

| Subsystem | VISE Core ABI 1.4 Primitive | ViceHook Bridge (`ViceHook.dll`) | ScriptHook-VI Bridge (`ShviPluginBridge`) |
| :--- | :--- | :--- | :--- |
| Script Fibers | `register_script` / `unregister_script` / `script_wait` | `scriptRegister`, `scriptRegisterAdditionalThread`, `scriptUnregister`, `scriptWait` (`WAIT`) — loader-lock safe queue drained on script tick | `script_register`, `module_unregister`, `script_wait` |
| Per-Frame Ticks | `register_tick` / `unregister_tick` | Internal housekeeping tick | `tick_register`, `module_unregister` |
| Natives | `invoke_native`, `resolve_native_name`, `NativeRegistry` | `nativeInit`, `nativePush64`, `nativeCall`, `nativeExists` (64-bit GTA VI hashes) | `native_init`, `native_push64`, `native_call`, `native_exists` (raw 64-bit hashes, `0x5649... \| atStringHash(name)` engine hashes via `NativeRegistry::find_hash_by_joaat`, plus pure `STRING_HASH`) |
| Keyboard & Pad | `register_key` / `unregister_key` | `keyboardHandlerRegister`, `keyboardHandlerUnregister` (full Win32 transition flags), `blockGameInput`, `getPadState` (dynamic XInput merge) | `keyboard_register`, `input_block` |
| 2D Overlay & Toasts | `register_hud` (`vise_draw_api_v1`) | `drawRect`, `drawText`, `createTexture`, `drawImage`, `showNotification` | Synthetic `UI_DRAW_RECT`, `UI_DRAW_TEXT`, `UI_DISABLE_MENU_CONTROLS`, `notify`, `texture_load`, `draw_image` |
| Game HUD & Spawning | `VISE::_SHOW_OBJECTIVE`, `VISE::_CLEAR_OBJECTIVE`, `VISE::_SHOW_HINT`, `VISE::_CREATE_PED`, `VISE::_CREATE_VEHICLE`, `VISE::_ADD_CASH` | `spawnPed`, `spawnVehicle`, `spawnObject`, `giveWeapon`, `addStoryCash` | `hud_subtitle_show`, `hud_subtitle_clear`, `hud_help_show`, `hud_help_clear`, `ped_create` |
| Target Image & Memory | `target_image`, `PatternScanner`, `invoke_guarded` | `getGameVersion`, `getHookVersion`, `getGameBase`, `logLine` | `game_name`, `game_build`, `game_image`, `game_find`, `game_call`, `log` |

---

## Supported Exports & ABI Coverage

### 1. ViceHook (`ViceHook.dll` + `ViceHook.lib`)

All 26 ViceHook 0.6.0 C exports (plus `scriptRegisterAdditionalThread` alias) are exported with exact unmangled C names and x64 calling conventions:

| Export | Status | Notes |
| :--- | :--- | :--- |
| `scriptRegister`, `scriptRegisterAdditionalThread`, `scriptUnregister`, `scriptWait` | Full | Safe to call inside `DllMain`; fibers run on VISE's cooperative fiber scheduler. Waits >60s are chunked cleanly. |
| `nativeInit`, `nativePush64`, `nativeCall`, `nativeExists` | Full | Thread-local staging buffer (up to 32 arg cells, 16 zero-padded return cells). Supports 16-byte `Entity` and `Vector3` cells. |
| `keyboardHandlerRegister`, `keyboardHandlerUnregister` | Full | Translates VISE `register_key` events into Win32 `KeyboardHandler` parameters (`scanCode`, `isExtended`, `isWithAlt`, `wasDownBefore`, `isUpNow`). |
| `blockGameInput`, `getPadState` | Full | Tracks per-frame block flags; `getPadState` merges connected XInput controllers dynamically without a hard import on `xinput1_4.dll`. |
| `drawRect`, `drawText`, `createTexture`, `drawImage`, `showNotification` | Full | Normalized `0..1` coordinates and `0xRRGGBBAA` colors rendered through VISE's `register_hud` callback; up to 5 stacked corner notifications. |
| `spawnVehicle`, `spawnPed`, `addStoryCash` | Full | Bridged to VISE's verified `VISE::_CREATE_VEHICLE`, `VISE::_CREATE_PED`, and `VISE::_ADD_CASH` natives. |
| `spawnObject`, `giveWeapon` | Conditional | Bridged to `OBJECT::CREATE_OBJECT` / `WEAPON::GIVE_WEAPON_TO_PED` when resolved in the active build's native map. |
| `getGameVersion`, `getHookVersion`, `getGameBase`, `logLine` | Full | Reports target PE COFF timestamp (e.g. `1794606036` for 1.0.2.1), `0x000600`, mapped image base, and forwards logs to VISE. |
| `flowRun` | Safe stub | Writes a clear diagnostic string to `out` and returns `0`. |

### 2. ScriptHook-VI (`shvi_api` ABI 1.0 - 1.14)

Every ScriptHook-VI plugin exporting `shvi_plugin_load` (and optional `shvi_plugin_unload`) receives a full ABI `1.14` `shvi_api` table:

| ABI Version | Functions | Status |
| :--- | :--- | :--- |
| 1.0 | `log`, `game_name`, `game_build`, `is_blocked`, `script_register`, `module_unregister`, `script_wait`, `native_init`, `native_push64`, `native_call`, `keyboard_register` | Full (`global_ptr` returns `NULL` as GTA VI has no global array) |
| 1.1 | `tick_register` | Full |
| 1.2 | `world_get_all`, `entity_ptr` | Returns `SHVI_E_UNSUPPORTED` / `NULL` (direct pool iteration unavailable via public ABI) |
| 1.3 | `static_ptr` | Returns `NULL` |
| 1.4 | `present_register`, `present_unregister` | Full registration/validation/fault-guarded dispatch |
| 1.5 | `native_exists` | Full (raw 64-bit hashes, bare/full JOAAT `0x5649...` engine hashes, synthetic UI natives, `STRING_HASH`) |
| 1.6 - 1.7 | `script_function_call`, `script_object_pin`, `script_object_unpin` | Returns `SHVI_E_UNSUPPORTED` |
| 1.8 | `hud_subtitle_show`, `hud_subtitle_clear`, `hud_help_show`, `hud_help_clear` | Full (bridged to `VISE::_SHOW_OBJECTIVE` / `_CLEAR_OBJECTIVE` / `_SHOW_HINT` / `_CLEAR_MESSAGE_REQUEST`) |
| 1.9 | `script_context_enter`, `script_context_leave`, `script_native_task`, `script_task_is_completed` | Returns `SHVI_E_UNSUPPORTED` |
| 1.10 | `script_owner_tick` | Full (`SHVI_OK` inside script/tick callback, `SHVI_E_NOT_READY` outside) |
| 1.11 | `input_block`, `notify`, `texture_load`, `draw_image` | Full (backed by VISE HUD overlay) |
| 1.12 | `ped_create` | Full (bridged to `VISE::_CREATE_PED`) |
| 1.13 | `game_image` | Full (backed by VISE `target_image`) |
| 1.14 | `game_find`, `game_call` | Full (`PatternScanner` + `invoke_guarded` for 0..12 args; `game_hook`/`game_unhook` return `SHVI_E_UNSUPPORTED` by design) |

---

## Recompiling Mods Directly with `sdk/compat/`

Mod authors can include VISE's MIT compatibility SDK headers directly via CMake (`vise::compat_sdk`) or by adding `sdk/compat/` to their include path:

- **ViceHook source compatibility:** `#include <vicehook/main.h>`, `#include <vicehook/nativecaller.h>`, `#include <vicehook/types.h>` (link against `ViceHook.lib` from target `vise_compat_vicehook`).
- **ScriptHook-VI source compatibility:** `#include <shvi/shvi.h>` (C11) or `#include <shvi/shvi.hpp>` (C++20).
- **Migrating to native VISE ABI 1.4:** `#include <vise_compat.hpp>` provides `EntityRef`, `Vec3Cell`, `engine_hash()`, `wait_ms()`, and `invoke_hash<R>()` directly on top of `<vise.hpp>` with zero external DLL dependencies.
