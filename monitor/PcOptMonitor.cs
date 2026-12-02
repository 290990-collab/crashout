// PcOptMonitor: per-process CPU / RAM / I/O sampler, and the starter of third-party services on demand (services.json). Runs as SYSTEM from C:\Program Files\PcOpt (admin-only),
// started at boot by the scheduled task "PcOptMonitor". Reads only DATA from the user-writable pcopt folder
// (config.json "monitor" numbers, bounds-checked; state.json profile name, pattern-checked) and writes only to
// C:\ProgramData\PcOpt\monitor (admin-write, users-read). One CSV per day, columns as in pcopt_report.py.
//   PcOptMonitor.exe            run forever (the task)
//   PcOptMonitor.exe --once N   one N-second sample printed to stdout (manual check)
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.IO.Compression;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;

static class PcOptMonitor
{
    const string UserDir = @"C:\Tools\pc-opt\pcopt";
    const string OutDir = @"C:\ProgramData\PcOpt\monitor";
    const string ErrLog = @"C:\ProgramData\PcOpt\monitor.err";
    static readonly CultureInfo Inv = CultureInfo.InvariantCulture;
    static readonly Regex ProfileRe = new Regex("^[a-z_]{1,20}$");

    // ---------------- Win32 ----------------
    [StructLayout(LayoutKind.Sequential, CharSet = CharSet.Unicode)]
    struct PE32 { public uint dwSize, cntUsage, th32ProcessID; public IntPtr th32DefaultHeapID; public uint th32ModuleID,
        cntThreads, th32ParentProcessID; public int pcPriClassBase; public uint dwFlags;
        [MarshalAs(UnmanagedType.ByValTStr, SizeConst = 260)] public string szExeFile; }
    [StructLayout(LayoutKind.Sequential)] struct IOC { public ulong ro, wo, oo, rb, wb, ob; }
    [StructLayout(LayoutKind.Sequential)] struct PMC { public uint cb, PageFaultCount; public UIntPtr PeakWS, WS, a, b, c,
        d, PF, PeakPF; }
    [StructLayout(LayoutKind.Sequential)] struct MSX { public uint dwLength, dwMemoryLoad; public ulong tot, avail, tpf,
        apf, tv, av, aev; }

    [DllImport("kernel32", SetLastError = true)] static extern IntPtr CreateToolhelp32Snapshot(uint f, uint pid);
    [DllImport("kernel32", CharSet = CharSet.Unicode)] static extern bool Process32FirstW(IntPtr s, ref PE32 e);
    [DllImport("kernel32", CharSet = CharSet.Unicode)] static extern bool Process32NextW(IntPtr s, ref PE32 e);
    [DllImport("kernel32")] static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
    [DllImport("kernel32")] static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32")] static extern bool GetProcessTimes(IntPtr h, out long c, out long x, out long k, out long u);
    [DllImport("kernel32")] static extern bool GetProcessIoCounters(IntPtr h, out IOC io);
    [DllImport("kernel32")] static extern bool K32GetProcessMemoryInfo(IntPtr h, ref PMC pmc, uint cb);
    [DllImport("kernel32")] static extern bool GetSystemTimes(out long idle, out long kernel, out long user);
    [DllImport("kernel32")] static extern bool GlobalMemoryStatusEx(ref MSX m);

    struct P { public string Name; public long Cpu; public ulong Rb, Wb, Ws; }

