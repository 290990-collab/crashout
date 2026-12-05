<div align="center">

<img src="crashout/assets/crashout_preview.png" alt="CRASHOUT" width="160">

# CRASHOUT

**CRASHOUT helps you squeeze the best out of your Windows PC.**

</div>

CRASHOUT watches what you are doing on your PC and switches Windows to the right setup for it: a game starts the Game profile, a PC left alone goes to a quiet Server profile, and you can add a profile for anything else you do (music, video editing, a local AI model...). Each profile can set its own power plan and slow down background apps so they do not steal CPU time from what you are doing.

It also keeps a light log of what every process costs (CPU, RAM, disk), warns you about serious errors in the event log, tracks what gets installed, and exports everything as one Markdown file for an AI assistant, whose answer you can review and apply change by change.

<p align="center"><img src="docs/screenshots/1-overview.png" alt="CRASHOUT console, Overview tab" width="760"></p>

| Part | What it does | Runs as |
|---|---|---|
| Agent (`pcopt_agent.py`) | Picks the profile, sets the power plan, calms background apps, learns new apps, sends alerts | Your user, at logon, no window |
| Monitor (`PcOptMonitor.exe`) | Samples CPU, RAM and I/O of every process, starts some services only when needed, applies the administrator actions you approve | SYSTEM, at boot |
| Console (`pcopt.py`) | Terminal interface: see everything, switch and edit profiles, review AI proposals | Your user, when you open it |

Nothing is sent anywhere: CRASHOUT has no network connection of its own.

## Contents

