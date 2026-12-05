import os
import shutil
import tempfile
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcopt_core as core  # noqa: E402

# The five fixed profiles of the first version (what a personal config of that time looks like): most tests use it,
# so they keep checking that such a config works as before. The public example (config.example.json) is generic and
# has its own tests (ExampleConfig).
CLASSIC = r"""{
  "mode": "observe",
  "poll_s": 2,
  "hold_s": 60,
  "away_after_s": 900,
  "default_profile": "normal",
  "away_profile": "server",
  "monitor": {"interval_s": 10, "interval_s_by_profile": {"audio": 2}, "keep_days": 14,
              "min_cpu_core_pct": 0.5, "min_io_kbs": 64, "min_ws_mb": 300, "full_every_min": 60},
  "report": {"keep_summary_days": 90},
  "alerts": {"every_min": 60},
  "signals": {"call": "stay", "recording": "stay", "render": "stay", "media": "stay", "download": "stay",
              "remote": "stay", "battery": null},
  "calm": {"apps": ["chrome.exe", "msedge.exe", "code.exe", "onedrive.exe", "phoneexperiencehost.exe"]},
  "notes": {"done": [], "refused": []},
  "profiles": {
    "audio":  {"label": "Audio",    "priority": 30, "plan": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c", "calm": true},
    "game":   {"label": "Game",     "priority": 25, "plan": "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c", "calm": true},
    "ai":     {"label": "AI model", "priority": 20, "plan": "381b4222-f694-41f0-9685-ff5bb260df2e"},
    "normal": {"label": "Normal",   "priority": 10, "plan": "381b4222-f694-41f0-9685-ff5bb260df2e"},
    "server": {"label": "Server",   "priority": 0,  "plan": "381b4222-f694-41f0-9685-ff5bb260df2e"}
  },
  "rules": [
    {"profile": "audio", "prefix": ["cubase", "nuendo", "ableton live", "fl64", "fl.exe", "studio one", "protools",
                                    "spectralayers", "wavelab", "dorico", "resolve"]},
    {"profile": "game",
     "path": ["C:\\Program Files (x86)\\Steam\\steamapps\\common", "C:\\Program Files\\Epic Games",
              "C:\\Program Files\\EA Games", "C:\\XboxGames"]},
    {"profile": "ai", "prefix": ["llama-server", "ollama", "koboldcpp", "lm studio"]}
  ]
}"""
CFG = core.check_config(__import__("json").loads(CLASSIC))  # fixed values, not the personal config
EXAMPLE = os.path.join(core.HERE, "config.example.json")


def _no_new_plans(base, name):
    raise AssertionError("a test tried to create a real power plan: patch core.copy_plan")


core.copy_plan = _no_new_plans  # safety net, like the one for process priorities below


def ed_new_high():
    import pcopt_edit as ed
    return ed.Editor.NEW_HIGH


def _no_real_processes(pid, on):
    raise AssertionError(f"a test tried to change the priority of real process {pid}: give Calmer a fake setter")


# Safety net: a Calmer made without arguments in a test (the agent loop builds its own) never touches the real
# processes of this PC and never reads the real monitor data. Tests that want real priorities call set_calm on a
# process they started themselves (RealPriority).
import pcopt_calm as _calm  # noqa: E402
_calm.Calmer.__init__.__defaults__ = (_no_real_processes, lambda pid: False, lambda *a: {})


class Decide(unittest.TestCase):
    def d(self, active, last, now, away=False, override=None):
        return core.decide(CFG, set(active), last, now, away, override)

    def test_highest_priority_wins(self):
        self.assertEqual(self.d({"ai", "audio"}, {}, 100), "audio")

    def test_hold_then_fall_back(self):
        last = {}
        self.assertEqual(self.d({"audio"}, last, 100), "audio")
        self.assertEqual(self.d(set(), last, 100 + CFG["hold_s"] - 1), "audio")   # still held
        self.assertEqual(self.d(set(), last, 100 + CFG["hold_s"]), "normal")      # hold expired

    def test_audio_closes_ai_still_running(self):
        last = {}
        self.d({"audio", "ai"}, last, 0)
        self.assertEqual(self.d({"ai"}, last, CFG["hold_s"] + 1), "ai")

    def test_away_only_when_nothing_active(self):
        self.assertEqual(self.d(set(), {}, 0, away=True), "server")
        self.assertEqual(self.d({"ai"}, {}, 0, away=True), "ai")

    def test_hold_zero_still_picks_the_running_profile(self):
        import json
        cfg = json.loads(json.dumps(CFG))
        cfg["hold_s"] = 0
        last = {}
        self.assertEqual(core.decide(cfg, {"game"}, last, 100, False), "game")
        self.assertEqual(core.decide(cfg, set(), last, 100.5, False), "normal")   # closed: no hold at all

    def test_override_wins_and_is_validated(self):
        self.assertEqual(self.d({"audio"}, {}, 0, override="normal"), "normal")
        with self.assertRaises(ValueError):
            self.d(set(), {}, 0, override="nope")


class Match(unittest.TestCase):
    def test_rules(self):
        m = core.match_profiles(CFG, {"ableton live 12 suite.exe", "koboldcpp.exe", "llama-server.exe",
                                      "reaper.exe", "bitwig studio.exe", "fusion.exe", "code.exe"})
        self.assertEqual(m, {"audio": ["ableton live 12 suite.exe"],
                             "ai": ["koboldcpp.exe", "llama-server.exe"]})

    def test_game_by_name_and_by_library_folder(self):
        cfg = dict(CFG, rules=CFG["rules"] + [{"profile": "game", "prefix": ["mygame.exe"]}])
        m = core.match_profiles(cfg, {"mygame.exe", "explorer.exe"},
                                {r"c:\program files\epic games\gtav\gta5.exe", r"c:\windows\explorer.exe",
                                 r"c:\program files (x86)\steam\steamapps\commonx\fake.exe"})
        self.assertEqual(m, {"game": ["gta5.exe", "mygame.exe"]})

    def test_game_beats_ai_loses_to_audio(self):
        self.assertEqual(core.decide(CFG, {"game", "ai"}, {}, 0, False), "game")
        self.assertEqual(core.decide(CFG, {"game", "audio"}, {}, 0, False), "audio")

    def test_bad_config_rejected(self):
        import json
        import tempfile
        bad = dict(CFG, default_profile="ghost")
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(bad, f)
        try:
            with self.assertRaises(ValueError):
                core.load_config(f.name)
        finally:
            os.remove(f.name)




