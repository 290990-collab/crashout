"""Administrator actions a proposal may carry ({"op": "admin", "action": ..., ...}): a fixed catalog, each action
checked here, described in plain words and reversible (the previous value is kept so it can be put back).
Nothing here runs with administrator rights: applying is the monitor's job (SYSTEM) after one UAC prompt that
writes the approved list to C:\\ProgramData\\PcOpt (phase 3b). An AI-written script is never one of these: it
goes in a "note" and is only shown."""
import ctypes
import hashlib
import json
import os
import re

import pcopt_core as core

SVC_RE = re.compile(r"^[A-Za-z0-9 ._\-]{1,80}$")
TASK_RE = re.compile(r"^\\[^<>:\"|?*\r\n]{1,250}$")
STARTS = ("manual", "disabled", "auto", "delayed")
# power plan settings a proposal may change: name -> (subgroup GUID, setting GUID, low, high, unit)
PLAN_SETTINGS = {
    "cpu_min": ("54533251-82be-4824-96c1-47b60b740d00", "893dee8e-2bef-41e0-89c6-b55d0929964c", 0, 100, "%"),
    "cpu_max": ("54533251-82be-4824-96c1-47b60b740d00", "bc5038f7-23e0-4960-96da-33abaf5935ec", 1, 100, "%"),
    "screen_s": ("7516b95f-f776-4464-8c53-06167f40cc99", "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e", 0, 86400, "s"),
    "disk_s": ("0012ee47-9041-4b5d-9b77-535fba8b1442", "6738e2c4-e8a5-4a42-b16a-e040e769756e", 0, 86400, "s"),
    "usb_suspend": ("2a737441-1930-4402-8d77-b2bebba308a3", "48e6b7a6-50f5-4782-a5d4-53bb8f07e226", 0, 1, ""),
    "aspm": ("501a4d13-42af-4429-9fd1-a8218c268e20", "ee12f906-d277-404b-b6da-e5fa1a576df5", 0, 2, ""),
}
# services a proposal may never change: Windows would not start, update, protect itself or reach the network
PROTECTED = {s.lower() for s in (
    "RpcSs", "RpcEptMapper", "DcomLaunch", "LSM", "SamSs", "Winmgmt", "EventLog", "PlugPlay", "Power", "ProfSvc",
    "BFE", "mpssvc", "WinDefend", "WdNisSvc", "SecurityHealthService", "Sense", "wscsvc", "wuauserv", "UsoSvc",
    "TrustedInstaller", "BITS", "CryptSvc", "Dhcp", "Dnscache", "NlaSvc", "nsi", "LanmanWorkstation", "AudioSrv",
    "AudioEndpointBuilder", "Schedule", "SystemEventsBroker", "TimeBrokerSvc", "CoreMessagingRegistrar",
    "gpsvc", "UserManager", "StateRepository", "AppXSvc", "ClipSVC", "KeyIso", "VaultSvc", "WinHttpAutoProxySvc",
    "W32Time", "EFS", "BrokerInfrastructure", "DeviceInstall", "Themes", "Wcmsvc", "WlanSvc", "netprofm")}

# scheduled task folders a proposal may never turn off: updates, security, recovery, the scheduler itself
TASK_DENY = ("\\microsoft\\windows\\windowsupdate\\", "\\microsoft\\windows\\updateorchestrator\\",
             "\\microsoft\\windows\\waasmedic\\", "\\microsoft\\windows\\windows defender\\",
             "\\microsoft\\windows\\exploitguard\\", "\\microsoft\\windows\\systemrestore\\",
             "\\microsoft\\windows\\taskscheduler\\", "\\microsoft\\windows\\bitlocker\\",
             "\\microsoft\\windows\\tpm\\", "\\microsoft\\windows\\device setup\\")

CATALOG = {
    "service_start": 'set a service\'s start type: {"service": "<service name>", "start": "manual|disabled|auto|delayed"}',
    "plan_value": 'set a value of a power plan (AC): {"plan": "<plan GUID>", "setting": "' +
                  "|".join(PLAN_SETTINGS) + '", "value": <number>}',
    "task": 'turn a scheduled task off or on: {"task": "\\\\Folder\\\\Task name", "enabled": false|true}',
}


def check(c: dict) -> str | None:
    """None if the action is in the catalog and well formed, else why not (never an error, whatever the fields)."""
    try:
        return _check(c)
    except (TypeError, KeyError, AttributeError, ValueError):
        return "malformed action"


