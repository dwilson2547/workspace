# Schedule I (Schedule 1)

Currently playing. Unity game, modded via [MelonLoader](../melonloader.md) with mods managed by
[Vortex](../vortex.md). On the Steam branch **`alternate-beta`** (Mono) since 2026-12-15; before
that, `beta` (IL2CPP).

## Save backups (where they are, how to make one, how to restore)

Game save backups for Schedule 1 are zips on the network share (Tower, mapped as `Z:` in Windows):
**`Z:\Game Backups\Schedule I\schedule-1-saves_<date>_<time>.zip`**. Each holds every save slot.

To back up, close the game and run from WSL:

```bash
powershell.exe -ExecutionPolicy Bypass -File "$(wslpath -w ~/documents/workspace/tools/scripts/powershell/schedule-1-backup/backup-saves.ps1)"
```

It is manual: nothing runs it on a schedule. Restore steps are in the script's README,
`tools/scripts/powershell/schedule-1-backup/README.md`. **Run it before switching Steam branches or
playing on a new beta build.**

The game also makes its own zip in `Saves\<steam id>\Backups` when a save is loaded, but it reuses
the same file name per slot and game version, so the next load replaces it. Don't rely on it.

## Install paths (this machine)

| Thing | Windows path | WSL path |
|---|---|---|
| Game (Steam, D: library) | `D:\SteamLibrary\steamapps\common\Schedule I` | `/mnt/d/SteamLibrary/steamapps/common/Schedule I` |
| Executable | `…\Schedule I\Schedule I.exe` | `…/Schedule I/Schedule I.exe` |
| Saves (`SaveGame_1` to `SaveGame_5`) | `%USERPROFILE%\AppData\LocalLow\TVGS\Schedule I\Saves\<steam id>` | same, under `/mnt/c/Users/…` |
| Game logs (`Player.log`, `Player-prev.log`) | `%USERPROFILE%\AppData\LocalLow\TVGS\Schedule I` | same, under `/mnt/c/Users/…` |
| MelonLoader logs | `…\Schedule I\MelonLoader\Logs` | `…/Schedule I/MelonLoader/Logs` |

Note the game folder is **"Schedule I"** (Roman numeral, with a space), not "Schedule 1".

## Engine / loader facts

- **The Steam branch decides the engine backend, and mods must match it.** A mod built for one
  fails to load on the other.

  | Steam branch | Backend | How to tell | Mod build needed |
  |---|---|---|---|
  | default, `beta` | IL2CPP | `GameAssembly.dll` in the game root | Il2Cpp |
  | `alternate`, `alternate-beta` | Mono | `MonoBleedingEdge/` in the game root | Mono |

  Seen 2026-12-15 on `alternate-beta`: MelonLoader v0.7.3 itself starts, but LaundryApp, Mod Manager &
  Phone App and MoreDealerCustomers (`.Il2Cpp.dll`) failed to load, and CasinoDirectDeposit loaded with
  errors.
- On the IL2CPP branches:
  - Install the **Il2Cpp** MelonLoader variant.
  - The **.NET 6 Desktop Runtime** is required (an IL2CPP prerequisite). If the game crashes on
    startup, repair .NET 6 first.
- MelonLoader Nexus page for this game: https://www.nexusmods.com/schedule1/mods/1196 (v4.2.0).

## Current state (as documented)

The game folder already contains a working loader — no need to reinstall it unless it breaks. (The
mods on top of it do not work on the current branch, see above.)

- `MelonLoader/`, `version.dll` — MelonLoader is installed (`version.dll` is its proxy).
- `Mods/`, `Plugins/`, `UserData/` — MelonLoader's standard folders are present.
- `vortex.deployment.json` — Vortex is actively managing/deploying mods here.
- Also present: `bepinex/`, `doorstop_config.ini`, `winhttp.dll` — remnants of a BepInEx loader.
  MelonLoader is the active loader; leave BepInEx alone unless a specific mod calls for it, and
  don't run two loaders fighting over the same hooks if something misbehaves.

## Known problem: saves missing from the menu (2026-12-15, beta 0.4.8f9)

**Symptom:** only two of five saves listed after a beta update. **The saves were not lost**; all five
were intact on disk. Mods were not the cause.

- **Cause:** build 0.4.8f9 on `beta` shipped without `Schedule I_Data\StreamingAssets\aa` (the
  localization files). The menu crashed on the "last played" label and stopped drawing the list.
  The files are absent from Steam's manifest for that build, so "Verify files" cannot restore them.
- **How to recognise it:** `SelectedLocale is null` repeated in `Player.log`, then a
  `NullReferenceException` in `SaveDisplay.GetTimeLabel`.
- **Do not save on a build like that:** loading slot 5 gave `LOAD ERROR` for Quests and Shops.
- **Fix:** back up, then switch to `alternate-beta` (Steam > Properties > Betas). Its build has the
  files; slot 5 loaded with no errors and saved normally. ⚠ unverified whether `beta` has been fixed
  since: check that the `aa` folder exists before going back.
- The default branch was still the October build then, older than a 0.4.8 save, so it was not a safe
  rollback.

## Getting back into it (checklist)

1. Launch **Schedule I** once from Steam. Look for the **MelonLoader console** on startup — that
   confirms the loader is alive. If it doesn't appear, re-run the MelonLoader installer against the
   path above.
2. Open **[Vortex](../vortex.md)** (`Black Tree Gaming Ltd\Vortex\Vortex.exe`) → Schedule I profile
   → make sure mods are **enabled and deployed** (Vortex "Deploy Mods" if needed).
3. New mods: download via the mod's **"Mod Manager Download"** button on Nexus (hands off to
   Vortex), enable, deploy, relaunch.
