"""CRASHOUT look: a few colours, each with one job, and the layout every tab is built with.
Colours
- FG text, DIM secondary text (units, times, column heads), FAINT lines and bar tracks;
- ACCENT only for "where you are": the active tab, the selected row, a value changed and not saved;
- OK / WARN / BAD only for state, always with a word next to the dot (colour is never the only signal);
- the profile colours only for profile names (none of them is a state colour).
Layout
- everything sits in one centred column, at most MAX_W wide (it shrinks with the window);
- a tab has ONE column grid (Cols, proportions): every section of the tab uses it, so columns line up from one
  section to the next and keep their proportions when the window is resized;
- a section is a title with a line to the right edge (an optional note, e.g. the time, at the end of the line),
  its rows right under it, two blank lines before the next section."""
from rich.console import Group
from rich.measure import Measurement
from rich.padding import Padding
from rich.segment import Segment
from rich.style import Style
from rich.table import Table
from rich.text import Text

FG, DIM, FAINT = "#ece6f5", "#9a8fae", "#4b3f5c"
ACCENT, INK = "#ffd23f", "#1a0e24"
OK, WARN, BAD = "#3ddc84", "#ffa62b", "#ff4b3e"
PROFILE = {"audio": "#e879f9", "game": "#f472b6", "ai": "#22d3ee", "normal": "#e2dcef", "server": "#7aa2ff"}
EXTRA = ["#a3e635", "#fb923c", "#c084fc", "#2dd4bf", "#facc15", "#f87171", "#60a5fa", "#e2dcef"]


def profile_color(p) -> str:
    """The profile's colour: fixed for the five built-in names, else picked from the name (same name, same colour)."""
    if p in PROFILE:
        return PROFILE[p]
    if not p:
        return FG
    return EXTRA[sum(map(ord, str(p))) % len(EXTRA)]
GAP = 3       # spaces between columns
MAX_W = 108   # widest the content column gets
SECTION_GAP = 2


def content_width(window_w: int) -> int:
    return max(40, min(window_w - 6, MAX_W))


class Title:
    """SECTION ──────────────────── note   (fills the width it is given)."""
    def __init__(self, title, note=""):
        self.title, self.note = title.upper(), note

    def __rich_console__(self, console, options):
        w = options.max_width
        note = f" {self.note}" if self.note else ""
        line = max(w - len(self.title) - len(note) - 1, 2)
        yield Segment(self.title, Style.parse(f"bold {FG}"))
        yield Segment(" " + "─" * line, Style.parse(FAINT))
        if note:
            yield Segment(note, Style.parse(DIM))
        yield Segment.line()


def section(title, body, note=""):
    return Padding(Group(Title(title, note), body), (0, 0, SECTION_GAP, 0))


class Cols:
    """The column grid of a tab: proportions turned into widths for the current content width.
    table(justify..., span=[...]) makes a table on it; span merges neighbouring columns (e.g. [2, 3] = a label over
    the first two grid columns and a value over the other three)."""
    def __init__(self, width, ratios, mins=None):
        tot = sum(ratios)
        mins = mins or [GAP + 3] * len(ratios)
        self.w = [max(int(width * r / tot), m) for r, m in zip(ratios, mins)]
        while sum(self.w) > width:  # narrow window: take from the columns with the most room above their minimum
            i = max(range(len(self.w)), key=lambda k: self.w[k] - mins[k])
            if self.w[i] <= mins[i]:
                break
            self.w[i] -= 1
        self.w[-1] += max(width - sum(self.w), 0)
        self.width = width

    def span_width(self, start, n):
        return sum(self.w[start:start + n])

    def table(self, *justify, head=None, span=None):
        span = span or [1] * len(self.w)
        widths, i = [], 0
        for s in span:
            widths.append(sum(self.w[i:i + s]))
            i += s
        t = Table(box=None, padding=(0, GAP, 0, 0), show_header=bool(head), header_style=DIM, show_edge=False,
                  pad_edge=False, expand=False)
        last = len(widths) - 1
        for k, (wd, j) in enumerate(zip(widths, justify)):
            t.add_column(head[k] if head else "", justify=j, width=max(wd - GAP, 1), no_wrap=k != last,
                         overflow="fold" if k == last else "ellipsis")
        return t