    // key (pid, creation time): a reused PID is never diffed against an older, different process
    static Dictionary<KeyValuePair<uint, long>, P> ReadProcesses(out int denied)
    {
        var list = new List<KeyValuePair<uint, string>>();
        IntPtr snap = CreateToolhelp32Snapshot(2, 0);
        if (snap == IntPtr.Zero || snap == new IntPtr(-1)) throw new Exception("CreateToolhelp32Snapshot failed");
        try {
            var e = new PE32(); e.dwSize = (uint)Marshal.SizeOf(typeof(PE32));
            for (bool ok = Process32FirstW(snap, ref e); ok; ok = Process32NextW(snap, ref e))
                list.Add(new KeyValuePair<uint, string>(e.th32ProcessID, e.szExeFile.ToLowerInvariant()));
        } finally { CloseHandle(snap); }
        var o = new Dictionary<KeyValuePair<uint, long>, P>();
        denied = 0;
        foreach (var kv in list) {
            if (kv.Key == 0 || kv.Key == 4) continue;  // Idle / System: covered by the _total_ row
            IntPtr h = OpenProcess(0x1000, false, kv.Key);  // PROCESS_QUERY_LIMITED_INFORMATION
            if (h == IntPtr.Zero) { denied++; continue; }
            try {
                long c, x, k, u;
                if (!GetProcessTimes(h, out c, out x, out k, out u)) { denied++; continue; }
                var p = new P { Name = kv.Value, Cpu = k + u };
                IOC io; if (GetProcessIoCounters(h, out io)) { p.Rb = io.rb; p.Wb = io.wb; }
                var pmc = new PMC(); pmc.cb = (uint)Marshal.SizeOf(typeof(PMC));
                if (K32GetProcessMemoryInfo(h, ref pmc, pmc.cb)) p.Ws = pmc.WS.ToUInt64();
                o[new KeyValuePair<uint, long>(kv.Key, c)] = p;
            } finally { CloseHandle(h); }
        }
        return o;
    }

    static double RamUsedMb()
    {
        var m = new MSX(); m.dwLength = (uint)Marshal.SizeOf(typeof(MSX));
        if (!GlobalMemoryStatusEx(ref m)) throw new Exception("GlobalMemoryStatusEx failed");
        return (m.tot - m.avail) / 1048576.0;
    }

    // ---------------- config / profile (untrusted data from the user folder) ----------------
    static double interval = 10, minCpu = 0.5, minIo = 64, minWs = 300; static int keepDays = 14, fullEvery = 60;
    static Dictionary<string, double> byProfile = new Dictionary<string, double>();
    static DateTime cfgStamp = DateTime.MinValue;

    static double Num(object v, double lo, double hi)
    {
        double d = Convert.ToDouble(v, Inv);
        if (double.IsNaN(d) || d < lo || d > hi) throw new Exception("value out of range: " + d);
        return d;
    }

    static void LoadConfig()
    {
        string path = Path.Combine(UserDir, "config.json");
        DateTime t = File.GetLastWriteTimeUtc(path);
        if (t == cfgStamp) return;
        cfgStamp = t;
        try {
            var root = (Dictionary<string, object>)new JavaScriptSerializer().DeserializeObject(File.ReadAllText(path));
            var m = (Dictionary<string, object>)root["monitor"];
            double iv = Num(m["interval_s"], 1, 600), mc = Num(m["min_cpu_core_pct"], 0, 10000),
                   mi = Num(m["min_io_kbs"], 0, 1e7);
            object w; double mw = m.TryGetValue("min_ws_mb", out w) ? Num(w, 0, 1e7) : 300;
            int kd = (int)Num(m["keep_days"], 1, 90);
            object fe; int fv = m.TryGetValue("full_every_min", out fe) ? (int)Num(fe, 0, 1440) : 60;
            var bp = new Dictionary<string, double>();
            object raw;
            if (m.TryGetValue("interval_s_by_profile", out raw))
                foreach (var kv in (Dictionary<string, object>)raw)
                    if (ProfileRe.IsMatch(kv.Key)) bp[kv.Key] = Num(kv.Value, 1, 600);
            interval = iv; minCpu = mc; minIo = mi; minWs = mw; keepDays = kd; fullEvery = fv; byProfile = bp;
        } catch (Exception ex) { Err("config rejected, previous values kept: " + ex.Message); }
    }

