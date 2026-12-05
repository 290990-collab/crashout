"""Summary of the files written by PcOptMonitor.exe (task "PcOptMonitor", SYSTEM; source monitor/PcOptMonitor.cs).
For each profile ("agente_fermo" = nobody logged on / agent not running): time in it, machine load, and per process
CPU / I/O averaged over the whole time in that profile.
The monitor writes the active processes one by one and the idle ones summed in a "_rest_" row; finished days are
gzipped by the monitor (yyyy-MM-dd.csv.gz) and deleted after its keep_days. Each finished day is summarised once into
logs/report_cache/<day>.json.gz (a few KB), kept for report.keep_summary_days (default 90) so the report can cover
more days than the raw files; today's file is read incrementally (only the new bytes) by a long-running caller.
  python pcopt_report.py [days=7] [profile] [top=15]"""
import csv
import glob
import gzip
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
MONDIR = r"C:\ProgramData\PcOpt\monitor"
CACHE = os.path.join(HERE, "logs", "report_cache")
REST = "_rest_"  # the monitor's row for all processes below its thresholds
# the monitor's own names in the profile column (kept in its files as they are), as the report shows them
MONITOR_NAMES = {"agente_fermo": "agent stopped", "sconosciuto": "unknown"}
SNAP = "~"       # name prefix of the hourly snapshot rows: the idle processes inside _rest_, one by one
FIELDS = ["ts", "profile", "name", "pid", "cpu_avg", "cpu_max", "peak_ts", "ws_mb", "io_read_kbs", "io_write_kbs", "dt_s"]


class Acc:
    """Additive per-profile sums, so days can be cached and merged. Rows must come in file order (sample by sample):
    a process name counts once per sample and its RAM is summed over its PIDs within the sample."""
    def __init__(self, data=None):
        self.tot = {}    # profile -> [time_s, busy_pct*dt, ram_mb_sum, samples]
        self.procs = {}  # profile -> name -> [cpu*dt, cpu_max, minutes_seen, io_mb, ws_max, last_ts, ws_cur, peak]
        self.snap = {}   # profile -> [snapshot minutes, last ts, {name: [cpu_sum, ws_sum, io_kbs_sum]}]
        if data:
            self.tot, self.procs, self.snap = data["tot"], data["procs"], data.get("snap", {})

    def add(self, r) -> None:
        prof, dt, name = r["profile"], float(r["dt_s"]), r["name"]
        if name == "_total_":
            t = self.tot.setdefault(prof, [0.0, 0.0, 0.0, 0])
            t[0] += dt
            t[1] += float(r["cpu_avg"]) * dt
            t[2] += float(r["ws_mb"])
            t[3] += 1
            return
        if name.startswith(SNAP):  # snapshot of an idle process: already counted in _rest_
            s = self.snap.setdefault(prof, [0, "", {}])
            if r["ts"] != s[1]:
                s[0], s[1] = s[0] + 1, r["ts"]
            p = s[2].setdefault(name[1:], [0.0, 0.0, 0.0])
            p[0] += float(r["cpu_avg"])
            p[1] += float(r["ws_mb"])
            p[2] += float(r["io_read_kbs"]) + float(r["io_write_kbs"])
            return
        p = self.procs.setdefault(prof, {}).setdefault(name, [0.0, 0.0, 0, 0.0, 0.0, "", 0.0, ""])
        cpu, cmax, ws = float(r["cpu_avg"]), float(r["cpu_max"]), float(r["ws_mb"])
        p[0] += cpu * dt
        if cmax > p[1]:  # per PID, with the second it happened
            p[1], p[7] = cmax, r["ts"][:11] + r["peak_ts"]
        p[3] += (float(r["io_read_kbs"]) + float(r["io_write_kbs"])) * dt / 1024
        if r["ts"] != p[5]:
            p[2] += 1
            p[5], p[6] = r["ts"], 0.0
        p[6] += ws
        p[4] = max(p[4], p[6])

    def merge(self, o: "Acc") -> None:
        for prof, t in o.tot.items():
            m = self.tot.setdefault(prof, [0.0, 0.0, 0.0, 0])
            for i in range(4):
                m[i] += t[i]
        for prof, names in o.procs.items():
            mine = self.procs.setdefault(prof, {})
            for n, p in names.items():
                m = mine.setdefault(n, [0.0, 0.0, 0, 0.0, 0.0, "", 0.0, ""])
                m[0] += p[0]
                if p[1] > m[1]:
                    m[1], m[7] = p[1], p[7]
                m[2] += p[2]
                m[3] += p[3]
                m[4] = max(m[4], p[4])
        for prof, (n, ts, names) in o.snap.items():
            s = self.snap.setdefault(prof, [0, "", {}])
            s[0] += n
            for name, p in names.items():
                m = s[2].setdefault(name, [0.0, 0.0, 0.0])
                for i in range(3):
                    m[i] += p[i]

    def idle(self, prof: str) -> tuple:
        """(snapshot minutes, [(name, cpu % of one core, RAM MB, I/O KB/s)] averaged over the snapshots, absent = 0)
        for the idle processes of a profile, by CPU."""
        n, _, names = self.snap.get(prof, [0, "", {}])
        return n, sorted(((k, c / n, w / n, i / n) for k, (c, w, i) in names.items()), key=lambda x: -x[1]) if n else []

    def result(self) -> dict:
        """profile -> {"time_s", "busy_pct", "ram_mb", "procs": {name: {"cpu_avg", "cpu_max", "seen_pct", "io_mb",
        "ws_mb"}}}. cpu_avg: time-weighted mean over the whole profile time (absent = 0), in % of one core."""
        out = {}
        for prof, (t, busy, ram, n) in self.tot.items():
            if t <= 0:
                continue
            out[prof] = {"time_s": t, "busy_pct": busy / t, "ram_mb": ram / n,
                         "procs": {name: {"cpu_avg": p[0] / t, "cpu_max": p[1], "peak": p[7], "seen_pct": min(p[2] / n * 100, 100),
                                          "io_mb": p[3], "ws_mb": p[4]}
                                   for name, p in self.procs.get(prof, {}).items()}}
        return out