def _check(c: dict) -> str | None:
    a = c.get("action")
    if a == "service_start":
        s = c.get("service")
        if not isinstance(s, str) or not SVC_RE.match(s):
            return "service name missing or not valid"
        if s.lower() in PROTECTED:
            return f"{s} is a core Windows service: CRASHOUT never changes it"
        if c.get("start") not in STARTS:
            return f"start must be one of {', '.join(STARTS)}"
        return None
    if a == "plan_value":
        if not isinstance(c.get("plan"), str) or not core.GUID_RE.fullmatch(c["plan"]):
            return "plan must be a power plan GUID"
        if c.get("setting") not in PLAN_SETTINGS:
            return f"setting must be one of {', '.join(PLAN_SETTINGS)}"
        lo, hi = PLAN_SETTINGS[c["setting"]][2:4]
        v = c.get("value")
        if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
            return f"value must be a whole number from {lo} to {hi}"
        return None
    if a == "task":
        t = c.get("task")
        if not isinstance(t, str) or not TASK_RE.match(t):
            return 'task must be the full task path, like "\\\\Microsoft\\\\Windows\\\\...\\\\Name"'
        if t.lower().startswith(TASK_DENY):
            return "a Windows update, security or recovery task: CRASHOUT never changes it"
        if not isinstance(c.get("enabled"), bool):
            return "enabled must be true or false"
        return None
    return f"{str(a)[:40]!r} is not in the administrator catalog ({', '.join(CATALOG)})"


def describe(c: dict) -> str:
    bad = check(c)
    a = c.get("action")
    if bad:
        return f"{a}: {bad}"
    if a == "service_start":
        return f"service {c['service']}: start {c['start']}"
    if a == "plan_value":
        unit = PLAN_SETTINGS[c["setting"]][4]
        return f"plan {c['plan'][:8]}: {c['setting']} = {c['value']}{(' ' + unit) if unit else ''}"
    return f"task {c['task']}: {'on' if c['enabled'] else 'off'}"


REQUEST = os.path.join(core.HERE, "admin_request.json")
SCRIPT = r"C:\Program Files\PcOpt\admin_queue.ps1"
DONE = r"C:\ProgramData\PcOpt\admin_done.json"
FIELDS = ("action", "service", "start", "plan", "setting", "value", "task", "enabled")


def _runas(args: str) -> bool:
    """powershell.exe with the UAC prompt; True if the user approved it (the call waits for the answer)."""
    return ctypes.windll.shell32.ShellExecuteW(None, "runas", "powershell.exe", args, None, 0) > 32


def _send(obj: dict, runas=None) -> bool | None:
    """Writes the request, then runs the admin-only copy of admin_queue.ps1 with UAC, passing the SHA-256 of the
    exact bytes written (the script refuses a file changed in between). None if the monitor's scripts are missing."""
    if not os.path.exists(SCRIPT) and runas is None:
        return None
    data = json.dumps(obj, ensure_ascii=False, indent=1).encode("utf-8")
    with open(REQUEST, "wb") as f:
        f.write(data)
    digest = hashlib.sha256(data).hexdigest()
    args = (f'-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{SCRIPT}" '
            f'-Request "{REQUEST}" -Sha256 {digest}')
    return (runas or _runas)(args)


def submit(actions: list, runas=None) -> tuple:
    """(approved, message): hands the actions to the monitor with one UAC prompt; the monitor checks and applies
    each one and keeps its previous value (AI tab ▸ Z puts it back). Only the catalog fields are sent."""
    acts = [{k: c[k] for k in FIELDS if k in c} for c in actions if check(c) is None]
    if not acts:
        return False, "no valid administrator action"
    ok = _send({"actions": acts}, runas)
    if ok is None:
        return False, "administrator actions need the monitor's scripts: run scripts\\monitor_installa.ps1 as admin"
    return (True, f"{len(acts)} administrator actions approved, the monitor applies them in a few seconds") if ok \
        else (False, "cancelled at the Windows prompt: nothing applied")


def undo(numbers: list, runas=None) -> str:
    ok = _send({"undo": [int(n) for n in numbers]}, runas)
    if ok is None:
        return "undo needs the monitor's scripts: run scripts\\monitor_installa.ps1 as admin"
    return "undo approved: the monitor puts the previous value back" if ok else "undo cancelled at the Windows prompt"


def done(path: str | None = None) -> list:
    """The actions the monitor applied, newest first: [{"n", "ts", "action": {...}, "old", "status", ...}]."""
    try:
        with open(path or DONE, encoding="utf-8-sig") as f:
            got = json.load(f)
    except (OSError, ValueError):
        return []
    return [e for e in reversed(got) if isinstance(e, dict) and isinstance(e.get("action"), dict)]