    static string Profile()
    {
        try {
            var st = (Dictionary<string, object>)new JavaScriptSerializer().DeserializeObject(
                File.ReadAllText(Path.Combine(UserDir, "state.json")));
            double updated = Convert.ToDouble(st["updated"], Inv);
            double now = (DateTime.UtcNow - new DateTime(1970, 1, 1)).TotalSeconds;
            if (now - updated > 30) return "agente_fermo";  // nobody logged on, or the agent is not running
            string p = st["profile"] as string;
            return p != null && ProfileRe.IsMatch(p) ? p : "sconosciuto";
        } catch (FileNotFoundException) { return "agente_fermo"; }
        catch (Exception) { return "sconosciuto"; }  // e.g. read while the agent replaces the file
    }

    // ---------------- third-party services on demand ----------------
    // C:\ProgramData\PcOpt\services.json, admin-write / users-read (written by scripts\servizi_audio.ps1), e.g.
    //   {"hold_s": 60, "services": {"VendorLicenseService": ["@audio", "vendor manager.exe"], "VendorUpdater": []}}
    // A service runs while one of its triggers holds: "@<profile>" = that profile is active, "<name>.exe" = that
    // program runs. It is started when a trigger begins and stopped hold_s after the last one ended, but only if this
    // monitor started it: a service started by something else (an app, a plugin, the user) is left alone. An empty
    // list: never started or stopped here (it stays on manual start). Only third-party services are accepted: the
    // service must exist and its program must be outside the Windows folder. Each start / stop goes to services.log.
    // Once a minute (and when services.json changes) every listed service is checked in the registry: one that an
    // update set back to automatic start is put on manual start again; one that is not installed (any more) is skipped,
    // with one line in services.log, until it is back. The Health tab of CRASHOUT offers to drop it from the list.
    const string SvcFile = @"C:\ProgramData\PcOpt\services.json";
    const string SvcLog = @"C:\ProgramData\PcOpt\services.log";
    static readonly Regex SvcRe = new Regex(@"^[A-Za-z0-9 ._\-]{1,80}$");
    static readonly Regex TrigRe = new Regex(@"^(@[a-z_]{1,20}|[a-z0-9 ._\-()+]{1,80}\.exe)$");
    static Dictionary<string, string[]> svcRules = new Dictionary<string, string[]>();
    static HashSet<string> svcOk = new HashSet<string>();       // listed, installed, third-party: the ones handled
    static Dictionary<string, string> svcBad = new Dictionary<string, string>();  // listed but skipped -> why (logged once)
    static Dictionary<string, double> svcLast = new Dictionary<string, double>();
    static HashSet<string> svcOurs = new HashSet<string>();
    static Dictionary<string, double> svcFail = new Dictionary<string, double>();  // no retry for a minute after a failure
    static HashSet<string> running = new HashSet<string>();
    static double svcHold = 60, svcChecked = -1e9;
    static DateTime svcStamp = DateTime.MinValue;