def aggregate(rows) -> dict:
    a = Acc()
    for r in rows:
        a.add(r)
    return a.result()


def _rows(lines):
    return [r for r in csv.DictReader(lines, fieldnames=FIELDS) if r["ts"] != "ts" and r["dt_s"]]


def _feed(path, acc: Acc, start=0, chunk=4 << 20) -> int:
    """Adds the complete lines from byte `start` on to acc, 4 MB at a time (a day is ~130 MB); returns the offset
    after the last complete line, where the next call continues. The header line is skipped."""
    total, rest = 0, b""
    with (gzip.open if path.endswith(".gz") else open)(path, "rb") as f:
        if start:
            f.seek(start)
        while True:
            data = f.read(chunk)
            if not data:
                break
            total += len(data)
            data = rest + data
            cut = data.rfind(b"\n") + 1
            rest = data[cut:]
            for r in _rows(data[:cut].decode("utf-8", "replace").splitlines()):
                acc.add(r)
    return start + total - len(rest)


def _cache_read(day: str):
    """(source size, Acc) of a cached day summary, or None."""
    try:
        with gzip.open(os.path.join(CACHE, day + ".json.gz"), "rt", encoding="utf-8") as f:
            c = json.load(f)
        return c["size"], Acc(c["acc"])
    except (FileNotFoundError, OSError, ValueError, KeyError):
        return None


def _day_acc(path: str) -> Acc:
    """Summary of a finished day, from the cache when the file has not changed since (gzipping the file changes its
    size: the day is summarised once more, then cached again)."""
    os.makedirs(CACHE, exist_ok=True)
    day = os.path.basename(path)[:10]
    size = os.path.getsize(path)
    c = _cache_read(day)
    if c and c[0] == size:
        return c[1]
    a = Acc()
    _feed(path, a)
    cpath = os.path.join(CACHE, day + ".json.gz")
    with gzip.open(cpath + ".tmp", "wt", encoding="utf-8") as f:
        json.dump({"size": size, "acc": {"tot": a.tot, "procs": a.procs, "snap": a.snap}}, f, separators=(",", ":"))
    os.replace(cpath + ".tmp", cpath)
    old = os.path.join(CACHE, day + ".json")  # uncompressed cache of an older version
    if os.path.exists(old):
        os.remove(old)
    return a


_today = {"path": None, "offset": 0, "acc": None}  # incremental state, lives as long as the process


def _today_acc(path: str) -> Acc:
    if _today["path"] != path:
        _today.update(path=path, offset=0, acc=Acc())
    _today["offset"] = _feed(path, _today["acc"], _today["offset"])
    return _today["acc"]


