"""CRASHOUT alerts: the agent asks the System event log, every cfg["alerts"]["every_min"] minutes (0 = off), for
the serious events logged since the previous check, and shows one Windows notification when there are new ones:
hardware errors (WHEA), blue screens, unexpected shutdowns, GPU driver resets, disk errors that mean data at risk.
Each kind of event is notified at most once a day (a failing USB disk would otherwise notify every hour).
One short PowerShell run per check in a background thread; a second one only to show a notification.
State (last check, what was told when) in alerts.json."""
import json
import os
import subprocess
import threading
import time

import pcopt_core as core
import pcopt_health as hl

FILE = os.path.join(core.HERE, "alerts.json")
AUMID = "CRASHOUT"
ICON = os.path.join(core.HERE, "assets", "crashout-face.ico")
QUIET_S = 86400
DEFAULT_EVERY = 60

_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$f = @{LogName = 'System'; Level = 1, 2, 3; StartTime = [datetime]::Parse($env:CO_SINCE)
       ProviderName = 'Microsoft-Windows-WHEA-Logger', 'Microsoft-Windows-Kernel-Power',
                      'Microsoft-Windows-WER-SystemErrorReporting', 'nvlddmkm', 'Display', 'disk', 'stornvme',
                      'storahci', 'Ntfs'}
$ev = @(Get-WinEvent -FilterHashtable $f -MaxEvents 300 | ForEach-Object {
  [pscustomobject]@{prov = $_.ProviderName; id = $_.Id; t = $_.TimeCreated.ToString('yyyy-MM-dd HH:mm:ss');
                    msg = ($_.Message -split "`n")[0]} })
$d = @()
if ($ev | Where-Object { $_.prov -in 'disk', 'stornvme', 'storahci', 'Ntfs' }) {
  $d = @(Get-PhysicalDisk | ForEach-Object { [pscustomobject]@{id = [string]$_.DeviceId; name = $_.FriendlyName} })
}
@{ev = $ev; disks = $d} | ConvertTo-Json -Depth 3 -Compress
"""

_TOAST = r"""
$ErrorActionPreference = 'Stop'
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null
$x = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(
       [Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$t = $x.GetElementsByTagName('text')
[void]$t.Item(0).AppendChild($x.CreateTextNode($env:CO_TITLE))
[void]$t.Item(1).AppendChild($x.CreateTextNode($env:CO_BODY))
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:CO_APP).Show(
  [Windows.UI.Notifications.ToastNotification]::new($x))
"""


def kind(e: dict):
    """Short name of a serious event, or None for one not worth a notification."""
    p, i = e["prov"], e["id"]
    if p == "Microsoft-Windows-WHEA-Logger":
        return "hardware error (WHEA)"
    if p == "Microsoft-Windows-WER-SystemErrorReporting":
        return "blue screen"
    if p == "Microsoft-Windows-Kernel-Power":
        return "unexpected shutdown" if i == 41 else None
    if p == "nvlddmkm" or (p == "Display" and i == 4101):
        return "GPU driver reset"
    if i in hl.SERIOUS:
        return hl.MEANING[i]
    return None


def summarize(events: list, disks: list) -> dict:
    """{key: (text, count)}: one entry per kind of serious event and disk."""
    out = {}
    for e in events:
        k = kind(e)
        if not k:
            continue
        who = hl.disk_of(e["msg"], disks) if e["prov"] in ("disk", "stornvme", "storahci", "Ntfs") else None
        key = f"{e['prov']}/{e['id']}/{who or ''}"
        text = f"{who}: {k}" if who else k
        out[key] = (text, out.get(key, ("", 0))[1] + 1)
    return out


def query(since: str) -> dict:
    env = dict(os.environ, CO_SINCE=since)
    r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], capture_output=True,
                       text=True, timeout=60, creationflags=core.NO_WINDOW, encoding="utf-8", errors="replace",
                       env=env)
    d = json.loads(r.stdout or "{}")
    for k in ("ev", "disks"):
        v = d.get(k)
        d[k] = [] if v is None else v if isinstance(v, list) else [v]
    return d


def register_app() -> None:
    """Name and icon of the notifications (HKCU, no admin rights)."""
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"Software\Classes\AppUserModelId\{AUMID}") as k:
        winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, "CRASHOUT")
        if os.path.exists(ICON):
            winreg.SetValueEx(k, "IconUri", 0, winreg.REG_SZ, ICON)


def toast(title: str, body: str) -> bool:
    try:
        register_app()
        env = dict(os.environ, CO_TITLE=title, CO_BODY=body, CO_APP=AUMID)
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _TOAST], capture_output=True,
                           text=True, timeout=30, creationflags=core.NO_WINDOW, env=env)
        return r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def every_min(cfg: dict) -> int:
    return cfg.get("alerts", {}).get("every_min", DEFAULT_EVERY)


class Alerts:
    def __init__(self, notify=toast, ask=query):
        self.notify, self.ask = notify, ask
        self.busy, self.next = False, 0.0
        self.st = core.read_json(FILE) or {}

    def tick(self, cfg: dict, now: float) -> None:
        """Called on every agent poll; starts a check in the background when one is due."""
        every = every_min(cfg)
        if not every or self.busy or now < self.next:
            return
        self.next, self.busy = now + every * 60, True
        threading.Thread(target=self.check, daemon=True).start()

    def check(self) -> list:
        """One check; returns the lines notified (empty if none)."""
        try:
            started = time.strftime("%Y-%m-%d %H:%M:%S")
            since = self.st.get("last") or time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 3600))
            d = self.ask(since)
            told = self.st.get("told", {})
            now = time.time()
            new = []
            for key, (t, n) in summarize(d["ev"], d["disks"]).items():
                if now - told.get(key, 0) >= QUIET_S:
                    told[key] = now
                    new.append((t, n))
            if new:
                lines = [f"{t} ×{n}" if n > 1 else t for t, n in new]
                self.notify("CRASHOUT: " + ("problem found" if len(new) == 1 else f"{len(new)} problems found"),
                            "; ".join(lines) + ". Details in the Health tab.")
            self.st = {"last": started, "checked": started, "told": {k: v for k, v in told.items()
                                                                       if now - v < QUIET_S * 7}}
            core.write_json(FILE, self.st)
            return [t for t, _ in new]
        except Exception:  # noqa: BLE001  (a failed check is retried at the next interval)
            return []
        finally:
            self.busy = False