    [DllImport("advapi32", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern IntPtr OpenSCManagerW(string machine, string db, uint access);
    [DllImport("advapi32", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern IntPtr OpenServiceW(IntPtr scm, string name, uint access);
    [DllImport("advapi32", SetLastError = true, CharSet = CharSet.Unicode)]
    static extern bool ChangeServiceConfigW(IntPtr svc, uint type, uint start, uint errCtl, string bin, string group,
        IntPtr tag, string deps, string user, string pwd, string display);
    [DllImport("advapi32")] static extern bool CloseServiceHandle(IntPtr h);

    static void SetManualStart(string name)
    {
        IntPtr scm = OpenSCManagerW(null, null, 0x1);  // SC_MANAGER_CONNECT
        if (scm == IntPtr.Zero) throw new Exception("OpenSCManager " + Marshal.GetLastWin32Error());
        try {
            IntPtr s = OpenServiceW(scm, name, 0x2);  // SERVICE_CHANGE_CONFIG
            if (s == IntPtr.Zero) throw new Exception("OpenService " + Marshal.GetLastWin32Error());
            try {
                const uint NoChange = 0xFFFFFFFF;
                if (!ChangeServiceConfigW(s, NoChange, 3, NoChange, null, null, IntPtr.Zero, null, null, null, null))
                    throw new Exception("ChangeServiceConfig " + Marshal.GetLastWin32Error());  // 3 = demand start
            } finally { CloseServiceHandle(s); }
        } finally { CloseServiceHandle(scm); }
    }

    static void LoadServices()
    {
        if (!File.Exists(SvcFile)) {
            svcRules = new Dictionary<string, string[]>(); svcOk.Clear(); svcStamp = DateTime.MinValue; return;
        }
        DateTime t = File.GetLastWriteTimeUtc(SvcFile);
        if (t == svcStamp) return;
        svcStamp = t;
        try {
            var root = (Dictionary<string, object>)new JavaScriptSerializer().DeserializeObject(File.ReadAllText(SvcFile));
            object h; double hold = root.TryGetValue("hold_s", out h) ? Num(h, 0, 3600) : 60;
            var rules = new Dictionary<string, string[]>();
            foreach (var kv in (Dictionary<string, object>)root["services"]) {
                if (!SvcRe.IsMatch(kv.Key)) { Err("services.json: bad service name " + kv.Key); continue; }
                var trig = new List<string>();
                object[] list = kv.Value as object[] ?? (kv.Value is string ? new object[] { kv.Value } : new object[0]);
                foreach (object o in list) {
                    string s = (o as string ?? "").ToLowerInvariant();
                    if (TrigRe.IsMatch(s)) trig.Add(s); else Err("services.json: bad trigger for " + kv.Key + ": " + s);
                }
                rules[kv.Key] = trig.ToArray();
            }
            svcRules = rules; svcHold = hold; svcChecked = -1e9;  // check the new list at once
        } catch (Exception ex) { Err("services.json rejected, previous rules kept: " + ex.Message); }
    }

    // once a minute: which listed services can be handled, and back to manual start if an update set them to auto
    static void CheckServices(double now)
    {
        if (now - svcChecked < 60) return;
        svcChecked = now;
        var ok = new HashSet<string>();
        foreach (string name in svcRules.Keys) {
            string why = null; int start = -1;
            using (var k = Microsoft.Win32.Registry.LocalMachine.OpenSubKey(@"SYSTEM\CurrentControlSet\Services\" + name)) {
                if (k == null) why = "not installed";
                else {
                    string img = Environment.ExpandEnvironmentVariables((k.GetValue("ImagePath") as string) ?? "").ToLowerInvariant();
                    if (img.Length == 0 || img.Contains(@"\windows\") || img.StartsWith("system32")) why = "part of Windows, refused";
                    else start = Convert.ToInt32(k.GetValue("Start", 3), Inv);
                }
            }
            string was;
            if (why != null) {
                if (!svcBad.TryGetValue(name, out was) || was != why) { svcBad[name] = why; SvcNote(name + ": " + why + ", skipped"); }
                continue;
            }
            if (svcBad.Remove(name)) SvcNote(name + ": installed again");
            ok.Add(name);
            if (start == 2) {  // automatic (also delayed): an installer / update put it back
                try { SetManualStart(name); SvcNote(name + ": start auto -> manual (set back by an update)"); }
                catch (Exception ex) { Err("service " + name + ": back to manual failed: " + ex.Message); }
            }
        }
        foreach (string name in new List<string>(svcBad.Keys)) if (!svcRules.ContainsKey(name)) svcBad.Remove(name);
        svcOk = ok;
    }

    static void ServicesStep(string profile, double now)
    {
        CheckServices(now);
        foreach (var kv in svcRules) {
            if (kv.Value.Length == 0 || !svcOk.Contains(kv.Key) ||
                (svcFail.ContainsKey(kv.Key) && now - svcFail[kv.Key] < 60)) continue;
            string why = null;
            foreach (string t in kv.Value)
                if (t[0] == '@' ? t.Substring(1) == profile : running.Contains(t)) { why = t; break; }
            try {
                using (var sc = new System.ServiceProcess.ServiceController(kv.Key)) {
                    var s = sc.Status;
                    if (why != null) {
                        svcLast[kv.Key] = now;
                        if (s == System.ServiceProcess.ServiceControllerStatus.Stopped) {
                            sc.Start(); svcOurs.Add(kv.Key); SvcNote("start " + kv.Key + " (" + why + ")");
                        }
                    } else if (svcOurs.Contains(kv.Key) && now - (svcLast.ContainsKey(kv.Key) ? svcLast[kv.Key] : 0) >= svcHold) {
                        if (s == System.ServiceProcess.ServiceControllerStatus.Running && sc.CanStop) {
                            sc.Stop(); SvcNote("stop " + kv.Key);
                        }
                        svcOurs.Remove(kv.Key);
                    }
                }
            } catch (Exception ex) { Err("service " + kv.Key + ": " + ex.Message); svcFail[kv.Key] = now; }
        }
    }

    static void SvcNote(string msg)
    {
        try {
            var fi = new FileInfo(SvcLog);
            if (fi.Exists && fi.Length > 200000) { File.Delete(SvcLog + ".old"); File.Move(SvcLog, SvcLog + ".old"); }
            File.AppendAllText(SvcLog, DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss ", Inv) + msg + "\r\n");
        } catch (Exception) { }
    }

    // ---------------- sampling ----------------
    static string F(double d) { return d.ToString("0.##", Inv); }

    // One CSV row per process (PID) per minute and profile: averages over the samples of the minute, the highest
    // sample and when it happened. The _total_ row: cpu = whole machine busy %, ws_mb = RAM in use, pid = processes
    // not readable (max in the minute). Processes below every threshold (CPU peak, I/O, RAM) are not written one by
    // one but summed into one _rest_ row per minute and profile (pid = how many), so the totals still add up.
    // Every full_every_min minutes (default 60, 0 = never) those idle processes are also written one by one with
    // a "~" before the name: a snapshot of what the _rest_ row is made of (the report keeps them apart).
    // Finished days are gzipped (yyyy-MM-dd.csv.gz); files older than keep_days are deleted.
    const string Header = "ts,profile,name,pid,cpu_avg,cpu_max,peak_ts,ws_mb,io_read_kbs,io_write_kbs,dt_s";

    class M { public string Name, Prof, PeakTs = ""; public uint Pid; public double CpuDt, CpuMax = -1, Ws, RdDt, WrDt, Dt; }

    static void Accumulate(Dictionary<string, M> min, Dictionary<KeyValuePair<uint, long>, P> prev,
                           Dictionary<KeyValuePair<uint, long>, P> cur, double dt, string hms, string profile)
    {
        foreach (var kv in cur) {
            P p0; if (!prev.TryGetValue(kv.Key, out p0)) continue;
            P p = kv.Value;
            double cpu = (p.Cpu - p0.Cpu) / 1e7 / dt * 100;
            string key = kv.Key.Key + ":" + kv.Key.Value + ":" + profile;
            M m; if (!min.TryGetValue(key, out m)) min[key] = m = new M { Name = p.Name, Pid = kv.Key.Key, Prof = profile };
            m.CpuDt += cpu * dt; m.Dt += dt;
            m.RdDt += (p.Rb - p0.Rb) / 1024.0; m.WrDt += (p.Wb - p0.Wb) / 1024.0;
            if (cpu > m.CpuMax) { m.CpuMax = cpu; m.PeakTs = hms; }
            m.Ws = Math.Max(m.Ws, p.Ws / 1048576.0);
        }
    }

    static void AddRows(StringBuilder sb, string ts, IEnumerable<M> rows, bool full)
    {
        var rest = new Dictionary<string, M>();  // per profile: sums of the processes below every threshold
        foreach (M m in rows) {
            if (m.Dt <= 0) continue;
            double r = m.RdDt / m.Dt, w = m.WrDt / m.Dt;
            if (m.CpuMax < minCpu && r + w < minIo && m.Ws < minWs) {
                M t; if (!rest.TryGetValue(m.Prof, out t)) rest[m.Prof] = t = new M { Prof = m.Prof };
                t.Pid++; t.CpuDt += m.CpuDt / m.Dt; t.CpuMax = Math.Max(t.CpuMax, m.CpuMax); t.Ws += m.Ws;
                t.RdDt += r; t.WrDt += w; t.Dt = Math.Max(t.Dt, m.Dt);
                if (full)
                    sb.Append(string.Join(",", ts, m.Prof, Csv("~" + m.Name), m.Pid.ToString(Inv), F(m.CpuDt / m.Dt),
                                          F(m.CpuMax), "", m.Ws.ToString("0.0", Inv), F(r), F(w), F(m.Dt))).Append("\r\n");
                continue;
            }
            sb.Append(string.Join(",", ts, m.Prof, Csv(m.Name), m.Pid.ToString(Inv), F(m.CpuDt / m.Dt), F(m.CpuMax),
                                  m.PeakTs, m.Ws.ToString("0.0", Inv), F(r), F(w), F(m.Dt))).Append("\r\n");
        }
        foreach (M t in rest.Values)
            sb.Append(string.Join(",", ts, t.Prof, "_rest_", t.Pid.ToString(Inv), F(t.CpuDt), F(t.CpuMax), "",
                                  t.Ws.ToString("0.0", Inv), F(t.RdDt), F(t.WrDt), F(t.Dt))).Append("\r\n");
    }

    static string Csv(string s) { return s.IndexOfAny(new[] { ',', '"' }) < 0 ? s : "\"" + s.Replace("\"", "\"\"") + "\""; }

    // the same message at most once an hour, and the file is kept under 200 KB (+ one .old): a fault that repeats
    // every second cannot fill the disk
    static Dictionary<string, DateTime> errLast = new Dictionary<string, DateTime>();

    static void Err(string msg)
    {
        DateTime now = DateTime.Now, last;
        if (errLast.TryGetValue(msg, out last) && (now - last).TotalHours < 1) return;
        if (errLast.Count > 500) errLast.Clear();
        errLast[msg] = now;
        try {
            var fi = new FileInfo(ErrLog);
            if (fi.Exists && fi.Length > 200000) { File.Delete(ErrLog + ".old"); File.Move(ErrLog, ErrLog + ".old"); }
            File.AppendAllText(ErrLog, now.ToString("yyyy-MM-dd HH:mm:ss ", Inv) + msg + "\r\n");
        } catch (Exception) { }  // the error log itself failing has nowhere else to go
    }

    // once a day: gzip the finished days (about 1/8 of the size), delete what is older than keep_days
    static void Prune(string today)
    {
        string cutoff = DateTime.Now.AddDays(-keepDays).ToString("yyyy-MM-dd", Inv);
        foreach (string f in Directory.GetFiles(OutDir, "????-??-??.csv*")) {
            string day = Path.GetFileName(f).Substring(0, 10);
            if (string.CompareOrdinal(day, cutoff) < 0) { File.Delete(f); continue; }
            if (!f.EndsWith(".csv") || day == today) continue;
            string tmp = f + ".gz.tmp";
            using (var src = File.OpenRead(f))
            using (var dst = File.Create(tmp))
            using (var gz = new GZipStream(dst, CompressionLevel.Optimal)) src.CopyTo(gz);
            if (File.Exists(f + ".gz")) File.Delete(f + ".gz");  // a half-finished earlier attempt
            File.Move(tmp, f + ".gz");
            File.Delete(f);
        }
    }

    static int Main(string[] args)
    {
        if (args.Length == 2 && args[0] == "--once") {
            LoadConfig();
            int d0; var a = ReadProcesses(out d0);
            Thread.Sleep((int)(double.Parse(args[1], Inv) * 1000));
            int d1; var b = ReadProcesses(out d1);
            Console.WriteLine("readable " + b.Count + ", not readable " + d1);
            var once = new Dictionary<string, M>();
            Accumulate(once, a, b, double.Parse(args[1], Inv), DateTime.Now.ToString("HH:mm:ss", Inv), "manual");
            var o = new StringBuilder(); AddRows(o, "once", once.Values, true); Console.Write(o.ToString());
            return 0;
        }
        bool created;
        using (var mx = new Mutex(true, @"Global\PcOptMonitor", out created)) {
            if (!created) return 1;
            Directory.CreateDirectory(OutDir);
            var minute = new Dictionary<string, M>();
            var tot = new Dictionary<string, M>();  // per profile: CpuDt = busy*dt, Ws = RAM sum, Pid = denied max
            var samples = new Dictionary<string, int>();
            Dictionary<KeyValuePair<uint, long>, P> prev = null;
            long sb0 = 0, st0 = 0;
            var clock = System.Diagnostics.Stopwatch.StartNew();
            double tPrev = 0;
            DateTime curMin = DateTime.MinValue;
            string day = null;
            while (true) {
                try {
                    LoadConfig();
                    LoadServices();
                    string profile = Profile();
                    double every = byProfile.ContainsKey(profile) ? byProfile[profile] : interval;
                    double now = clock.Elapsed.TotalSeconds;
                    DateTime wall = DateTime.Now;
                    DateTime thisMin = new DateTime(wall.Year, wall.Month, wall.Day, wall.Hour, wall.Minute, 0);
                    if (curMin != DateTime.MinValue && thisMin != curMin && (minute.Count > 0 || tot.Count > 0)) {
                        string ts = curMin.ToString("yyyy-MM-dd HH:mm:ss", Inv), today = curMin.ToString("yyyy-MM-dd", Inv);
                        string path = Path.Combine(OutDir, today + ".csv");
                        var sbld = new StringBuilder();
                        if (!File.Exists(path)) sbld.Append(Header).Append("\r\n");
                        foreach (M t in tot.Values)
                            sbld.Append(string.Join(",", ts, t.Prof, "_total_", t.Pid.ToString(Inv), F(t.CpuDt / t.Dt),
                                                    F(t.CpuMax), t.PeakTs, (t.Ws / samples[t.Prof]).ToString("0", Inv),
                                                    "", "", F(t.Dt))).Append("\r\n");
                        AddRows(sbld, ts, minute.Values,
                                fullEvery > 0 && (curMin.Hour * 60 + curMin.Minute) % fullEvery == 0);
                        File.AppendAllText(path, sbld.ToString(), new UTF8Encoding(false));
                        minute.Clear(); tot.Clear(); samples.Clear();
                        if (today != day) { day = today; Prune(today); }
                    }
                    curMin = thisMin;
                    if (prev == null || now - tPrev >= every) {
                        int denied; var cur = ReadProcesses(out denied);
                        var names = new HashSet<string>();
                        foreach (P p in cur.Values) names.Add(p.Name);
                        running = names;
                        long idle, k, u; if (!GetSystemTimes(out idle, out k, out u)) throw new Exception("GetSystemTimes");
                        long sb = k + u - idle, st = k + u;
                        if (prev != null) {
                            double dt = now - tPrev;
                            string hms = wall.ToString("HH:mm:ss", Inv);
                            double busy = (sb - sb0) * 100.0 / Math.Max(st - st0, 1);
                            M t; if (!tot.TryGetValue(profile, out t)) tot[profile] = t = new M { Name = "_total_", Prof = profile };
                            t.CpuDt += busy * dt; t.Dt += dt; t.Ws += RamUsedMb(); t.Pid = Math.Max(t.Pid, (uint)denied);
                            if (busy > t.CpuMax) { t.CpuMax = busy; t.PeakTs = hms; }
                            samples[profile] = (samples.ContainsKey(profile) ? samples[profile] : 0) + 1;
                            Accumulate(minute, prev, cur, dt, hms, profile);
                        }
                        prev = cur; sb0 = sb; st0 = st; tPrev = now;
                    }
                    if (svcRules.Count > 0) ServicesStep(profile, now);
                } catch (Exception ex) { Err(ex.ToString()); }
                Thread.Sleep(1000);
            }
        }
    }
}