class Report(unittest.TestCase):
    """Rows as PcOptMonitor writes them: one per PID per minute (and a _total_ row per minute)."""
    @staticmethod
    def row(ts, prof, name, pid, avg, mx, peak, ws, rd=0, wr=0, dt=60):
        import pcopt_report as rep
        return dict(zip(rep.FIELDS, map(str, (ts, prof, name, pid, avg, mx, peak, ws, rd, wr, dt))))

    def test_aggregate_is_time_weighted_with_peak_time(self):
        import pcopt_report as rep
        r = self.row
        a = rep.aggregate([r("2026-12-01 10:00:00", "audio", "_total_", 0, 10, 30, "10:00:20", 1000),
                           r("2026-12-01 10:00:00", "audio", "x.exe", 7, 50, 80, "10:00:40", 10, 100, 0, 12),
                           r("2026-12-01 10:01:00", "audio", "_total_", 0, 0, 0, "10:01:00", 1000)])["audio"]
        self.assertAlmostEqual(a["time_s"], 120)
        self.assertAlmostEqual(a["busy_pct"], 5.0)
        x = a["procs"]["x.exe"]
        self.assertAlmostEqual(x["cpu_avg"], 50 * 12 / 120)  # present 12 s of the 120 s in the profile
        self.assertEqual((x["cpu_max"], x["peak"], x["seen_pct"]), (80.0, "2026-12-01 10:00:40", 50.0))
        self.assertAlmostEqual(x["io_mb"], 100 * 12 / 1024)

    def test_last_minute_is_newest_minute_summed_over_pids(self):
        import pcopt_report as rep
        r = self.row
        rows = [r("2026-12-01 10:00:00", "normal", "x.exe", 1, 99, 99, "10:00:10", 5),   # older minute: out
                r("2026-12-01 10:01:00", "normal", "_total_", 0, 3, 5, "10:01:10", 9000),
                r("2026-12-01 10:01:00", "normal", "x.exe", 1, 10, 20, "10:01:20", 5, 50),
                r("2026-12-01 10:01:00", "normal", "x.exe", 2, 6, 6, "10:01:30", 5)]      # 2nd PID, same name
        ts, procs = rep.summarize_last(rows)
        self.assertEqual(ts, "2026-12-01 10:01:00")
        self.assertEqual(procs, [("x.exe", 16.0, 10.0, 50.0)])

    def test_cached_and_incremental_equal_full_read(self):
        import shutil
        import tempfile
        import pcopt_report as rep
        rows = []
        for m in range(6):
            ts = f"2026-12-01 10:{m:02d}:00"
            prof = "audio" if m < 3 else "normal"
            rows.append([ts, prof, "_total_", 0, 5 + m, 9, f"10:{m:02d}:30", 8000, "", "", 60])
            rows.append([ts, prof, "a.exe", 1, m * 3, m * 4, f"10:{m:02d}:10", 100, 10, 0, 60])
            rows.append([ts, prof, "a.exe", 2, 1, 2, f"10:{m:02d}:20", 50, 0, 5, 60])
            if m % 2:
                rows.append([ts, prof, "b.exe", 3, 20, 25, f"10:{m:02d}:40", 30, 0, 0, 60])
        d = tempfile.mkdtemp()
        old = rep.CACHE
        try:
            rep.CACHE = os.path.join(d, "cache")
            path = os.path.join(d, "2026-12-01.csv")
            text = ",".join(rep.FIELDS) + "\n" + "".join(",".join(map(str, r)) + "\n" for r in rows)
            with open(path, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            full = rep.aggregate(dict(zip(rep.FIELDS, map(str, r))) for r in rows)
            self.assertEqual(rep._day_acc(path).result(), full)   # computed and cached
            self.assertEqual(rep._day_acc(path).result(), full)   # read back from the cache
            half = len(text.encode()) // 2                        # incremental: file grows mid-row
            with open(path, "wb") as f:
                f.write(text.encode()[:half])
            rep._today.update(path=None)
            rep._today_acc(path)
            with open(path, "wb") as f:
                f.write(text.encode())
            self.assertEqual(rep._today_acc(path).result(), full)
            self.assertEqual(full["audio"]["procs"]["a.exe"]["ws_mb"], 150.0)  # 2 PIDs summed in a minute
            self.assertEqual(full["normal"]["procs"]["a.exe"]["peak"], "2026-12-01 10:05:10")
            self.assertAlmostEqual(full["normal"]["procs"]["b.exe"]["seen_pct"], 200 / 3)
        finally:
            rep.CACHE = old
            shutil.rmtree(d)

    def test_gzipped_day_and_summary_only_day(self):
        import gzip
        import pcopt_report as rep
        rows = [["2026-12-01 10:00:00", "normal", "_total_", 0, 5, 9, "10:00:30", 8000, "", "", 60],
                ["2026-12-01 10:00:00", "normal", "a.exe", 1, 3, 4, "10:00:10", 400, 10, 0, 60],
                ["2026-12-01 10:00:00", "normal", rep.REST, 90, 1.5, 0.4, "", 900, 2, 1, 60]]
        text = ",".join(rep.FIELDS) + "\n" + "".join(",".join(map(str, r)) + "\n" for r in rows)
        d = tempfile.mkdtemp()
        old = rep.CACHE, rep.MONDIR
        try:
            rep.CACHE, rep.MONDIR = os.path.join(d, "cache"), d
            plain, gz = os.path.join(d, "2026-12-01.csv"), os.path.join(d, "2026-12-01.csv.gz")
            with open(plain, "w", encoding="utf-8", newline="") as f:
                f.write(text)
            with gzip.open(gz, "wt", encoding="utf-8", newline="") as f:
                f.write(text)
            self.assertEqual(rep.day_files()["2026-12-01"], gz)   # the gzipped copy wins
            self.assertEqual(rep._day_acc(gz).result(), rep._day_acc(plain).result())
            os.remove(plain)
            os.remove(gz)                                          # raw gone: the cached summary remains
            self.assertEqual(rep._cache_read("2026-12-01")[1].result()["normal"]["procs"]["a.exe"]["cpu_avg"], 3)
            ts, procs = rep.summarize_last([dict(zip(rep.FIELDS, map(str, r))) for r in rows])
            self.assertEqual([p[0] for p in procs], ["a.exe"])     # _rest_ never shows as a process
        finally:
            rep.CACHE, rep.MONDIR = old
            shutil.rmtree(d)

    def test_snapshot_rows_stay_out_of_the_totals(self):
        import pcopt_report as rep
        rows = [["2026-12-01 10:00:00", "normal", "_total_", 0, 5, 9, "10:00:30", 8000, "", "", 60],
                ["2026-12-01 10:00:00", "normal", rep.REST, 2, 0.6, 0.4, "", 300, 2, 1, 60],
                ["2026-12-01 10:00:00", "normal", "~idle.exe", 7, 0.4, 0.4, "", 200, 1, 0, 60],
                ["2026-12-01 10:00:00", "normal", "~tiny.exe", 8, 0.2, 0.3, "", 100, 1, 1, 60],
                ["2026-12-01 10:01:00", "normal", "_total_", 0, 5, 9, "10:01:30", 8000, "", "", 60],
                ["2026-12-01 10:01:00", "normal", rep.REST, 2, 0.6, 0.4, "", 300, 2, 1, 60]]
        a = rep.Acc()
        for r in rows:
            a.add(dict(zip(rep.FIELDS, map(str, r))))
        self.assertNotIn("~idle.exe", a.result()["normal"]["procs"])
        n, idle = a.idle("normal")
        self.assertEqual(n, 1)
        self.assertEqual([x[0] for x in idle], ["idle.exe", "tiny.exe"])
        b = rep.Acc({"tot": {}, "procs": {}, "snap": a.snap})
        b.merge(a)
        self.assertEqual(b.idle("normal")[0], 2)
        self.assertEqual(rep.Acc({"tot": {}, "procs": {}}).snap, {})                     # older cache files


class Settings(unittest.TestCase):
    def test_step_moves_through_the_choices(self):
        import pcopt_settings as cs
        self.assertEqual(cs.step(("poll_s",), 2, 1), 3)
        self.assertEqual(cs.step(("poll_s",), 2, -1), 1)
        self.assertEqual(cs.step(("poll_s",), 1, -1), 1)
        self.assertEqual(cs.step(("poll_s",), 4, 1), 5)              # a value between two choices

    def test_disk_estimate_grows_with_lower_thresholds(self):
        import copy
        import pcopt_settings as cs
        calib = {"minutes": 1, "rows": [[0, 0, 10], [0.6, 0, 10], [0, 100, 10], [0, 0, 400]], "gz_ratio": 0.1}
        cfg = copy.deepcopy(CFG)
        cfg["monitor"].update(min_cpu_core_pct=0.5, min_io_kbs=64, min_ws_mb=300, full_every_min=0)
        hi = cs.disk_estimate(cfg, calib)
        cfg["monitor"].update(min_cpu_core_pct=0, min_io_kbs=0, min_ws_mb=0)
        lo = cs.disk_estimate(cfg, calib)
        self.assertAlmostEqual(hi[0], 5 * cs.BYTES_PER_ROW * 1440 / 1e6)  # 3 rows + _total_ + _rest_
        self.assertGreater(lo[0], hi[0])
        cfg["monitor"].update(min_cpu_core_pct=0.5, min_io_kbs=64, min_ws_mb=300, full_every_min=60)
        snap = cs.disk_estimate(cfg, calib)
        self.assertAlmostEqual(snap[0] - hi[0], 1 / 60 * cs.BYTES_PER_ROW * 1440 / 1e6)  # 1 idle row, once an hour

    def test_editor_add_remove_app_and_save_validates(self):
        import json
        import pcopt_edit as ed
        import pcopt_settings as cs
        order = sorted(CFG["profiles"], key=lambda p: -CFG["profiles"][p]["priority"])
        e = ed.Editor(CFG, order, {"WARN": "", "MUTED": "", "INK": "", "section": lambda t, b: b})
        e._add("normal", "notepad.exe")
        self.assertTrue(e.dirty)
        self.assertIn({"profile": "normal", "prefix": ["notepad.exe"]}, e.draft["rules"])
        e._remove("normal", "notepad.exe")
        self.assertFalse(e.dirty)
        d = tempfile.mkdtemp()
        old = core.CONFIG
        try:
            core.CONFIG = os.path.join(d, "config.json")
            with open(core.CONFIG, "w", encoding="utf-8") as f:
                json.dump(CFG, f)
            bad = json.loads(json.dumps(CFG))
            bad["default_profile"] = "nope"
            self.assertIn("not saved", cs.save(bad) or "")
            self.assertEqual(core.load_config(core.CONFIG), CFG)          # the bad draft did not land
        finally:
            core.CONFIG = old
            shutil.rmtree(d)

    def test_editor_never_overwrites_an_outside_edit(self):
        import json
        import pcopt_edit as ed
        d = tempfile.mkdtemp()
        old = core.CONFIG
        try:
            core.CONFIG = os.path.join(d, "config.json")
            with open(core.CONFIG, "w", encoding="utf-8") as f:
                json.dump(CFG, f)
            order = sorted(CFG["profiles"], key=lambda p: -CFG["profiles"][p]["priority"])
            e = ed.Editor(core.load_config(core.CONFIG), order)

            def outside(**kw):
                c = core.load_config(core.CONFIG)
                c.update(kw)
                with open(core.CONFIG, "w", encoding="utf-8") as f:
                    json.dump(c, f)
                e.mtime = None  # the file system clock may not tick between two writes in a test

            outside(hold_s=30)                                     # no unsaved changes: reloaded
            self.assertIn("reloaded", e.sync())
            self.assertEqual(e.saved["hold_s"], 30)
            e.draft["poll_s"] = 5                                  # unsaved change, then an outside edit
            outside(hold_s=10)
            self.assertIn("blocked", e.sync())
            self.assertIn("Not saved", e.key("s", "Settings", {})[1])
            self.assertEqual(core.load_config(core.CONFIG)["hold_s"], 10)     # the outside edit survived
            e.key("u", "Settings", {})                             # U reads the file again
            self.assertEqual((e.saved["hold_s"], e.dirty), (10, False))
            e.draft["poll_s"] = 5
            self.assertIn("Saved", e.key("s", "Settings", {})[1])
            self.assertEqual(core.load_config(core.CONFIG)["poll_s"], 5)
        finally:
            core.CONFIG = old
            shutil.rmtree(d)

    def test_monitor_cpu_estimate_weighs_the_audio_interval(self):
        import json
        import pcopt_settings as cs
        cfg = json.loads(json.dumps(CFG))
        cfg["monitor"].update(interval_s=10, interval_s_by_profile={"audio": 2})
        times = {"normal": 3600, "audio": 3600}
        self.assertAlmostEqual(cs.monitor_samples(cfg, times), (1 / 10 + 1 / 2) / 2)
        faster = json.loads(json.dumps(cfg))
        faster["monitor"]["interval_s_by_profile"]["audio"] = 1
        self.assertGreater(cs.monitor_samples(faster, times), cs.monitor_samples(cfg, times))
        self.assertAlmostEqual(cs.monitor_samples(cfg, {}), 1 / 10)


class ConfigChecks(unittest.TestCase):
    def check(self, **kw):
        import json
        cfg = json.loads(json.dumps(CFG))
        for path, v in kw.items():
            node = cfg
            keys = path.split("__")
            for k in keys[:-1]:
                node = node[k]
            node[keys[-1]] = v
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(cfg, f)
        try:
            return core.load_config(f.name)
        finally:
            os.remove(f.name)

    def test_numbers_are_bounded_like_the_monitor(self):
        for kw in ({"poll_s": 0}, {"poll_s": -1}, {"poll_s": "2"}, {"hold_s": True},
                   {"monitor__keep_days": 120}, {"monitor__interval_s": 0},
                   {"monitor__interval_s_by_profile": {"audio": 0}}, {"alerts__every_min": -5}):
            with self.assertRaises(ValueError, msg=kw):
                self.check(**kw)
        self.assertEqual(self.check(poll_s=0.5)["poll_s"], 0.5)

    def test_profiles_and_plans_are_checked(self):
        import json
        with self.assertRaises(ValueError):
            self.check(profiles=dict(CFG["profiles"], **{"Bad Name": CFG["profiles"]["normal"]}))
        bad = json.loads(json.dumps(CFG["profiles"]))
        bad["normal"]["plan"] = "balanced"
        with self.assertRaises(ValueError):
            self.check(profiles=bad)

    def test_agent_logs_what_changed(self):
        import json
        import pcopt_agent as ag
        new = json.loads(json.dumps(CFG))
        new["monitor"]["min_ws_mb"] = 500
        new["profiles"]["audio"]["plan"] = "381b4222-f694-41f0-9685-ff5bb260df2e"
        new["notes"] = {"done": ["free text"]}
        ch = ag.config_changes(CFG, new)
        self.assertEqual([k for k, _, _ in ch], ["monitor.min_ws_mb", "profiles.audio.plan"])
        self.assertEqual(ch[0][1:], [300, 500])

    def test_report_flags_monitor_changes_in_the_period(self):
        import json
        import pcopt_report as rep
        d = tempfile.mkdtemp()
        old = rep.SETTINGS_LOG
        try:
            rep.SETTINGS_LOG = os.path.join(d, "settings.jsonl")
            with open(rep.SETTINGS_LOG, "w", encoding="utf-8") as f:
                for ts, ch in (("2026-12-01 10:00:00", [["monitor.min_ws_mb", 300, 500]]),
                               ("2026-12-02 10:00:00", [["hold_s", 60, 30], ["monitor.keep_days", 14, 7]]),
                               ("2026-12-05 10:00:00", [["monitor.interval_s", 10, 5]])):
                    f.write(json.dumps({"ts": ts, "changes": ch}) + "\n")
            self.assertEqual(rep.monitor_changes("2026-12-01", "2026-12-03"),
                             [("2026-12-01 10:00:00", "min_ws_mb 300 → 500")])
        finally:
            rep.SETTINGS_LOG = old
            shutil.rmtree(d)


class HealthAndExport(unittest.TestCase):
    def test_findings_name_the_disk_and_grade_the_event(self):
        import pcopt_health as hl
        h = hl.Health()
        disks = [{"id": "3", "name": "T5"}, {"id": "4", "name": "T7"}]
        h.data = {"whea": [], "bsod": [], "power": [], "gpu": [], "crash": [], "disks": disks,
                  "storage": [{"prov": "disk", "id": 51, "n": 2, "last": "2026-12-02 11:30",
                               "msg": r"Errore nel dispositivo \Device\Harddisk3\DR3"},
                              {"prov": "disk", "id": 158, "n": 1, "last": "2026-12-02 00:01",
                               "msg": "Alcuni identificatori del disco 4 sono uguali"}]}
        f = {label: (ok, n, what) for ok, label, n, last, what, _ in h.findings()}
        self.assertEqual(f["Hardware errors (WHEA)"], (True, 0, "none"))
        self.assertFalse(f["T5"][0])                       # paging error: red
        self.assertIsNone(f["T7"][0])                      # cloned disk ID: only a warning
        self.assertEqual(f["T5"][1], 2)
        self.assertIn("paging", f["T5"][2])

    def test_export_has_no_user_or_computer_name(self):
        import pcopt_export as ex
        old = os.environ.get("USERNAME")
        os.environ["USERNAME"] = "Normal"                  # a word that does appear in the export
        try:
            t = ex.build(CFG, None, [("CPU power", "30 W", "avg 28")], 1)
        finally:
            os.environ["USERNAME"] = old
        self.assertNotIn("Normal", t)
        import pcopt_export as ex2
        self.assertNotIn("S-1-5-21", ex2.re.sub(r"S-1-5-21(-\d+){3,4}", "<SID>", "Task-S-1-5-21-1-22-333-1001"))
        self.assertIn("CPU power: 30 W", t)
        self.assertLess(len(t.encode()), 64 * 1024)


class CalmApps(unittest.TestCase):
    def setUp(self):
        import pcopt_calm as calm
        self.calm = calm
        self.old, calm.FILE = calm.FILE, os.path.join(tempfile.mkdtemp(), "calm.json")
        self.old_open = calm.openable
        calm.openable = lambda n, procs: n != "msmpeng.exe"               # Defender: another user's process
        self.log, self.sc, self.denied = [], {}, set()
        self.c = self.make()
        self.cfg = {"profiles": {"game": {"calm": True}, "normal": {}},
                    "rules": [{"profile": "game", "prefix": ["mygame.exe", "chromegame"]}],
                    "calm": {"apps": ["chrome", "code.exe"]}}

    def make(self, audio=lambda pid: False):
        def setter(pid, on):
            self.log.append((pid, on))
            return None if pid in self.denied else True
        return self.calm.Calmer(setter, audio, lambda profiles, idle: self.sc)

    def tearDown(self):
        self.calm.FILE, self.calm.openable = self.old, self.old_open

    def test_calm_in_profile_restore_after(self):
        procs = [(1, "chrome.exe"), (2, "code.exe"), (3, "mygame.exe"), (4, "chromegame.exe"), (5, "x.exe")]
        self.assertEqual(self.c.step(self.cfg, "game", procs), 2)          # trigger apps are never touched
        self.assertEqual(self.c.step(self.cfg, "game", procs), 2)          # each process only once
        self.assertEqual(self.log, [(1, True), (2, True)])
        self.assertEqual(self.c.step(self.cfg, "normal", procs[1:]), 0)    # pid 1 ended: only 2 restored
        self.assertEqual(self.log[2:], [(2, False)])
        self.assertEqual(core.read_json(self.calm.FILE)["pids"], {})
        self.assertEqual(self.c.take_period(), ["chrome.exe", "code.exe"])  # for the transition log, even if
        self.assertEqual(self.c.take_period(), [])                          # chrome ended before the switch

    def test_restart_puts_back_what_was_left(self):
        self.c.step(self.cfg, "game", [(1, "chrome.exe")])
        self.make().step(self.cfg, "normal", [(1, "chrome.exe")])
        self.assertEqual(self.log[-1], (1, False))

    def test_process_playing_audio_is_left_alone(self):
        c = self.make(audio=lambda pid: pid == 1)
        self.assertEqual(c.step(self.cfg, "game", [(1, "chrome.exe"), (2, "chrome.exe")]), 1)
        self.assertEqual(self.log, [(2, True)])

    def test_automatic_list_from_usage(self):
        self.sc = {"spotify.exe": 2.0, "helper.exe": 0.5, "tiny.exe": 0.2, "msmpeng.exe": 4.0, "python.exe": 9.0}
        procs = [(1, "spotify.exe"), (2, "helper.exe"), (3, "tiny.exe"), (4, "msmpeng.exe"), (5, "python.exe")]
        self.c.step(self.cfg, "game", procs)
        self.assertEqual(self.c.auto, ["spotify.exe", "helper.exe"])     # not protected, not Python, ≥ 0.3 %
        self.assertEqual(sorted(p for p, _ in self.log), [1, 2])
        self.assertEqual(self.calm.pick(self.sc, ["tiny.exe"], set()), ["python.exe", "msmpeng.exe", "spotify.exe",
                                                                        "helper.exe", "tiny.exe"])  # kept ≥ 0.15
        self.assertEqual(len(self.calm.pick({f"a{i}.exe": 1.0 for i in range(20)}, [], set())), self.calm.AUTO_MAX)

    def test_denied_process_gives_its_place_away(self):
        self.sc = {"svc.exe": 3.0, "app.exe": 1.0}
        self.denied = {1}
        self.c.step(self.cfg, "game", [(1, "svc.exe"), (2, "app.exe")])
        self.assertIn("svc.exe", self.c.denied)
        self.assertNotIn("svc.exe", self.c.auto)
        self.c.step(self.cfg, "game", [(1, "svc.exe"), (2, "app.exe")])
        self.assertIn((2, True), self.log)


class Learning(unittest.TestCase):
    def setUp(self):
        import pcopt_learn as learn
        self.l = learn
        self.saved = (learn.FILE, learn.win.foreground, learn.win.fills_screen, learn.win.modules)
        learn.FILE = os.path.join(tempfile.mkdtemp(), "learned.json")
        self.fg, self.full, self.mods, self.gpu = None, False, set(), {}
        learn.win.foreground = lambda: self.fg
        learn.win.fills_screen = lambda h: self.full
        learn.win.modules = lambda pid: self.mods
        self.saved_w, self.windows = learn.win.windowed_pids, set()
        learn.win.windowed_pids = lambda: self.windows

        class G:
            collect = lambda _: self.gpu  # noqa: E731
        self.x = learn.Learner(gpu=G())
        self.x.asio = {"focusriteusbasio.dll"}
        self.cfg = {"profiles": CFG["profiles"], "rules": [{"profile": "audio", "prefix": ["cubase"]}]}

    def tearDown(self):
        self.l.FILE, self.l.win.foreground, self.l.win.fills_screen, self.l.win.modules = self.saved
        self.l.win.windowed_pids = self.saved_w

    def test_daw_learned_from_its_asio_driver(self):
        self.fg, self.mods = (1, 10), {"kernel32.dll", "focusriteusbasio.dll"}
        self.assertEqual(self.x.step(self.cfg, [(10, "bitwig studio.exe")], 0), [("bitwig studio.exe", "audio", "asio")])
        self.assertEqual(self.x.rules(self.cfg), [{"profile": "audio", "prefix": ["bitwig studio.exe"]}])
        self.fg = (1, 11)
        self.assertEqual(self.x.step(self.cfg, [(11, "cubase14.exe")], 5), [])  # already in config

    def test_game_needs_fullscreen_and_gpu_twice(self):
        self.fg, self.full, self.gpu = (1, 20), True, {20: [60.0, 0.0, 1e9]}
        procs = [(20, "newgame.exe")]
        self.assertEqual(self.x.step(self.cfg, procs, 0), [])
        self.assertEqual(self.x.step(self.cfg, procs, 10), [("newgame.exe", "game", "fullscreen_gpu")])
        self.full, self.fg = False, (1, 21)
        self.assertEqual(self.x.step(self.cfg, [(21, "other.exe")], 20), [])  # GPU busy but windowed

    def test_ai_from_gpu_compute_and_memory_then_never(self):
        self.gpu = {30: [97.0, 0.0, 8 * 2**30], 31: [50.0, 0.0, 1 * 2**30], 32: [90.0, 0.0, 6 * 2**30]}
        procs = [(30, "llm.exe"), (31, "small.exe"), (32, "windowedgame.exe")]
        self.windows = {32}
        self.x.step(self.cfg, procs, 0)
        self.assertEqual(self.x.step(self.cfg, procs, 10), [("llm.exe", "ai", "vram_headless")])  # small: memory; game: a window
        cfg = dict(self.cfg, learn={"never": ["llm.exe"]})
        self.x.step(cfg, procs, 20)
        self.assertEqual(self.x.rules(cfg), [])
        self.x.step(cfg, procs, 30)
        self.assertEqual(self.x.rules(cfg), [])                                  # not learned again

    def test_learned_apps_count_only_while_in_use(self):
        self.x.apps = {"daw.exe": {"profile": "audio", "seen": 0}, "llm.exe": {"profile": "ai", "seen": 0}}
        procs = [(40, "daw.exe"), (41, "llm.exe")]
        self.assertEqual(self.x.active_rules(self.cfg, procs), [])                     # no window, no model loaded
        self.windows, self.x.g = {40}, {41: [0.0, 0.0, 4 * 2**30]}
        self.assertEqual(self.x.active_rules(self.cfg, procs), [{"profile": "ai", "prefix": ["llm.exe"]},
                                                      {"profile": "audio", "prefix": ["daw.exe"]}])
        self.assertEqual(len(self.x.rules(self.cfg)), 2)                              # all of them, for "never calm"

    def test_stale_config_apps(self):
        st = {"rules_seen": {"cubase": 100.0}, "start": 0.0}
        self.assertEqual(self.l.stale(self.cfg, st, 100 + 59 * 86400), set())
        self.assertEqual(self.l.stale(self.cfg, st, 100 + 61 * 86400), {"cubase"})


class InventoryChanges(unittest.TestCase):
    def test_changes_and_notification(self):
        import pcopt_inventory as inv
        old = (inv.FILE, inv.SEEN)
        d = tempfile.mkdtemp()
        inv.FILE, inv.SEEN = os.path.join(d, "inv.json"), os.path.join(d, "seen.json")
        base = {"programs": {"App": "1"}, "services": {"Win": ["Win", "manual", "svchost.exe", True]},
                "startup": {"Old": ["HKCU Run", False]}, "tasks": {"\\Vendor\\Old": True, "\\Microsoft\\X": True}}
        cur, told = [base], []
        i = inv.Inventory(notify=lambda t, b: told.append(b), snap=lambda o, t: cur[0])
        try:
            self.assertEqual(i.check(True), [])                               # first run: inventory only
            cur[0] = {"programs": {"App": "2", "New": "1"},                   # a version change is not news
                      "services": {"Win": ["Win", "auto", "svchost.exe", True],  # Windows' own start type: no
                                   "Agent": ["Some Agent", "auto", "agent.exe", False]},
                      "startup": {"Old": ["HKCU Run", True]},
                      "tasks": {"\\Vendor\\Old": True, "\\Vendor\\Update": True, "\\Microsoft\\X": False}}
            ch = i.check(True)
            self.assertEqual([(c["kind"], c["name"], c["what"], c["bg"]) for c in ch],
                             [("program", "New", "installed", False), ("service", "Some Agent", "added", True),
                              ("service", "Win", "start manual → auto", False),   # Windows' own: history only
                              ("startup", "Old", "enabled at startup", True),
                              ("task", "\\Vendor\\Update", "new scheduled task", True),
                              ("task", "\\Microsoft\\X", "task disabled", False)])
            self.assertEqual(len(told), 1)
            self.assertIn("Some Agent", told[0])
            self.assertEqual(i.check(False), [])                               # light check, nothing new
            self.assertEqual(len(inv.visible()), 6)
            core.write_json(inv.SEEN, {"hidden": [inv.key(c) for c in ch]})
            self.assertEqual(inv.visible(), [])
        finally:
            inv.FILE, inv.SEEN = old


class AudioServices(unittest.TestCase):
    def test_vendor_paths_missing_and_footer(self):
        import pcopt_inventory as inv
        import pcopt
        for p in (r'"c:\program files (x86)\pace anti-piracy\license support\x.exe"',
                  r"c:\program files\native instruments\hardware\nihardwareservice.exe",
                  r"c:\program files\waves\waveslocalserver\wls.exe"):
            self.assertTrue(inv.AUDIO_VENDORS.search(p), p)
        for p in (r"c:\windows\system32\svchost.exe -k netsvcs", r"c:\program files\wavesoft\x.exe",
                  r"c:\program files\nvidia corporation\display.nvcontainer\nvdisplay.container.exe"):
            self.assertFalse(inv.AUDIO_VENDORS.search(p), p)
        a = inv.audio_services({"services": {"NoSuchService_crashout": ["@audio"], "EventLog": []}})
        self.assertEqual(a["missing"], ["NoSuchService_crashout"])            # uninstalled: offered for removal
        self.assertNotIn("EventLog", [n for n, _ in a["new"]])                 # listed: never offered again
        self.assertEqual(inv.audio_services({}), {})                            # on-demand services not set up
        import io
        from rich.console import Console

        def keys(pend):
            c = Console(file=io.StringIO(), width=100)
            c.print(pcopt.footer("Health", "", pend, 100))
            return c.file.getvalue()
        self.assertNotIn("audio services", keys(False))
        self.assertIn("audio services", keys(True))


class MissingPlan(unittest.TestCase):
    def test_falls_back_to_balanced_and_tells_once(self):
        import pcopt_agent as ag
        calls, told = [], []
        saved = (ag.core.set_plan, ag.core.plan_names, ag.core.active_plan, ag.alerts.toast)

        def set_plan(g):
            calls.append(g)
            if g != ag.BALANCED:
                raise RuntimeError("gone")
        ag.core.set_plan, ag.core.plan_names = set_plan, lambda: {ag.BALANCED: "Balanced"}
        ag.core.active_plan, ag.alerts.toast = lambda: ag.BALANCED, lambda t, b: told.append(t)
        old_log, ag.ERRLOG = ag.ERRLOG, os.path.join(tempfile.mkdtemp(), "agent.err")
        try:
            self.assertEqual(ag.apply_plan("dead-plan", "Game"), ag.BALANCED)
            self.assertEqual(ag.apply_plan("dead-plan", "Game"), ag.BALANCED)
            self.assertEqual(len(told), 1)
            self.assertEqual(calls, ["dead-plan", ag.BALANCED, "dead-plan", ag.BALANCED])
        finally:
            ag.core.set_plan, ag.core.plan_names, ag.core.active_plan, ag.alerts.toast = saved
            ag.ERRLOG = old_log


class RealPriority(unittest.TestCase):
    def test_real_process_priority(self):
        import subprocess
        import pcopt_calm
        self.calm = pcopt_calm
        k = self.calm._K32
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        prio = lambda: k.GetPriorityClass(int(p._handle))  # noqa: E731
        try:
            self.assertTrue(self.calm.set_calm(p.pid, True))
            self.assertEqual(prio(), self.calm.BELOW)
            self.assertFalse(self.calm.set_calm(p.pid, True))             # not normal any more: left alone
            self.assertTrue(self.calm.set_calm(p.pid, False))
            self.assertEqual(prio(), self.calm.NORMAL)
        finally:
            p.kill()
            p.wait()


class AlertsCheck(unittest.TestCase):
    def test_serious_events_once_a_day(self):
        import pcopt_alerts as al
        old, al.FILE = al.FILE, os.path.join(tempfile.mkdtemp(), "alerts.json")
        told = []
        ev = [{"prov": "disk", "id": 51, "msg": r"\Device\Harddisk3\DR3", "t": ""},
              {"prov": "disk", "id": 51, "msg": r"\Device\Harddisk3\DR3", "t": ""},
              {"prov": "disk", "id": 158, "msg": "disco 4", "t": ""},              # not serious
              {"prov": "Microsoft-Windows-Kernel-Power", "id": 41, "msg": "", "t": ""}]
        a = al.Alerts(lambda t, b: told.append((t, b)), lambda since: {"ev": ev, "disks": [{"id": "3", "name": "T5"}]})
        try:
            self.assertEqual(sorted(a.check()), ["T5: error while reading/writing (paging)", "unexpected shutdown"])
            self.assertIn("T5: error while reading/writing (paging) ×2", told[0][1])
            self.assertEqual(a.check(), [])                                     # same kinds: quiet for a day
            self.assertEqual(len(told), 1)
        finally:
            al.FILE = old


if __name__ == "__main__":
    unittest.main()


# ---------------- observe mode, profiles without a plan (generalisation, phase 1) ----------------
FAST = "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c"
BAL = "381b4222-f694-41f0-9685-ff5bb260df2e"


def acting_cfg(**kw):
    """The example config as a personal config of today looks: no "mode" or "signals" (it must act as before)."""
    import json
    cfg = json.loads(json.dumps(CFG))
    cfg.pop("mode", None)
    cfg.pop("signals", None)
    cfg.update(kw)
    return cfg


class ObserveConfig(unittest.TestCase):
    def load(self, cfg):
        import json
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            json.dump(cfg, f)
        try:
            return core.load_config(f.name)
        finally:
            os.remove(f.name)

    def test_example_observes_and_old_configs_act(self):
        self.assertEqual(CFG["mode"], "observe")              # a new install changes nothing on the PC
        self.assertFalse(core.acting(CFG))
        self.assertTrue(core.acting(self.load(acting_cfg())))  # a personal config without "mode": as before
        self.assertTrue(core.acting(self.load(acting_cfg(mode="act"))))

    def test_bad_mode_plan_and_calm_are_refused(self):
        for kw in ({"mode": "Observe"}, {"mode": ""}, {"mode": None}, {"mode": 1}, {"mode": True}):
            with self.assertRaises(ValueError, msg=kw):
                self.load(acting_cfg(**kw))
        for bad in ({"plan": ""}, {"plan": "balanced"}, {"plan": 5}, {"calm": "yes"}, {"calm": 1}):
            cfg = acting_cfg()
            cfg["profiles"]["game"].update(bad)
            with self.assertRaises(ValueError, msg=bad):
                self.load(cfg)

    def test_profile_without_plan_is_valid(self):
        cfg = acting_cfg()
        del cfg["profiles"]["normal"]["plan"]
        cfg["profiles"]["server"]["plan"] = None
        got = self.load(cfg)
        self.assertIsNone(core.plan_of(got, "normal"))
        self.assertIsNone(core.plan_of(got, "server"))
        self.assertEqual(core.plan_of(got, "game"), FAST)
        self.assertIsNone(core.plan_of(got, "gone"))            # a profile removed from the config


class PlanDecision(unittest.TestCase):
    @staticmethod
    def old_rule(cfg, prev, target, cur):
        """The decision as it was before observe mode (every profile had a plan)."""
        want = cfg["profiles"][target]["plan"].lower()
        if prev is None:
            base = cfg["profiles"][cfg["default_profile"]]["priority"]
            ours = {p["plan"].lower() for p in cfg["profiles"].values() if p["priority"] > base}
            apply = cfg["profiles"][target]["priority"] > base or cur in ours
        else:
            apply = True
        return apply, (want if apply and want != cur else None)

    def test_act_mode_decides_exactly_as_before(self):
        import pcopt_agent as ag
        cfg = acting_cfg()
        for prev in [None] + list(cfg["profiles"]):
            for target in cfg["profiles"]:
                for cur in (FAST, BAL, "11111111-2222-3333-4444-555555555555"):
                    self.assertEqual(ag.plan_decision(cfg, prev, target, cur),
                                     self.old_rule(cfg, prev, target, cur), (prev, target, cur))

    def test_observe_and_missing_plan_change_nothing(self):
        import pcopt_agent as ag
        obs = acting_cfg(mode="observe")
        for prev in (None, "normal"):
            self.assertEqual(ag.plan_decision(obs, prev, "audio", BAL), (False, None))
        cfg = acting_cfg()
        del cfg["profiles"]["audio"]["plan"]
        self.assertEqual(ag.plan_decision(cfg, "normal", "audio", BAL), (False, None))
        self.assertEqual(ag.plan_decision(cfg, "audio", "game", BAL), (True, FAST))
        del cfg["profiles"]["normal"]["plan"]                  # the default profile itself without a plan
        self.assertEqual(ag.plan_decision(cfg, None, "game", BAL), (True, FAST))
        self.assertEqual(ag.plan_decision(cfg, None, "ai", FAST), (True, BAL))  # FAST is a plan of ours: fixed


class AgentLoop(unittest.TestCase):
    """The real agent loop, with the Windows calls replaced: config.json is edited while it runs."""
    class Stop(BaseException):
        pass

    def test_switching_mode_and_plans_while_running(self):
        import json
        import pcopt_agent as ag
        import pcopt_calm as calm
        d = tempfile.mkdtemp()
        sv = {}

        def patch(mod, name, val):
            sv.setdefault((mod, name), getattr(mod, name))
            setattr(mod, name, val)
        patch(core, "LAST_PROCS", [])                                   # put back afterwards, like every patch
        pc = {"plan": BAL, "procs": [(10, "chrome.exe")], "t": 1000.0}
        sets, calls, toasts = [], [], []
        learned = [[("bitwig.exe", "audio", "asio")]]
        orig_load = core.load_config

        class Dummy:
            def __init__(self, *a, **k):
                pass

            def start(self):
                pass

            def tick(self, *a):
                pass

            def step(self, *a):
                return learned.pop() if learned else []

            def rules(self):
                return []

            def active_rules(self, procs):
                return []

        def snapshot(with_paths=False):
            core.LAST_PROCS = list(pc["procs"])
            return {n for _, n in pc["procs"]}, set()

        def set_plan(g):
            sets.append(g)
            pc["plan"] = g
        cfgpath = os.path.join(d, "config.json")
        mt = [1e9]

        def write(cfg):
            with open(cfgpath, "w", encoding="utf-8") as f:
                json.dump(cfg, f) if isinstance(cfg, dict) else f.write(cfg)
            mt[0] += 10
            os.utime(cfgpath, (mt[0], mt[0]))
        cfg = acting_cfg(hold_s=60, calm={"apps": ["chrome.exe"], "auto": False})
        states = []

        def run(*a):
            pc["t"] += 2
            states.append(core.read_json(core.STATE))
            calls.append(list(sets))
            if not steps:
                raise self.Stop()
            steps.pop(0)()

        def no_plan():
            c = json.loads(json.dumps(cfg))
            del c["profiles"]["normal"]["plan"]
            write(c)
        steps = [
            lambda: pc.update(procs=[(10, "chrome.exe"), (11, "cubase14.exe")]),     # 1: audio
            lambda: write(dict(cfg, mode="observe")),                                 # 2: observe while in audio
            lambda: pc.update(procs=[(10, "chrome.exe")], t=pc["t"] + 120),            # 3: audio ends, observed
            lambda: write(dict(cfg, mode="act")),                                     # 4: back to act
            no_plan,                                                                  # 5: normal keeps any plan
            lambda: pc.update(procs=[(10, "chrome.exe"), (12, "cubase14.exe")]),      # 6: audio again
            lambda: pc.update(procs=[(10, "chrome.exe")], t=pc["t"] + 120),            # 7: normal, no plan
            lambda: write('{"mode": "maybe"'),                                         # 8: broken edit
        ]
        try:
            for name in ("STATE", "OVERRIDE", "TRANSITIONS", "LOGDIR"):
                patch(core, name, os.path.join(d, name.lower()))
            patch(core, "CONFIG", cfgpath)
            patch(core, "load_config", lambda path=None: orig_load(path or core.CONFIG))
            patch(core, "process_snapshot", snapshot)
            patch(core, "idle_seconds", lambda: 0.0)
            patch(core, "active_plan", lambda: pc["plan"])
            patch(core, "set_plan", set_plan)
            patch(core, "plan_names", lambda: {FAST: "Fast", BAL: "Balanced"})
            patch(core, "now_s", lambda: pc["t"])
            patch(ag, "_single_instance", lambda: None)
            patch(ag, "_toast", lambda title, body: toasts.append(body))
            patch(ag, "ERRLOG", os.path.join(d, "agent.err"))
            patch(ag, "SETTINGS_LOG", os.path.join(d, "settings.jsonl"))
            patch(ag.inventory, "Inventory", Dummy)
            patch(ag.learn, "Learner", Dummy)
            patch(ag.alerts, "Alerts", Dummy)
            patch(calm, "FILE", os.path.join(d, "calm.json"))
            real = sv.get((calm, "Calmer")) or calm.Calmer
            patch(calm, "Calmer", lambda: real(lambda pid, on: calls.append(("calm", pid, on)) or True,
                                               lambda pid: False, lambda profiles, idle: {}))
            patch(ag.time, "sleep", run)
            write(cfg)
            with self.assertRaises(self.Stop):
                ag.main()
        finally:
            for (mod, name), v in sv.items():
                setattr(mod, name, v)
        def read(name):
            with open(os.path.join(d, name), encoding="utf-8") as f:
                return f.read()
        trans = [json.loads(x) for x in read("transitions").splitlines()]
        st = [(s["profile"], s["mode"], s["plan"], s["calmed"]) for s in states]
        self.assertEqual(st[0], ("normal", "act", BAL, 0))
        self.assertEqual(st[1], ("audio", "act", FAST, 1))          # plan set, chrome calmed
        self.assertEqual(st[2], ("audio", "observe", FAST, 0))      # observe: chrome put back, plan left
        self.assertEqual(st[3], ("normal", "observe", FAST, 0))     # switch seen, nothing changed
        self.assertEqual(st[4], ("normal", "act", BAL, 0))          # act again: the plan of the profile at once
        self.assertEqual(st[6], ("audio", "act", FAST, 1))
        self.assertEqual(st[7], ("normal", "act", FAST, 0))         # normal without a plan: left as it is
        self.assertEqual(st[8], ("normal", "act", FAST, 0))         # broken config: previous one kept
        self.assertEqual(sets, [FAST, BAL, FAST])
        self.assertEqual(toasts, ["bitwig → Audio: loads an ASIO audio driver. Profiles ▸ X forgets it."])
        self.assertIn(("calm", 10, True), calls)
        self.assertIn(("calm", 10, False), calls)
        obs = [t for t in trans if t.get("observe")]
        self.assertEqual(len(obs), 1)
        self.assertEqual((obs[0]["from"], obs[0]["to"], obs[0]["applied"]), ("audio", "normal", False))
        self.assertEqual(obs[0]["would"], {"plan": BAL, "calm": False})
        self.assertIn(["plan changed"], [t["why"] for t in trans])
        self.assertIn('"mode"', read("settings.jsonl"))
        self.assertIn("config reload rejected", read("agent.err"))
        shutil.rmtree(d, ignore_errors=True)


class ObserveConsole(unittest.TestCase):
    """The console edits and shows the new settings without errors, and only valid configs are saved."""
    def setUp(self):
        import json
        self.d = tempfile.mkdtemp()
        self.old = core.CONFIG, core.TRANSITIONS
        core.CONFIG, core.TRANSITIONS = os.path.join(self.d, "config.json"), os.path.join(self.d, "tr.jsonl")
        with open(core.CONFIG, "w", encoding="utf-8") as f:
            json.dump(acting_cfg(), f)

    def tearDown(self):
        core.CONFIG, core.TRANSITIONS = self.old
        shutil.rmtree(self.d, ignore_errors=True)

    def editor(self):
        import pcopt_edit as ed
        cfg = core.load_config(core.CONFIG)
        return ed.Editor(cfg, sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"]))

    def test_mode_setting_toggles_and_saves(self):
        import pcopt_settings as cs
        self.assertEqual(cs.get(acting_cfg(), ("mode",)), "act")        # shown as act when the key is missing
        self.assertEqual(cs.step(("mode",), "act", -1), "observe")
        self.assertEqual(cs.step(("mode",), "observe", -1), "observe")
        self.assertEqual(cs.step(("mode",), "observe", 1), "act")
        self.assertEqual(cs.step(("mode",), "bogus", 1), "observe")
        self.assertEqual(cs.shown(("mode",), "observe"), "observe")
        e = self.editor()
        e.sel["Settings"] = [f[0] for f in cs.FIELDS].index(("mode",))
        e.key("-", "Settings", {})
        self.assertIn("Saved", e.key("s", "Settings", {})[1])
        self.assertEqual(core.load_config(core.CONFIG)["mode"], "observe")
        e.key("+", "Settings", {})
        e.key("s", "Settings", {})
        self.assertTrue(core.acting(core.load_config(core.CONFIG)))
        self.editor().settings_view(100)                              # every field renders

    def test_plan_list_offers_the_plans_here_and_every_choice_saves(self):
        plans = {FAST: "Fast", BAL: "Balanced"}
        e = self.editor()
        e.sel["Profiles"] = e.order.index("normal")
        e.key("p", "Profiles", plans)
        self.assertEqual(e.picker[1], ["not changed by this profile", "Balanced", "Fast"])  # by name, no "new"
        self.assertEqual(e.picker[1][e.picker[2]], "Balanced")    # the cursor starts on the current plan
        e.key("esc", "Profiles", plans)
        seen = []
        for j in (2, 0, 1):
            e.key("p", "Profiles", plans)
            e.picker = (e.picker[0], e.picker[1], j, e.picker[3])
            msg = e.key("enter", "Profiles", plans)[1]
            self.assertIn("Saved", e.key("s", "Profiles", plans)[1], msg)
            seen.append(core.plan_of(core.load_config(core.CONFIG), "normal"))
            e.profiles_extra()
        self.assertEqual(seen, [FAST, None, BAL])
        e.key("p", "Profiles", plans)
        e.picker = (e.picker[0], e.picker[1], 0, e.picker[3])
        e.key("enter", "Profiles", plans)
        e.key("s", "Profiles", plans)
        self.assertNotIn("plan", core.load_config(core.CONFIG)["profiles"]["normal"])  # the key is gone, not null

    def test_a_pc_without_high_performance_can_make_one(self):
        """A laptop that lists only Balanced: P offers a new High performance plan (a copy of Windows' own)."""
        made = []

        def copy_plan(base, name):
            made.append((base, name))
            return "11111111-2222-3333-4444-555555555555"
        plans = {BAL: "Balanced"}
        saved = core.copy_plan, core.plan_names
        core.copy_plan = copy_plan
        core.plan_names = lambda: {BAL: "Balanced", "11111111-2222-3333-4444-555555555555": "High performance"}
        try:
            e = self.editor()
            e.sel["Profiles"] = e.order.index("game")
            e.key("p", "Profiles", plans)
            self.assertEqual(e.picker[1][-1], ed_new_high())
            e.picker = (e.picker[0], e.picker[1], len(e.picker[1]) - 1, e.picker[3])
            msg = e.key("enter", "Profiles", plans)[1]
            self.assertIn("created", msg)
            self.assertEqual(made, [(core.HIGH, "High performance")])
            self.assertEqual(core.plan_of(e.draft, "game"), "11111111-2222-3333-4444-555555555555")
            self.assertIn("11111111-2222-3333-4444-555555555555", plans)  # the console's list knows it at once
            e.key("p", "Profiles", plans)
            self.assertNotIn(ed_new_high(), e.picker[1])              # one is enough
        finally:
            core.copy_plan, core.plan_names = saved

    def test_a_plan_missing_on_this_pc_is_shown_and_can_be_replaced(self):
        e = self.editor()
        e.sel["Profiles"] = e.order.index("game")                 # High performance, not on this "laptop"
        e.key("p", "Profiles", {BAL: "Balanced"})
        self.assertIn("missing 8c5e7fda", e.picker[1])
        self.assertEqual(e.picker[1][e.picker[2]], "missing 8c5e7fda")

    def test_tabs_render_observe_state_and_new_profiles(self):
        import io
        import json
        from rich.console import Console
        import pcopt as ui
        cfg = acting_cfg(mode="observe")
        del cfg["profiles"]["normal"]["plan"]
        cfg["profiles"]["studio_b"] = {"label": "Studio B", "priority": 5}   # a new name, no plan, no calm
        with open(core.CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        cfg = core.load_config(core.CONFIG)
        import time as _t
        for t in ({"from": "audio", "to": "studio_b", "why": [], "plan": BAL, "applied": False, "observe": True,
                   "would": {"plan": None, "calm": False}, "ts": "2026-12-03 10:00:00"},
                  {"from": "studio_b", "to": "audio", "why": ["cubase.exe"], "plan": FAST, "applied": True,
                   "ts": "2026-12-03 10:05:00"}):
            core.log_transition(t)
        out = io.StringIO()
        con = Console(file=out, width=120, color_system=None)
        plans = {FAST: "Fast", BAL: "Balanced"}
        for p in ("studio_b", "normal"):
            st = {"profile": p, "since": _t.time(), "override": None, "matched": {}, "away": False, "plan": BAL,
                  "pid": 1, "calmed": 0, "mode": "observe", "updated": _t.time()}
            con.print(ui.tab_overview(cfg, st, plans, 5.0, {"util": None, "mem": None, "memtot": None, "temp": None},
                                      (None, []), [], (True, "ok"), 100))
        con.print(ui.tab_history(plans, 100))
        e = self.editor()
        for i in range(len(e.order)):
            e.sel["Profiles"] = i
            con.print(ui.tab_profiles(e, st, plans, e.order, 100))
        text = out.getvalue()
        self.assertIn("observe only", text)
        self.assertIn("(observe)", text)
        self.assertIn("Studio B", text)
        self.assertIn("not changed", text)
        old = {k: v for k, v in st.items() if k != "mode"}            # state.json of an agent before this change
        con.print(ui.tab_overview(cfg, old, plans, 5.0, {"util": None, "mem": None, "memtot": None, "temp": None},
                                  (None, []), [], (True, "ok"), 100))

    def test_export_with_observe_and_no_plan(self):
        import pcopt_export as ex
        cfg = acting_cfg(mode="observe")
        del cfg["profiles"]["normal"]["plan"]
        t = ex.build(cfg, None, [], 1)
        self.assertIn("Mode: observe", t)
        self.assertIn("plan not changed by this profile", t)

    def test_services_listed_under_their_profile(self):
        import pcopt_edit as ed
        svc = {"services": {"Lic": ["@audio", "license manager.exe"], "Hw": ["@audio", "sampler.exe"],
                            "Inst": ["installer central.exe"], "Fw": ["dj app.exe"], "Gpu": ["@game"]}}
        audio = ed.services_of(svc, "audio", ["cubase"])
        self.assertEqual(audio, [("Lic", True), ("Hw", True), ("Inst", False), ("Fw", False)])  # as before
        self.assertEqual(ed.services_of(svc, "game", ["dj app"]), [("Fw", False), ("Gpu", True)])
        self.assertIsNone(ed.services_of(svc, "ai", []))
        self.assertEqual(ed.services_of(None, "audio", []), [])            # "always running"
        self.assertIsNone(ed.services_of(None, "studio_b", []))
        self.assertEqual(ed.services_of({"services": {"X": "@ai"}}, "ai", []), [("X", True)])

    def test_calm_releases_when_no_profile_is_acted_on(self):
        import pcopt_calm as calm
        old, calm.FILE = calm.FILE, os.path.join(self.d, "calm.json")
        log = []
        try:
            c = calm.Calmer(lambda pid, on: log.append((pid, on)) or True, lambda pid: False, lambda p, i: {})
            cfg = {"profiles": {"game": {"calm": True}}, "rules": [], "calm": {"apps": ["chrome.exe"], "auto": False}}
            self.assertEqual(c.step(cfg, "game", [(1, "chrome.exe")]), 1)
            self.assertEqual(c.step(cfg, None, [(1, "chrome.exe")]), 0)
            self.assertEqual(log, [(1, True), (1, False)])
        finally:
            calm.FILE = old


# ---------------- signals: learned apps mapped to any profile (generalisation, phase 2) ----------------
class Signals(unittest.TestCase):
    def setUp(self):
        import pcopt_learn as learn
        self.l = learn

    def cfg(self, **kw):
        cfg = acting_cfg(**kw)
        cfg["profiles"]["studio_b"] = {"label": "Studio B", "priority": 28, "plan": FAST}
        return cfg

    def test_defaults_are_the_old_mapping(self):
        self.assertEqual(self.l.signal_map(acting_cfg()),
                         {"asio": "audio", "fullscreen_gpu": "game", "vram_headless": "ai"})
        no_ai = acting_cfg()
        del no_ai["profiles"]["ai"]
        self.assertIsNone(self.l.signal_map(no_ai)["vram_headless"])     # no ai profile: that signal is off
        m = self.l.signal_map(self.cfg(signals={"asio": "studio_b", "vram_headless": None}))
        self.assertEqual(m, {"asio": "studio_b", "fullscreen_gpu": "game", "vram_headless": None})

    def test_config_checks(self):
        ok = ObserveConfig().load
        self.assertEqual(ok(self.cfg(signals={"asio": "studio_b"}))["signals"], {"asio": "studio_b"})
        ok(self.cfg(signals={"asio": None, "fullscreen_gpu": None, "vram_headless": None}))
        ok(self.cfg(signals={}))
        for bad in ({"midi": "audio"}, {"asio": "nope"}, {"asio": ""}, {"asio": 3}, ["asio"], "audio"):
            with self.assertRaises(ValueError, msg=bad):
                ok(self.cfg(signals=bad))

    def test_old_learned_apps_keep_working_and_follow_the_map(self):
        old = {"profile": "ai", "why": "x"}                              # learned.json before signals
        self.assertEqual(self.l.signal_of(old), "vram_headless")
        self.assertEqual(self.l.profile_of(acting_cfg(), old), "ai")
        self.assertEqual(self.l.profile_of(self.cfg(signals={"vram_headless": "studio_b"}), old), "studio_b")
        self.assertIsNone(self.l.profile_of(self.cfg(signals={"vram_headless": None}), old))
        self.assertIsNone(self.l.signal_of({"profile": "normal"}))          # nothing to map: never counts


class SignalLearning(Learning):
    """The Learning set-up, with the signals sent elsewhere."""
    def test_learns_into_the_mapped_profile_and_not_when_off(self):
        cfg = dict(self.cfg, profiles=dict(CFG["profiles"], studio_b={"label": "B", "priority": 1, "plan": FAST}),
                   signals={"asio": "studio_b", "fullscreen_gpu": None})
        self.fg, self.mods = (1, 10), {"focusriteusbasio.dll"}
        self.assertEqual(self.x.step(cfg, [(10, "bitwig.exe")], 0), [("bitwig.exe", "studio_b", "asio")])
        self.assertEqual(self.x.rules(cfg), [{"profile": "studio_b", "prefix": ["bitwig.exe"]}])
        self.assertEqual(self.x.rules(self.cfg), [{"profile": "audio", "prefix": ["bitwig.exe"]}])  # map back
        self.assertEqual(self.x.rules(dict(cfg, signals={"asio": None})), [])                     # off
        self.fg, self.full, self.gpu, self.mods = (1, 20), True, {20: [60.0, 0.0, 1e9]}, set()
        for t in (10, 20, 30):
            self.assertEqual(self.x.step(cfg, [(20, "newgame.exe")], t), [])   # fullscreen_gpu is off

    def test_video_memory_rule_follows_the_signal_not_the_name(self):
        cfg = dict(self.cfg, profiles=dict(CFG["profiles"], render={"label": "R", "priority": 1}),
                   signals={"vram_headless": "render"})
        self.x.apps = {"llm.exe": {"profile": "ai", "seen": 0}}           # an old entry, learned as AI
        self.x.g = {41: [0.0, 0.0, 4 * 2**30]}
        self.assertEqual(self.x.active_rules(cfg, [(41, "llm.exe")]), [{"profile": "render", "prefix": ["llm.exe"]}])
        self.x.g = {41: [0.0, 0.0, 0]}
        self.windows = {41}                                               # a window does not make it count
        self.assertEqual(self.x.active_rules(cfg, [(41, "llm.exe")]), [])


class SignalConsole(ObserveConsole):
    def test_signal_key_cycles_and_every_step_saves(self):
        import pcopt_learn as learn
        e = self.editor()
        self.assertTrue(e.key("g", "Profiles", {})[0])
        self.assertEqual(len(e.picker[1]), 3 + 7)                 # learned, then live signals
        seen = []
        for _ in range(len(e.order) + 1):                     # every profile, then off, then back to the first
            msg = e.key("enter", "Profiles", {})[1]
            self.assertIn("S to save", msg)
            self.assertIsNotNone(e.picker)                    # the list stays open
            e.key("esc", "Profiles", {})
            self.assertIn("Saved", e.key("s", "Profiles", {})[1])
            seen.append(learn.signal_map(core.load_config(core.CONFIG))["asio"])
            e.key("g", "Profiles", {})
        self.assertEqual(seen[:2], [e.order[e.order.index("audio") + 1], e.order[e.order.index("audio") + 2]])
        self.assertIn(None, seen)
        self.assertEqual(len(set(seen)), len(seen))

    def test_profiles_and_settings_render_with_any_profile_set(self):
        import io
        import json
        from rich.console import Console
        import pcopt as ui
        import pcopt_settings as cs
        cfg = acting_cfg(signals={"asio": "studio_b"}, away_profile="normal")
        cfg["profiles"]["studio_b"] = {"label": "Studio B", "priority": 31}
        del cfg["profiles"]["audio"]                        # no audio profile at all
        cfg["rules"] = [r for r in cfg["rules"] if r["profile"] != "audio"]
        cfg["monitor"]["interval_s_by_profile"] = {}
        with open(core.CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        e = self.editor()
        paths = [f[0] for f in cs.fields(e.draft)]
        self.assertNotIn(("monitor", "interval_s_by_profile", "audio"), paths)
        self.assertIn("Normal profile after idle", [f[1] for f in cs.fields(e.draft)])
        e.sel["Settings"] = 99                              # a selection past the shorter list
        e.key("down", "Settings", {})
        out = io.StringIO()
        con = Console(file=out, width=120, color_system=None)
        con.print(e.settings_view(100))
        for i in range(len(e.order)):
            e.sel["Profiles"] = i
            con.print(ui.tab_profiles(e, None, {FAST: "Fast", BAL: "Balanced"}, e.order, 100))
        self.assertIn("Learns apps", out.getvalue())
        self.assertIn("loads an ASIO audio driver", out.getvalue())
        import pcopt_export as ex
        t = ex.build(core.load_config(core.CONFIG), None, [], 1)
        self.assertIn("asio (loads an ASIO audio driver) → studio_b", t)
        self.assertIn("Away (Normal profile)", t)

    def test_calm_usage_leaves_out_the_away_profile(self):
        import pcopt_calm as calm
        old, calm.FILE = calm.FILE, os.path.join(self.d, "calm.json")
        got = []
        try:
            c = calm.Calmer(lambda pid, on: True, lambda pid: False, lambda p, idle: got.append((p, idle)) or {})
            cfg = {"profiles": {"game": {"calm": True}, "idle": {}}, "away_profile": "idle", "rules": [],
                   "calm": {"apps": []}}
            c.step(cfg, "game", [])
            self.assertEqual(got, [(["game"], ["idle"])])
        finally:
            calm.FILE = old


# ---------------- live signals and time rules (generalisation, phase 2b) ----------------
class FakeReaders:
    """Readers for pcopt_live, driven by the test; calls are counted."""
    def __init__(self):
        self.cpu_busy, self.cpu_t, self.busy_s = 50.0, 0.0, 0.0  # % busy of the next interval
        self.net, self.power, self.capture, self.remote, self.battery = 0.0, 0, [], False, False
        self.calls, self.broken = {}, set()

    def _f(self, name, fn):
        def call():
            self.calls[name] = self.calls.get(name, 0) + 1
            if name in self.broken:
                raise OSError("counter gone")
            return fn()
        return call

    def cpu(self):
        self.cpu_t += 2.0 * 16
        self.busy_s += 2.0 * 16 * self.cpu_busy / 100
        return self.busy_s, self.cpu_t

    def readers(self):
        return {"cpu": self._f("cpu", self.cpu), "net": self._f("net", lambda: self.net),
                "power": self._f("power", lambda: self.power), "capture": self._f("capture", lambda: self.capture),
                "remote": self._f("remote", lambda: self.remote), "battery": self._f("battery", lambda: self.battery)}


class LiveSignals(unittest.TestCase):
    def setUp(self):
        import pcopt_live as live
        self.live, self.f = live, FakeReaders()
        self.x = live.Live(self.f.readers())
        self.t = 0.0

    def cfg(self, **sig):
        return acting_cfg(signals=sig)

    def run_for(self, cfg, seconds, gpu=None):
        on = {}
        end = self.t + seconds
        while self.t < end:
            self.t += 2
            on = self.x.step(cfg, self.t, gpu)
        return on

    def test_off_by_default_and_nothing_is_read(self):
        self.assertEqual(self.live.targets(acting_cfg()), {s: None for s in core.LIVE})  # an older config
        self.assertEqual(self.run_for(acting_cfg(), 120), {})
        self.assertEqual(self.f.calls, {})                                            # not even measured

    def test_targets_profile_stay_and_a_removed_profile(self):
        cfg = self.cfg(render="game", media="stay", call="gone")
        t = self.live.targets(cfg)
        self.assertEqual((t["render"], t["media"], t["call"], t["download"]), ("game", "stay", None, None))

    def test_render_needs_a_busy_minute_and_has_hysteresis(self):
        cfg = self.cfg(render="stay")
        self.f.cpu_busy = 75
        self.assertEqual(self.run_for(cfg, 40), {})                     # not a full minute yet
        self.assertIn("render", self.run_for(cfg, 20))
        self.f.cpu_busy = 50                                            # between off (40) and on (60): stays
        self.assertIn("render", self.run_for(cfg, 60))
        self.f.cpu_busy = 20
        self.assertEqual(self.run_for(cfg, 60), {})
        self.f.cpu_busy = 50
        self.assertEqual(self.run_for(cfg, 60), {})                     # 50 % does not turn it on again

    def test_download_average_and_hysteresis(self):
        cfg = self.cfg(download="stay")
        self.f.net = 3 * 2**20
        on = self.run_for(cfg, 60)
        self.assertEqual(on, {"download": "3.0 MB/s"})
        self.f.net = 1 * 2**20
        self.assertIn("download", self.run_for(cfg, 60))
        self.f.net = 0.1 * 2**20
        self.assertEqual(self.run_for(cfg, 60), {})
        self.f.net = 10 * 2**20                                          # a 6 s burst is no large download
        self.assertEqual(self.run_for(cfg, 6), {})

    def test_media_video_or_audio_and_short_pauses(self):
        cfg = self.cfg(media="stay")
        self.f.power = 2
        self.assertEqual(self.run_for(cfg, 2), {"media": "video"})
        self.f.power = 0
        self.assertEqual(self.run_for(cfg, 20), {"media": "video"})     # paused for a moment
        self.assertEqual(self.run_for(cfg, 20), {})
        self.f.power = 1
        self.assertEqual(self.run_for(cfg, 2), {"media": "audio"})

    def test_recording_from_the_gpu_encoder(self):
        cfg = self.cfg(recording="stay")
        self.assertEqual(self.run_for(cfg, 2, {1: [10.0, 0.0, 1e9, 3.0]}), {"recording": "encoder 3 %"})
        self.assertIn("recording", self.run_for(cfg, 2, {1: [10.0, 0.0, 1e9, 1.5]}))   # hysteresis
        self.assertEqual(self.run_for(cfg, 2, {1: [10.0, 0.0, 1e9, 0.5]}), {})
        self.assertEqual(self.run_for(cfg, 2, {1: [10.0, 0.0, 1e9]}), {})     # an older GPU row: no encoder value
        self.assertEqual(self.run_for(cfg, 2, None), {})                      # no GPU counters at all

    def test_call_is_read_every_10_s_remote_and_battery(self):
        cfg = self.cfg(call="stay", remote="stay", battery="normal")
        self.f.capture, self.f.remote, self.f.battery = ["discord.exe"], True, True
        self.assertEqual(self.run_for(cfg, 20), {"call": "discord.exe", "remote": "Remote Desktop",
                                                 "battery": "on battery"})
        self.assertEqual(self.f.calls["capture"], 2)
        self.assertEqual(self.f.calls["remote"], 10)

    def test_a_failing_reader_turns_only_its_signal_off(self):
        cfg = self.cfg(media="stay", remote="stay")
        self.f.power, self.f.remote = 2, True
        self.f.broken.add("power")
        self.t += 2
        self.assertEqual(self.x.step(cfg, self.t), {"remote": "Remote Desktop"})
        self.assertEqual(self.x.errors, ["power"])

    def test_apply_adds_profiles_and_stay(self):
        cfg = self.cfg(render="game", media="stay")
        matched, stay = self.live.apply(cfg, {"render": "CPU 80 %"}, {"normal": ["x.exe"]})
        self.assertEqual((matched, stay), ({"normal": ["x.exe"], "game": ["render"]}, False))
        matched, stay = self.live.apply(cfg, {"media": "video", "download": "3 MB/s"}, {})
        self.assertEqual((matched, stay), ({}, True))                    # download has no target: ignored


class LiveConfig(unittest.TestCase):
    def test_checks(self):
        ok = ObserveConfig().load
        ok(acting_cfg(signals={"media": "stay", "render": "game", "call": None}))
        bad_sig = ({"asio": "stay"}, {"media": "nope"}, {"media": "Stay"}, {"telepathy": "stay"})
        for sig in bad_sig:
            with self.assertRaises(ValueError, msg=sig):
                ok(acting_cfg(signals=sig))
        cfg = acting_cfg()
        cfg["profiles"]["stay"] = {"label": "Stay", "priority": 1}
        with self.assertRaises(ValueError):
            ok(cfg)
        for rule in ({"profile": "game", "hours": ["21-23"]}, {"profile": "game", "hours": ["24:00-01:00"]},
                     {"profile": "game", "hours": "21:00-23:00"}, {"profile": "game", "days": ["monday"]},
                     {"profile": "game"}, {"profile": "game", "prefix": []}):
            cfg = acting_cfg()
            cfg["rules"].append(rule)
            with self.assertRaises(ValueError, msg=rule):
                ok(cfg)
        cfg = acting_cfg()
        cfg["rules"].append({"profile": "game", "hours": ["21:00-23:30", "22:00-02:00"], "days": ["fri", "sat"]})
        ok(cfg)


class TimeRules(unittest.TestCase):
    def at(self, s):
        import time as _t
        return _t.strptime(s, "%Y-%m-%d %H:%M")                       # 2026-12-04 is a Friday

    def test_hours_days_and_past_midnight(self):
        r = {"hours": ["22:00-02:00"], "days": ["fri"]}
        got = [core.in_hours(r, self.at(x)) for x in
               ("2026-12-04 21:59", "2026-12-04 22:00", "2026-12-05 01:59", "2026-12-05 02:00", "2026-12-05 23:00")]
        self.assertEqual(got, [False, True, True, False, False])
        self.assertTrue(core.in_hours({}, self.at("2026-12-04 03:00")))
        self.assertTrue(core.in_hours({"days": ["sat", "sun"]}, self.at("2026-12-06 10:00")))
        self.assertFalse(core.in_hours({"days": ["sat", "sun"]}, self.at("2026-12-07 10:00")))

    def test_match_with_and_without_apps(self):
        cfg = acting_cfg()
        cfg["rules"] += [{"profile": "game", "hours": ["21:00-23:00"]},
                         {"profile": "ai", "prefix": ["myllm"], "hours": ["09:00-18:00"]}]
        at9pm, at10am = self.at("2026-12-04 21:30"), self.at("2026-12-04 10:00")
        self.assertEqual(core.match_profiles(cfg, {"x.exe"}, when=at9pm), {"game": ["time 21:00-23:00"]})
        self.assertEqual(core.match_profiles(cfg, {"x.exe"}, when=at10am), {})
        self.assertEqual(core.match_profiles(cfg, {"myllm.exe"}, when=at10am), {"ai": ["myllm.exe"]})
        self.assertEqual(core.match_profiles(cfg, {"myllm.exe"}, when=at9pm)["game"], ["time 21:00-23:00"])
        self.assertNotIn("ai", core.match_profiles(cfg, {"myllm.exe"}, when=at9pm))
        old = acting_cfg()                                              # rules without hours: any time, as before
        for when in (at9pm, at10am):
            self.assertEqual(core.match_profiles(old, {"cubase14.exe"}, when=when), {"audio": ["cubase14.exe"]})


class LiveConsole(ObserveConsole):
    def test_live_signal_cycles_to_stay_and_keeps_the_others(self):
        import json
        import pcopt_live as live
        cfg = acting_cfg(signals={"asio": "game", "render": "stay"})
        with open(core.CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        e = self.editor()
        e.key("g", "Profiles", {})
        i = next(j for j, x in enumerate(e.picker[1]) if live.WHY["media"] in x)
        e.picker = (e.picker[0], e.picker[1], i, e.picker[3])
        seen = []
        for _ in range(len(e.order) + 2):
            e.key("enter", "Profiles", {})
            e.key("esc", "Profiles", {})
            self.assertIn("Saved", e.key("s", "Profiles", {})[1])
            c = core.load_config(core.CONFIG)
            seen.append(live.targets(c)["media"])
            self.assertEqual((c["signals"]["asio"], c["signals"]["render"]), ("game", "stay"))  # untouched
            e.key("g", "Profiles", {})
            e.picker = (e.picker[0], e.picker[1], i, e.picker[3])
        self.assertEqual(seen, e.order + ["stay", None])

    def test_hours_shown_and_kept_when_apps_are_removed(self):
        import io
        import json
        from rich.console import Console
        import pcopt as ui
        cfg = acting_cfg()
        cfg["rules"].append({"profile": "game", "hours": ["21:00-23:00"], "days": ["fri"]})
        cfg["rules"].append({"profile": "game", "prefix": ["onlyone.exe"], "hours": ["09:00-10:00"]})
        with open(core.CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        e = self.editor()
        e._remove("game", "onlyone.exe")
        self.assertIn({"profile": "game", "hours": ["21:00-23:00"], "days": ["fri"]}, e.draft["rules"])
        self.assertNotIn({"profile": "game", "hours": ["09:00-10:00"]}, e.draft["rules"])  # emptied: gone, else it
        self.assertIn("Saved", e.key("s", "Profiles", {})[1])         # would start Game every day 9-10 by itself
        e.sel["Profiles"] = e.order.index("game")
        out = io.StringIO()
        Console(file=out, width=120, color_system=None).print(ui.tab_profiles(e, None, {}, e.order, 100))
        self.assertIn("21:00-23:00   fri", out.getvalue())

    def test_overview_shows_live_signals(self):
        import io
        import time as _t
        from rich.console import Console
        import pcopt as ui
        cfg = acting_cfg(signals={"media": "stay", "render": "game"})
        st = {"profile": "game", "since": _t.time(), "override": None, "matched": {"game": ["render"]},
              "away": False, "plan": FAST, "pid": 1, "calmed": 0, "mode": "act", "updated": _t.time(),
              "live": {"media": "video", "render": "CPU 80 % for a minute"}, "stay": True}
        out = io.StringIO()
        Console(file=out, width=120, color_system=None).print(ui.tab_overview(
            cfg, st, {FAST: "Fast"}, 5.0, {"util": None, "mem": None, "memtot": None, "temp": None}, (None, []), [],
            (True, "ok"), 100))
        self.assertIn("media: video", out.getvalue())
        self.assertNotIn("away profile", out.getvalue())             # no explanation after the signal
        self.assertIn("render: CPU 80 %", out.getvalue())


class AgentLiveLoop(unittest.TestCase):
    """The agent loop with live signals: "stay" holds the away profile off, a signal can start a profile."""
    class Stop(BaseException):
        pass

    def test_stay_and_signal_profile(self):
        import json
        import pcopt_agent as ag
        import pcopt_calm as calm
        import pcopt_live as live
        d = tempfile.mkdtemp()
        sv = {}

        def patch(mod, name, val):
            sv.setdefault((mod, name), getattr(mod, name))
            setattr(mod, name, val)
        patch(core, "LAST_PROCS", [])                                   # put back afterwards, like every patch
        fake = FakeReaders()
        pc = {"t": 1000.0, "idle": 0.0}
        cfgpath = os.path.join(d, "config.json")
        cfg = acting_cfg(hold_s=0, signals={"media": "stay", "render": "game"})
        with open(cfgpath, "w", encoding="utf-8") as f:
            json.dump(cfg, f)
        orig_load = core.load_config

        class Dummy:
            def __init__(self, *a, **k):
                self.g, self.gpu = {}, None

            def start(self):
                pass

            def tick(self, *a):
                pass

            def step(self, *a):
                return []

            def rules(self, *a):
                return []

            def active_rules(self, *a):
                return []
        states = []
        steps = [lambda: pc.update(idle=2000.0),                         # 1: idle, nothing holds: away
                 lambda: setattr(fake, "power", 2),                      # 2: a video plays: not away
                 lambda: setattr(fake, "power", 0),                      # 3: video over (held 30 s)
                 lambda: pc.update(t=pc["t"] + 40),                      # 4: hold over: away again
                 lambda: setattr(fake, "cpu_busy", 90)]                  # 5..: a long render
        steps += [lambda: pc.update(t=pc["t"] + 0)] * 32

        def run(*a):
            pc["t"] += 2
            states.append(core.read_json(core.STATE))
            if not steps:
                raise self.Stop()
            steps.pop(0)()
        try:
            for name in ("STATE", "OVERRIDE", "TRANSITIONS", "LOGDIR"):
                patch(core, name, os.path.join(d, name.lower()))
            patch(core, "CONFIG", cfgpath)
            patch(core, "load_config", lambda path=None: orig_load(path or core.CONFIG))
            patch(core, "process_snapshot", lambda with_paths=False: (set(), set()))
            patch(core, "idle_seconds", lambda: pc["idle"])
            patch(core, "active_plan", lambda: BAL)
            patch(core, "set_plan", lambda g: None)
            patch(core, "now_s", lambda: pc["t"])
            patch(ag, "_single_instance", lambda: None)
            patch(ag, "_toast", lambda *a: None)
            patch(ag, "ERRLOG", os.path.join(d, "agent.err"))
            patch(ag, "SETTINGS_LOG", os.path.join(d, "settings.jsonl"))
            patch(ag.inventory, "Inventory", Dummy)
            patch(ag.learn, "Learner", Dummy)
            patch(ag.alerts, "Alerts", Dummy)
            patch(calm, "FILE", os.path.join(d, "calm.json"))
            real_calm = calm.Calmer
            patch(calm, "Calmer", lambda: real_calm(lambda pid, on: True, lambda pid: False, lambda *a: {}))
            real_live = sv.get((live, "Live")) or live.Live
            patch(live, "Live", lambda: real_live(fake.readers()))
            patch(ag.time, "sleep", run)
            with self.assertRaises(self.Stop):
                ag.main()
        finally:
            for (mod, name), v in sv.items():
                setattr(mod, name, v)
            shutil.rmtree(d, ignore_errors=True)
        prof = [(s["profile"], s["stay"], sorted(s["live"])) for s in states]
        self.assertEqual(prof[0], ("normal", False, []))
        self.assertEqual(prof[1], ("server", False, []))                 # idle: away profile
        self.assertEqual(prof[2], ("normal", True, ["media"]))           # video: "stay", back from away
        self.assertEqual(prof[3], ("normal", True, ["media"]))
        self.assertEqual(prof[4], ("server", False, []))
        self.assertEqual(prof[-1][0], "game")                           # the render minute started Game
        self.assertIn("render", prof[-1][2])
        self.assertEqual(states[-1]["matched"], {"game": ["render"]})


# ---------------- AI proposals (generalisation, phase 3) ----------------
class ProposalBase(unittest.TestCase):
    def setUp(self):
        import json
        import pcopt_proposal as pr
        self.pr = pr
        self.d = tempfile.mkdtemp()
        self.saved = (pr.FILE, pr.LOG, core.CONFIG)
        pr.FILE, pr.LOG = os.path.join(self.d, "proposal.json"), os.path.join(self.d, "proposals.jsonl")
        core.CONFIG = os.path.join(self.d, "config.json")
        with open(core.CONFIG, "w", encoding="utf-8") as f:
            json.dump(acting_cfg(), f)
        self.cfg = core.load_config(core.CONFIG)

    def tearDown(self):
        self.pr.FILE, self.pr.LOG, core.CONFIG = self.saved
        shutil.rmtree(self.d, ignore_errors=True)

    def prop(self, *changes, summary="s"):
        import json
        return json.dumps({"crashout_proposal": 1, "summary": summary, "changes": list(changes)})


class ProposalParse(ProposalBase):
    def test_found_in_any_answer_shape(self):
        raw = self.prop({"op": "note", "text": "hi"})
        self.assertEqual(self.pr.parse_text(raw)["changes"][0]["op"], "note")
        prose = "Here is my analysis.\n\n```json\n" + raw + "\n```\nGood luck."
        self.assertEqual(len(self.pr.parse_text(prose)["changes"]), 1)
        self.assertEqual(len(self.pr.parse_text("Answer: " + raw + " end")["changes"]), 1)
        two = "```json\n{\"other\": 1}\n```\n```json\n" + raw + "\n```"     # the first block is something else
        self.assertEqual(len(self.pr.parse_text(two)["changes"]), 1)

    def test_refused_with_a_reason(self):
        import json
        for text, why in (("no json here", "no CRASHOUT"), ('{"crashout_proposal": 2, "changes": [{}]}', "format"),
                          ('{"crashout_proposal": 1, "changes": []}', "no changes"),
                          (json.dumps({"crashout_proposal": 1, "changes": [{"op": "note"}] * 2001}), "at most"),
                          ("x" * (1 << 20 + 1), "1 MB")):
            with self.assertRaises(ValueError) as e:
                self.pr.parse_text(text)
            self.assertIn(why, str(e.exception))
        p = self.pr.parse_text(json.dumps({"crashout_proposal": 1, "summary": 5, "changes": ["junk", 3]}))
        self.assertEqual(p["summary"], "")
        self.assertEqual([c["op"] for c in p["changes"]], ["?", "?"])  # kept, shown as "not understood"


class ProposalApply(ProposalBase):
    def test_the_example_in_the_instructions_applies(self):
        import re
        import pcopt_learn as learn
        import pcopt_live as live
        text = self.pr.schema_text(self.cfg, {})
        p = self.pr.parse_text(re.search(r"```json\n(.*?)```", text, re.S).group(1))
        new, errors = self.pr.apply(self.cfg, p["changes"], self.pr.default_selected(p["changes"]))
        self.assertEqual(errors, {})
        core.check_config(new)
        self.assertEqual(new["profiles"]["streaming"]["label"], "Streaming")
        self.assertIn({"profile": "streaming", "prefix": ["obs64.exe"]}, new["rules"])
        self.assertIn("discord.exe", new["calm"]["never"])
        self.assertEqual(live.targets(new)["recording"], "streaming")
        self.assertEqual(learn.signal_map(new)["asio"], "audio")        # untouched signals keep their default
        self.assertEqual(self.pr.default_selected(p["changes"])[4:], [False, False])  # admin, note: not selected

    def test_each_change_refused_alone(self):
        ch = [{"op": "add_profile", "profile": "streaming", "label": "Streaming", "priority": 27},
              {"op": "add_rule", "profile": "streaming", "prefix": ["obs64.exe"]},
              {"op": "set_profile", "profile": "game", "fields": {"priority": 5000}},
              {"op": "set_setting", "key": "poll_s", "value": 0},
              {"op": "set_setting", "key": "notes", "value": []},
              {"op": "remove_profile", "profile": "normal"},
              {"op": "add_rule", "profile": "game", "prefix": ["Cubase"]},
              {"op": "set_signal", "signal": "asio", "target": "stay"},
              {"op": "set_profile", "profile": "game", "fields": {"label": 5}},
              {"op": "set_signal", "signal": "media", "target": "stay"},
              {"op": "explode"}, {"op": "?", "raw": 3}]
        sel = [True] * len(ch)
        sel[0] = False                                                  # the new profile is not taken...
        new, errors = self.pr.apply(self.cfg, ch, sel)
        self.assertEqual(sorted(errors), [1, 2, 3, 4, 5, 6, 7, 8])  # ...so its rule is refused too
        self.assertEqual(self.pr.default_selected(ch)[10:], [False, False])  # not understood: never applied
        self.assertIn("no profile 'streaming'", errors[1])
        self.assertIn("already in a rule", errors[6])
        self.assertEqual(new["signals"], {"media": "stay"})            # the one valid change
        core.check_config(new)
        self.assertEqual(self.cfg, core.load_config(core.CONFIG))      # the input config is never changed

    def test_remove_profile_cleans_up_and_keeps_the_config_valid(self):
        cfg = acting_cfg(signals={"vram_headless": "ai", "render": "ai"})
        cfg["monitor"]["interval_s_by_profile"]["ai"] = 5
        new, errors = self.pr.apply(cfg, [{"op": "remove_profile", "profile": "ai"}], [True])
        self.assertEqual(errors, {})
        self.assertNotIn("ai", new["profiles"])
        self.assertFalse([r for r in new["rules"] if r["profile"] == "ai"])
        self.assertEqual((new["signals"]["vram_headless"], new["signals"]["render"]), (None, None))
        self.assertNotIn("ai", new["monitor"]["interval_s_by_profile"])

    def test_random_garbage_never_crashes_and_never_breaks_the_config(self):
        import random
        rnd = random.Random(7)
        vals = [None, "", "x", "Game", "game", "stay", "audio", 5, -3, 1e9, True, [], ["a.exe"], {}, {"label": 1},
                {"priority": 40}, "21:00-23:00", ["25:00-26:00"], ["mon"], "381b4222-f694-41f0-9685-ff5bb260df2e",
                "poll_s", "hold_s", "mode", "observe", "act", "media", "asio", "always", "never", [1, 2]]
        keys = ["op", "profile", "label", "priority", "plan", "calm", "fields", "prefix", "path", "hours", "days",
                "app", "signal", "target", "list", "key", "value", "text", "script", "action", "service", "start"]
        ch = []
        for _ in range(3000):
            c = {k: rnd.choice(vals) for k in rnd.sample(keys, rnd.randint(1, 6))}
            c["op"] = rnd.choice(list(self.pr.OPS) + ["bogus", None])
            ch.append(c)
        new, errors = self.pr.apply(self.cfg, ch, [True] * len(ch))
        core.check_config(new)
        labels = self.pr.new_labels(ch)
        for c in ch:
            self.pr.describe(c)
            self.pr.group_of(new, c, labels)


class ProposalReview(ProposalBase):
    def editor(self):
        import pcopt_edit as ed
        cfg = core.load_config(core.CONFIG)
        return ed.Editor(cfg, sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"]))

    def render(self, x):
        import io
        from rich.console import Console
        out = io.StringIO()
        Console(file=out, width=120, color_system=None).print(x)
        return out.getvalue()

    def test_select_apply_and_the_log(self):
        import json
        import pcopt_review as rv
        r, e = rv.Review(scan_folder=self.d), self.editor()
        self.assertIn("No proposal yet", self.render(r.view(e.saved)))
        msg = r.paste(self.prop({"op": "add_profile", "profile": "streaming", "label": "Streaming", "priority": 27},
                                {"op": "add_rule", "profile": "streaming", "prefix": ["obs64.exe"], "why": "OBS"},
                                {"op": "calm_app", "app": "discord.exe", "list": "never"},
                                {"op": "note", "text": "[bold]markup[/bold] stays text", "script": "rm -rf /"},
                                {"op": "admin", "action": "service_start", "service": "WinDefend", "start": "disabled"}))
        self.assertIn("5 changes", msg)
        text = self.render(r.view(e.saved))
        self.assertIn("[bold]markup[/bold]", text)                     # shown as plain text, not interpreted
        self.assertIn("core Windows service", text)                    # refused admin action, not selectable
        rows = r.rows(e.saved)
        self.assertEqual([x[1] for x in rows if x[0] == "group"],
                         ["Profile Streaming", "Calm", "Suggestions", "Needs administrator"])
        r.cur = rows.index(("group", "Calm", [2]))
        r.key(" ", e)                                                  # the Calm group off
        self.assertEqual(r.p["selected"][:3], [True, True, False])
        r.key("a", e)
        self.assertEqual(r.p["selected"][:3], [True, True, True])
        e.draft["poll_s"] = 5                                          # unsaved edits elsewhere: refused
        self.assertIn("first", r.key("s", e)[1])
        e.key("u", "Settings", {})
        msg = r.key("s", e)[1]
        self.assertIn("3 changes saved", msg)
        cfg = core.load_config(core.CONFIG)
        self.assertIn("streaming", cfg["profiles"])
        self.assertIn("streaming", e.order)                            # the console sees it at once
        self.assertIsNone(r.p)
        with open(self.pr.LOG, encoding="utf-8") as f:
            log = [json.loads(x) for x in f]
        self.assertEqual([x["event"] for x in log], ["imported", "applied"])
        self.assertEqual((log[1]["applied"], log[1]["admin"]), (3, 0))

    def test_hundreds_of_changes_scroll_and_discard(self):
        import pcopt_review as rv
        r, e = rv.Review(scan_folder=self.d), self.editor()
        r.paste(self.prop(*[{"op": "calm_app", "app": f"app{i}.exe", "list": "always"} for i in range(300)]))
        for _ in range(5):
            r.key("pgdn", e)
        text = self.render(r.view(e.saved))
        self.assertIn("rows above", text)
        self.assertIn("rows below", text)
        self.assertIn("300 selected", text)
        self.assertIn("discarded", r.key("d", e)[1])
        self.assertIsNone(rv.Review(scan_folder=self.d).p)             # gone for a new console too

    def test_downloads_file_is_picked_once(self):
        import pcopt_review as rv
        r = rv.Review(scan_folder=self.d)
        self.assertEqual(r.poll(), "")
        with open(os.path.join(self.d, "crashout-proposal (1).txt"), "w", encoding="utf-8") as f:
            f.write("no proposal in here")
        self.assertIn("not a CRASHOUT proposal", r.poll())
        self.assertEqual(r.poll(), "")                                 # remembered, not offered again
        with open(os.path.join(self.d, "crashout-proposal.json"), "w", encoding="utf-8") as f:
            f.write(self.prop({"op": "note", "text": "x"}))
        with open(os.path.join(self.d, "crashout-proposal.exe"), "w", encoding="utf-8") as f:
            f.write(self.prop({"op": "note", "text": "x"}))
        self.assertIn("crashout-proposal.json", r.poll())
        self.assertEqual(r.poll(), "")
        self.assertEqual(rv.Review(scan_folder=self.d).poll(), "")    # also after a console restart


class SchemaDoc(unittest.TestCase):
    def test_docs_file_matches_the_code(self):
        import pcopt_proposal as pr
        path = os.path.join(core.HERE, "..", "docs", "config-schema.md")
        if not os.path.exists(path):
            self.skipTest("docs/ is in the repository only, not in the installed copy")
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), pr.schema_doc(), "run: python -c \"import pcopt_proposal as p; p.write_doc()\"")

    def test_every_setting_is_described(self):
        import pcopt_proposal as pr
        import pcopt_settings as cs
        text = pr.schema_text(None, {})
        for f in cs.FIELDS:
            if f[0][:2] != ("monitor", "interval_s_by_profile"):
                self.assertIn("`" + ".".join(f[0]) + "`", text)
        for s in core.SIGNALS + core.LIVE:
            self.assertIn(f"`{s}`", text)


class NewProfileKeys(ProposalBase):
    def test_type_a_name_create_and_remove(self):
        import pcopt_edit as ed
        cfg = core.load_config(core.CONFIG)
        e = ed.Editor(cfg, sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"]))
        e.sel["Profiles"] = e.order.index("game")
        e.key("+", "Profiles", {})
        for k in ["s", "t", "r", "e", "a", "m", " ", "q", "1", "é", "backspace", "x"]:
            self.assertTrue(e.key(k, "Profiles", {})[0])               # q is a letter here, not quit
        self.assertEqual(e.prompt[1], "stream_x")
        self.assertIn("added", e.key("enter", "Profiles", {})[1])
        self.assertEqual(e.draft["profiles"]["stream_x"], {"label": "Stream x", "priority": 24})
        self.assertEqual(e.order[e.sel["Profiles"]], "stream_x")
        self.assertIn("Saved", e.key("s", "Profiles", {})[1])
        e.key("+", "Profiles", {})
        for k in "game":
            e.key(k, "Profiles", {})
        self.assertIn("exists already", e.key("enter", "Profiles", {})[1])
        self.assertIn("removed", e.key("delete", "Profiles", {})[1])  # stream_x is selected
        self.assertIn("Saved", e.key("s", "Profiles", {})[1])
        self.assertNotIn("stream_x", core.load_config(core.CONFIG)["profiles"])
        e.sel["Profiles"] = e.order.index("normal")
        self.assertIn("Not removed", e.key("delete", "Profiles", {})[1])   # the default profile
        e.key("+", "Profiles", {})
        e.key("esc", "Profiles", {})
        self.assertIsNone(e.prompt)
        self.assertFalse(e.dirty)


class StricterChecks(unittest.TestCase):
    def test_wrong_types_are_errors_not_crashes(self):
        import json
        base = acting_cfg()
        cases = [("profiles", []), ("profiles", {}), ("rules", {}), ("rules", ["x"]), ("calm", []),
                 ("learn", {"on": 2}), ("notes", {"done": "text"}), ("signals", None)]
        for key, v in cases:
            cfg = json.loads(json.dumps(base))
            cfg[key] = v
            with self.assertRaises(ValueError, msg=(key, v)):
                core.check_config(cfg)
        for bad in ({"label": 5}, {"label": ""}, {"label": "x" * 41}, {"label": "a\nb"}):
            cfg = json.loads(json.dumps(base))
            cfg["profiles"]["game"].update(bad)
            with self.assertRaises(ValueError, msg=bad):
                core.check_config(cfg)
        cfg = json.loads(json.dumps(base))
        cfg["calm"]["apps"] = "chrome.exe"
        with self.assertRaises(ValueError):
            core.check_config(cfg)
        with self.assertRaises(ValueError):
            core.check_config([])
        cfg = json.loads(json.dumps(base))
        del cfg["rules"]
        with self.assertRaises(ValueError):                           # a missing key: ValueError too
            core.check_config(cfg)


class ProposalReviewFuzz(ProposalBase):
    editor, render = ProposalReview.editor, ProposalReview.render

    def test_garbage_proposal_renders_and_applies_safely(self):
        import json
        import random
        import pcopt_review as rv
        rnd = random.Random(11)
        vals = [None, "", "x", "game", "stay", 5, True, [], ["a.exe"], {}, {"label": 1}, [1], "[red]x[/red]", "\x1b[2J"]
        keys = ["profile", "label", "priority", "fields", "prefix", "app", "signal", "target", "list", "key", "value",
                "text", "script", "action", "service", "start", "plan", "setting", "task", "enabled"]
        ch = [dict({k: rnd.choice(vals) for k in rnd.sample(keys, rnd.randint(0, 6))},
                   op=rnd.choice(list(self.pr.OPS) + ["x", None, 3])) for _ in range(600)]
        r, e = rv.Review(scan_folder=self.d), self.editor()
        self.assertIn("600 changes", r.paste(json.dumps({"crashout_proposal": 1, "changes": ch})))
        for k in ["down"] * 50 + [" ", "a", " ", "pgdn", " ", "up", "pgup", "a"]:
            r.key(k, e)
            self.render(r.view(e.saved))
        r.key("s", e)
        core.load_config(core.CONFIG)                                  # still a valid config on disk

    def test_control_characters_never_reach_the_terminal(self):
        import json
        import pcopt_review as rv
        r, e = rv.Review(scan_folder=self.d), self.editor()
        r.paste(json.dumps({"crashout_proposal": 1, "summary": "a\x1b[2Jb", "changes": [
            {"op": "note", "text": "x\x1b]0;evil\x07y", "why": "w\x1b[31m", "script": "line1\nline2\x1b[2J"},
            {"op": "add_profile", "profile": "p_x", "label": "L\x1b[5m"}]}))
        for i in range(4):
            r.cur = i
            self.assertNotIn("\x1b", self.render(r.view(e.saved)))
        r.cur = r.rows(e.saved).index(("item", 0))                    # the note: its script is shown, lines kept
        text = self.render(r.view(e.saved))
        self.assertIn("line1", text)
        self.assertIn("line2?[2J", text)


# ---------------- administrator actions (generalisation, phase 3b) ----------------
class AdminCatalog(unittest.TestCase):
    def test_monitor_and_python_check_the_same_lists(self):
        import re
        import pcopt_admin as adm
        path = os.path.join(core.HERE, "..", "monitor", "PcOptMonitor.cs")
        if not os.path.exists(path):
            path = os.path.join(core.HERE, "monitor", "PcOptMonitor.cs")    # the installed copy
        with open(path, encoding="utf-8-sig") as f:
            src = f.read()
        block = src[src.index("// ADMIN-LISTS-BEGIN"):src.index("// ADMIN-LISTS-END")]
        prot = block[block.index("AdmProtected"):block.index("AdmTaskDeny")]
        deny = block[block.index("AdmTaskDeny"):block.index("AdmPlan")]
        plan = block[block.index("AdmPlan"):]
        unq = lambda s: s.replace("\\\\", "\\")  # noqa: E731
        self.assertEqual({unq(x).lower() for x in re.findall(r'"([^"]+)"', prot)}, adm.PROTECTED)
        self.assertEqual(tuple(unq(x) for x in re.findall(r'"([^"]+)"', deny)), adm.TASK_DENY)
        got = {m[0]: (m[1], m[2], int(m[3]), int(m[4]))
               for m in re.findall(r'\{ "(\w+)", new\[\] \{ "([\w-]+)", "([\w-]+)", "(\d+)", "(\d+)" \} \}', plan)}
        self.assertEqual(got, {k: v[:4] for k, v in adm.PLAN_SETTINGS.items()})

    def test_checks(self):
        import pcopt_admin as adm
        ok = [{"action": "service_start", "service": "SomeVendorUpdater", "start": "manual"},
              {"action": "plan_value", "plan": BAL, "setting": "cpu_min", "value": 5},
              {"action": "task", "task": "\\Vendor\\Updater", "enabled": False}]
        for c in ok:
            self.assertIsNone(adm.check(c), c)
        bad = [{"action": "service_start", "service": "windefend", "start": "disabled"},     # any case
               {"action": "service_start", "service": "x;rm", "start": "manual"},
               {"action": "service_start", "service": "X", "start": "boot"},
               {"action": "plan_value", "plan": BAL, "setting": "cpu_min", "value": 101},
               {"action": "plan_value", "plan": BAL, "setting": "cpu_min", "value": True},
               {"action": "plan_value", "plan": BAL, "setting": "cpu_min", "value": 5.5},
               {"action": "plan_value", "plan": "balanced", "setting": "cpu_min", "value": 5},
               {"action": "plan_value", "plan": BAL, "setting": ["cpu_min"], "value": 5},
               {"action": "task", "task": "\\Microsoft\\Windows\\WindowsUpdate\\Scheduled Start", "enabled": False},
               {"action": "task", "task": "Vendor\\Updater", "enabled": False},
               {"action": "task", "task": "\\Vendor\\Up", "enabled": "no"},
               {"action": "format_disk"}, {"action": {}}, {}]
        for c in bad:
            self.assertIsNotNone(adm.check(c), c)
            adm.describe(c)


class AdminSubmit(unittest.TestCase):
    def setUp(self):
        import pcopt_admin as adm
        self.adm, self.d = adm, tempfile.mkdtemp()
        self.old = adm.REQUEST
        adm.REQUEST = os.path.join(self.d, "admin_request.json")

    def tearDown(self):
        self.adm.REQUEST = self.old
        shutil.rmtree(self.d, ignore_errors=True)

    def test_request_is_signed_and_has_only_catalog_fields(self):
        import hashlib
        import json
        calls = []
        ok, msg = self.adm.submit([{"op": "admin", "action": "service_start", "service": "VendorSvc", "start": "manual",
                                    "why": "x", "extra": "y"},
                                   {"op": "admin", "action": "service_start", "service": "WinDefend", "start": "disabled"}],
                                  runas=lambda args: calls.append(args) or True)
        self.assertTrue(ok)
        self.assertIn("1 administrator actions approved", msg)
        with open(self.adm.REQUEST, "rb") as f:
            data = f.read()
        self.assertEqual(json.loads(data), {"actions": [{"action": "service_start", "service": "VendorSvc",
                                                         "start": "manual"}]})
        self.assertIn("-Sha256 " + hashlib.sha256(data).hexdigest(), calls[0])
        self.assertIn(self.adm.SCRIPT, calls[0])
        self.assertEqual(self.adm.submit([{"action": "x"}], runas=lambda a: True), (False, "no valid administrator action"))
        ok, msg = self.adm.submit([{"action": "task", "task": "\\V\\T", "enabled": False}], runas=lambda a: False)
        self.assertFalse(ok)
        self.assertIn("cancelled", msg)
        self.assertIn("undo approved", self.adm.undo([3], runas=lambda a: True))
        with open(self.adm.REQUEST, encoding="utf-8") as f:
            self.assertEqual(json.load(f), {"undo": [3]})

    def test_done_list_reads_what_the_monitor_wrote(self):
        import json
        p = os.path.join(self.d, "done.json")
        with open(p, "w", encoding="utf-8-sig") as f:      # the monitor writes UTF-8; a BOM must not matter
            json.dump([{"n": 1, "ts": "t", "action": {"action": "task"}, "status": "done", "old": True},
                       "junk", {"n": 2, "action": "bad"},
                       {"n": 3, "ts": "t", "action": {"action": "task"}, "status": "undone"}], f)
        self.assertEqual([e["n"] for e in self.adm.done(p)], [3, 1])
        self.assertEqual(self.adm.done(os.path.join(self.d, "missing.json")), [])


class AdminReview(ProposalBase):
    editor, render = ProposalReview.editor, ProposalReview.render

    def test_cancel_applies_nothing_approve_applies_all(self):
        import pcopt_admin as adm
        import pcopt_review as rv
        r, e = rv.Review(scan_folder=self.d), self.editor()
        r.paste(self.prop({"op": "calm_app", "app": "discord.exe", "list": "never"},
                          {"op": "admin", "action": "service_start", "service": "VendorSvc", "start": "manual"}))
        self.assertEqual(r.p["selected"], [True, False])                   # admin: opt in
        r.cur = r.rows(e.saved).index(("item", 1))
        r.key(" ", e)
        sent = []
        old = adm.submit
        try:
            adm.submit = lambda acts: (sent.append(acts), (False, "cancelled at the Windows prompt: nothing applied"))[1]
            self.assertIn("nothing applied", r.key("s", e)[1])
            self.assertNotIn("discord.exe", core.load_config(core.CONFIG).get("calm", {}).get("never", []))
            self.assertIsNotNone(r.p)                                    # still there to try again
            adm.submit = lambda acts: (sent.append(acts), (True, "1 administrator actions approved"))[1]
            msg = r.key("s", e)[1]
        finally:
            adm.submit = old
        self.assertIn("approved", msg)
        self.assertIn("1 changes saved", msg)
        self.assertIn("discord.exe", core.load_config(core.CONFIG)["calm"]["never"])
        self.assertEqual(sent[-1][0]["service"], "VendorSvc")
        self.assertIsNone(r.p)

    def test_undo_list(self):
        import json
        import pcopt_admin as adm
        import pcopt_review as rv
        r, e = rv.Review(scan_folder=self.d), self.editor()
        r.done_path = os.path.join(self.d, "done.json")
        self.assertIn("No administrator action", r.key("z", e)[1])
        with open(r.done_path, "w", encoding="utf-8") as f:
            json.dump([{"n": 1, "ts": "2026-12-03 19:00:00", "status": "done", "old": "auto",
                        "action": {"action": "service_start", "service": "VendorSvc", "start": "manual"}},
                       {"n": 2, "ts": "2026-12-03 19:00:00", "status": "refused: a driver",
                        "action": {"action": "service_start", "service": "Drv", "start": "manual"}}], f)
        self.assertIn("was auto", self.render(r.view(e.saved)))
        self.assertIn("refused: a driver", self.render(r.view(e.saved)))
        r.key("z", e)
        self.assertIn("UNDO AN ADMINISTRATOR ACTION", self.render(r.view(e.saved)))
        asked = []
        old = adm.undo
        try:
            adm.undo = lambda ns: asked.append(ns) or "undo approved"
            self.assertEqual(r.key("enter", e)[1], "undo approved")
        finally:
            adm.undo = old
        self.assertEqual(asked, [[1]])
        self.assertIsNone(r.undoing)


class SourceHygiene(unittest.TestCase):
    def test_no_control_characters_in_the_sources(self):
        import glob
        root = os.path.join(core.HERE, "..")
        files = glob.glob(os.path.join(core.HERE, "*.py")) + glob.glob(os.path.join(root, "monitor", "*.cs")) + \
            glob.glob(os.path.join(root, "scripts", "*")) + glob.glob(os.path.join(root, "*.ps1")) + \
            glob.glob(os.path.join(root, "*.md"))
        for f in files:
            with open(f, "rb") as fh:
                data = fh.read()
            bad = [i for i, c in enumerate(data) if c < 32 and c not in (9, 10, 13)]
            self.assertEqual(bad, [], f"control character in {f}")


class FinalReview(ProposalBase):
    """Regressions found in the final review (2026-12-03)."""
    def editor(self):
        import pcopt_edit as ed
        cfg = core.load_config(core.CONFIG)
        return ed.Editor(cfg, sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"]))

    def test_a_held_profile_removed_from_the_config_is_no_crash(self):
        cfg = acting_cfg()
        self.assertEqual(core.decide(cfg, set(), {"gone": 99.0}, 100.0, False), "normal")

    def test_new_app_does_not_land_in_a_rule_limited_to_hours(self):
        e = self.editor()
        e.draft["rules"].insert(0, {"profile": "ai", "hours": ["21:00-23:00"]})
        e._add("ai", "newmodel.exe")
        self.assertEqual(e.draft["rules"][0], {"profile": "ai", "hours": ["21:00-23:00"]})
        self.assertTrue(any("newmodel.exe" in r.get("prefix", []) and not r.get("hours") for r in e.draft["rules"]))

    def test_remove_app_drops_the_emptied_rule_in_a_proposal_too(self):
        cfg = acting_cfg()
        cfg["rules"].append({"profile": "game", "prefix": ["onlyone.exe"], "days": ["sat"]})
        new, err = self.pr.apply(cfg, [{"op": "remove_app", "profile": "game", "app": "onlyone.exe"}], [True])
        self.assertEqual(err, {})
        self.assertFalse([r for r in new["rules"] if r.get("days") == ["sat"]])

    def test_interval_of_any_profile_as_the_schema_says(self):
        ch = [{"op": "set_setting", "key": "monitor.interval_s_by_profile.game", "value": 5},
              {"op": "set_setting", "key": "monitor.interval_s_by_profile.nope", "value": 5},
              {"op": "set_setting", "key": "monitor.interval_s_by_profile.game", "value": 0}]
        new, err = self.pr.apply(self.cfg, ch, [True, True, True])
        self.assertEqual(new["monitor"]["interval_s_by_profile"]["game"], 5)
        self.assertEqual(sorted(err), [1, 2])
        bad = acting_cfg()
        bad["monitor"]["interval_s_by_profile"] = [2]
        with self.assertRaises(ValueError):
            core.check_config(bad)

    def test_children_of_a_calmed_app_are_put_back(self):
        import pcopt_calm as calm
        old = calm.FILE
        calm.FILE = os.path.join(self.d, "calm.json")
        try:
            log = []
            c = calm.Calmer(lambda pid, on: log.append((pid, on)) or True, lambda pid: False, lambda p, i: {})
            cfg = {"profiles": {"game": {"calm": True}, "normal": {}}, "calm": {"apps": ["code.exe"], "auto": 0},
                   "rules": [{"profile": "game", "prefix": ["mygame.exe"]}]}
            procs, par = [(1, "code.exe"), (2, "pwsh.exe")], {1: 100, 2: 1}  # 2 ran before: not inherited
            c.step(cfg, "game", procs, par)
            procs, par = procs + [(3, "pwsh.exe"), (4, "python.exe"), (5, "mygame.exe")], {**par, 3: 1, 4: 3, 5: 1}
            c.step(cfg, "game", procs, par)
            self.assertEqual(log, [(1, True), (5, False)])                 # a game started by it: back at once
            self.assertEqual(sorted(core.read_json(calm.FILE)["pids"]), ["1", "3", "4"])  # a restart puts them back
            c.step(cfg, "normal", procs, par)
            self.assertEqual(sorted(log[2:]), [(1, False), (3, False), (4, False)])
            self.assertEqual(c.kids, {})
        finally:
            calm.FILE = old

    def test_unsaved_profile_cannot_be_forced(self):
        import pcopt as ui
        old = core.OVERRIDE
        core.OVERRIDE = os.path.join(self.d, "override.json")
        try:
            msg = ui.handle_key("1", "Profiles", self.cfg, ["draft_only"], "")
            self.assertIn("not saved yet", msg)
            self.assertFalse(os.path.exists(core.OVERRIDE))
        finally:
            core.OVERRIDE = old

    def test_esc_in_the_undo_list_cancels_it_and_keys_never_crash(self):
        import pcopt as ui
        import pcopt_review as rv
        e, r = self.editor(), rv.Review(scan_folder=self.d)
        r.undoing = 0
        r.done_path = os.path.join(self.d, "none.json")
        out = ui.on_key("esc", "AI", 5, "", self.cfg, e.order, {}, e, r, None, None, {}, False, (None, 7),
                        [0] * len(ui.TABS), 10)
        self.assertFalse(out[0])                                         # not quit
        self.assertIsNone(r.undoing)
        self.assertTrue(ui.on_key("esc", "AI", 5, "", self.cfg, e.order, {}, e, r, None, None, {}, False,
                                  (None, 7), [0] * len(ui.TABS), 10)[0])  # without the list Esc quits, as before

    def test_audio_vendor_rule_is_the_same_in_the_service_script(self):
        import re
        import pcopt_inventory as inv
        with open(os.path.join(core.HERE, "..", "scripts", "audio_services.ps1"), encoding="utf-8-sig") as f:
            ps = f.read()
        m = re.search(r"# AUDIO-VENDORS-BEGIN\s*\$vendors = '([^']*)'\s*# AUDIO-VENDORS-END", ps)
        self.assertEqual(m.group(1), inv.AUDIO_VENDORS.pattern)

    def test_no_personal_setup_in_published_files(self):
        """Words of one PC's own setup, kept as hashes so this test does not publish them itself."""
        import glob
        import hashlib
        import re
        banned = {"377386820f8746b7", "48e55dd560335b6a", "d3768aa924677985", "82ba7e1f6f4171d3"}
        root = os.path.join(core.HERE, "..")
        files = glob.glob(os.path.join(core.HERE, "*.py")) + glob.glob(os.path.join(core.HERE, "*.json")) + \
            glob.glob(os.path.join(root, "scripts", "*")) + glob.glob(os.path.join(root, "monitor", "*.cs")) + \
            glob.glob(os.path.join(root, "*.md")) + glob.glob(os.path.join(root, "docs", "*.md"))
        for f in files:
            if os.path.basename(f) in ("config.json", "state.json", "CLAUDE.md") or not os.path.isfile(f):
                continue  # the personal config, runtime files and local notes are not published (.gitignore)
            with open(f, encoding="utf-8-sig", errors="replace") as fh:
                words = set(re.findall(r"[a-z]+", fh.read().lower()))
            hit = {w for w in words if hashlib.sha256(w.encode()).hexdigest()[:16] in banned}
            self.assertEqual(hit, set(), f)


class EveryKey(ProposalBase):
    """Every key on every tab, in many states (open lists, a name being typed, unsaved drafts, a proposal, an outside
    edit): the console never crashes, never quits unless asked, and config.json on disk always stays valid."""
    KEYS = (list("abcdefghijklmnopqrstuvwxyz0123456789+-=_ ") +
            ["up", "down", "left", "right", "tab", "enter", "esc", "backspace", "delete", "pgup", "pgdn", "home",
             "wheel_up", "wheel_down"])

    def test_no_key_crashes_or_breaks_the_config(self):
        import io
        import json
        import random
        from rich.console import Console
        import pcopt as ui
        import pcopt_admin as adm
        import pcopt_edit as ed
        import pcopt_inventory as inv
        import pcopt_review as rv
        saved = (core.OVERRIDE, inv.SEEN, ui.ex.export, adm._runas, ed.window_apps, rv.pr.clipboard_text)
        core.OVERRIDE, inv.SEEN = os.path.join(self.d, "override.json"), os.path.join(self.d, "seen.json")
        fake_md = os.path.join(self.d, "crashout-test.md")
        with open(fake_md, "w", encoding="utf-8") as f:
            f.write("x")
        ui.ex.export = lambda *a, **k: fake_md                             # the real one opens Explorer
        adm._runas = lambda args: False                                   # the UAC prompt: always "cancelled"
        ed.window_apps = lambda: ["someapp.exe", "other.exe"]
        rv.pr.clipboard_text = lambda: self.prop({"op": "add_profile", "profile": "clip", "priority": 3})

        class FakeHealth:
            data, ts, at, busy = None, None, "", False

            def refresh(self, force=False):
                pass

            def findings(self):
                return []
        try:
            proposal = self.prop(
                {"op": "add_profile", "profile": "streaming", "priority": 27, "calm": True},
                {"op": "add_rule", "profile": "streaming", "prefix": ["obs64.exe"]},
                {"op": "remove_profile", "profile": "ai"}, {"op": "set_signal", "signal": "media", "target": "stay"},
                {"op": "calm_app", "app": "discord.exe", "list": "never"},
                {"op": "set_setting", "key": "poll_s", "value": 5}, {"op": "note", "text": "x", "script": "echo"},
                {"op": "admin", "action": "task", "task": r"\Vendor\Updater", "enabled": False},
                {"op": "bogus"})
            rnd, said = random.Random(7), set()
            plans = {FAST: "Fast", BAL: "Balanced"}
            for run in range(12):
                cfg = core.load_config(core.CONFIG)
                order = sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"])
                e, r = ed.Editor(cfg, order), rv.Review(scan_folder=self.d)
                r.done_path = os.path.join(self.d, "done.json")
                if run % 3 == 0:
                    r.paste(proposal)
                tab, msg, inv_c, report, offsets = rnd.randrange(len(ui.TABS)), "", ui.Cached(lambda: [], 5), \
                    (None, 7), [0] * len(ui.TABS)
                for step in range(400):
                    if step == 200 and run % 4 == 1:  # an outside edit in the middle (another console, by hand)
                        c2 = core.load_config(core.CONFIG)
                        c2["poll_s"] = 3
                        with open(core.CONFIG, "w", encoding="utf-8") as f:
                            json.dump(c2, f)
                        os.utime(core.CONFIG, (1, 1 + run))
                    name = ui.TABS[tab]
                    m = e.sync()
                    k = rnd.choice(self.KEYS)
                    if k in ("q", "esc") and not (e.picker or e.prompt or (name == "AI" and r.undoing is not None)):
                        continue                                          # those quit, as they should
                    quit_, msg, tab, inv_c, report = ui.on_key(
                        k, name, tab, msg or m, e.saved, e.order, plans, e, r, FakeHealth(), inv_c, {}, False,
                        report, offsets, 20)
                    self.assertFalse(quit_, f"quit on {k!r} in {name}")
                    said.add(msg.split(" (")[0] if msg else "")
                    self.assertNotRegex(msg or "", r"^[A-Z]\w*Error: ", f"{k!r} in {name} failed")
                    name = ui.TABS[tab]
                    if e.prompt and name in ui.EDIT_TABS:
                        body = e.prompt_view(100)
                    elif e.picker and name in ui.EDIT_TABS:
                        body = e.picker_view(100)
                    elif name == "AI":
                        body = r.view(e.saved, 100)
                    elif name == "Settings":
                        body = e.settings_view(100)
                    elif name == "Profiles":
                        body = ui.tab_profiles(e, None, plans, e.order, 100)
                    elif name == "History":
                        body = ui.tab_history(plans, 100, e.saved)
                    else:
                        body = ui.tab_report(None, 7, 100, e.saved)
                    Console(file=io.StringIO(), width=100, color_system=None).print(body)
                    core.load_config(core.CONFIG)                          # still valid on disk
                    ov = core.read_json(core.OVERRIDE)
                    if ov:
                        self.assertIn(ov["profile"], core.load_config(core.CONFIG)["profiles"])
            text = " | ".join(sorted(said))
            for want in ("Saved", "changes saved", "Mode manual", "Profile ", "Proposal discarded"):
                self.assertIn(want, text)                                 # the walk really edited, saved, applied
        finally:
            (core.OVERRIDE, inv.SEEN, ui.ex.export, adm._runas, ed.window_apps, rv.pr.clipboard_text) = saved

    def test_profiles_are_named_by_their_label_everywhere(self):
        import io
        from rich.console import Console
        import pcopt as ui
        self.assertEqual(ui.cfg_label("ai", self.cfg), "AI model")
        self.assertEqual(ui.cfg_label("agente_fermo", self.cfg), "agent stopped")
        self.assertEqual(ui.cfg_label("gone", self.cfg), "gone")
        data = ("2026-12-01", "2026-12-03", [{"name": "ai", "hours": 1, "busy": 1, "ram_gb": 1, "n": 0, "rows": [],
                                               "other": 0, "idle": [], "kernel": 0}])
        out = io.StringIO()
        Console(file=out, width=110, color_system=None).print(ui.tab_report(data, 7, 100, self.cfg))
        self.assertIn("AI MODEL", out.getvalue())

    def test_only_the_arrow_is_in_the_accent_colour(self):
        from rich.console import Console
        import pcopt_review as rv
        import pcopt_theme as th
        r = rv.Review(scan_folder=self.d)
        r.paste(self.prop({"op": "calm_app", "app": "discord.exe", "list": "never"}))
        t = r._row(("item", 0), True, {})
        con = Console(color_system="truecolor")
        at = t.plain.index("discord")
        self.assertEqual(str(t.get_style_at_offset(con, 0).color.name).lower(), th.ACCENT)
        self.assertNotEqual(str(t.get_style_at_offset(con, at).color and t.get_style_at_offset(con, at).color.name),
                            th.ACCENT)


class DesignPass(ProposalBase):
    """The user's design review (2026-12-03): lists, their keys, the message line, the key grid."""
    def editor(self):
        import pcopt_edit as ed
        cfg = core.load_config(core.CONFIG)
        return ed.Editor(cfg, sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"]))

    def test_calm_list_keeps_an_app_through_the_whole_cycle(self):
        import pcopt_edit as ed
        old = ed.window_apps
        ed.window_apps = lambda: []                                       # chrome.exe is not open now
        try:
            e = self.editor()
            e.key("l", "Profiles", {})
            i = next(j for j, x in enumerate(e.picker[1]) if x.endswith("chrome.exe"))
            seen = []
            for _ in range(4):                                            # always -> never -> none -> always
                e.picker = (e.picker[0], e.picker[1], i, e.picker[3])
                e.key("enter", "Profiles", {})
                seen.append(next(x for x in e.picker[1] if x.endswith("chrome.exe"))[:2])
            self.assertEqual(seen, ["− ", "  ", "+ ", "− "])
        finally:
            ed.window_apps = old

    def test_an_open_list_shows_its_own_keys_and_a_short_title(self):
        import io
        from rich.console import Console
        import pcopt as ui
        e = self.editor()
        self.assertIn(("P", "power plan"), ui.footer_items("Profiles", editor=e))
        e.key("g", "Profiles", {})
        self.assertEqual(ui.footer_items("Profiles", editor=e), [("↑↓", "select"), ("a-z", "find"),
                                                                 ("Enter", "next profile"),
                                                               ("Esc", "close")])
        out = io.StringIO()
        Console(file=out, width=110, color_system=None).print(e.picker_view(100))
        lines = out.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("SIGNALS ─"))                 # the title alone on its line
        self.assertEqual(lines[1].strip(), "")                            # then a blank line
        e.key("esc", "Profiles", {})
        e.key("+", "Profiles", {})
        self.assertEqual(ui.footer_items("Profiles", editor=e), ui.KEYS["prompt"])

    def test_key_grid_lines_up_and_message_stands_apart(self):
        import io
        from rich.console import Console
        import pcopt as ui
        import pcopt_theme as th
        out = io.StringIO()
        Console(file=out, width=108, color_system=None).print(th.keys_grid(ui.KEYS["Profiles"], 100))
        rows = out.getvalue().splitlines()
        ks = ui.KEYS["Profiles"]
        self.assertEqual(len(rows), 4)
        start = 0
        for col in ([0, 1, 2, 3], [4, 5, 6, 7], [8, 9, 10, 11], [12, 13]):
            items = [ks[i] for i in col if ks[i]]
            kw = max(len(k) for k, _ in items)
            for r, (k, w) in enumerate(items):                            # keys line up, descriptions line up
                self.assertEqual(rows[r][start:start + len(k)], k)
                self.assertEqual(rows[r][start + kw + 1:start + kw + 1 + len(w)], w)
            start += kw + 1 + max(len(w) for _, w in items) + th.KEY_GAP
        self.assertTrue(rows[0].rstrip().endswith("S save") or "S save" in rows[0])  # save and undo together
        self.assertEqual(ui.message_line("").plain, "")
        self.assertEqual(ui.message_line("Saved", "  ").plain, "  › Saved")
        self.assertNotIn("then the AI tab", str(ui.KEYS["Report"]))


class FreshPc(DesignPass):
    """The test on a PC that never had CRASHOUT (2026-12-04): a generic example, plans that are there, English
    names, a wide choice of apps."""
    def test_the_example_has_no_personal_profiles(self):
        import pcopt_learn as learn
        cfg = core.load_config(EXAMPLE)
        self.assertEqual(set(cfg["profiles"]), {"game", "normal", "server"})
        self.assertEqual(cfg["mode"], "observe")
        for p, prof in cfg["profiles"].items():
            self.assertNotIn("plan", prof, p)                    # a plan may not exist on this PC: none by default
        self.assertEqual(learn.signal_map(cfg), {"asio": None, "fullscreen_gpu": "game", "vram_headless": None})
        cfg["profiles"]["audio"] = {"label": "Audio", "priority": 30}  # a profile made later is not taken silently
        self.assertIsNone(learn.signal_map(cfg)["asio"])
        self.assertFalse(cfg["monitor"].get("interval_s_by_profile"))
        self.assertEqual({r["profile"] for r in cfg["rules"]}, {"game"})

    def test_windows_plans_are_named_in_english(self):
        own = "11111111-2222-3333-4444-555555555555"
        copy = "22222222-2222-3333-4444-555555555555"
        found = {BAL: "Bilanciato", FAST: "Prestazioni elevate", own: "Mine", copy: "Prestazioni eccellenti",
                 "33333333-2222-3333-4444-555555555555": "Prestazioni elevate"}
        names = core.english_names(found, {"Prestazioni eccellenti": "Ultimate performance"})
        self.assertEqual(names[BAL], "Balanced")
        self.assertEqual(names[FAST], "High performance")
        self.assertEqual(names[own], "Mine")
        self.assertEqual(names[copy], "Ultimate performance")     # a copy that kept the original's name
        self.assertEqual(names["33333333-2222-3333-4444-555555555555"], "High performance")

    def _apps(self, win=(), run=(), inst=()):
        import pcopt_edit as ed
        saved = ed.window_apps, ed.running_apps, ed.installed_apps
        ed.window_apps, ed.running_apps, ed.installed_apps = (lambda: list(win)), (lambda: list(run)), \
            (lambda: list(inst))
        return saved

    def test_add_app_offers_running_and_installed_apps_and_any_name(self):
        import pcopt_edit as ed
        saved = self._apps(["notepad.exe"], ["notepad.exe", "steam.exe", "cubase14.exe"],
                           ["blender.exe", "steam.exe", "zoom.exe"] + [f"app{i:02}.exe" for i in range(40)])
        try:
            e = self.editor()
            e.sel["Profiles"] = e.order.index("game")
            e.key("n", "Profiles", {})
            items = e.picker[1]
            self.assertEqual(items[0], "notepad.exe" + ed.SEP + "window")
            self.assertIn("steam.exe" + ed.SEP + "running", items)
            self.assertNotIn("steam.exe" + ed.SEP + "installed", items)    # once, where it is most alive
            self.assertNotIn("cubase14.exe" + ed.SEP + "running", items)  # already the app of a profile ("cubase")
            e.view_h = 15
            out = self.render(e.picker_view(100))
            self.assertIn("more", out)                                     # a long list scrolls
            self.assertLess(out.count(".exe"), 15)
            for ch in "blen":
                e.key(ch, "Profiles", {})
            self.assertEqual([e.picker[1][j] for j in e.picker_shown()], ["blender.exe" + ed.SEP + "installed"])
            self.assertIn("blender.exe", e.key("enter", "Profiles", {})[1])
            self.assertIn("blender.exe", [x for r in e.draft["rules"] if r["profile"] == "game"
                                          for x in r.get("prefix", [])])
            e.key("n", "Profiles", {})
            for ch in "my game":
                e.key(ch, "Profiles", {})
            self.assertIn("no match: Enter adds my game", self.render(e.picker_view(100)))
            e.key("enter", "Profiles", {})
            self.assertIn("Saved", e.key("s", "Profiles", {})[1])
            cfg = core.load_config(core.CONFIG)
            self.assertIn("my game", [x for r in cfg["rules"] for x in r.get("prefix", [])])
            self.assertIn("game", core.match_profiles(cfg, {"my game.exe"}))
        finally:
            ed.window_apps, ed.running_apps, ed.installed_apps = saved

    def test_typing_finds_by_name_not_by_mark(self):
        saved = self._apps([], ["steam.exe"], ["zoom.exe", "vlc.exe"])
        try:
            e = self.editor()
            e.key("n", "Profiles", {})
            for ch in "st":                                                # "installed" has "st" in it too
                e.key(ch, "Profiles", {})
            self.assertEqual([e.picker[1][j].split()[0] for j in e.picker_shown()], ["steam.exe"])
            e.key("esc", "Profiles", {})
            e.key("esc", "Profiles", {})
            e.key("l", "Profiles", {})                                     # calm list: a toggle keeps the search
            for ch in "chr":
                e.key(ch, "Profiles", {})
            self.assertEqual(len(e.picker_shown()), 1)
            e.key("enter", "Profiles", {})
            self.assertEqual(e.picker_find, "chr")
            self.assertEqual([e.picker[1][j][2:] for j in e.picker_shown()], ["chrome.exe"])
        finally:
            import pcopt_edit as ed
            ed.window_apps, ed.running_apps, ed.installed_apps = saved

    def test_no_tailscale_no_tailscale_rows(self):
        import pcopt as ui
        import pcopt_health as hl
        cfg = core.load_config(EXAMPLE)
        out = self.render(ui.tab_overview(cfg, None, {}, 5.0, {"util": None, "mem": None, "memtot": None,
                                                              "temp": None}, (None, []), [], (None, "not installed"), 100))
        self.assertNotIn("Tailscale", out)

        class H:
            data, ts, at = {"whea": [], "bsod": [], "power": [], "gpu": [], "storage": [], "disks": []}, None, ""

            def findings(self):
                return hl.Health.findings(self)
        saved = hl.TAILSCALE
        hl.TAILSCALE = os.path.join(tempfile.gettempdir(), "no-such-dir", "tailscale.exe")
        try:
            self.assertNotIn("Tailscale", self.render(ui.tab_health(cfg, H(), [], {}, 100)))
        finally:
            hl.TAILSCALE = saved

    def test_key_hint_counts_the_profiles(self):
        import pcopt as ui
        import pcopt_edit as ed
        cfg = core.load_config(EXAMPLE)
        e = ed.Editor(cfg, sorted(cfg["profiles"], key=lambda p: -cfg["profiles"][p]["priority"]))
        self.assertIn(("1-3", "force a profile"), ui.footer_items("Overview", editor=e))
        self.assertIn(("1-3", "force a profile"), ui.footer_items("Profiles", editor=e))

    def test_sample_interval_of_any_profile_by_its_label(self):
        import pcopt_settings as cs
        cfg = core.load_config(EXAMPLE)
        self.assertFalse([f for f in cs.fields(cfg) if f[0][:2] == ("monitor", "interval_s_by_profile")])
        cfg["monitor"]["interval_s_by_profile"] = {"game": 5}
        f = [f for f in cs.fields(cfg) if f[0][:2] == ("monitor", "interval_s_by_profile")]
        self.assertEqual([(x[0], x[1]) for x in f], [(("monitor", "interval_s_by_profile", "game"),
                                                      "Monitor sample in Game")])
        self.assertEqual(cs.step(f[0][0], 5, 1), 10)
        self.assertEqual([x[1] for x in cs.fields(CFG) if x[0][:2] == ("monitor", "interval_s_by_profile")],
                         ["Monitor sample in Audio"])                      # the five-profile config: as before

    def test_esc_clears_the_search_then_closes(self):
        saved = self._apps(["a.exe"], [], ["b.exe"])
        try:
            e = self.editor()
            e.key("n", "Profiles", {})
            e.key("b", "Profiles", {})
            e.key("esc", "Profiles", {})
            self.assertIsNotNone(e.picker)
            self.assertEqual(e.picker_find, "")
            e.key("esc", "Profiles", {})
            self.assertIsNone(e.picker)
        finally:
            import pcopt_edit as ed
            ed.window_apps, ed.running_apps, ed.installed_apps = saved

    def test_the_real_app_sources_answer(self):
        import pcopt_edit as ed
        inst = ed.installed_apps()
        self.assertTrue(all(a.endswith(".exe") and "unins" not in a for a in inst))
        self.assertTrue(all(a.endswith(".exe") for a in ed.running_apps()))

    @staticmethod
    def render(body):
        import io
        from rich.console import Console
        out = io.StringIO()
        Console(file=out, width=100, color_system=None).print(body)
        return out.getvalue()
