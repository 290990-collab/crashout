"""CRASHOUT health checks, all read-only and run only while the Health tab is open (or on R):
- Windows event logs, last 7 days: WHEA hardware errors, unexpected shutdowns, blue screens, GPU driver resets,
  disk / storage controller / NTFS errors (with the disk they refer to), application crashes;
- disk health as Windows reports it (Get-PhysicalDisk);
- temperatures and watts from HWiNFO's shared memory, only if HWiNFO runs with "Shared Memory Support" on
  (no driver of our own);
- Tailscale: for each online device, direct connection or relayed through a DERP server.
The event query is one PowerShell run in a background thread (about a second), repeated at most every 10 minutes."""
import ctypes
import json
import os
import re
import subprocess
import threading
import time
from ctypes import wintypes as wt

import pcopt_core as core

TAILSCALE = r"C:\Program Files\Tailscale\tailscale.exe"
EVERY_S = 600
MEANING = {7: "bad block", 11: "controller error", 51: "error while reading/writing (paging)",
           55: "file system corrupt", 98: "file system needs a check", 129: "device reset by its driver",
           140: "write could not be flushed", 153: "read/write retried", 157: "disk removed while in use",
           158: "two disks share an ID (cloned disk)"}
SERIOUS = {7, 11, 51, 55, 98, 140, 153}  # bad block, controller error, paging error, NTFS corrupt, retries
DAYS = 7

_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$since = (Get-Date).AddDays(-%DAYS%)
function Q($log, $prov, $ids) {
  $f = @{LogName = $log; StartTime = $since}
  if ($prov) { $f.ProviderName = $prov }
  if ($ids) { $f.Id = $ids }
  @(Get-WinEvent -FilterHashtable $f -MaxEvents 500 | Where-Object { $_.Level -ge 1 -and $_.Level -le 3 })
}
function Pack($evs) {
  @($evs | Group-Object ProviderName, Id, { [regex]::Match($_.Message, '(?i)Harddisk\d+|(?:disk|disco|Datentr.ger) \d+').Value } | ForEach-Object {
    $e = $_.Group[0]
    $m = ($e.Message -split "`n")[0]; if ($m.Length -gt 160) { $m = $m.Substring(0, 160) }
    [pscustomobject]@{prov = $e.ProviderName; id = $e.Id; n = $_.Count; last = $e.TimeCreated.ToString('yyyy-MM-dd HH:mm'); msg = $m}
  })
}
$r = [ordered]@{}
$r.whea = Pack (Q 'System' 'Microsoft-Windows-WHEA-Logger' $null)
$r.power = Pack (Q 'System' 'Microsoft-Windows-Kernel-Power' @(41))
$r.bsod = Pack (@(Get-WinEvent -FilterHashtable @{LogName = 'System'; ProviderName = 'Microsoft-Windows-WER-SystemErrorReporting'; StartTime = $since} -MaxEvents 50))
$r.gpu = Pack (Q 'System' @('nvlddmkm', 'Display') $null)
$r.storage = Pack (Q 'System' @('disk', 'stornvme', 'storahci', 'Ntfs', 'volmgr', 'partmgr', 'UASPStor', 'USBSTOR') $null)
$r.crash = @(Get-WinEvent -FilterHashtable @{LogName = 'Application'; ProviderName = 'Application Error'; Id = 1000; StartTime = $since} -MaxEvents 300 |
  Group-Object { $_.Properties[0].Value } | Sort-Object Count -Descending | Select-Object -First 8 | ForEach-Object {
    $e = $_.Group[0]
    [pscustomobject]@{app = $_.Name; n = $_.Count; last = $e.TimeCreated.ToString('yyyy-MM-dd HH:mm');
                      module = [string]$e.Properties[3].Value; code = ('{0:x8}' -f $e.Properties[6].Value)} })
$r.disks = @(Get-PhysicalDisk | ForEach-Object {
  [pscustomobject]@{id = [string]$_.DeviceId; name = $_.FriendlyName; health = [string]$_.HealthStatus;
                    status = [string]$_.OperationalStatus; media = [string]$_.MediaType; bus = [string]$_.BusType;
                    gb = [math]::Round($_.Size / 1e9)} })
