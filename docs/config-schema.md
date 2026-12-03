# CRASHOUT proposal format

This file is generated from the code (`pcopt_proposal.schema_text`); the export (Report ▸ E) ends with the same text plus the power plans and profiles of the PC. A test fails if the two drift apart.

## How to answer: a CRASHOUT proposal

After your explanation, end the answer with ONE JSON code block in exactly this format (also offer it as a
file named `crashout-proposal.json` if you can create files). The user imports it into CRASHOUT, sees every
change with your reason, and picks what to apply. Nothing in it runs by itself.

Rules:
- Use only the operations listed here; anything else (an app setting, a BIOS option, a command) goes in a
  `note`, with an optional `script` text the user may read and run by hand.
- Give each change a short `why` with the measured number when there is one.
- Do not propose what the sections "Already done" or "The user does not want" list.
- Profile names: 1-20 lower-case letters or `_` (not `stay`). Exe names are lower case, matched as prefixes.
- At most 2000 changes; changes are applied in order (add a profile before its rules).

### Operations

| op | fields | does |
|---|---|---|
| `add_profile` | `profile`, `label`, `priority` (-1000..1000, higher wins), `plan` (GUID, optional), `calm` (bool) | a new profile |
| `set_profile` | `profile`, `fields` {label, priority, plan (null: leave the plan alone), calm} | changes one |
| `remove_profile` | `profile` | removes it, its rules and signals (not the default or away profile) |
| `add_rule` | `profile` + any of `prefix` [exe names], `path` [folders], `hours` ["HH:MM-HH:MM"], `days` [mon..sun] | the profile starts while one of the apps runs, within the hours / days if given; hours alone start it by time |
| `remove_app` | `profile`, `app` | removes an app or folder from its rules |
| `set_signal` | `signal`, `target` (profile, `stay` for live signals, or null = off) | see Signals |
| `calm_app` | `app`, `list` (always / never / auto) | background app slowed down in calm profiles |
| `set_setting` | `key`, `value` | see Settings |
| `note` | `text`, `script` (optional) | shown to the user, never applied |
| `admin` | `action` + its fields | needs administrator rights, see Administrator actions |

### Signals

Learned (an app doing this is learned into the target profile): `asio` = loads an ASIO audio driver; `fullscreen_gpu` = fills the screen and keeps the GPU busy; `vram_headless` = works the GPU with GBs of video memory and no window.
Live (while it holds: the target profile competes, `stay` keeps the PC from the away profile): `call` = an app uses the microphone or the webcam; `recording` = the GPU video encoder is recording; `render` = the CPU is busy for minutes (render, compile); `media` = video or audio is playing; `download` = a large download is running; `remote` = you are connected with Remote Desktop; `battery` = the PC runs on battery.

### Settings (`set_setting` keys)

| key | meaning | allowed |
|---|---|---|
| `mode` | Actions on the PC (observe: none) | observe / act |
| `poll_s` | Agent checks every | 0.5..60 s |
| `hold_s` | Keep profile after app closes | 0..86400 s |
| `away_after_s` | Seconds without input before the away profile | 10..86400 s |
| `monitor.interval_s` | Monitor sample every | 1..600 s |
| `monitor.interval_s_by_profile.<profile>` | Monitor sample interval in that profile | 1..600 s |
| `monitor.min_cpu_core_pct` | Log processes above CPU | 0..10000 %/core |
| `monitor.min_io_kbs` | or above disk I/O | 0..10000000 KB/s |
| `monitor.min_ws_mb` | or above RAM | 0..10000000 MB |
| `monitor.full_every_min` | Snapshot of all processes | 0..1440 min |
| `monitor.keep_days` | Keep monitor files | 1..90 days |
| `alerts.every_min` | Check serious errors every | 0..10080 min |
| `learn.on` | Learn new apps | 0 / 1 |
| `calm.auto` | Calm apps from usage | 0 / 1 |
| `report.keep_summary_days` | Keep daily summaries | 1..3650 days |

### Administrator actions (`admin`)

Applied only after the user accepts them one by one and confirms an administrator prompt; reversible. Core Windows services (security, update, network, audio, the scheduler) are refused.

- `service_start`: set a service's start type: {"service": "<service name>", "start": "manual|disabled|auto|delayed"}
- `plan_value`: set a value of a power plan (AC): {"plan": "<plan GUID>", "setting": "cpu_min|cpu_max|screen_s|disk_s|usb_suspend|aspm", "value": <number>}
- `task`: turn a scheduled task off or on: {"task": "\\Folder\\Task name", "enabled": false|true}
- power plan settings: `cpu_min` (0..100 %), `cpu_max` (1..100 %), `screen_s` (0..86400 s), `disk_s` (0..86400 s), `usb_suspend` (0..1), `aspm` (0..2)

### Example

```json
{"crashout_proposal": 1, "summary": "Streaming gets its own profile; Discord is never slowed down.", "changes": [
 {"op": "add_profile", "profile": "streaming", "label": "Streaming", "priority": 27, "calm": true, "why": "OBS runs 2 h a day next to games"},
 {"op": "add_rule", "profile": "streaming", "prefix": ["obs64.exe"], "why": "starts it"},
 {"op": "calm_app", "app": "discord.exe", "list": "never", "why": "voice chat while playing"},
 {"op": "set_signal", "signal": "recording", "target": "streaming", "why": "any recorder counts"},
 {"op": "admin", "action": "service_start", "service": "SomeVendorUpdater", "start": "manual", "why": "0.4 %/core all day, only needed to update"},
 {"op": "note", "text": "Turn off the overlay in the app's settings: it costs 1 %/core in games.", "why": "not something CRASHOUT can change"}
]}
```
