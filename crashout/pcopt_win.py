"""Small Windows helpers for the agent, all plain Win32 calls (no PowerShell, no extra packages):
- Gpu: per-process GPU use from the "GPU Engine" and "GPU Process Memory" performance counters (PDH), the same
  numbers as Task Manager; one collect costs a few ms;
- foreground window, whether it fills its screen, which processes have a visible window;
- the modules (DLLs) a process has loaded, the ASIO driver DLLs installed;
- for the live signals (pcopt_live): system-wide power requests, network receive rate, whole-machine CPU busy,
  microphone / webcam in use, remote session, battery. None of them needs administrator rights."""
import ctypes
import os
import winreg
from ctypes import wintypes as wt

_K32 = ctypes.windll.kernel32
_U32 = ctypes.windll.user32
_K32.OpenProcess.restype = ctypes.c_void_p
_K32.CloseHandle.argtypes = [ctypes.c_void_p]
_K32.K32EnumProcessModulesEx.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD),
                                         wt.DWORD]
_K32.K32GetModuleBaseNameW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wt.LPWSTR, wt.DWORD]
_U32.GetForegroundWindow.restype = wt.HWND
_U32.MonitorFromWindow.restype = ctypes.c_void_p
_U32.MonitorFromWindow.argtypes = [wt.HWND, wt.DWORD]
_U32.GetMonitorInfoW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]


# ---------------- GPU counters ----------------
class _Val(ctypes.Structure):
    _fields_ = [("status", wt.DWORD), ("value", ctypes.c_double)]


class _Item(ctypes.Structure):
    _fields_ = [("name", wt.LPWSTR), ("v", _Val)]


_PDH = ctypes.WinDLL("pdh")
for _f in ("PdhOpenQueryW", "PdhAddEnglishCounterW", "PdhCollectQueryData", "PdhGetFormattedCounterArrayW",
           "PdhCloseQuery"):
    getattr(_PDH, _f).restype = ctypes.c_long
