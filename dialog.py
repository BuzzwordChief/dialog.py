"""
dialog.py — Whiptail/dialog-style TUI library.

Single file. Pure standard library. Python 3.9+. Cross-platform: works on
Unix terminals (xterm, gnome-terminal, iTerm, Terminal.app, ...) and on
Windows 10+ console (cmd.exe, PowerShell, Windows Terminal). Does NOT use
curses/ncurses and does NOT depend on anything from PyPI.

The API mirrors classic dialog(1) / whiptail(1) widgets, but as plain
Python functions returning the user's answer (or ``None`` on cancel).

Quick start
-----------

    import dialog as d

    if d.yesno("Run setup?"):
        name  = d.inputbox("Your name?", default="anon")
        pw    = d.passwordbox("Password?")
        env   = d.menu("Environment:", [
            ("dev",  "Development"),
            ("stg",  "Staging"),
            ("prod", "Production"),
        ])
        feats = d.checklist("Optional features:", [
            ("logs",  "Verbose logs",   False),
            ("cache", "On-disk cache",  True),
        ])
        with d.gauge("Installing...") as g:
            for i in range(101):
                g.update(i, f"Step {i}/100")
        d.msgbox(f"Hi {name} — env={env}, features={feats}")

Return values
-------------

* ``msgbox``      → ``True`` (always; Esc/Ctrl-C raise ``KeyboardInterrupt``).
* ``yesno``       → ``True``/``False``; ``None`` if Esc.
* ``inputbox``    → ``str``; ``None`` if Esc/Cancel.
* ``passwordbox`` → ``str``; ``None`` if Esc/Cancel.
* ``menu``        → key of selected item; ``None`` if Esc/Cancel.
* ``radiolist``   → key of selected item; ``None`` if Esc/Cancel.
* ``checklist``   → list of selected keys; ``None`` if Esc/Cancel.
* ``gauge``       → context manager with ``.update(percent, text=None)``.

Theme tweaks: call ``dialog.theme(box=..., title=..., ...)`` with full
ANSI escape strings. See ``THEME`` for keys.
"""

from __future__ import annotations

import os
import sys
import textwrap
from typing import List, Optional, Sequence, Tuple, Union

__all__ = [
    "msgbox", "yesno", "inputbox", "passwordbox",
    "menu", "checklist", "radiolist", "gauge",
    "theme", "THEME",
]

IS_WINDOWS = os.name == "nt"

if IS_WINDOWS:
    import ctypes
    import msvcrt
else:
    import select
    import termios
    import tty


# ---------------------------------------------------------------------------
# Theme / colors
# ---------------------------------------------------------------------------

CSI = "\x1b["
RESET = CSI + "0m"

THEME = {
    "screen":     CSI + "44m" + CSI + "37m",      # blue bg / white fg (backdrop)
    "box":        CSI + "47m" + CSI + "30m",      # white bg / black fg (dialog)
    "title":      CSI + "47m" + CSI + "31;1m",    # red bold on white
    "shadow":     CSI + "40m",                    # plain black drop shadow
    "text":       CSI + "47m" + CSI + "30m",
    "field":      CSI + "46m" + CSI + "30m",      # cyan input field
    "field_off":  CSI + "47m" + CSI + "30m",      # field while not focused
    "btn":        CSI + "47m" + CSI + "30m",
    "btn_on":     CSI + "41m" + CSI + "37;1m",    # red bg, bold white = active
    "item":       CSI + "47m" + CSI + "30m",
    "item_on":    CSI + "44m" + CSI + "37;1m",    # blue bg = highlighted item
    "tag":        CSI + "47m" + CSI + "31;1m",
    "tag_on":     CSI + "44m" + CSI + "33;1m",
    "bar_done":   CSI + "44m" + CSI + "37;1m",
    "bar_todo":   CSI + "47m" + CSI + "30m",
    "hint":       CSI + "44m" + CSI + "37;1m",    # bold white on blue
    "buddy":      CSI + "43m" + CSI + "30m",      # yellow bg / black fg
    "buddy_title":CSI + "43m" + CSI + "31;1m",    # red bold on yellow
    "mascot":     CSI + "43m" + CSI + "34;1m",    # bold blue on yellow
}


HINT_MSGBOX  = "Enter: OK   Esc: cancel   ?/F1: help"
HINT_YESNO   = "Tab / ← →: switch   Enter: confirm   Esc: cancel   ?/F1: help"
HINT_INPUT   = "Tab: switch   Enter: confirm   Esc: cancel   F1: help"
HINT_MENU    = ("↑ ↓: move   Enter: pick   Esc: cancel   ?/F1: help")
HINT_RADIO   = ("↑ ↓: move   Space: select   Tab: switch   "
                "Enter: confirm   ?/F1: help")
HINT_CHECK   = ("↑ ↓: move   Space: toggle   Tab: switch   "
                "Enter: confirm   ?/F1: help")


# Per-widget default help text shown by the buddy when no custom help arg is
# provided. Keep these short; they appear next to the mascot.

DEFAULT_HELP = {
    "msgbox":  ("This is a message box. Read the text above, then press "
                "Enter (or activate OK) to dismiss it. Esc also closes it."),
    "yesno":   ("Pick Yes or No. Use Tab or the arrow keys to switch "
                "between buttons, then Enter to confirm. Esc cancels."),
    "input":   ("Type your answer in the highlighted field. Tab moves focus "
                "between the field and the OK / Cancel buttons. Pressing "
                "Enter from inside the field jumps to OK."),
    "password":("Type your password — characters are hidden with *. Tab "
                "moves to the OK / Cancel buttons. Enter from the field "
                "advances to OK."),
    "menu":    ("Pick one item from the list. Use ↑ / ↓ to move (or type "
                "the first letter of an item's tag to jump). Enter picks. "
                "The Cancel row at the bottom aborts."),
    "radio":   ("Choose exactly one option. ↑ / ↓ move the cursor, Space "
                "selects, Tab moves to the buttons, Enter on OK confirms."),
    "check":   ("Toggle one or more options. ↑ / ↓ move the cursor, Space "
                "flips each entry on/off, Tab moves to the buttons, Enter "
                "on OK confirms."),
}