def keep_summary_days() -> int:
    try:
        with open(os.path.join(HERE, "config.json"), encoding="utf-8") as f:
            return max(1, int(json.load(f).get("report", {}).get("keep_summary_days", 90)))
    except (OSError, ValueError):
        return 90


def _prune_cache(keep_days: int) -> None:
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - keep_days * 86400))
    if os.path.isdir(CACHE):
        for fn in os.listdir(CACHE):
            if fn[:10] < cutoff and (fn.endswith(".json.gz") or fn.endswith(".json")):
                os.remove(os.path.join(CACHE, fn))


def day_files() -> dict:
    """day -> raw monitor file; the gzipped one when both exist (the monitor deletes the .csv right after)."""
    out = {}
    for f in sorted(glob.glob(os.path.join(MONDIR, "????-??-??.csv*"))):
        if f.endswith(".csv") or f.endswith(".csv.gz"):
            day = os.path.basename(f)[:10]
            if day not in out or f.endswith(".gz"):
                out[day] = f
    return out


def merged(days: int) -> tuple:
    """(first day, last day, Acc) of the last `days` days, or None without data."""
    today = time.strftime("%Y-%m-%d")
    cutoff = time.strftime("%Y-%m-%d", time.localtime(time.time() - (days - 1) * 86400))
    _prune_cache(keep_summary_days())
    raw = {d: f for d, f in day_files().items() if d >= cutoff}
    cached = {fn[:10] for fn in os.listdir(CACHE) if fn.endswith(".json.gz")} if os.path.isdir(CACHE) else set()
    days_ = sorted(set(raw) | {d for d in cached if d >= cutoff and d != today})
    if not days_:
        return None
    acc = Acc()
    for d in days_:
        if d in raw:
            acc.merge(_today_acc(raw[d]) if d == today else _day_acc(raw[d]))
        else:  # raw file already deleted by the monitor: its summary is enough
            c = _cache_read(d)
            if c:
                acc.merge(c[1])
    return days_[0], days_[-1], acc


def usage(days: int = 14) -> dict:
    """{process name: (average CPU % of one core, RAM MB)} over all the time of the last `days` days; processes
    only seen in the hourly snapshots (idle ones) get the snapshot average."""
    m = merged(days)
    if not m:
        return {}
    acc = m[2]
    total = sum(t[0] for t in acc.tot.values()) or 1
    cpu, ws = {}, {}
    for procs in acc.procs.values():
        for name, p in procs.items():
            cpu[name] = cpu.get(name, 0.0) + p[0]
            ws[name] = max(ws.get(name, 0.0), p[4])
    out = {n: (cpu[n] / total, ws[n]) for n in cpu}
    snap = {}
    for n, _, names in acc.snap.values():
        for name, (c, w, _) in names.items():
            s = snap.setdefault(name, [0.0, 0.0, 0])
            s[0], s[1], s[2] = s[0] + c, s[1] + w, s[2] + n
    for name, (c, w, n) in snap.items():
        if name not in out and n:
            out[name] = (c / n, w / n)
    return out


def report_data(days: int, only: str | None = None, top: int = 15, idle_top: int = 5):
    """(first day, last day, [per profile, longest first: {"name", "hours", "busy", "ram_gb", "n", "rows":
    [(process, avg, max, peak, seen %, I/O MB, RAM MB)], "other", "idle": [(process, cpu, RAM MB)], "kernel"}])
    or None without data. CPU in % of one core."""
    m = merged(days)
    if not m:
        return None
    first, last, acc = m
    out = []
    for prof, a in sorted(acc.result().items(), key=lambda kv: -kv[1]["time_s"]):
        if only and prof != only:
            continue
        procs = sorted(a["procs"].items(), key=lambda kv: -kv[1]["cpu_avg"])
        named = sum(p["cpu_avg"] for _, p in procs)
        shown = [(n, p) for n, p in procs if n != REST][:top]
        out.append({"name": prof, "hours": a["time_s"] / 3600, "busy": a["busy_pct"], "ram_gb": a["ram_mb"] / 1024,
                    "n": len(a["procs"]) - (REST in a["procs"]),
                    "rows": [(n.removesuffix(".exe"), p["cpu_avg"], p["cpu_max"], p["peak"], p["seen_pct"], p["io_mb"],
                              p["ws_mb"]) for n, p in shown],
                    "other": named - sum(p["cpu_avg"] for _, p in shown),
                    "idle": [(n.removesuffix(".exe"), c, w) for n, c, w, _ in acc.idle(prof)[1][:idle_top]],
                    "kernel": max(a["busy_pct"] * (os.cpu_count() or 1) - named, 0)})
    return first, last, out


