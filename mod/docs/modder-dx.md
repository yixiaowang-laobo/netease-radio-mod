# Modder DX & Framework Helpers

VISE includes runtime profiling, high-DPI UI density scaling, and composable Luau helper libraries for building rich world and roleplay mods without boilerplate or cross-mod conflicts.

## Live Per-Mod Frame-Time Profiler (`vise.perf`)

Every loaded Luau script's tick execution is timed in C++ (`plugins/luau`) with zero setup required. Read the live breakdown from any script using `vise.perf`:

```lua
local snap = vise.perf.stats()
-- snap.ticks, snap.total_last_ms, snap.total_avg_ms, snap.total_max_ms
for _, s in ipairs(snap.scripts) do
    -- Sorted by avg_ms descending:
    -- s.name, s.ticks, s.last_ms, s.avg_ms, s.max_ms, s.total_ms, s.memory_kb, s.handlers, s.timers
    vise.log(string.format("%s: avg=%.2fms max=%.2fms heap=%.0fKiB", s.name, s.avg_ms, s.max_ms, s.memory_kb))
end
```

### API Reference

| Function | Returns | Notes |
|---|---|---|
| `vise.perf.stats()` | `VisePerfStats` | Snapshot of runtime totals (`ticks`, `total_last_ms`, `total_avg_ms`, `total_max_ms`) and per-script entries (`scripts`, sorted by `avg_ms` descending). |
| `vise.perf.reset()` | `()` | Zeroes accumulated per-script and runtime profiler counters/peaks without resetting `vise.stats().ticks` or uptime. |
| `vise.perf.now_ms()` | `number` | Monotonic milliseconds since the Luau runtime started, suitable for benchmarking subsections of your own tick handler. |

### Toggleable Profiler HUD (`scripts/examples/perf_hud.luau`)

Copy `scripts/examples/perf_hud.luau` into your `scripts/` folder alongside `scripts/lib/ui_kit*.luau`:

- **F8** (or **LB + View**) toggles the live top-right profiler HUD panel.
- **F10** (or **LB + RB**) opens the shared Mods menu -> **Perf Profiler** to reset peaks, adjust visible script count, or change the frame-budget warning threshold.

### C++ Core Plugin Tick Stats

Offline hosts and core integrations using `vise::offline::Core` (`core/include/vise/offline_core.hpp`) can query per-plugin tick timing via `core.plugin_tick_perf()` (returning `name`, `ticks`, `last_ms`, `avg_ms`, `max_ms`, `total_ms`) and clear peaks with `core.reset_plugin_tick_perf()`.

---

## Compact 4K `ui_kit` Density Mode

On 1440p and 4K displays, the game's 1080p-measured row spacing can feel overly large when browsing long mod menus. `ui_kit` provides a compact layout density mode with tighter row pitch, highlights, button hints, and HUD spacing — see [Compact density mode (1440p / 4K)](ui/kit.md#compact-density-mode-1440p--4k) in the UI kit guide.

```lua
local UI = require("ui_kit")
UI.set_density("auto") -- switches to "compact" automatically at >= 1440p, "normal" at <= 1080p
```

---

## Entity-Bound Persistent Metadata (`scripts/lib/entity_meta.luau`)

Attach structured key/value metadata to 16-byte GTA VI entity handles (peds, vehicles, objects) with automatic GC cleanup when entities despawn, die, or pass a TTL, plus optional `vise.storage` persistence via stable IDs.

```lua
local EntityMeta = require("entity_meta")

-- Isolated store for a vehicle fuel system
local Fuel = EntityMeta.scope("fuel", {
    prune_interval_s = 1.0,
    prune_dead = false,
    auto_save = true,
})
Fuel:load()

Fuel:on_prune(function(ent, data, reason)
    vise.log("Pruned vehicle metadata (" .. reason .. "), fuel=" .. tostring(data.liters))
end)

-- Attach live metadata and optionally bind a stable ID for persistence across reloads
Fuel:bind_id(veh, "personal_car")
Fuel:patch(veh, { liters = 42.5, grade = "premium" })

vise.on_tick(function(dt)
    EntityMeta.tick(dt) -- ticks default + all scoped stores
end)
```

### Key Features

- **Automatic GC pruning**: `EntityMeta.tick(dt)` periodically checks tracked handles via `ENTITY::DOES_ENTITY_EXIST` (and `ENTITY::IS_ENTITY_DEAD` when `prune_dead = true`) plus per-entry `ttl_s` expiration, firing `on_prune(entity, data, reason)` with `"despawned"`, `"dead"`, `"expired"`, or `"cleared"`.
- **Namespaced scopes**: `EntityMeta.scope(name, opts)` keeps subsystems isolated while sharing a single `EntityMeta.tick(dt)` call.
- **Session persistence**: `bind_id(entity, stable_id)` maps ephemeral 16-byte handles to stable string keys persisted via `save()` / `load()` in `vise.storage` (and auto-flushed on `vise.on_unload` when `auto_save = true`).
- **Offline testability**: Override `EntityMeta.hooks.entity_exists`, `entity_dead`, and `clock` for unit tests without a running game.

---

## Composable Interaction-Prompt Coordinator (`scripts/lib/prompt_hub.luau`)

`prompt_hub` builds on [`prompt_helpers`](ui/prompts.md) to arbitrate GTA VI world interaction prompts across multiple features in one mod and across independent scripts loaded simultaneously.

```lua
local PromptHub = require("prompt_hub")

local trunk = PromptHub.register({
    id = "open_trunk",
    entity = veh,
    offset = { 0, -2.0, 0.3 },
    range = 2.8,
    priority = 20,
    cooldown_s = 0.5,
    text = function()
        return if trunk_open then "CLOSE TRUNK" else "OPEN TRUNK"
    end,
    on_press = function()
        trunk_open = not trunk_open
    end,
})

vise.on_tick(function(dt)
    PromptHub.tick(dt)
end)
```

### Arbitration Rules

1. Prompts belong to a conflict `group` (default `"world"`). Use `PromptHub.set_group_limit(group, n)` if a group should allow more than one simultaneous prompt.
2. Within each group, eligible prompts (enabled, off cooldown, `when()` true, entity exists, within `range`) are ranked by:
   - Higher `priority` first
   - Shorter 3D distance to the player next
   - Deterministic ID tie-break
3. Native prompts are created lazily only for active winners, automatically recreated if the game drops an interaction after a save load, updated in place when dynamic text changes, and removed immediately when displaced or unloaded.
4. **Cross-script coordination**: Separate scripts using `prompt_hub` broadcast lightweight claims on `vise.events` (`"vise.prompt_hub.claim"`). A lower-priority script automatically yields its native slot to a higher-priority peer and reclaims it as soon as the peer moves out of range, releases, or unloads.