def theme(**kwargs) -> None:
    """Update one or more THEME entries with full ANSI escape strings."""
    THEME.update(kwargs)


# ---------------------------------------------------------------------------
# Terminal IO primitives
# ---------------------------------------------------------------------------

def _term_size() -> Tuple[int, int]:
    try:
        sz = os.get_terminal_size()
        return sz.lines, sz.columns
    except OSError:
        return 24, 80


def _enable_vt_windows() -> None:
    """Enable virtual-terminal processing on the Windows console."""
    kernel32 = ctypes.windll.kernel32
    ENABLE_VT = 0x0004
    ENABLE_PROCESSED_OUTPUT = 0x0001
    for handle_id in (-11, -12):  # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
        h = kernel32.GetStdHandle(handle_id)
        mode = ctypes.c_ulong()
        if kernel32.GetConsoleMode(h, ctypes.byref(mode)):
            kernel32.SetConsoleMode(h, mode.value | ENABLE_VT | ENABLE_PROCESSED_OUTPUT)


class _RawTerminal:
    """Context manager: raw input + alt screen buffer + hidden cursor."""

    def __init__(self) -> None:
        self._old = None
        self._fd = None

    def __enter__(self) -> "_RawTerminal":
        if IS_WINDOWS:
            _enable_vt_windows()
        else:
            self._fd = sys.stdin.fileno()
            self._old = termios.tcgetattr(self._fd)
            tty.setcbreak(self._fd)
        sys.stdout.write(CSI + "?1049h")  # alt-screen
        sys.stdout.write(CSI + "?25l")    # hide cursor
        sys.stdout.flush()
        return self

    def __exit__(self, *exc) -> None:
        sys.stdout.write(RESET)
        sys.stdout.write(CSI + "?25h")    # show cursor
        sys.stdout.write(CSI + "?1049l")  # leave alt-screen
        sys.stdout.flush()
        if self._old is not None:
            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._old)


# Symbolic keys returned by _read_key().
KEY_UP = "up";          KEY_DOWN = "down"
KEY_LEFT = "left";      KEY_RIGHT = "right"
KEY_ENTER = "enter";    KEY_ESC = "esc"
KEY_TAB = "tab";        KEY_STAB = "shift_tab"
KEY_SPACE = "space";    KEY_BACKSPACE = "backspace"
KEY_DELETE = "delete";  KEY_HOME = "home";  KEY_END = "end"
KEY_PGUP = "pgup";      KEY_PGDN = "pgdn"
KEY_F1 = "f1"


_ESC_SEQ = {
    "[A": KEY_UP, "[B": KEY_DOWN, "[C": KEY_RIGHT, "[D": KEY_LEFT,
    "[H": KEY_HOME, "[F": KEY_END, "[Z": KEY_STAB,
    "OA": KEY_UP, "OB": KEY_DOWN, "OC": KEY_RIGHT, "OD": KEY_LEFT,
    "OH": KEY_HOME, "OF": KEY_END,
    "[1~": KEY_HOME, "[4~": KEY_END,
    "[3~": KEY_DELETE, "[5~": KEY_PGUP, "[6~": KEY_PGDN,
    "[7~": KEY_HOME, "[8~": KEY_END,
    "OP": KEY_F1, "[11~": KEY_F1, "[[A": KEY_F1,
}


def _read_key_unix() -> str:
    # Bypass sys.stdin's TextIO buffer: it would swallow the rest of an
    # escape sequence (e.g. "[D") on the same read as ESC, leaving select()
    # to wrongly report "no more bytes" and us to mis-report KEY_ESC.
    fd = sys.stdin.fileno()
    b = os.read(fd, 1)
    if not b:
        return ""
    if b == b"\x1b":
        r, _, _ = select.select([fd], [], [], 0.05)
        if not r:
            return KEY_ESC
        more = os.read(fd, 32)
        seq = more.decode("utf-8", errors="replace")
        return _ESC_SEQ.get(seq, "")
    first = b[0]
    if first < 0x80:
        ch = chr(first)
    else:
        if first & 0xE0 == 0xC0:
            n = 1
        elif first & 0xF0 == 0xE0:
            n = 2
        elif first & 0xF8 == 0xF0:
            n = 3
        else:
            return ""
        try:
            ch = (b + os.read(fd, n)).decode("utf-8")
        except UnicodeDecodeError:
            return ""
    if ch in ("\r", "\n"):
        return KEY_ENTER
    if ch in ("\x7f", "\x08"):
        return KEY_BACKSPACE
    if ch == "\t":
        return KEY_TAB
    if ch == " ":
        return KEY_SPACE
    if ch == "\x03":
        raise KeyboardInterrupt
    if ord(ch) < 32:
        return ""
    return ch


_WIN_SPECIAL = {
    "H": KEY_UP, "P": KEY_DOWN, "K": KEY_LEFT, "M": KEY_RIGHT,
    "G": KEY_HOME, "O": KEY_END, "I": KEY_PGUP, "Q": KEY_PGDN,
    "S": KEY_DELETE, ";": KEY_F1,
}


def _read_key_win() -> str:
    ch = msvcrt.getwch()
    if ch in ("\x00", "\xe0"):
        ch2 = msvcrt.getwch()
        return _WIN_SPECIAL.get(ch2, "")
    if ch == "\r":
        return KEY_ENTER
    if ch == "\x1b":
        return KEY_ESC
    if ch == "\x08":
        return KEY_BACKSPACE
    if ch == "\t":
        return KEY_TAB
    if ch == " ":
        return KEY_SPACE
    if ch == "\x03":
        raise KeyboardInterrupt
    if ord(ch) < 32:
        return ""
    return ch