$r | ConvertTo-Json -Depth 4 -Compress
""".replace("%DAYS%", str(DAYS))


def events():
    """Dict from the PowerShell query above, or {"error": text}."""
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _PS], capture_output=True,
                           text=True, timeout=60, creationflags=core.NO_WINDOW, encoding="utf-8", errors="replace")
        d = json.loads(r.stdout or "{}")
    except (OSError, subprocess.TimeoutExpired, ValueError) as e:
        return {"error": type(e).__name__}
    for k in ("whea", "power", "bsod", "gpu", "storage", "crash", "disks"):  # one item comes back as a dict
        v = d.get(k)
        d[k] = [] if v is None else v if isinstance(v, list) else [v]
    return d


def disk_of(msg, disks):
    """'\\Device\\Harddisk2\\DR2' in an event message -> that disk's name."""
    m = re.search(r"Harddisk(\d+)|(?:disk|disco|Datenträger) (\d+)", msg or "", re.I)
    if not m:
        return None
    n = m.group(1) or m.group(2)
    return next((d["name"] for d in disks if d["id"] == n), f"disk {n}")


# ---------------- HWiNFO shared memory ----------------
class _Head(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("sig", wt.DWORD), ("ver", wt.DWORD), ("rev", wt.DWORD), ("poll", ctypes.c_int64),
                ("s_off", wt.DWORD), ("s_size", wt.DWORD), ("s_num", wt.DWORD),
                ("r_off", wt.DWORD), ("r_size", wt.DWORD), ("r_num", wt.DWORD)]


class _Sensor(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("id", wt.DWORD), ("inst", wt.DWORD), ("name", ctypes.c_char * 128), ("user", ctypes.c_char * 128)]


class _Reading(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("type", wt.DWORD), ("sensor", wt.DWORD), ("id", wt.DWORD), ("label", ctypes.c_char * 128),
                ("user", ctypes.c_char * 128), ("unit", ctypes.c_char * 16), ("value", ctypes.c_double),
                ("min", ctypes.c_double), ("max", ctypes.c_double), ("avg", ctypes.c_double)]


_K32 = ctypes.windll.kernel32
_K32.OpenFileMappingW.restype = ctypes.c_void_p
_K32.OpenFileMappingW.argtypes = [wt.DWORD, wt.BOOL, wt.LPCWSTR]
_K32.MapViewOfFile.restype = ctypes.c_void_p
_K32.MapViewOfFile.argtypes = [ctypes.c_void_p, wt.DWORD, wt.DWORD, wt.DWORD, ctypes.c_size_t]
_K32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]
_K32.CloseHandle.argtypes = [ctypes.c_void_p]
TEMP, POWER = 1, 5


def hwinfo():
    """[(sensor name, label, type, unit, value, min, max, avg)] from HWiNFO, or None when it is not sharing."""
    h = _K32.OpenFileMappingW(4, False, "Global\\HWiNFO_SENS_SM2")  # FILE_MAP_READ
    if not h:
        return None
    try:
        p = _K32.MapViewOfFile(h, 4, 0, 0, 0)
        if not p:
            return None
        try:
            hd = _Head.from_buffer_copy(ctypes.string_at(p, ctypes.sizeof(_Head)))
            if hd.sig != 0x53695748:  # "HWiS"; "DEAD" once HWiNFO stops sharing
                return None
            names = [_Sensor.from_buffer_copy(ctypes.string_at(p + hd.s_off + i * hd.s_size, ctypes.sizeof(_Sensor)))
                     for i in range(hd.s_num)]
            out = []
            for i in range(hd.r_num):
                r = _Reading.from_buffer_copy(ctypes.string_at(p + hd.r_off + i * hd.r_size, ctypes.sizeof(_Reading)))
                s = names[r.sensor] if r.sensor < len(names) else None
                dec = lambda b: b.split(b"\0")[0].decode("utf-8", "replace")  # noqa: E731
                out.append(((dec(s.user) or dec(s.name)) if s else "?", dec(r.user) or dec(r.label), r.type,
                            dec(r.unit), r.value, r.min, r.max, r.avg))
            return out
        finally:
            _K32.UnmapViewOfFile(p)
    finally:
        _K32.CloseHandle(h)


