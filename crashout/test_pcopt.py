import os
import shutil
import tempfile
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pcopt_core as core  # noqa: E402

CFG = core.load_config(os.path.join(core.HERE, "config.example.json"))  # fixed values, not the personal config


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
        return self.calm.Calmer(setter, audio, lambda profiles: self.sc)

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
        self.assertEqual(self.x.step(self.cfg, [(10, "bitwig studio.exe")], 0), [("bitwig studio.exe", "audio")])
        self.assertEqual(self.x.rules(), [{"profile": "audio", "prefix": ["bitwig studio.exe"]}])
        self.fg = (1, 11)
        self.assertEqual(self.x.step(self.cfg, [(11, "cubase14.exe")], 5), [])  # already in config

    def test_game_needs_fullscreen_and_gpu_twice(self):
        self.fg, self.full, self.gpu = (1, 20), True, {20: [60.0, 0.0, 1e9]}
        procs = [(20, "newgame.exe")]
        self.assertEqual(self.x.step(self.cfg, procs, 0), [])
        self.assertEqual(self.x.step(self.cfg, procs, 10), [("newgame.exe", "game")])
        self.full, self.fg = False, (1, 21)
        self.assertEqual(self.x.step(self.cfg, [(21, "other.exe")], 20), [])  # GPU busy but windowed

    def test_ai_from_gpu_compute_and_memory_then_never(self):
        self.gpu = {30: [97.0, 0.0, 8 * 2**30], 31: [50.0, 0.0, 1 * 2**30], 32: [90.0, 0.0, 6 * 2**30]}
        procs = [(30, "llm.exe"), (31, "small.exe"), (32, "windowedgame.exe")]
        self.windows = {32}
        self.x.step(self.cfg, procs, 0)
        self.assertEqual(self.x.step(self.cfg, procs, 10), [("llm.exe", "ai")])  # small: memory; game: a window
        cfg = dict(self.cfg, learn={"never": ["llm.exe"]})
        self.x.step(cfg, procs, 20)
        self.assertEqual(self.x.rules(), [])
        self.x.step(cfg, procs, 30)
        self.assertEqual(self.x.rules(), [])                                  # not learned again

    def test_learned_apps_count_only_while_in_use(self):
        self.x.apps = {"daw.exe": {"profile": "audio", "seen": 0}, "llm.exe": {"profile": "ai", "seen": 0}}
        procs = [(40, "daw.exe"), (41, "llm.exe")]
        self.assertEqual(self.x.active_rules(procs), [])                     # no window, no model loaded
        self.windows, self.x.g = {40}, {41: [0.0, 0.0, 4 * 2**30]}
        self.assertEqual(self.x.active_rules(procs), [{"profile": "ai", "prefix": ["llm.exe"]},
                                                      {"profile": "audio", "prefix": ["daw.exe"]}])
        self.assertEqual(len(self.x.rules()), 2)                              # all of them, for "never calm"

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