def _read_key() -> str:
    return _read_key_win() if IS_WINDOWS else _read_key_unix()


# ---------------------------------------------------------------------------
# Drawing primitives
# ---------------------------------------------------------------------------

def _move(row: int, col: int) -> str:
    return f"{CSI}{row};{col}H"


def _puts(s: str) -> None:
    sys.stdout.write(s)


def _flush() -> None:
    sys.stdout.flush()


def _fill_screen() -> None:
    rows, cols = _term_size()
    blank = " " * cols
    parts = [THEME["screen"]]
    for r in range(1, rows + 1):
        parts.append(_move(r, 1))
        parts.append(blank)
    parts.append(RESET)
    _puts("".join(parts))


def _draw_hint(text: str) -> None:
    """Render a one-line keybinding hint on the bottom row of the screen."""
    rows, cols = _term_size()
    if len(text) > cols - 2:
        text = text[: cols - 2]
    pad = max(0, (cols - len(text)) // 2)
    line = " " * pad + text
    line = line + " " * max(0, cols - len(line))
    line = line[:cols]
    _puts(_move(rows, 1) + THEME["hint"] + line + RESET)


def _draw_box(top: int, left: int, height: int, width: int,
              title: Optional[str] = None,
              footer: Optional[str] = None) -> None:
    style = THEME["box"]
    out = [style]
    horiz = "─" * (width - 2)
    out.append(_move(top, left) + "┌" + horiz + "┐")
    blank = " " * (width - 2)
    for r in range(1, height - 1):
        out.append(_move(top + r, left) + "│" + blank + "│")
    out.append(_move(top + height - 1, left) + "└" + horiz + "┘")

    if title:
        t = " " + title.strip() + " "
        if len(t) > width - 4:
            t = t[: width - 4]
        tl = left + (width - len(t)) // 2
        out.append(_move(top, tl) + THEME["title"] + t + style)
    if footer:
        f = " " + footer.strip() + " "
        if len(f) > width - 4:
            f = f[: width - 4]
        fl = left + (width - len(f)) // 2
        out.append(_move(top + height - 1, fl) + style + f)

    rows, cols = _term_size()
    shadow = THEME["shadow"]
    if top + height <= rows:
        out.append(_move(top + height, left + 1) + shadow + (" " * width))
    for r in range(1, height + 1):
        if left + width <= cols:
            out.append(_move(top + r, left + width) + shadow + " ")
    out.append(RESET)
    _puts("".join(out))


def _wrap(text: str, width: int) -> List[str]:
    out: List[str] = []
    for para in text.split("\n"):
        if not para:
            out.append("")
        else:
            wrapped = textwrap.wrap(para, width=width) or [""]
            out.extend(wrapped)
    return out


def _draw_text(top: int, left: int, width: int, lines: Sequence[str]) -> None:
    style = THEME["text"]
    parts = [style]
    for i, ln in enumerate(lines):
        s = ln[:width]
        parts.append(_move(top + i, left) + s + " " * (width - len(s)))
    parts.append(RESET)
    _puts("".join(parts))


def _draw_buttons(row: int, left: int, total_width: int,
                  labels: Sequence[str], focus: int) -> None:
    rendered = [f"< {b} >" for b in labels]
    sep = 3
    total = sum(len(b) for b in rendered) + sep * (len(rendered) - 1)
    x = left + max(0, (total_width - total) // 2)
    parts = []
    for i, b in enumerate(rendered):
        st = THEME["btn_on"] if i == focus else THEME["btn"]
        parts.append(_move(row, x) + st + b)
        x += len(b) + sep
    parts.append(RESET)
    _puts("".join(parts))


def _layout(text_lines: Sequence[str],
            extra_rows: int,
            want_width: Optional[int],
            want_height: Optional[int],
            min_width: int = 40) -> Tuple[int, int, int, int]:
    rows, cols = _term_size()
    max_w = max(min_width, cols - 4)
    max_h = max(7, rows - 2)
    if want_width is None:
        content_w = max((len(l) for l in text_lines), default=0)
        want_width = max(min_width, content_w + 6)
    want_width = min(want_width, max_w)
    if want_height is None:
        # 2 borders + 1 top pad + len(text) + 1 pad + extra_rows + 1 button row + 1 pad
        want_height = 2 + 1 + len(text_lines) + 1 + extra_rows + 1 + 1
    want_height = min(want_height, max_h)
    top = max(1, (rows - want_height) // 2 + 1)
    left = max(1, (cols - want_width) // 2 + 1)
    return top, left, want_height, want_width


# ---------------------------------------------------------------------------
# Buddy (Clippy-style help mascot)
# ---------------------------------------------------------------------------

MASCOT = [
    "  ___  ",
    " /o o\\ ",
    " \\ v / ",
    "  \\_/  ",
]


def _pick_buddy_pos(rows: int, cols: int, bh: int, bw: int,
                    dt: int, dl: int, dh: int, dw: int) -> Tuple[int, int]:
    """Try the four screen corners; return the first one that doesn't collide
    with the dialog rect. Falls back to top-right (overlay) if nothing fits."""
    candidates = [
        (2, max(1, cols - bw)),
        (2, 1),
        (max(1, rows - bh - 1), max(1, cols - bw)),
        (max(1, rows - bh - 1), 1),
    ]
    for t, l in candidates:
        if t < 1 or l < 1 or t + bh > rows or l + bw > cols:
            continue
        if (t + bh <= dt or t >= dt + dh
                or l + bw <= dl or l >= dl + dw):
            return t, l
    return candidates[0]


def _draw_buddy(widget_help: str, item_help: Optional[str],
                dlg_top: int, dlg_left: int,
                dlg_h: int, dlg_w: int) -> None:
    """Render the help bubble. Combines per-item help (if any) with the
    widget-level explanation, beside an ASCII mascot."""
    rows, cols = _term_size()
    body = "\n\n".join(p for p in (item_help, widget_help) if p) \
        or "(no help available)"

    mascot_w = max(len(m) for m in MASCOT)
    bw = min(max(32, mascot_w + 28), cols - 2)
    text_w = bw - mascot_w - 5     # 2 borders + mascot + gap + right pad
    show_mascot = text_w >= 14
    if not show_mascot:
        text_w = bw - 4
    lines = _wrap(body, text_w)
    bh = min(rows - 2, max(len(MASCOT) + 2, len(lines) + 2))

    btop, bleft = _pick_buddy_pos(rows, cols, bh, bw,
                                  dlg_top, dlg_left, dlg_h, dlg_w)

    style = THEME["buddy"]
    title_style = THEME["buddy_title"]
    horiz = "─" * (bw - 2)
    blank = " " * (bw - 2)
    parts = [style, _move(btop, bleft) + "┌" + horiz + "┐"]
    for r in range(1, bh - 1):
        parts.append(_move(btop + r, bleft) + "│" + blank + "│")
    parts.append(_move(btop + bh - 1, bleft) + "└" + horiz + "┘")
    title = " Buddy says... "
    if len(title) <= bw - 4:
        tl = bleft + (bw - len(title)) // 2
        parts.append(_move(btop, tl) + title_style + title + style)
    parts.append(RESET)
    _puts("".join(parts))

    text_left = bleft + 2
    if show_mascot:
        mascot_style = THEME["mascot"]
        for i, ml in enumerate(MASCOT):
            if i + 1 >= bh - 1:
                break
            _puts(_move(btop + 1 + i, bleft + 2) + mascot_style + ml + RESET)
        text_left = bleft + 2 + mascot_w + 1

    parts = [style]
    for i, ln in enumerate(lines):
        if i + 1 >= bh - 1:
            break
        s = ln[:text_w]
        parts.append(_move(btop + 1 + i, text_left)
                     + s + " " * (text_w - len(s)))
    parts.append(RESET)
    _puts("".join(parts))


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

ItemLike = Union[str, Tuple[str, str], Tuple[str, str, bool]]


def _normalize_items(items: Sequence[ItemLike], default_check: bool = False
                     ) -> List[Tuple[str, str, bool]]:
    out: List[Tuple[str, str, bool]] = []
    for it in items:
        if isinstance(it, str):
            out.append((it, it, default_check))
        elif len(it) == 2:
            k, lab = it  # type: ignore[misc]
            out.append((str(k), str(lab), default_check))
        else:
            k, lab, on = it  # type: ignore[misc]
            out.append((str(k), str(lab), bool(on)))
    return out


def _btn_accel(key: str, labels: Sequence[str]) -> Optional[int]:
    if len(key) != 1:
        return None
    k = key.lower()
    for i, lab in enumerate(labels):
        if lab and lab[0].lower() == k:
            return i
    return None


# ---------------------------------------------------------------------------
# Widget: simple message / yesno
# ---------------------------------------------------------------------------

def _run_buttons(text: str, title: str,
                 buttons: Sequence[str],
                 focus: int,
                 height: Optional[int],
                 width: Optional[int],
                 hint: str = HINT_MSGBOX,
                 buddy_help: Optional[str] = None) -> Optional[int]:
    cur = focus
    buddy_on = False
    with _RawTerminal():
        while True:
            rows, cols = _term_size()
            text_w = (width or min(cols - 8, 70)) - 4
            lines = _wrap(text, text_w)
            top, left, h, w = _layout(lines, extra_rows=0,
                                      want_width=width, want_height=height)
            text_w = w - 4
            lines = _wrap(text, text_w)
            text_avail = h - 4

            _fill_screen()
            _draw_box(top, left, h, w, title=title)
            _draw_text(top + 1, left + 2, w - 4, lines[:text_avail])
            _draw_buttons(top + h - 2, left + 1, w - 2, buttons, cur)
            _draw_hint(hint)
            if buddy_on:
                _draw_buddy(buddy_help or "", None, top, left, h, w)
            _flush()

            k = _read_key()
            if k == KEY_ESC:
                return None
            if k == "?" or k == KEY_F1:
                buddy_on = not buddy_on
                continue
            if k == KEY_ENTER or k == KEY_SPACE:
                return cur
            if k in (KEY_LEFT, KEY_STAB):
                cur = (cur - 1) % len(buttons)
            elif k in (KEY_RIGHT, KEY_TAB):
                cur = (cur + 1) % len(buttons)
            else:
                hit = _btn_accel(k, buttons)
                if hit is not None:
                    return hit


def msgbox(text: str, title: str = "Message",
           height: Optional[int] = None, width: Optional[int] = None,
           ok_label: str = "OK", help: Optional[str] = None) -> bool:
    """Display a message with a single OK button. Returns True.
    Press ?/F1 to toggle the help buddy."""
    res = _run_buttons(text, title, [ok_label], 0, height, width,
                       buddy_help=help or DEFAULT_HELP["msgbox"])
    if res is None:
        raise KeyboardInterrupt
    return True


def yesno(text: str, title: str = "Question",
          height: Optional[int] = None, width: Optional[int] = None,
          default_yes: bool = True,
          yes_label: str = "Yes", no_label: str = "No",
          help: Optional[str] = None) -> Optional[bool]:
    """Yes/No prompt. Returns True/False, or None if user pressed Esc.
    Press ?/F1 to toggle the help buddy."""
    focus = 0 if default_yes else 1
    res = _run_buttons(text, title, [yes_label, no_label], focus, height, width,
                       hint=HINT_YESNO,
                       buddy_help=help or DEFAULT_HELP["yesno"])
    if res is None:
        return None
    return res == 0


# ---------------------------------------------------------------------------
# Widget: input box (also powers passwordbox)
# ---------------------------------------------------------------------------

def _run_input(text: str, title: str, default: str,
               height: Optional[int], width: Optional[int],
               password: bool,
               buddy_help: Optional[str] = None) -> Optional[str]:
    value = list(default)
    cursor = len(value)
    scroll = 0
    focus = 0  # 0=field, 1=OK, 2=Cancel
    buttons = ("OK", "Cancel")
    buddy_on = False

    with _RawTerminal():
        while True:
            rows, cols = _term_size()
            est_w = width or min(cols - 8, max(50, len(default) + 12))
            lines = _wrap(text, est_w - 4)
            top, left, h, w = _layout(lines, extra_rows=2,
                                      want_width=width, want_height=height,
                                      min_width=50)
            field_row = top + 1 + len(lines) + 1
            if field_row > top + h - 3:
                field_row = top + h - 3
            field_col = left + 3
            field_w = w - 6

            if cursor - scroll >= field_w:
                scroll = cursor - field_w + 1
            elif cursor < scroll:
                scroll = max(0, cursor)

            visible = "".join(value)[scroll:scroll + field_w]
            shown = ("*" * len(visible)) if password else visible
            shown = shown + " " * (field_w - len(shown))
            field_style = THEME["field"] if focus == 0 else THEME["field_off"]

            _fill_screen()
            _draw_box(top, left, h, w, title=title)
            _draw_text(top + 1, left + 2, w - 4, lines[:field_row - top - 2])
            _puts(_move(field_row, field_col) + field_style + shown + RESET)
            _draw_buttons(top + h - 2, left + 1, w - 2, buttons,
                          -1 if focus == 0 else focus - 1)

            _draw_hint(HINT_INPUT)
            if buddy_on:
                _draw_buddy(buddy_help or "", None, top, left, h, w)
            if focus == 0 and not buddy_on:
                _puts(_move(field_row, field_col + (cursor - scroll)))
                _puts(CSI + "?25h")
            else:
                _puts(CSI + "?25l")
            _flush()

            k = _read_key()
            if k == KEY_ESC:
                return None
            if k == KEY_F1:
                buddy_on = not buddy_on; continue
            if k == KEY_TAB:
                focus = (focus + 1) % 3; continue
            if k == KEY_STAB:
                focus = (focus - 1) % 3; continue
            if focus == 0:
                # Field has focus: Enter/Space act on the field, not the dialog.
                if k == KEY_ENTER:
                    focus = 1                       # advance to OK
                elif k == KEY_SPACE:
                    value.insert(cursor, " "); cursor += 1
                elif k == KEY_BACKSPACE and cursor > 0:
                    del value[cursor - 1]; cursor -= 1
                elif k == KEY_DELETE and cursor < len(value):
                    del value[cursor]
                elif k == KEY_LEFT:
                    if cursor > 0:
                        cursor -= 1
                    else:
                        focus = 2  # wrap left out of field to last button
                elif k == KEY_RIGHT:
                    if cursor < len(value):
                        cursor += 1
                    else:
                        focus = 1
                elif k == KEY_HOME:
                    cursor = 0
                elif k == KEY_END:
                    cursor = len(value)
                elif k == KEY_DOWN:
                    focus = 1
                elif k == KEY_UP:
                    pass
                elif len(k) == 1 and k.isprintable():
                    value.insert(cursor, k); cursor += 1
            else:
                # Button has focus: Enter and Space both activate it.
                if k == KEY_ENTER or k == KEY_SPACE:
                    if focus == 1:
                        return "".join(value)
                    return None
                elif k == KEY_LEFT:
                    focus = max(1, focus - 1)
                elif k == KEY_RIGHT:
                    focus = min(2, focus + 1)
                elif k == KEY_UP:
                    focus = 0
                else:
                    hit = _btn_accel(k, buttons)
                    if hit is not None:
                        if hit == 0:
                            return "".join(value)
                        return None


def inputbox(text: str, title: str = "Input", default: str = "",
             height: Optional[int] = None, width: Optional[int] = None,
             help: Optional[str] = None) -> Optional[str]:
    """Prompt the user for a single line of text. F1 toggles the help buddy
    (``?`` is reserved as a typeable character inside the field)."""
    return _run_input(text, title, default, height, width, password=False,
                      buddy_help=help or DEFAULT_HELP["input"])


def passwordbox(text: str, title: str = "Password", default: str = "",
                height: Optional[int] = None, width: Optional[int] = None,
                help: Optional[str] = None) -> Optional[str]:
    """Like ``inputbox`` but masks characters with ``*``. F1 toggles buddy."""
    return _run_input(text, title, default, height, width, password=True,
                      buddy_help=help or DEFAULT_HELP["password"])


# ---------------------------------------------------------------------------
# Widget: menu / radiolist / checklist
# ---------------------------------------------------------------------------

def _run_menu(text: str, title: str,
              items: List[Tuple[str, str, bool]],
              default_key: Optional[str],
              cancel_label: str,
              height: Optional[int], width: Optional[int],
              buddy_help: Optional[str] = None,
              item_help: Optional[dict] = None,
              ) -> Optional[str]:
    """Compact menu: no OK/Cancel buttons. The list itself is the only widget;
    a 'Cancel' row sits at the bottom, separated from the items by a blank."""
    if not items:
        raise ValueError("items must be non-empty")

    cancel_idx = len(items)            # virtual cursor index for Cancel row
    cursor = 0
    if default_key is not None:
        for i, (ikey, _, _) in enumerate(items):
            if ikey == default_key:
                cursor = i
                break
    scroll = 0

    key_w = max(len(ik) for ik, _, _ in items)
    lab_w = max(len(lab) for _, lab, _ in items)
    item_inner = key_w + 2 + lab_w
    min_inner = max(item_inner, len(cancel_label))
    item_help = item_help or {}
    buddy_on = False

    with _RawTerminal():
        while True:
            rows, cols = _term_size()
            est_w = width or min(cols - 8, max(min_inner + 6, 40))
            lines = _wrap(text, est_w - 4) if text else []
            text_block = len(lines) + (1 if lines else 0)   # text + 1-line gap
            # Vertical layout (top→bottom):
            #   borders(2) + top pad(1) + text_block + items + sep(1) + cancel(1) + bot pad(1)
            non_list = 2 + 1 + text_block + 1 + 1 + 1
            wanted_h = height or min(rows - 2, non_list + len(items))
            wanted_h = max(non_list + 1, min(wanted_h, rows - 2))
            list_h = min(len(items), wanted_h - non_list)
            list_h = max(1, list_h)
            actual_h = non_list + list_h
            w = max(min_inner + 6, min(est_w, cols - 4))
            top = max(1, (rows - actual_h) // 2 + 1)
            left = max(1, (cols - w) // 2 + 1)

            if cursor < cancel_idx:
                if cursor < scroll:
                    scroll = cursor
                elif cursor >= scroll + list_h:
                    scroll = cursor - list_h + 1
            scroll = max(0, min(scroll, max(0, len(items) - list_h)))

            _fill_screen()
            _draw_box(top, left, actual_h, w, title=title)
            text_top = top + 1
            if lines:
                _draw_text(text_top, left + 2, w - 4, lines)
            list_top = text_top + (text_block if lines else 0)
            list_left = left + 3
            list_w = w - 6

            parts = []
            for row in range(list_h):
                idx = scroll + row
                rowy = list_top + row
                if idx >= len(items):
                    parts.append(_move(rowy, list_left)
                                 + THEME["item"] + " " * list_w)
                    continue
                ik, ilab, _ = items[idx]
                line = f"{ik.ljust(key_w)}  {ilab}"
                line = line[:list_w]
                line = line + " " * (list_w - len(line))
                hl = (idx == cursor and cursor < cancel_idx)
                style = THEME["item_on"] if hl else THEME["item"]
                parts.append(_move(rowy, list_left) + style + line)
            parts.append(RESET)
            _puts("".join(parts))

            if scroll > 0:
                _puts(_move(list_top, left + w - 2) + THEME["box"] + "▲")
            if scroll + list_h < len(items):
                _puts(_move(list_top + list_h - 1, left + w - 2)
                      + THEME["box"] + "▼")

            sep_row = list_top + list_h
            _puts(_move(sep_row, list_left) + THEME["box"] + " " * list_w)
            cancel_row = sep_row + 1
            cline = cancel_label.center(list_w)[:list_w]
            cline = cline + " " * (list_w - len(cline))
            cstyle = THEME["item_on"] if cursor == cancel_idx else THEME["item"]
            _puts(_move(cancel_row, list_left) + cstyle + cline + RESET)
            _draw_hint(HINT_MENU)
            if buddy_on:
                if cursor == cancel_idx:
                    cur_help = ("Cancel and close the menu without picking "
                                "anything. Same as pressing Esc.")
                else:
                    ck = items[cursor][0]
                    cur_help = item_help.get(ck)
                _draw_buddy(buddy_help or "", cur_help,
                            top, left, actual_h, w)
            _flush()

            ev = _read_key()
            if ev == KEY_ESC:
                return None
            if ev == "?" or ev == KEY_F1:
                buddy_on = not buddy_on; continue
            if ev == KEY_UP:
                if cursor > 0:
                    cursor -= 1
            elif ev == KEY_DOWN:
                if cursor < cancel_idx:
                    cursor += 1
            elif ev == KEY_HOME:
                cursor = 0
            elif ev == KEY_END:
                cursor = cancel_idx
            elif ev == KEY_PGUP:
                cursor = max(0, cursor - list_h)
            elif ev == KEY_PGDN:
                cursor = min(cancel_idx, cursor + list_h)
            elif ev == KEY_TAB:
                cursor = cursor + 1 if cursor < cancel_idx else 0
            elif ev == KEY_STAB:
                cursor = cursor - 1 if cursor > 0 else cancel_idx
            elif ev in (KEY_ENTER, KEY_SPACE):
                if cursor == cancel_idx:
                    return None
                return items[cursor][0]
            elif len(ev) == 1 and ev.isprintable():
                # Tag shortcuts act immediately -- no extra Enter required.
                low = ev.lower()
                for ik, _, _ in items:
                    if ik[:1].lower() == low:
                        return ik


# kind: "radio" | "check"
def _run_list(text: str, title: str,
              items: List[Tuple[str, str, bool]],
              kind: str,
              default_key: Optional[str],
              height: Optional[int], width: Optional[int],
              buddy_help: Optional[str] = None,
              item_help: Optional[dict] = None,
              ) -> Union[None, str, List[str]]:
    if not items:
        raise ValueError("items must be non-empty")

    selected = [bool(on) for _, _, on in items]
    if kind == "radio":
        # Enforce single-selection invariant on the incoming state.
        if not any(selected):
            selected[0] = True
        on_idx = next(i for i, s in enumerate(selected) if s)
        for i in range(len(selected)):
            selected[i] = (i == on_idx)
    cursor = 0
    if default_key is not None:
        for i, (k, _, _) in enumerate(items):
            if k == default_key:
                cursor = i; break
    elif kind == "radio":
        cursor = next((i for i, s in enumerate(selected) if s), 0)

    scroll = 0
    focus = 0  # 0=list, 1=OK, 2=Cancel
    buttons = ("OK", "Cancel")
    item_help = item_help or {}
    buddy_on = False

    key_w = max(len(k) for k, _, _ in items)
    lab_w = max(len(lab) for _, lab, _ in items)
    item_w = 4 + key_w + 2 + lab_w   # 4 = "[X] " / "(*) "

    with _RawTerminal():
        while True:
            rows, cols = _term_size()
            est_w = width or min(cols - 8, max(item_w + 8, 50))
            lines = _wrap(text, est_w - 4)
            list_rows_wanted = min(len(items), max(3, rows - 12))
            top, left, h, w = _layout(lines,
                                      extra_rows=1 + list_rows_wanted,
                                      want_width=width, want_height=height,
                                      min_width=max(item_w + 8, 50))
            list_top = top + 1 + len(lines) + 1
            if list_top > top + h - 3:
                list_top = top + h - 3
            list_h = max(1, top + h - 2 - list_top)
            list_left = left + 3
            list_w = w - 6

            if cursor < scroll:
                scroll = cursor
            elif cursor >= scroll + list_h:
                scroll = cursor - list_h + 1

            _fill_screen()
            _draw_box(top, left, h, w, title=title)
            _draw_text(top + 1, left + 2, w - 4, lines[:list_top - top - 2])

            parts = []
            for row in range(list_h):
                idx = scroll + row
                rowy = list_top + row
                if idx >= len(items):
                    parts.append(_move(rowy, list_left)
                                 + THEME["item"] + " " * list_w)
                    continue
                k, lab, _ = items[idx]
                if kind == "check":
                    mark = "[X] " if selected[idx] else "[ ] "
                else:                          # radio
                    mark = "(*) " if selected[idx] else "( ) "
                tag = k.ljust(key_w)
                line = f"{mark}{tag}  {lab}"
                line = line[:list_w]
                line = line + " " * (list_w - len(line))
                if idx == cursor and focus == 0:
                    parts.append(_move(rowy, list_left) + THEME["item_on"] + line)
                else:
                    parts.append(_move(rowy, list_left) + THEME["item"] + line)
            parts.append(RESET)
            _puts("".join(parts))

            if scroll > 0:
                _puts(_move(list_top, left + w - 2) + THEME["box"] + "▲")
            if scroll + list_h < len(items):
                _puts(_move(list_top + list_h - 1, left + w - 2)
                      + THEME["box"] + "▼")

            _draw_buttons(top + h - 2, left + 1, w - 2, buttons,
                          -1 if focus == 0 else focus - 1)
            _draw_hint(HINT_CHECK if kind == "check" else HINT_RADIO)
            if buddy_on:
                cur_help = None
                if focus == 0 and 0 <= cursor < len(items):
                    cur_help = item_help.get(items[cursor][0])
                elif focus == 1:
                    cur_help = "Confirm your selection and close the dialog."
                elif focus == 2:
                    cur_help = "Discard the selection and close the dialog."
                _draw_buddy(buddy_help or "", cur_help, top, left, h, w)
            _flush()

            k = _read_key()
            if k == KEY_ESC:
                return None
            if k == "?" or k == KEY_F1:
                buddy_on = not buddy_on; continue
            if k == KEY_TAB:
                focus = (focus + 1) % 3; continue
            if k == KEY_STAB:
                focus = (focus - 1) % 3; continue
            if focus == 0:
                # List has focus: Enter advances focus, never submits.
                if k == KEY_ENTER:
                    focus = 1
                elif k == KEY_SPACE:
                    if kind == "check":
                        selected[cursor] = not selected[cursor]
                    else:                      # radio
                        for i in range(len(selected)):
                            selected[i] = (i == cursor)
                elif k == KEY_UP:
                    cursor = (cursor - 1) % len(items)
                elif k == KEY_DOWN:
                    cursor = (cursor + 1) % len(items)
                elif k == KEY_PGUP:
                    cursor = max(0, cursor - list_h)
                elif k == KEY_PGDN:
                    cursor = min(len(items) - 1, cursor + list_h)
                elif k == KEY_HOME:
                    cursor = 0
                elif k == KEY_END:
                    cursor = len(items) - 1
                elif len(k) == 1 and k.isprintable():
                    klow = k.lower()
                    for off in range(1, len(items) + 1):
                        i = (cursor + off) % len(items)
                        if items[i][0][:1].lower() == klow:
                            cursor = i; break
            else:
                # Button has focus: Enter and Space both activate it.
                if k == KEY_ENTER or k == KEY_SPACE:
                    if focus == 2:
                        return None
                    return _list_result(items, selected, kind)
                elif k == KEY_LEFT:
                    focus = max(1, focus - 1)
                elif k == KEY_RIGHT:
                    focus = min(2, focus + 1)
                elif k == KEY_UP:
                    focus = 0
                else:
                    hit = _btn_accel(k, buttons)
                    if hit is not None:
                        if hit == 1:
                            return None
                        return _list_result(items, selected, kind)


def _list_result(items, selected, kind):
    if kind == "check":
        return [items[i][0] for i, s in enumerate(selected) if s]
    # radio
    for i, s in enumerate(selected):
        if s:
            return items[i][0]
    return None


def menu(text: str, items: Sequence[ItemLike], title: str = "Menu",
         default: Optional[str] = None, cancel_label: str = "Cancel",
         height: Optional[int] = None, width: Optional[int] = None,
         help: Optional[str] = None,
         item_help: Optional[dict] = None,
         ) -> Optional[str]:
    """Compact single-choice list. ``items`` may be ``[key, ...]``, ``[(key,
    label), ...]``, or ``[(key, label, _), ...]``.  Returns the chosen key,
    or None if the user picks the inline Cancel row (or presses Esc).

    Menus have no separate OK/Cancel buttons -- the list itself is the only
    widget. A Cancel row appears at the bottom of the list separated by a
    blank line; navigate to it and press Enter to cancel.

    ``help`` overrides the buddy's widget-level explanation; ``item_help``
    is a ``{key: text}`` mapping shown when that item is highlighted. Press
    ``?`` or ``F1`` to toggle the buddy."""
    norm = _normalize_items(items)
    return _run_menu(text, title, norm, default, cancel_label, height, width,
                     buddy_help=help or DEFAULT_HELP["menu"],
                     item_help=item_help)


def radiolist(text: str, items: Sequence[ItemLike], title: str = "Select",
              default: Optional[str] = None,
              height: Optional[int] = None, width: Optional[int] = None,
              help: Optional[str] = None,
              item_help: Optional[dict] = None,
              ) -> Optional[str]:
    """Single-choice radio list. ``items`` accept ``(key, label, on)``.
    Returns the selected key, or None on cancel.

    ``help`` overrides the buddy text; ``item_help`` is ``{key: text}`` for
    per-option explanations. Press ``?`` or ``F1`` to toggle the buddy."""
    norm = _normalize_items(items)
    res = _run_list(text, title, norm, "radio", default, height, width,
                    buddy_help=help or DEFAULT_HELP["radio"],
                    item_help=item_help)
    return res  # type: ignore[return-value]


def checklist(text: str, items: Sequence[ItemLike], title: str = "Select",
              height: Optional[int] = None, width: Optional[int] = None,
              help: Optional[str] = None,
              item_help: Optional[dict] = None,
              ) -> Optional[List[str]]:
    """Multi-choice list. ``items`` accept ``(key, label, on)``.  Space
    toggles, Enter accepts. Returns list of selected keys, or None.

    ``help`` overrides the buddy text; ``item_help`` is ``{key: text}`` for
    per-option explanations. Press ``?`` or ``F1`` to toggle the buddy."""
    norm = _normalize_items(items)
    res = _run_list(text, title, norm, "check", None, height, width,
                    buddy_help=help or DEFAULT_HELP["check"],
                    item_help=item_help)
    return res  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Widget: gauge / progress bar
# ---------------------------------------------------------------------------

class gauge:
    """Progress bar context manager.

    Use as ``with gauge("Working...") as g: g.update(percent, text=...)``.
    """

    def __init__(self, text: str = "", title: str = "Progress",
                 percent: int = 0,
                 height: Optional[int] = None, width: Optional[int] = None):
        self._text = text
        self._title = title
        self._percent = max(0, min(100, percent))
        self._height = height
        self._width = width
        self._term = _RawTerminal()

    def __enter__(self) -> "gauge":
        self._term.__enter__()
        self._draw()
        return self

    def __exit__(self, *exc) -> None:
        self._term.__exit__(*exc)

    def update(self, percent: int, text: Optional[str] = None) -> None:
        self._percent = max(0, min(100, int(percent)))
        if text is not None:
            self._text = text
        self._draw()

    def _draw(self) -> None:
        rows, cols = _term_size()
        lines = _wrap(self._text, (self._width or min(cols - 8, 60)) - 4)
        top, left, h, w = _layout(lines, extra_rows=2,
                                  want_width=self._width,
                                  want_height=self._height,
                                  min_width=40)
        _fill_screen()
        _draw_box(top, left, h, w, title=self._title)
        _draw_text(top + 1, left + 2, w - 4, lines[: h - 5])
        bar_row = top + h - 3
        bar_left = left + 3
        bar_w = w - 6
        done = (self._percent * bar_w) // 100
        label = f" {self._percent:3d}% "
        bar_chars = list(" " * bar_w)
        # overlay percent label centered
        lstart = (bar_w - len(label)) // 2
        for i, c in enumerate(label):
            if 0 <= lstart + i < bar_w:
                bar_chars[lstart + i] = c
        done_part = "".join(bar_chars[:done])
        todo_part = "".join(bar_chars[done:])
        _puts(_move(bar_row, bar_left) + THEME["bar_done"] + done_part
              + THEME["bar_todo"] + todo_part + RESET)
        _flush()


# ---------------------------------------------------------------------------
# Demo
# ---------------------------------------------------------------------------

def _demo() -> None:
    import time
    msgbox("Welcome to dialog.py.\n\nThis is a demo of every widget. "
           "Try pressing ? or F1 in any dialog to summon the buddy!",
           title="Demo")
    if not yesno("Continue with the demo?"):
        return
    name = inputbox("What's your name?", default="World")
    if name is None:
        return
    pw = passwordbox("Pick a (fake) password:")
    if pw is None:
        return
    color = menu("Pick a color:", [
        ("r", "Red"), ("g", "Green"), ("b", "Blue"),
        ("y", "Yellow"), ("p", "Purple"),
    ], default="g", item_help={
        "r": "A warm, attention-grabbing color. Often signals urgency.",
        "g": "Calm and natural. Easy on the eyes for long sessions.",
        "b": "Cool and corporate. The default for most UI chrome.",
        "y": "Bright and cheerful, but tiring at high contrast.",
        "p": "Royal and rare. Use sparingly for accents.",
    })
    if color is None:
        return
    plan = radiolist("Choose a plan:", [
        ("free", "Free tier",        True),
        ("pro",  "Pro ($9/mo)",     False),
        ("ent",  "Enterprise",      False),
    ], item_help={
        "free": "No cost, no support, fair-use limits. Great for kicking the tires.",
        "pro":  "$9/month. Email support and higher rate limits.",
        "ent":  "Custom pricing. Dedicated support, SSO, and an SLA.",
    })
    if plan is None:
        return
    feats = checklist("Optional features:", [
        ("logs",  "Verbose logs",   False),
        ("cache", "On-disk cache",  True),
        ("tel",   "Send telemetry", False),
        ("auto",  "Auto-update",    True),
    ], item_help={
        "logs":  "Writes detailed traces to ~/.app/logs. Helpful when debugging.",
        "cache": "Persists results between runs. Faster, but uses disk space.",
        "tel":   "Sends anonymized usage data to help us improve the product.",
        "auto":  "Checks for new releases on startup and applies them silently.",
    })
    if feats is None:
        return
    with gauge("Installing your selections...", title="Please wait") as g:
        for i in range(0, 101, 4):
            g.update(i, f"Installing... ({i}%)")
            time.sleep(0.04)
    msgbox(f"Hi {name}!\n\n"
           f"Color: {color}\n"
           f"Plan: {plan}\n"
           f"Features: {', '.join(feats) or '(none)'}\n"
           f"Password length: {len(pw)}",
           title="Done")


if __name__ == "__main__":
    try:
        _demo()
    except KeyboardInterrupt:
        sys.stdout.write("\n")
