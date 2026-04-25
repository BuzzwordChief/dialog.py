# dialog.py

A whiptail/dialog-style TUI library in a single Python file, with no
dependencies outside the standard library.

- **Single file.** Drop `dialog.py` into your project and `import dialog`.
- **No PyPI deps, no curses.** Pure ANSI escapes over `os.read` / `msvcrt`.
- **Python 3.9+.**
- **Cross-platform.** Works on Unix terminals (xterm, gnome-terminal, iTerm,
  Terminal.app, …) and on the Windows 10+ console (cmd.exe, PowerShell,
  Windows Terminal).
- **Clippy-style help buddy.** Press `?` or `F1` in any widget to summon a
  context-aware mascot that explains the dialog and the focused option.

## Install

There is no install. Copy `dialog.py` next to your script:

```
your-project/
├── dialog.py
└── app.py
```

## Quick start

```python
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
```

Run the built-in demo to see every widget:

```
python3 dialog.py
```

## Widgets

| Function       | Returns                                  |
| -------------- | ---------------------------------------- |
| `msgbox`       | `True` (Esc/Ctrl-C raise `KeyboardInterrupt`) |
| `yesno`        | `True` / `False`; `None` on Esc          |
| `inputbox`     | `str`; `None` on Esc/Cancel              |
| `passwordbox`  | `str`; `None` on Esc/Cancel              |
| `menu`         | key of selected item; `None` on cancel   |
| `radiolist`    | key of selected item; `None` on cancel   |
| `checklist`    | list of selected keys; `None` on cancel  |
| `gauge`        | context manager with `.update(percent, text=None)` |

### Item shapes

`menu`, `radiolist`, and `checklist` accept items in any of these forms:

```python
items = ["one", "two"]                       # bare keys (key == label)
items = [("k1", "Label 1"), ("k2", "Label 2")]
items = [("k1", "Label 1", True),            # with default check/select state
         ("k2", "Label 2", False)]
```

## The help buddy

Every interactive widget has a built-in help bubble — a small ASCII mascot in
the corner of the screen that explains the current widget and (where it makes
sense) the option you're focused on.

Toggle it with **`?`** or **`F1`**. Inside `inputbox` / `passwordbox` only
`F1` works, because `?` is a typeable character.

Pass your own copy:

```python
d.menu(
    "Pick an environment:",
    [("dev", "Development"), ("stg", "Staging"), ("prod", "Production")],
    help="Choose where the next deploy lands. Production is irreversible.",
    item_help={
        "dev":  "Your laptop. Logs to stdout, no real users.",
        "stg":  "Shared QA environment. Reset every Sunday.",
        "prod": "Live customer traffic. Requires a change-ticket.",
    },
)
```

Sensible defaults are provided per widget type, so you don't have to write
help text up front to get a useful buddy.

## Theming

Override any ANSI style at runtime:

```python
import dialog as d

d.theme(
    box      = d.CSI + "47m" + d.CSI + "30m",   # white bg / black fg
    title    = d.CSI + "47m" + d.CSI + "31;1m", # bold red
    item_on  = d.CSI + "44m" + d.CSI + "37;1m", # blue highlight
    buddy    = d.CSI + "43m" + d.CSI + "30m",   # yellow buddy bubble
)
```

See the `THEME` dict in `dialog.py` for every key.

## Keybindings

| Key                  | Action                                            |
| -------------------- | ------------------------------------------------- |
| `↑` / `↓`            | Move cursor in lists                              |
| `←` / `→` or `Tab`   | Switch buttons / fields                           |
| `Space`              | Toggle in `checklist` / `radiolist`; activate buttons |
| `Enter`              | Confirm; from a field, advances to OK             |
| `Esc`                | Cancel (returns `None`)                           |
| `Home` / `End`       | Jump to first / last list item                    |
| `PgUp` / `PgDn`      | Page through long lists                           |
| letter               | Jump to the item whose tag starts with that letter |
| `?` / `F1`           | Toggle the help buddy (only `F1` in input fields) |
| `Ctrl-C`             | Raises `KeyboardInterrupt`                        |

## Cancellation conventions

- `msgbox` always returns `True`. If the user hits Esc, you get a
  `KeyboardInterrupt` rather than a return value.
- Every other widget returns `None` on cancel — check for it explicitly.

```python
plan = d.radiolist("Pick a plan:", [...])
if plan is None:
    return     # user cancelled
```

## Limitations

- Terminal must support ANSI escape sequences. Modern terminals do; legacy
  `cmd.exe` is auto-upgraded via `SetConsoleMode`.
- The library uses the alternate screen buffer and hides the cursor while a
  widget is on screen — your previous terminal contents return when it exits.
- One widget at a time. There is no window manager or stacking; widgets are
  modal.

## License

Use it however you like.
