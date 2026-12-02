<div align="center">

<img src="crashout/assets/crashout_preview.png" alt="CRASHOUT" width="160">

# CRASHOUT

**CRASHOUT helps you squeeze the best out of your Windows PC.**

</div>

CRASHOUT watches what you are doing on your PC and switches Windows to the right setup for it. When you open a DAW it moves to the Audio profile, when you start a game it moves to Game, when you leave the PC alone it goes to a quiet Server profile. Each profile has its own power plan, and in Audio and Game the background apps are slowed down so they do not steal CPU time.

On top of that it keeps a light log of what every process costs (CPU, RAM, disk), warns you about serious errors in the event log, tracks what gets installed, and can export everything as one Markdown file to paste into an AI chat or hand to a local agent such as Claude Code.

It is made of three parts:

| Part | What it does | Runs as |
|---|---|---|
| Agent (`pcopt_agent.py`) | Picks the profile, sets the power plan, calms background apps, learns new apps, sends alerts | Your user, at logon, no window |
| Monitor (`PcOptMonitor.exe`) | Samples CPU, RAM and I/O of every process, starts some services only when needed | SYSTEM, at boot |
| Console (`pcopt.py`) | Terminal interface to see everything and change profiles and settings | Your user, when you open it |

## Requirements

| What | Notes |
|---|---|
| Windows 10 or 11, 64 bit | Uses Win32 APIs, power plans and the Task Scheduler |
| Python 3.10 or newer | `python` and `pythonw` on the PATH |
| [rich](https://pypi.org/project/rich/) | The only Python package needed (`pip install -r requirements.txt`) |
| .NET Framework 4 | Already part of Windows; its `csc.exe` compiles the monitor |
| Administrator rights | Only to install the monitor and the optional services script |
| HWiNFO (optional) | With "Shared Memory Support" on, temperatures and watts appear in the Health tab |
| Tailscale (optional) | If installed, the Health tab shows how each device is connected |

## Installation

> [!IMPORTANT]
> The install folder is fixed: `C:\Tools\pc-opt\pcopt`. The monitor and the scripts look for the agent's files there.

1. Clone the repository and install the dependency.

   ```powershell
   git clone https://github.com/290990-collab/crashout.git
   cd crashout
   pip install -r requirements.txt
   ```

2. Copy the code to the install folder. The script runs the tests first and copies nothing if they fail.

   ```powershell
   python scripts\deploy.py
   ```

3. Create your configuration from the example.

   ```powershell
   Copy-Item crashout\config.example.json C:\Tools\pc-opt\pcopt\config.json
   ```

4. From an **elevated** PowerShell, install the monitor. It is compiled on your PC from the source in this repository.

   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\monitor_installa.ps1
   ```

5. From the same elevated PowerShell, register the agent so it starts at every logon with normal user rights.

   ```powershell
   $py = (Get-Command pythonw.exe).Source
   $a = New-ScheduledTaskAction -Execute $py -Argument '-B "C:\Tools\pc-opt\pcopt\pcopt_agent.py"' -WorkingDirectory 'C:\Tools\pc-opt\pcopt'
   $t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
   $p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
   $s = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
   Register-ScheduledTask -TaskName PcOptAgent -Action $a -Trigger $t -Principal $p -Settings $s
   Start-ScheduledTask -TaskName PcOptAgent
   ```

6. Open the console with `C:\Tools\pc-opt\pcopt\pcopt.cmd`. A desktop shortcut to it works fine; the icon is in `assets\crashout-face.ico`.

> [!NOTE]
> The example config uses the standard High performance plan for Audio and Game and Balanced for the rest. Some PCs only have Balanced: in that case CRASHOUT falls back to it and tells you once. Choose the plans you want in the Profiles tab with `P`.

### Optional: audio services on demand

Many audio plugins install licensing and helper services that run all day. `scripts\servizi_audio.ps1` (run as administrator) sets the known ones to Manual, saves their original start type, and lets the monitor start them only while the Audio profile or their app is running. `-Restore` puts everything back as it was. Edit the `$defaults` list in the script for the services you have.

## Manual

### Profiles

| Profile | Starts when | Default plan | Calms background apps |
|---|---|---|---|
| Audio | A DAW is running (Cubase, Ableton Live, FL Studio, Studio One...) | High performance | Yes |
| Game | A program from a game library folder is running (Steam, Epic, EA, Xbox) | High performance | Yes |
| AI model | A local model server is running (llama-server, Ollama...) | Balanced | No |
| Normal | Nothing above is running | Balanced | No |
| Server | Nobody touched mouse or keyboard for 15 minutes | Balanced | No |

How the choice works:

- If more profiles match, the one with the highest priority wins (Audio over Game over AI).
- After the app closes, the profile stays for `hold_s` seconds (60 by default), so a restart of the app does not flip the plan back and forth.
- The power plan changes only when the profile changes. If you pick a plan by hand, it stays until the next switch.
- New apps are learned from what they do: an app that loads an ASIO driver is Audio, a full screen app that keeps the GPU busy is Game, a windowless app holding gigabytes of video memory is AI. You get a notification when it happens, and you can remove a learned app in the Profiles tab.
- You can force a profile at any time (keys `1` to `5`) and go back to automatic with `A`.

"Calm" means that, while Audio or Game runs, the apps in the calm list (and up to 8 apps that the monitor saw using the most CPU) get below normal priority and Windows' efficiency mode. They go back to normal when the profile ends. Processes playing audio, Windows' own processes and the apps that trigger a profile are never touched.

### The console

Move between tabs with `Tab`, the arrow keys or a mouse click. Scroll with the arrows, `PgUp`, `PgDn`, `Home` or the mouse wheel. `Q` quits.

| Tab | What you see | Keys |
|---|---|---|
| Overview | Current profile and why, power plan, CPU, GPU, RAM, disks, top processes | `1`-`5` force a profile, `A` automatic |
| Health | Serious events of the last 7 days, disk health, temperatures, Tailscale, recent installs and changes | `R` check again, `I` mark changes as seen, `A` update audio services |
| Profiles | Each profile with its plan, the apps that start it, learned apps, services and calm apps | `P` change plan, `N` add an open app, `X` remove an app, `C` calm on or off, `L` edit the calm list, `S` save, `U` undo |
| History | Every profile switch with the time and the reason | |
| Report | Time spent in each profile and what each process cost in it | `1` `7` `T` `M` `Y` for 1 day, 7 days, 2 weeks, 1 month, 3 months; `E` export for AI |
| Settings | The main config values, with the CPU and disk they cost now and with your changes | `+` `-` change, `S` save, `U` undo |

Changes in Profiles and Settings are a draft until you press `S`. The config is checked before it is written (profile names, power plan GUIDs, every number within its range), and the previous one is kept as `config.json.bak`. If you quit with unsaved changes, the first `Q` only warns you.

You can also edit `config.json` by hand or let an AI agent do it. The agent and the monitor load it within a few seconds, and a config that does not pass the checks is ignored (the previous one stays, the reason goes to `agent.err`). The console reloads it too. If you have unsaved changes at that moment, `S` is blocked so the outside edit is not overwritten, and `U` reads the file again.

A new power plan for the profile that is active right now is applied at once. Every config change the agent loads is written to `logs\settings.jsonl`. When the monitor thresholds or intervals change inside the period shown, the Report tab says so: the totals stay exact, but the lists of processes before and after the change are not fully comparable.

### Settings

| Setting | Key in `config.json` | Default |
|---|---|---|
| Agent checks every | `poll_s` | 2 s |
| Keep profile after app closes | `hold_s` | 60 s |
| Server profile after idle | `away_after_s` | 15 min |
| Monitor sample every | `monitor.interval_s` | 10 s |
| Monitor sample in Audio | `monitor.interval_s_by_profile.audio` | 2 s |
| Log processes above CPU, disk I/O or RAM | `monitor.min_cpu_core_pct`, `min_io_kbs`, `min_ws_mb` | 0.5 % of a core, 64 KB/s, 300 MB |
| Snapshot of all processes | `monitor.full_every_min` | every 60 min |
| Keep monitor files | `monitor.keep_days` | 14 days |
| Check serious errors every | `alerts.every_min` | 60 min |
| Learn new apps | `learn.on` | on |
| Calm apps from usage | `calm.auto` | on |
| Keep daily summaries | `report.keep_summary_days` | 90 days |

Other things you can edit by hand in `config.json`: profile names, labels and priorities (`profiles`), the apps and folders that start them (`rules`, by exe name prefix or by folder), and `notes`, where you list what you already did on the PC and what you do not want to change. The notes go into the AI export, so an assistant does not suggest the same things again.

### Export for AI

In the Report tab, `E` writes a Markdown file of about 20 KB to `C:\Tools\pc-opt\pcopt\export` and opens the folder. It contains the hardware with driver and BIOS versions, your notes, the profiles, the background programs with their measured cost, recent changes, health findings and the usage report. Your user name and computer name are removed. Nothing is sent anywhere: read the file, then paste it into the chat you want.

### Where the data is

| Path | Content |
|---|---|
| `C:\Tools\pc-opt\pcopt\config.json` | Your configuration |
| `C:\Tools\pc-opt\pcopt\logs\transitions.jsonl` | Every profile switch, with the apps calmed during the profile that ended (also in the History tab) |
| `C:\Tools\pc-opt\pcopt\logs\settings.jsonl` | Every config change: key, old value, new value |
| `C:\Tools\pc-opt\pcopt\logs\agent.err` | Agent errors, if any |
| `C:\Tools\pc-opt\pcopt\logs\report_cache\` | One small summary per day |
| `C:\ProgramData\PcOpt\monitor\` | Monitor data, one CSV per day (older days gzipped) |
| `C:\ProgramData\PcOpt\monitor.err` | Monitor errors, if any |
| `C:\ProgramData\PcOpt\services.json`, `services.log` | Services started on demand and their start and stop times |

You can also print the report without the console:

```powershell
python C:\Tools\pc-opt\pcopt\pcopt_report.py 7
```

### Uninstall

```powershell
# elevated PowerShell
Unregister-ScheduledTask -TaskName PcOptAgent -Confirm:$false
powershell -ExecutionPolicy Bypass -File scripts\servizi_audio.ps1 -Restore   # only if you used it
powershell -ExecutionPolicy Bypass -File scripts\monitor_rimuovi.ps1
Remove-Item C:\Tools\pc-opt\pcopt, C:\ProgramData\PcOpt -Recurse
```

## Development

| Command | What it does |
|---|---|
| `python -m unittest test_pcopt` (inside `crashout`) | Runs the tests, against `config.example.json` |
| `python scripts\deploy.py` | Tests, then copies the changed code to the install folder and restarts the agent |
| `python crashout\assets\icon_gen.py preview.png icon.ico` | Rebuilds the pixel art icon |

If `monitor\PcOptMonitor.cs` changed, `deploy.py` tells you to run `monitor_installa.ps1` again as administrator.