_PDH.PdhOpenQueryW.argtypes = [wt.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
_PDH.PdhAddEnglishCounterW.argtypes = [ctypes.c_void_p, wt.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(ctypes.c_void_p)]
_PDH.PdhCollectQueryData.argtypes = [ctypes.c_void_p]
_PDH.PdhGetFormattedCounterArrayW.argtypes = [ctypes.c_void_p, wt.DWORD, ctypes.POINTER(wt.DWORD),
                                              ctypes.POINTER(wt.DWORD), ctypes.c_void_p]
_PDH.PdhCloseQuery.argtypes = [ctypes.c_void_p]
_MORE_DATA = ctypes.c_long(0x800007D2).value
_FMT = 0x200 | 0x8000  # PDH_FMT_DOUBLE | PDH_FMT_NOCAP100


class Gpu:
    """collect() -> {pid: [3D engine %, compute engine %, dedicated video memory bytes, video encode engine %]}, the
    utilisation averaged since the previous collect (the first call only primes the counters)."""

    def __init__(self):
        self.q = ctypes.c_void_p()
        if _PDH.PdhOpenQueryW(None, 0, ctypes.byref(self.q)):
            raise OSError("PdhOpenQuery failed")
        self.eng, self.mem = ctypes.c_void_p(), ctypes.c_void_p()
        if (_PDH.PdhAddEnglishCounterW(self.q, r"\GPU Engine(*)\Utilization Percentage", 0, ctypes.byref(self.eng)) or
                _PDH.PdhAddEnglishCounterW(self.q, r"\GPU Process Memory(*)\Dedicated Usage", 0,
                                           ctypes.byref(self.mem))):
            _PDH.PdhCloseQuery(self.q)
            raise OSError("GPU counters not available")

    @staticmethod
    def _array(counter):
        size, n = wt.DWORD(0), wt.DWORD(0)
        if _PDH.PdhGetFormattedCounterArrayW(counter, _FMT, ctypes.byref(size), ctypes.byref(n), None) != _MORE_DATA:
            return []
        buf = ctypes.create_string_buffer(size.value)
        if _PDH.PdhGetFormattedCounterArrayW(counter, _FMT, ctypes.byref(size), ctypes.byref(n), buf):
            return []
        items = ctypes.cast(buf, ctypes.POINTER(_Item * n.value)).contents
        return [(it.name, it.v.value) for it in items if it.v.status in (0, 1)]

    def collect(self) -> dict:
        if _PDH.PdhCollectQueryData(self.q):
            return {}
        out = {}
        for name, v in self._array(self.eng):  # pid_123_luid_..._eng_0_engtype_3D
            try:
                pid = int(name.split("_", 2)[1])
            except (IndexError, ValueError):
                continue
            kind = name.rsplit("engtype_", 1)[-1].lower()
            row = out.setdefault(pid, [0.0, 0.0, 0.0, 0.0])
            if kind == "3d":
                row[0] += v
            elif "compute" in kind or "cuda" in kind:
                row[1] += v
            elif "videoencode" in kind:  # NVENC / AMF / Quick Sync: recording and streaming
                row[3] += v
        for name, v in self._array(self.mem):  # pid_123_luid_..._phys_0
            try:
                out.setdefault(int(name.split("_", 2)[1]), [0.0, 0.0, 0.0, 0.0])[2] += v
            except (IndexError, ValueError):
                continue
        return out


# ---------------- live signals ----------------
def power_requests() -> int:
    """Windows' system-wide execution state: 1 = an app keeps the system awake (an audio stream counts, some
    downloads), 2 = an app keeps the display on (video playing). 0 if it cannot be read."""
    st = wt.ULONG()
    try:
        if ctypes.windll.powrprof.CallNtPowerInformation(16, None, 0, ctypes.byref(st), ctypes.sizeof(st)) == 0:
            return st.value & 0x3
    except OSError:
        pass
    return 0


class Net:
    """rate() -> bytes received per second on the busiest network interface since the previous call (the max, not
    the sum: a VPN interface carries the same bytes as the adapter under it). None if it cannot be read."""
    def __init__(self):
        self.q, self.c = ctypes.c_void_p(), ctypes.c_void_p()
        if _PDH.PdhOpenQueryW(None, 0, ctypes.byref(self.q)):
            raise OSError("PdhOpenQuery failed")
        if _PDH.PdhAddEnglishCounterW(self.q, r"\Network Interface(*)\Bytes Received/sec", 0, ctypes.byref(self.c)):
            _PDH.PdhCloseQuery(self.q)
            raise OSError("network counters not available")
        _PDH.PdhCollectQueryData(self.q)

    def rate(self):
        if _PDH.PdhCollectQueryData(self.q):
            return None
        vals = [v for _, v in Gpu._array(self.c)]
        return max(vals) if vals else 0.0


class _FT(ctypes.Structure):
    _fields_ = [("lo", wt.DWORD), ("hi", wt.DWORD)]


def cpu_times() -> tuple:
    """(busy, total) seconds of all cores since boot; two calls give the whole machine's busy share between them."""
    i, k, u = _FT(), _FT(), _FT()
    if not _K32.GetSystemTimes(ctypes.byref(i), ctypes.byref(k), ctypes.byref(u)):
        raise OSError("GetSystemTimes failed")
    f = lambda t: ((t.hi << 32) | t.lo) / 1e7  # noqa: E731
    return f(k) + f(u) - f(i), f(k) + f(u)


_CAM = r"Software\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore"


def capture_in_use() -> list:
    """Short names of the apps using the microphone or the webcam right now (Windows' privacy records, the same
    that light the microphone icon in the taskbar): LastUsedTimeStart set and LastUsedTimeStop still 0."""
    out = []

    def walk(path, depth):
        try:
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, path)
        except OSError:
            return
        with k:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(k, i)
                except OSError:
                    break
                i += 1
                if depth == 0 and sub == "NonPackaged":  # desktop apps sit one level deeper
                    walk(path + "\\" + sub, 1)
                    continue
                try:
                    with winreg.OpenKey(k, sub) as sk:
                        start = winreg.QueryValueEx(sk, "LastUsedTimeStart")[0]
                        stop = winreg.QueryValueEx(sk, "LastUsedTimeStop")[0]
                except OSError:
                    continue
                if start and not stop:  # C:#Program Files#App#app.exe, or a store app family name
                    out.append(sub.split("#")[-1].split("_")[0].lower())
    for cap in ("microphone", "webcam"):
        walk(_CAM + "\\" + cap, 0)
    return sorted(set(out))