PAIR_MIN = 90  # narrower than this, side-by-side panels stack


def half(cw):
    """Width of one of two side-by-side panels (or the full width when they stack)."""
    return (cw - 4) // 2 if cw >= PAIR_MIN else cw


def pair(left, right, cw):
    """Two panels side by side with a gap between them; stacked when the window is narrow."""
    if cw < PAIR_MIN:
        return Group(left, right)
    t = Table(box=None, padding=0, show_header=False, show_edge=False, pad_edge=False)
    t.add_column(width=half(cw))
    t.add_column(width=4)
    t.add_column(width=cw - half(cw) - 4)
    t.add_row(left, "", right)
    return t


class Bar:
    """A bar as wide as its column: thick fill in the state colour, thin track (readable without colour)."""
    def __init__(self, pct, color=None):
        self.pct, self.color = max(0.0, min(pct, 100.0)), color or level(pct)

    def __rich_console__(self, console, options):
        w = max(options.max_width, 4)
        n = round(self.pct / 100 * w)
        yield Segment("━" * n, Style.parse(self.color))
        yield Segment("─" * (w - n), Style.parse(FAINT))

    def __rich_measure__(self, console, options):
        return Measurement(4, options.max_width)


def level(pct, warn=60, crit=85):
    return OK if pct < warn else WARN if pct < crit else BAD


def dot(state):
    """● in the colour of a state: True ok, False bad, None warning."""
    return Text("●", style={True: OK, False: BAD, None: WARN}[state])


def lit(state, label):
    """● label: the state dot glued to what it is about."""
    return dot(state) + Text(" " + str(label), style=FG)


def state_text(state, text):
    return Text(text, style={True: DIM, False: BAD, None: WARN}[state])


def dim(s):
    return Text(str(s), style=DIM)


def segments(options, active):
    """A switch: every option visible, the current one lit (like the tabs, quieter)."""
    t = Text()
    for i, o in enumerate(options):
        if i:
            t.append(" ")
        t.append(f" {o} ", style=f"bold {INK} on {DIM}" if o == active else DIM)
    return t


def _keys(group):
    t = Text()
    for i, (k, what) in enumerate(group):
        if i:
            t.append(" " * GAP)
        t.append(k, style=f"bold {FG}")
        t.append(" " + what, style=DIM)
    return t


KEY_GAP = 5  # spaces between two columns of keys


def keys_grid(items, width):
    """[(key, what it does)] in a grid of equal columns: every key in a column of its own, every description
    starting at the same place, filled top to bottom (so the keys read in their order), as many columns as fit and
    the rows balanced. None is an empty cell: it ends a column early so the next group starts a new one."""
    keys = [x for x in items if x]
    if not keys:
        return Text("")
    kw = max(len(k) for k, _ in keys)
    dw = max(len(w) for _, w in keys)
    cols = max(1, min(len(items), (width + KEY_GAP) // (kw + 1 + dw + KEY_GAP)))
    rows = -(-len(items) // cols)
    cols = -(-len(items) // rows)
    grid = [[items[c * rows + r] if c * rows + r < len(items) and items[c * rows + r] else ("", "")
             for r in range(rows)] for c in range(cols)]
    t = Table(box=None, padding=0, show_header=False, show_edge=False, pad_edge=False)
    for c, col in enumerate(grid):  # each column as wide as its own keys and descriptions
        t.add_column(width=max(len(k) for k, _ in col) + 1, no_wrap=True)
        t.add_column(width=max(len(w) for _, w in col) + (KEY_GAP if c < cols - 1 else 0), no_wrap=True)
    for r in range(rows):
        cells = []
        for col in grid:
            k, w = col[r]
            cells += [Text(k, style=f"bold {FG}"), Text(w, style=DIM)]
        t.add_row(*cells)
    return t