SETTINGS_LOG = os.path.join(HERE, "logs", "settings.jsonl")  # written by the agent on every config change


def monitor_changes(first: str, last: str) -> list:
    """[(time, "key old → new, ...")] for the changes of the monitor's settings between the days first and last
    (thresholds, intervals, snapshots): the process lists before and after such a change are not fully comparable,
    the totals are."""
    out = []
    try:
        with open(SETTINGS_LOG, encoding="utf-8") as f:
            lines = f.readlines()
    except FileNotFoundError:
        return out
    for ln in lines:
        try:
            e = json.loads(ln)
        except ValueError:
            continue
        if not first <= e.get("ts", "")[:10] <= last:
            continue
        ch = [f"{k[8:]} {a} → {b}" for k, a, b in e.get("changes", [])
              if k.startswith("monitor.") and k != "monitor.keep_days"]
        if ch:
            out.append((e["ts"], ", ".join(ch)))
    return out


def report_lines(days: int, only: str | None = None, top: int = 15, idle_top: int = 5) -> list:
    """The report as plain text lines (export, command line)."""
    d = report_data(days, only, top, idle_top)
    if not d:
        return [f"No data in {MONDIR}."]
    first, last, profs = d
    out = [f"{first} to {last}   (CPU: 100 % = 1 core)"]
    for ts, what in monitor_changes(first, last):
        out.append(f"monitor settings changed {ts[5:16]}: {what} (process lists before and after differ)")
    for p in profs:
        out += ["", f"{MONITOR_NAMES.get(p['name'], p['name']).upper()}   {p['hours']:.1f} h   CPU {p['busy']:.1f} %   RAM {p['ram_gb']:.1f} GB   "
                    f"{p['n']} processes",
                f"  {'process':30} {'avg':>7} {'max':>7}   {'peak at':<14} {'seen':>5} {'I/O MB':>8} {'RAM MB':>7}"]
        for n, avg, mx, peak, seen, io, ws in p["rows"]:
            out.append(f"  {n[:30]:30} {avg:7.2f} {mx:7.1f}   {peak[5:]:<14} {seen:4.0f}% {io:8.0f} {ws:7.0f}")
        out.append(f"  {'(other processes)':30} {p['other']:7.2f}")
        for n, c, w in p["idle"]:
            out.append(f"    {n[:28]:28} {c:7.2f}{'':40} {w:7.0f}")
        out.append(f"  {'(kernel, drivers, protected)':30} {p['kernel']:7.2f}")
    return out


def last_minute(tail_bytes: int = 128 << 10):  # a minute is ≤ ~25 KB even with every process logged
    """(timestamp of the newest minute or None, [(name, avg cpu % of one core, RAM MB, avg I/O KB/s)] for that minute,
    sorted by CPU; summed over the PIDs of a name."""
    path = os.path.join(MONDIR, time.strftime("%Y-%m-%d") + ".csv")
    try:
        size = os.path.getsize(path)
    except FileNotFoundError:
        return None, []
    with open(path, "rb") as f:
        f.seek(max(0, size - tail_bytes))
        data = f.read()
    lines = data[:data.rfind(b"\n") + 1].decode("utf-8", "replace").splitlines()
    if size > tail_bytes:
        lines = lines[1:]  # the first line may start mid-row
    return summarize_last(_rows(lines))


def summarize_last(rows) -> tuple:
    if not rows:
        return None, []
    newest = max(r["ts"] for r in rows)  # one row per PID per minute: the newest minute is the last one written
    acc: dict = {}
    for r in rows:
        if r["ts"] != newest or r["name"] in ("_total_", REST) or r["name"].startswith(SNAP):
            continue
        a = acc.setdefault(r["name"], [0.0, 0.0, 0.0])
        a[0] += float(r["cpu_avg"])
        a[1] += float(r["ws_mb"])
        a[2] += float(r["io_read_kbs"]) + float(r["io_write_kbs"])
    return newest, sorted(((n, *a) for n, a in acc.items()), key=lambda x: -x[1])


def main() -> None:
    days = int(sys.argv[1]) if len(sys.argv) > 1 else 7
    only = sys.argv[2] if len(sys.argv) > 2 else None
    top = int(sys.argv[3]) if len(sys.argv) > 3 else 15
    print("\n".join(report_lines(days, only, top)))


if __name__ == "__main__":
    main()
