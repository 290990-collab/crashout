"""The AI tab: review of the current proposal (pcopt_proposal). Changes are grouped (a profile, signals, calm,
settings, suggestions, administrator actions); Space toggles the change or the whole group under the cursor, A
selects all or none, S applies the selected config changes in one save (validated, config.json.bak kept, logged
like every config edit), D discards the proposal, I takes one from the clipboard. A file named
crashout-proposal* in Downloads is picked up on its own. Each change shows its reason; a change that cannot be
applied with the current selection says why (tried on a copy, the same way S applies it)."""
import os

from rich.console import Group
from rich.text import Text

import pcopt_admin as adm
import pcopt_proposal as pr
import pcopt_settings as cs
import pcopt_theme as th

VISIBLE = 24  # rows of the list shown around the cursor (a proposal can have hundreds of changes)


class Review:
    def __init__(self, scan_folder=None):
        self.st = pr.load_state()
        self.cur = 0
        self.folder = scan_folder   # None: the Downloads folder
        self._cache = None          # (key, (config after, errors))
        self.undoing = None         # cursor in the list of applied administrator actions (Z), or None
        self.done_path = None       # admin_done.json (None: the monitor's)

    @property
    def p(self):
        return self.st.get("current")

    # ---- import ----
    def poll(self):
        """A new crashout-proposal* file in Downloads becomes the current proposal; returns a message or ""."""
        try:
            got = pr.scan(self.st, self.folder)
        except OSError:
            return ""
        if not got:
            return ""
        path, text = got
        try:
            p = pr.take(self.st, text, os.path.basename(path))
        except ValueError as e:
            pr.save_state(self.st)
            return f"{os.path.basename(path)} is not a CRASHOUT proposal: {e}"
        self.cur, self._cache = 0, None
        return f"New AI proposal from {os.path.basename(path)}: {len(p['changes'])} changes, see the AI tab"

    def paste(self, text):
        try:
            p = pr.take(self.st, text, "clipboard")
        except ValueError as e:
            return f"Clipboard: {e}"
        self.cur, self._cache = 0, None
        return f"AI proposal from the clipboard: {len(p['changes'])} changes"

    # ---- model ----
    def rows(self, cfg):
        """[("group", name, [indexes]) | ("item", index)], groups in the order they first appear."""
        groups, labels = {}, pr.new_labels(self.p["changes"])
        for i, c in enumerate(self.p["changes"]):
            groups.setdefault(pr.group_of(cfg, c, labels), []).append(i)
        out = []
        for g, idx in groups.items():
            out.append(("group", g, idx))
            out += [("item", i) for i in idx]
        return out

    def selectable(self, i):
        c = self.p["changes"][i]
        if c.get("op") == "admin":
            return adm.check(c) is None
        return c.get("op") in pr.APPLY_OPS

    def preview(self, saved):
        """(config after the selected changes, {index: why refused}), cached until the selection changes."""
        key = (id(saved), tuple(self.p["selected"]))
        if not self._cache or self._cache[0] != key:
            self._cache = (key, pr.apply(saved, self.p["changes"], self.p["selected"]))
        return self._cache[1]

    # ---- administrator actions applied ----
    def undoable(self):
        return [e for e in adm.done(self.done_path) if e.get("status") == "done"]

    def admin_view(self):
        """The newest administrator actions the monitor handled, or the undo list (Z)."""
        if self.undoing is not None:
            items = self.undoable()
            lines = [Text(("▸ " if j == self.undoing else "  ") + f"#{e['n']}  {e.get('ts', '')[5:16]}  ") +
                     Text(pr.clean(adm.describe(e["action"]))) + th.dim(f"   was {pr.clean(e.get('old'))}")
                     for j, e in enumerate(items[:VISIBLE])]
            return th.section("Undo an administrator action", Group(
                Text(""), th.dim("the previous value goes back after one Windows prompt"), Text(""), *lines))
        got = adm.done(self.done_path)[:8]
        if not got:
            return Text("")
        lines = []
        for e in got:
            st = str(e.get("status", ""))
            style = th.OK if st == "done" else th.DIM if st == "undone" else th.BAD
            lines.append(Text(f"#{e['n']}  {e.get('ts', '')[5:16]}  ") + Text(pr.clean(adm.describe(e["action"]))) +
                         Text("   " + pr.clean(st)[:100], style=style) +
                         (th.dim(f"   was {pr.clean(e.get('old'))}") if "old" in e else Text("")) +
                         (Text("   undo failed: " + pr.clean(e["undo_error"])[:80], style=th.BAD)
                          if e.get("undo_error") else Text("")))
        return th.section("Administrator actions", Group(*lines))

    # ---- view ----
    def view(self, saved, cw=100):
        if self.undoing is not None:
            return self.admin_view()
        if not self.p:
            return Group(self._empty(), self.admin_view())
        return Group(self._proposal(saved), self.admin_view())

    def _empty(self):
        return th.section("AI proposal", Group(
            Text("No proposal yet. How to get one:"), Text(""),
            Text("1. Report ▸ E saves the export (a Markdown file with your data and the instructions for the AI)."),
            Text("2. Give it to any AI assistant (claude.ai, ChatGPT...) and ask it to follow the file."),
            Text("3. Save its answer as crashout-proposal.json in Downloads: it shows up here by itself."),
            Text("   Or copy the answer (or just its JSON block) and press I here."), Text(""),
            th.dim("Nothing is applied until you select the changes and press S.")))

    def _proposal(self, saved):
        p, sel = self.p, self.p["selected"]
        _, errors = self.preview(saved)
        rows = self.rows(saved)
        self.cur = max(0, min(self.cur, len(rows) - 1))
        n_sel = sum(1 for i, s in enumerate(sel) if s and self.selectable(i))
        head = Text(f"from {p.get('source')} at {p.get('imported', '')[11:16]}   "
                    f"{len(p['changes'])} changes, {n_sel} selected", style=th.DIM)
        lines = [head]
        if p.get("summary"):
            lines.append(Text(p["summary"]))
        lines.append(Text(""))
        lo = max(0, min(self.cur - VISIBLE // 2, len(rows) - VISIBLE))
        if lo:
            lines.append(th.dim(f"   … {lo} rows above"))
        for j in range(lo, min(lo + VISIBLE, len(rows))):
            lines.append(self._row(rows[j], j == self.cur, errors))
        if lo + VISIBLE < len(rows):
            lines.append(th.dim(f"   … {len(rows) - lo - VISIBLE} rows below"))
        parts = [th.section("AI proposal", Group(*lines))]
        if rows[self.cur][0] == "item":  # a group has no detail: its count is on its row
            parts.append(self._detail(rows[self.cur], errors))
        return Group(*parts)

    def _mark(self, i):
        if not self.selectable(i):
            return "   "
        return "[x]" if self.p["selected"][i] else "[ ]"

    def _row(self, row, here, errors):
        arrow = Text()  # appended, not Text(style=...): a styled first part would colour the whole row
        arrow.append("▸ " if here else "  ", style=th.ACCENT)
        if row[0] == "group":
            idx = [i for i in row[2] if self.selectable(i)]
            on = sum(1 for i in idx if self.p["selected"][i])
            box = "   " if not idx else "[x]" if on == len(idx) else "[ ]" if not on else "[-]"
            note = (f"   {on} of {len(idx)}" if idx else
                    "   shown only, never applied" if row[1] == "Suggestions" else "   not applied")
            return arrow + Text(f"{box} {pr.clean(row[1])[:80]}", style=f"bold {th.FG}") + th.dim(note)
        i = row[1]
        c = self.p["changes"][i]
        t = arrow + Text(f"    {self._mark(i)} ") + Text(pr.describe(c)[:200])
        if i in errors:
            t += Text("   ✗ " + errors[i][:120], style=th.BAD)
        elif c.get("op") == "admin" and adm.check(c):
            t += Text("   ✗ " + adm.check(c), style=th.BAD)
        return t

    def _detail(self, row, errors):
        if row[0] == "group":
            return Text("")  # the group's count is on its row; Space for the whole group is with the keys
        i = row[1]
        c = self.p["changes"][i]
        out = [Text(pr.describe(c)), Text("")]
        out.append(Text("why: ") + Text(pr.clean(c.get("why") or "-")[:1000]))
        if i in errors:
            out.append(Text("not applicable now: " + errors[i], style=th.BAD))
        if c.get("op") == "note" and c.get("script"):
            out += [Text(""), th.dim("script (never run by CRASHOUT; read it before running it yourself):"),
                    Text(pr.clean(c["script"], keep_lines=True)[:4000])]
        if c.get("op") == "admin":
            out.append(th.dim("needs administrator rights: applied after one confirmation prompt"))
        return th.section("Selected change", Group(*out))

    # ---- keys ----
    def key(self, k, editor):
        """Handles a key of the AI tab; returns (consumed, message)."""
        if self.undoing is not None:
            items = self.undoable()
            if k in ("up", "down") and items:
                self.undoing = max(0, min(len(items) - 1, self.undoing + (1 if k == "down" else -1)))
            elif k == "enter" and items:
                e = items[self.undoing]
                self.undoing = None
                return True, adm.undo([e["n"]])
            elif k in ("esc", "z"):
                self.undoing = None
            return True, ""
        if k == "z":
            if not self.undoable():
                return True, "No administrator action to undo"
            self.undoing = 0
            return True, ""
        if k == "i":
            return True, self.paste(pr.clipboard_text())
        if not self.p:
            return False, ""
        rows = self.rows(editor.saved)
        sel = self.p["selected"]
        if k in ("up", "down"):
            self.cur = max(0, min(len(rows) - 1, self.cur + (1 if k == "down" else -1)))
            return True, ""
        if k in ("pgup", "pgdn"):
            self.cur = max(0, min(len(rows) - 1, self.cur + (VISIBLE if k == "pgdn" else -VISIBLE)))
            return True, ""
        if k == " ":
            row = rows[self.cur]
            idx = [i for i in (row[2] if row[0] == "group" else [row[1]]) if self.selectable(i)]
            if idx:
                val = not all(sel[i] for i in idx)
                for i in idx:
                    sel[i] = val
                pr.save_state(self.st)
            return True, ""
        if k == "a":
            idx = [i for i in range(len(sel)) if self.selectable(i)]
            val = not all(sel[i] for i in idx)
            for i in idx:
                sel[i] = val
            pr.save_state(self.st)
            return True, "All selected" if val else "None selected"
        if k == "d":
            pr.close(self.st, "discarded", changes=len(self.p["changes"]))
            self._cache = None
            return True, "Proposal discarded"
        if k == "s":
            return True, self.apply(editor)
        return False, ""

    def apply(self, editor):
        if editor.dirty:
            return "Save (S) or undo (U) your changes in Profiles / Settings first"
        editor.sync()
        if editor.outside:
            return "config.json changed outside the console: U in Profiles reloads it, then apply"
        ch, sel = self.p["changes"], self.p["selected"]
        admin = [c for i, c in enumerate(ch) if sel[i] and c.get("op") == "admin" and adm.check(c) is None]
        new, errors = pr.apply(editor.saved, ch, sel)
        done = sum(1 for i, c in enumerate(ch) if sel[i] and c.get("op") in pr.APPLY_OPS and i not in errors)
        if not done and not admin:
            return "Nothing to apply: select some changes (Space, A)"
        msg = []
        if admin:  # first: cancelled at the prompt = nothing applied at all, the proposal stays
            ok, m = adm.submit(admin)
            if not ok:
                return m
            msg.append(m)
        if done:
            err = cs.save(new)
            if err:
                return err
            editor._reload()
            editor.mtime = editor._mtime()
            msg.append(f"{done} changes saved")
        if errors:
            msg.append(f"{len(errors)} refused")
        pr.close(self.st, "applied", applied=done, refused=len(errors), admin=len(admin),
                 skipped=sum(1 for i in range(len(ch)) if not sel[i]))
        self._cache = None
        return ", ".join(msg) + " (previous config in config.json.bak)" if done else ", ".join(msg)