- [Requirements](#requirements) · [Installation](#installation) · [Uninstall](#uninstall)
- Manual: [How profiles work](#how-profiles-work) · [The console](#the-console) · [Overview](#overview) · [Health](#health) · [Profiles](#profiles) · [History](#history) · [Report](#report) · [AI](#ai) · [Settings](#settings)
- [Editing config.json by hand](#editing-configjson-by-hand) · [Where the data is](#where-the-data-is) · [Development](#development)

## Requirements

| What | Notes |
|---|---|
| Windows 10 or 11, 64 bit | Uses Win32 APIs, power plans and the Task Scheduler |
| Python 3.10 or newer | From [python.org](https://www.python.org/downloads/) with "Add to PATH", or any Python on the PATH |
| [rich](https://pypi.org/project/rich/) | The only Python package needed; the installer adds it |
| .NET Framework 4 | Already part of Windows; its `csc.exe` compiles the monitor |
| Administrator rights | Once, during the install, for the monitor and the scheduled tasks |
| HWiNFO (optional) | With "Shared Memory Support" on, temperatures and watts go into the AI export |
| Tailscale (optional) | If installed, Overview and Health show how each device is connected |

## Installation

1. Download the repository (Code ▸ Download ZIP, then extract it) or clone it.
2. Open PowerShell in that folder and run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File install.ps1
   ```

3. Accept the administrator prompt. When the script ends, open CRASHOUT with the icon on the desktop.

| The installer | |
|---|---|
| Checks | Python 3.10+, installs `rich` |
| Copies | the program to `C:\Tools\pc-opt\pcopt` (tests first) |
| Creates | `config.json` from the example (an existing one is kept), the desktop icon |
| As administrator | compiles and starts the monitor, schedules the agent at logon |

To update, download the new version and run `install.ps1` again: your config and your data are kept.

> [!IMPORTANT]
> A new install starts in **observe mode**: CRASHOUT recognises the profiles, logs every switch and shows it, but changes nothing on the PC (no power plan, no calm, no services). History marks those switches with `(observe)`. When the profiles match what you do, set Settings ▸ *Actions on the PC* to `act` and press `S`.

> [!NOTE]
> The example profiles do not change the power plan: PCs have different plans (a laptop may list only Balanced). Choose one per profile in Profiles with `P`, which lists the plans of this PC and can create a High performance plan when there is none. A plan that is later deleted falls back to Balanced, with one notification.

**Optional: audio services on demand.** Audio plugins often install licensing and helper services that run all day. `install.ps1 -AudioServices` sets the services of known audio vendors (iLok / PACE, Native Instruments, Universal Audio, Waves, Arturia, iZotope, Steinberg and others) that start with Windows to Manual, saving their original start type; the monitor then starts them only while a profile named `audio` is active (make it first with `+` in Profiles: without it the option is skipped). In `C:\ProgramData\PcOpt\services.json` a service can also be started by the program that needs it (`"VendorService": ["@audio", "vendor app.exe"]`); the list is kept when the script runs again.

## Uninstall

```powershell
powershell -ExecutionPolicy Bypass -File uninstall.ps1               # keeps config, logs and monitor data
powershell -ExecutionPolicy Bypass -File uninstall.ps1 -DeleteData   # removes everything
```

Audio services set to Manual by CRASHOUT get their original start type back.

# Manual

## How profiles work

| Profile | Starts when | Default plan | Calms background apps |
|---|---|---|---|
| Game | A program from a game library folder runs (Steam, Epic, EA, Xbox), or an app fills the screen and keeps the GPU busy | not changed | Yes |
| Normal | Nothing above runs | not changed | No |
| Server | Nobody touched mouse or keyboard for 15 minutes | not changed | No |

These are the example profiles: add your own (`+` in Profiles, e.g. Audio for a DAW, AI for a local model server), give them apps (`N`) and a plan (`P`), rename or remove them.

- **Priority.** If more profiles match, the highest priority wins (a new profile goes just below the selected one).
- **Hold.** After the app closes the profile stays for `hold_s` seconds (60), so restarting the app does not flip the plan back and forth.
- **Plan.** The power plan changes only when the profile changes: a plan you pick by hand stays until the next switch. A profile without a plan leaves the plan alone.
- **Calm.** While a calm profile runs, the apps in the calm list and up to 8 apps that the monitor saw using the most CPU get below-normal priority and Windows' efficiency mode. Programs they start meanwhile are put back too. Never touched: processes playing audio, Windows' own processes, the apps that start a profile.
- **Rules.** A profile starts by exe name prefix or by folder, optionally only at some hours and days (`"hours": ["21:00-23:30"], "days": ["fri", "sat"]`; `22:00-02:00` runs past midnight). Hours alone start the profile by time.
- **Manual.** `1`, `2`... (one number per profile) forces a profile, `A` goes back to automatic.

**Learned apps.** New apps are learned from what they do, with a notification. Each signal can go to any profile or be off (`G` in Profiles):

| Signal | An app is learned when it | Default profile |
|---|---|---|
| `asio` | loads an ASIO audio driver (a DAW) | off |
| `fullscreen_gpu` | fills the screen and keeps the GPU 3D engine busy | Game |
| `vram_headless` | holds GBs of video memory with no window (a local AI model) | off |

**Live signals.** They say what you are doing right now and hold only while it lasts. Each one starts a profile, or `stay` (the PC is not treated as unattended, so the away profile waits), or is off:

| Signal | Holds while |
|---|---|
| `call` | an app uses the microphone or the webcam |
| `recording` | the GPU video encoder works (OBS, ShadowPlay, game capture) |
| `render` | the whole CPU is ≥ 60 % busy over a minute (render, compile); off under 40 % |
| `media` | a video plays or an audio stream runs |
| `download` | ≥ 2 MB/s are received over a minute; off under 0.5 MB/s |
| `remote` | you are in a Remote Desktop session |
| `battery` | the PC runs on battery |

## The console

| Key | Everywhere |
|---|---|
| `Tab`, `←` `→`, mouse click | change tab |
| `↑` `↓`, `PgUp` `PgDn`, `Home`, wheel | scroll (select, in Profiles, Settings and AI) |
| `Q` | quit (with unsaved changes the first `Q` only warns) |
| `Esc` | close a list or a prompt (in a list, first clears what you typed) |
| letters in a list | find: the list shows only what contains them |

The keys of what is on screen are always listed at the bottom: a list or a prompt opened inside a tab shows its own. The last message (saved, applied, an error) appears under them and goes away after 15 seconds.

Changes in Profiles and Settings are a **draft** until `S`: an *unsaved changes* badge shows it, `U` drops it. Every save is checked (names, plan GUIDs, every number in its range) and the previous config is kept as `config.json.bak`.

## Overview

<img src="docs/screenshots/1-overview.png" alt="Overview tab" width="680">

| Section | Shows |
|---|---|
| Profile | active profile, auto / manual, power plan, since when, what started it, live signals holding now |
| Status | agent, actions (act / observe), monitor, whether the plan matches the profile, Tailscale (if installed) |
| System | CPU, RAM, GPU, VRAM, GPU temperature |
| Top processes | the 5 that cost the most in the last minute (from the monitor) |
| Disks | free space of every drive |

Keys: `1`, `2`... force a profile, `A` automatic.

## Health

<img src="docs/screenshots/2-health.png" alt="Health tab" width="680">

| Section | Shows |
|---|---|
| Events | last 7 days: hardware errors (WHEA), blue screens, unexpected shutdowns, GPU driver resets, disk and storage errors with the disk they refer to |
| Audio services | audio services added since the set-up, or listed but no longer installed |
| Changes | programs installed or removed, services, startup entries and scheduled tasks added or changed |
| Disks | health of every physical disk as Windows reports it |
| App crashes | apps that crashed, with the module and the kind of error |
| Network | Tailscale devices: direct or relayed (only if Tailscale is installed) |

Keys: `R` check again, `I` mark the changes as seen, `A` update the audio services (one administrator prompt).

The agent also checks the event log every hour (Settings ▸ *Check serious errors every*) and shows a Windows notification for a serious event, at most once a day per kind. Something new that runs in the background (a service, a startup entry, a task) gets a notification too.

## Profiles

<img src="docs/screenshots/3-profiles.png" alt="Profiles tab" width="680">

The list of profiles with their plan and number of apps; below it, the selected profile: what its plan does (CPU min / max, screen and disk off, USB and PCIe saving), its apps (marked when unused for 60 days), learned apps, signals, hours, services, calm apps.

| Key | Does |
|---|---|
| `↑` `↓` | select a profile |
| `P` | power plan: the plans of this PC, "not changed", or a new High performance plan when there is none |
| `N` | add an app: open now, running in the background, or installed; type to find one, or type any name (an exe name prefix) |
| `X` | remove an app (a learned one is forgotten and not learned again) |
| `C` | calm on / off |
| `L` | calm list: always, never, or chosen from usage |
| `G` | where each learned and live signal goes |
| `+` | new profile (type its name) |
| `Del` | remove the profile with its apps and signals (not the default or away profile) |
| `S` / `U` | save / drop the draft |
| `1`, `2`..., `A` | force a profile / automatic |

## History

<img src="docs/screenshots/4-history.png" alt="History tab" width="680">

Every profile switch: when, from, to, why (the app, `away`, `manual`, a signal) and the plan set. `(observe)` marks a switch in observe mode, `(kept)` a plan left as it was; below a switch, the apps calmed during the profile that ended.

## Report

<img src="docs/screenshots/5-report.png" alt="Report tab" width="680">

Per profile: hours spent in it, machine load, and what each process cost: average and highest CPU (% of one core), when the peak happened, how often it ran, disk I/O and RAM. *Other processes* sums the rest, with the idle ones that cost the most below it; *kernel and drivers* is what the processes do not explain. When the monitor settings changed in the period, it says so.

| Key | Does |
|---|---|
| `1` `7` `T` `M` `Y` | 1 day, 7 days, 2 weeks, 1 month, 3 months |
| `E` | export for AI (see below) |

**Export for AI.** `E` writes a Markdown file of about 20 KB to `C:\Tools\pc-opt\pcopt\export` and opens the folder: hardware with driver and BIOS versions, your notes, profiles, background programs with their measured cost, recent changes, health, the usage report, and a last section, *How to answer*, that tells any assistant how to write a proposal ([docs/config-schema.md](docs/config-schema.md)). Your user name and computer name are removed. Read it, then give it to the assistant you want.

## AI

<img src="docs/screenshots/6-ai.png" alt="AI tab with a proposal" width="680">

| Step | |
|---|---|
| 1 | Report ▸ `E`, give the file to an AI assistant |
| 2 | Save its answer as `crashout-proposal.json` (or `.txt`, `.md`) in Downloads: it shows up here by itself. Or copy the answer and press `I` |
| 3 | Every change with its reason, grouped: profiles, signals, calm, settings, administrator actions, suggestions |
| 4 | Select with `Space` (a change or a whole group) or `A`, apply with `S` |

| Key | Does |
|---|---|
| `↑` `↓` `PgUp` `PgDn` | move |
| `Space` / `A` | select the change or group / all or none |
| `S` | apply the selection |
| `D` | discard the proposal |
| `I` | take a proposal from the clipboard |
| `Z` | undo an administrator action |

- Each change is tried on a copy of the config and kept only if the config stays valid; one that cannot apply says why, the rest still applies. The save is the same as `S` in Profiles.
- Suggestions and scripts are shown, never run.
- **Administrator actions** come from a fixed catalog, are never selected by default, and need one Windows prompt; the monitor checks each one again, keeps the previous value and applies it. `Z` puts it back.

  | Action | Changes | Never allowed |
  |---|---|---|
  | `service_start` | a service's start type | core Windows services (security, update, network, audio, the scheduler), services CRASHOUT starts on demand |
  | `plan_value` | CPU min / max, screen off, disk off, USB / PCIe saving of a plan | values outside their range |
  | `task` | a scheduled task on or off | Windows update, security and recovery tasks |

Every import, apply and discard goes to `logs\proposals.jsonl`; administrator actions to `C:\ProgramData\PcOpt\admin.log`.

## Settings

<img src="docs/screenshots/7-settings.png" alt="Settings tab" width="680">

`↑` `↓` select, `+` `-` change, `S` save, `U` undo. *Footprint* shows what CRASHOUT costs now (CPU of agent, monitor and console, disk used and per day) and, with unsaved changes, what it would cost with them.

| Setting | Key in `config.json` | Default |
|---|---|---|
| Actions on the PC | `mode`: `observe` / `act` | `observe` (no key: `act`) |
| Agent checks every | `poll_s` | 2 s |
| Keep profile after app closes | `hold_s` | 60 s |
| Server profile after idle | `away_after_s` | 15 min |
| Monitor sample every | `monitor.interval_s` | 10 s |
| Monitor sample in a profile | `monitor.interval_s_by_profile.<profile>` (shown for each profile that has one, and for a profile named `audio`) | as above |
| Log processes above CPU, I/O, RAM | `monitor.min_cpu_core_pct`, `min_io_kbs`, `min_ws_mb` | 0.5 %/core, 64 KB/s, 300 MB |
| Snapshot of all processes | `monitor.full_every_min` | 60 min |
| Keep monitor files | `monitor.keep_days` | 14 days |
| Check serious errors every | `alerts.every_min` | 60 min (0 = off) |
| Learn new apps | `learn.on` | on |
| Calm apps from usage | `calm.auto` | on |
| Keep daily summaries | `report.keep_summary_days` | 90 days |

## Editing config.json by hand

You can also edit `C:\Tools\pc-opt\pcopt\config.json` by hand or let an AI agent do it. The agent and the monitor load it within seconds; a config that fails the checks is ignored (the previous one stays, the reason goes to `logs\agent.err`). The console reloads it too; with unsaved changes in the console, `S` is blocked so the outside edit is not overwritten.

| Key | |
|---|---|
| `profiles` | name → `label`, `priority`, `plan` (GUID, optional), `calm` |
| `default_profile`, `away_profile` | the profile with nothing running, the one when nobody is at the PC |
| `rules` | `profile` + `prefix` (exe names), `path` (folders), `hours`, `days` |
| `signals` | signal → profile, `stay` (live signals) or `null` |
| `calm` | `apps` (always), `never`, `auto` |
| `learn` | `on`, `never` (apps never learned) |
| `notes` | `done` (what you already did on the PC), `refused` (what you do not want): they go into the AI export so the same advice is not given again |

Every config change the agent loads is written to `logs\settings.jsonl` (key, old value, new value).

## Where the data is

| Path | Content |
|---|---|
| `C:\Tools\pc-opt\pcopt\config.json` | your configuration |
| `C:\Tools\pc-opt\pcopt\logs\` | `transitions.jsonl` (profile switches), `settings.jsonl` (config changes), `proposals.jsonl`, `agent.err`, `report_cache\` (one summary per day) |
| `C:\Tools\pc-opt\pcopt\export\` | the AI exports (the 5 newest) |
| `C:\ProgramData\PcOpt\monitor\` | monitor data, one CSV per day (older days gzipped) |
| `C:\ProgramData\PcOpt\` | `monitor.err`, `services.json` and `services.log`, `admin.log` and `admin_done.json` |

The report also works without the console: `python C:\Tools\pc-opt\pcopt\pcopt_report.py 7`.

## Development

| Command | What it does |
|---|---|
| `python -m unittest test_pcopt` (inside `crashout`) | the tests (a fixed config inside the test file, and `config.example.json`) |
| `python scripts\deploy.py` | tests, then copies the changed code to the install folder and restarts the agent (no administrator rights) |
| `scripts\monitor_install.ps1` (administrator) | compiles and restarts the monitor after a change to `monitor\PcOptMonitor.cs` or the scripts it brings (`deploy.py` says when) |
| `python crashout\assets\icon_gen.py preview.png icon.ico` | rebuilds the pixel art icon |