def remote_session() -> bool:
    """True in a Remote Desktop session (other remote tools, Parsec or similar, look like a local session)."""
    return bool(_U32.GetSystemMetrics(0x1000))  # SM_REMOTESESSION


class _SPS(ctypes.Structure):
    _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("saver", ctypes.c_ubyte),
                ("life", wt.DWORD), ("full", wt.DWORD)]


def on_battery() -> bool:
    """True if the PC has a battery and runs on it (AC line offline)."""
    s = _SPS()
    if not _K32.GetSystemPowerStatus(ctypes.byref(s)):
        return False
    return s.ac == 0 and s.flag != 128  # 128: no system battery


# ---------------- windows ----------------
def dpi_aware():
    """Per-monitor DPI awareness for this process (it has no window of its own: nothing else changes)."""
    try:
        _U32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except (AttributeError, OSError):
        pass

class _MI(ctypes.Structure):
    _fields_ = [("cb", wt.DWORD), ("mon", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]


def foreground():
    """(hwnd, pid) of the foreground window, or None."""
    h = _U32.GetForegroundWindow()
    if not h:
        return None
    pid = wt.DWORD()
    _U32.GetWindowThreadProcessId(h, ctypes.byref(pid))
    return h, pid.value


def fills_screen(hwnd) -> bool:
    """True if the window covers its whole monitor (fullscreen or borderless), the desktop itself excluded."""
    cls = ctypes.create_unicode_buffer(32)
    _U32.GetClassNameW(hwnd, cls, 32)
    if cls.value in ("Progman", "WorkerW") or _U32.IsZoomed(hwnd):  # a maximized app window is not a game screen
        return False
    if _U32.GetWindowLongW(hwnd, -16) & 0x00C00000 == 0x00C00000:  # has a title bar (WS_CAPTION)
        return False
    r = wt.RECT()
    mi = _MI()
    mi.cb = ctypes.sizeof(_MI)
    if not _U32.GetWindowRect(hwnd, ctypes.byref(r)) or not _U32.GetMonitorInfoW(
            _U32.MonitorFromWindow(hwnd, 2), ctypes.byref(mi)):
        return False
    m = mi.mon
    return r.left <= m.left and r.top <= m.top and r.right >= m.right and r.bottom >= m.bottom


_ENUM = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)


def windowed_pids() -> set:
    """Pids that own a visible top-level window with a title (what a user sees as an app)."""
    pids = set()

    def cb(hwnd, _):
        if _U32.IsWindowVisible(hwnd) and _U32.GetWindowTextLengthW(hwnd) > 0:
            pid = wt.DWORD()
            _U32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            pids.add(pid.value)
        return True
    _U32.EnumWindows(_ENUM(cb), 0)
    return pids


# ---------------- modules ----------------
def modules(pid: int) -> set:
    """Lower-case file names of the DLLs loaded by a process of this user (empty if it cannot be read)."""
    h = _K32.OpenProcess(0x0410, False, pid)  # PROCESS_QUERY_INFORMATION | PROCESS_VM_READ
    if not h:
        return set()
    try:
        arr = (ctypes.c_void_p * 2048)()
        need = wt.DWORD()
        if not _K32.K32EnumProcessModulesEx(h, arr, ctypes.sizeof(arr), ctypes.byref(need), 3):
            return set()
        buf = ctypes.create_unicode_buffer(260)
        out = set()
        for i in range(min(need.value // ctypes.sizeof(ctypes.c_void_p), 2048)):
            if _K32.K32GetModuleBaseNameW(h, arr[i], buf, 260):
                out.add(buf.value.lower())
        return out
    finally:
        _K32.CloseHandle(h)


def asio_dlls() -> set:
    """File names of the installed ASIO drivers (HKLM\\SOFTWARE\\ASIO -> CLSID -> InprocServer32)."""
    out = set()
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\ASIO")
    except OSError:
        return out
    with k:
        i = 0
        while True:
            try:
                name = winreg.EnumKey(k, i)
            except OSError:
                break
            i += 1
            try:
                with winreg.OpenKey(k, name) as d:
                    clsid = winreg.QueryValueEx(d, "CLSID")[0]
                dll = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, rf"CLSID\{clsid}\InprocServer32")
            except OSError:
                continue
            if dll:
                out.add(os.path.basename(dll.strip('"')).lower())
    return out