def pick(readings, kind, *labels):
    """First reading of the type whose label matches one of the regexes, in that order of preference."""
    for lab in labels:
        for r in readings:
            if r[2] == kind and re.fullmatch(lab, r[1], re.I):
                return r
    return None


def sensors_summary(readings):
    """[(what, value text, detail)] for CPU and GPU temperature / power and the drive temperatures."""
    if not readings:
        return []
    out = []
    for what, kind, labels, unit in (
            ("CPU", TEMP, (r"CPU Package", r"CPU \(Tctl/Tdie\)", r"Core Max"), "°C"),
            ("CPU", POWER, (r"CPU Package Power", r"CPU PPT"), "W"),
            ("GPU", TEMP, (r"GPU Temperature",), "°C"),
            ("GPU", POWER, (r"GPU Power", r"Total GPU Power.*", r"GPU Rail Powers.*"), "W")):
        r = pick(readings, kind, *labels)
        if r:
            out.append((f"{what} {'temp' if kind == TEMP else 'power'}", f"{r[4]:.0f} {unit}",
                        f"min {r[5]:.0f}   avg {r[7]:.0f}   max {r[6]:.0f}"))
    for r in readings:
        if r[2] == TEMP and re.fullmatch(r"Drive Temperature", r[1], re.I):
            out.append((r[0][:34], f"{r[4]:.0f} °C", f"max {r[6]:.0f}"))
    return out


# ---------------- Tailscale ----------------
def tailscale_peers():
    """[(device, online, "direct" | "relay <region>" | "")] or None when Tailscale is missing / stopped."""
    if not os.path.exists(TAILSCALE):
        return None
    try:
        r = subprocess.run([TAILSCALE, "status", "--json"], capture_output=True, text=True, timeout=5,
                           creationflags=core.NO_WINDOW, encoding="utf-8", errors="replace")
        d = json.loads(r.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError):
        return None
    if d.get("BackendState") != "Running":
        return None
    out = []
    for p in (d.get("Peer") or {}).values():
        if not p.get("Online"):
            continue
        # "Relay" is only the home DERP region; the link is relayed only while traffic flows without a CurAddr
        how = "direct" if p.get("CurAddr") else (f"relay {p['Relay']}" if p.get("Active") and p.get("Relay") else "")
        out.append((p.get("HostName") or p.get("DNSName", "?"), True, how))
    return sorted(out)


# ---------------- background refresh ----------------
class Health:
    def __init__(self):
        self.data, self.ts, self.when, self.busy, self.at = None, None, 0.0, False, ""

    def refresh(self, force=False):
        """Starts a background check if the last one is older than EVERY_S (or force); never blocks."""
        if self.busy or (not force and time.monotonic() - self.when < EVERY_S and self.data is not None):
            return
        self.busy = True

        def run():
            try:
                ev, ts = events(), tailscale_peers()
                self.data, self.ts = ev, ts
                self.when, self.at = time.monotonic(), time.strftime("%H:%M")
            finally:
                self.busy = False
        threading.Thread(target=run, daemon=True).start()

    def findings(self):
        """[(ok: True/False/None, label, count, last "MM-DD HH:MM", meaning, event id)] in the order shown; empty
        until the first check is done."""
        d = self.data
        if d is None:
            return []
        if "error" in d:
            return [(None, "Event logs", 0, "", f"not readable ({d['error']})", None)]
        out = []
        for key, label, word in (("whea", "Hardware errors (WHEA)", "hardware error"),
                                 ("bsod", "Blue screens", "system crash"),
                                 ("power", "Unexpected shutdowns", "power lost or forced off"),
                                 ("gpu", "GPU driver resets", "driver restarted")):
            n = sum(e["n"] for e in d[key])
            last = max((e["last"] for e in d[key]), default="")[5:]
            out.append((n == 0, label, n, last, word if n else "none", None))
        if not d["storage"]:
            out.append((True, "Disks", 0, "", "none", None))
        for e in d["storage"]:
            out.append((False if e["id"] in SERIOUS else None, disk_of(e["msg"], d["disks"]) or "storage driver",
                        e["n"], e["last"][5:], MEANING.get(e["id"], e["msg"][:50]), e["id"]))
        return out
