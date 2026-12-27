"""Terminal output helpers"""

import os, re, select as selectlib, shutil, signal, sys, termios, time, tty, unicodedata

# ANSI colors
RESET, BOLD, DIM = "\033[0m", "\033[1m", "\033[2m"
BLUE, CYAN, GREEN, YELLOW, RED = (
    "\033[34m",
    "\033[36m",
    "\033[32m",
    "\033[33m",
    "\033[31m",
)
STATUS_COLOR = "\033[48;5;24m\033[38;5;255m"

_resize_pending = False
_active_bar = None
_pending_input = b""
TRANSCRIPT = []
MAX_TRANSCRIPT_LINES = 4000
_stream_line = ""


def _trim_transcript():
    if len(TRANSCRIPT) > MAX_TRANSCRIPT_LINES:
        del TRANSCRIPT[: len(TRANSCRIPT) - MAX_TRANSCRIPT_LINES]


def _on_resize(signum, frame):
    global _resize_pending
    _resize_pending = True


def _terminal_size():
    size = shutil.get_terminal_size((80, 24))
    return size.columns or 80, size.lines or 24


def redraw_screen():
    global _resize_pending
    _resize_pending = False
    bar = _active_bar
    if bar is None or not bar.enabled:
        return
    cols, rows = _terminal_size()
    if rows < 4:
        return
    bar.cols, bar.rows = cols, rows
    sys.stdout.write("\x1b[r\x1b[2J\x1b[3J\x1b[H")
    sys.stdout.write(f"\x1b[1;{rows - 2}r\x1b[1;1H")
    for line in TRANSCRIPT:
        sys.stdout.write(f"{line}\n")
    if _stream_line:
        sys.stdout.write(_stream_line)
    sys.stdout.write("\x1b7")
    bar._draw(cols, rows)
    sys.stdout.write("\x1b8")
    sys.stdout.flush()


def _handle_resize():
    global _resize_pending
    _resize_pending = False
    redraw_screen()


def emit(*args, sep=" ", end="\n"):
    if _resize_pending:
        _handle_resize()
    text = sep.join(str(arg) for arg in args) + end
    sys.stdout.write(text)
    sys.stdout.flush()
    if text.endswith("\n"):
        lines = text[:-1].split("\n")
    else:
        lines = text.split("\n")
    TRANSCRIPT.extend(lines)
    _trim_transcript()


def emit_stream(text):
    global _stream_line
    if not text:
        return
    if _resize_pending:
        _handle_resize()
    sys.stdout.write(text)
    sys.stdout.flush()
    _stream_line += text
    while "\n" in _stream_line:
        line, _stream_line = _stream_line.split("\n", 1)
        TRANSCRIPT.append(line)
    _trim_transcript()


def end_stream():
    global _stream_line
    if _stream_line:
        TRANSCRIPT.append(_stream_line)
        _stream_line = ""
    _trim_transcript()


def transcript_mark():
    return len(TRANSCRIPT)


def discard_stream(mark):
    global _stream_line
    _stream_line = ""
    del TRANSCRIPT[mark:]
    redraw_screen()


def separator():
    try:
        width = os.get_terminal_size().columns
    except OSError:
        width = 80
    return f"{DIM}{'─' * min(width, 80)}{RESET}"


def render_markdown(text):
    return re.sub(r"\*\*(.+?)\*\*", f"{BOLD}\\1{RESET}", text)


def clear_screen():
    global _stream_line
    if sys.stdout.isatty():
        TRANSCRIPT.clear()
        _stream_line = ""
        sys.stdout.write("\x1b[2J\x1b[3J\x1b[H")
        sys.stdout.flush()


def format_status(
    provider, model, reasoning, context_percent, tokens, messages, cwd
):
    return (
        f" {provider} │ {model} ({reasoning or 'default'}) │ "
        f"ctx {context_percent}% │ {tokens:,} tokens │ {messages} msgs │ {cwd} "
    )


class StatusBar:
    """Bottom status line using a terminal scroll region"""

    def __init__(self):
        self.enabled = sys.stdout.isatty()
        self.rows = 0
        self.cols = 0
        self.text = ""

    def _size(self):
        return _terminal_size()

    def _set_region(self, bottom):
        if bottom > 1:
            sys.stdout.write(f"\x1b[1;{bottom}r")
        else:
            sys.stdout.write("\x1b[r")

    def _output_bottom(self, rows):
        return rows - 2 if rows > 3 else max(rows - 1, 1)

    def _draw(self, cols, rows):
        width = max(cols - 1, 1)
        line = self.text[:width].ljust(width)
        sys.stdout.write(
            f"\x1b[{rows};1H\x1b[2K{STATUS_COLOR}{line}{RESET}"
        )

    def start(self):
        if not self.enabled:
            return
        cols, rows = self._size()
        if rows < 4:
            self.enabled = False
            return
        self.cols, self.rows = cols, rows
        self._set_region(self._output_bottom(rows))
        sys.stdout.write("\x1b[1;1H")
        sys.stdout.flush()
        global _active_bar, _resize_pending
        _active_bar = self
        _resize_pending = False
        if hasattr(signal, "SIGWINCH"):
            signal.signal(signal.SIGWINCH, _on_resize)

    def update(self, text=""):
        if not self.enabled:
            return
        self.text = text
        cols, rows = self._size()
        if rows < 4:
            return
        if (cols, rows) != (self.cols, self.rows):
            _handle_resize()
            return
        sys.stdout.write("\x1b7")
        self._draw(cols, rows)
        sys.stdout.write("\x1b8")
        sys.stdout.flush()

    def relayout(self):
        _handle_resize()

    def stop(self):
        if not self.enabled:
            return
        global _active_bar
        _, rows = self._size()
        sys.stdout.write("\x1b[r")
        if rows > 1:
            sys.stdout.write(f"\x1b[{rows - 1};1H\x1b[2K")
        sys.stdout.write(f"\x1b[{rows};1H\x1b[2K{RESET}")
        sys.stdout.flush()
        self.enabled = False
        if _active_bar is self:
            _active_bar = None


def _char_width(ch):
    return 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1


def _text_width(text):
    return sum(_char_width(ch) for ch in text)


def _strip_ansi(text):
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", text)


def _fit(text, width):
    if _text_width(text) <= width:
        return text
    out = []
    used = 0
    limit = max(width - 1, 0)
    for ch in text:
        w = _char_width(ch)
        if used + w > limit:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…"


def _select_numbered(title, options, initial_index):
    print(f"\n{BOLD}{title}{RESET}")
    for idx, option in enumerate(options):
        marker = f" {GREEN}*{RESET}" if idx == initial_index else ""
        print(f"  {idx + 1:3}. {option}{marker}")
    try:
        choice = input(
            f"\n{BOLD}Select {title.lower()} (number, Enter to cancel): {RESET}"
        ).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if not choice:
        return None
    try:
        idx = int(choice)
    except ValueError:
        print(f"{RED}⏺ Invalid selection{RESET}")
        return None
    if not 1 <= idx <= len(options):
        print(f"{RED}⏺ Invalid selection{RESET}")
        return None
    return idx - 1


def _read_byte(fd):
    global _pending_input
    if _pending_input:
        byte = _pending_input[:1]
        _pending_input = _pending_input[1:]
        return byte
    return os.read(fd, 1)


def _input_ready(fd, timeout):
    return bool(_pending_input) or bool(
        selectlib.select([fd], [], [], timeout)[0]
    )


def _read_key(fd):
    while True:
        if _resize_pending:
            return "resize"
        if _pending_input:
            break
        if selectlib.select([fd], [], [], 0.1)[0]:
            break
    if _resize_pending:
        return "resize"
    first = _read_byte(fd)
    if not first:
        return "eof"
    byte = first[0]
    if byte == 0x1B:
        if not _input_ready(fd, 0.05):
            return "esc"
        seq = _read_byte(fd).decode(errors="ignore")
        if seq in ("[", "O"):
            while _input_ready(fd, 0.01):
                ch = _read_byte(fd).decode(errors="ignore")
                seq += ch
                if ch.isalpha() or ch == "~":
                    break
            return {
                "[A": "up",
                "[B": "down",
                "OA": "up",
                "OB": "down",
                "[C": "right",
                "[D": "left",
                "OC": "right",
                "OD": "left",
                "[H": "home",
                "[F": "end",
                "OH": "home",
                "OF": "end",
                "[1~": "home",
                "[4~": "end",
                "[3~": "delete",
                "[5~": "pageup",
                "[6~": "pagedown",
            }.get(seq, "other")
        return "esc"
    if byte in (0x0D, 0x0A):
        return "enter"
    if byte == 0x03:
        return "ctrl-c"
    if byte == 0x04:
        return "ctrl-d"
    if byte in (0x7F, 0x08):
        return "backspace"
    if byte == 0x09:
        return "tab"
    if byte == 0x01:
        return "home"
    if byte == 0x05:
        return "end"
    if byte == 0x0B:
        return "kill-line"
    if byte == 0x15:
        return "clear-line"
    if byte == 0x17:
        return "delete-word"
    if byte < 0x20:
        return "other"
    if byte < 0x80:
        return chr(byte)
    if byte & 0xE0 == 0xC0:
        needed = 1
    elif byte & 0xF0 == 0xE0:
        needed = 2
    elif byte & 0xF8 == 0xF0:
        needed = 3
    else:
        return "other"
    data = first
    for _ in range(needed):
        part = _read_byte(fd)
        if not part:
            break
        data += part
    return data.decode("utf-8", errors="ignore") or "other"


def _cursor_position(fd, timeout=0.08):
    global _pending_input
    sys.stdout.write("\x1b[6n")
    sys.stdout.flush()
    data = b""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pending_input:
            ready = selectlib.select(
                [fd], [], [], max(deadline - time.monotonic(), 0)
            )[0]
            if not ready:
                break
        byte = _read_byte(fd)
        if not byte:
            break
        if not data:
            if byte != b"\x1b":
                _pending_input = byte + _pending_input
                break
            data = byte
            continue
        data += byte
        if byte == b"R" or len(data) > 32:
            break
    match = re.search(rb"\x1b\[(\d+);(\d+)R", data)
    if match:
        return int(match.group(1)), int(match.group(2))
    if data:
        _pending_input = data + _pending_input
    return None


def _draw_lines(lines, drawn):
    if drawn:
        sys.stdout.write(f"\x1b[{drawn}A")
    for line in lines:
        sys.stdout.write(f"\x1b[2K{line}\n")
    sys.stdout.flush()


def _clear_lines(drawn):
    if not drawn:
        return
    sys.stdout.write(f"\x1b[{drawn}A")
    for idx in range(drawn):
        sys.stdout.write("\x1b[2K")
        if idx < drawn - 1:
            sys.stdout.write("\n")
    if drawn > 1:
        sys.stdout.write(f"\x1b[{drawn - 1}A")
    sys.stdout.flush()


def select(title, options, initial_index=0):
    """Arrow-key list picker. Returns selected index or None."""
    if not options:
        return None
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return _select_numbered(title, options, initial_index)

    cols, rows = _terminal_size()
    selected = min(max(initial_index, 0), len(options) - 1)
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    drawn = 0
    result = None

    def reset_after_resize():
        nonlocal drawn
        drawn = 0
        _handle_resize()

    try:
        tty.setcbreak(fd)
        sys.stdout.write("\x1b[?25l")
        sys.stdout.flush()
        while True:
            if _resize_pending:
                reset_after_resize()
            cols, rows = _terminal_size()
            visible = max(1, min(len(options), rows - 4))
            width = max(cols - 4, 8)
            start = max(0, min(selected - visible // 2, len(options) - visible))
            end = start + visible
            lines = [f"{BOLD}{_fit(title, max(cols - 1, 1))}{RESET}"]
            for pos in range(start, end):
                option = _fit(options[pos], width)
                if pos == selected:
                    row = f"❯ {option}".ljust(width + 2)
                    lines.append(f"{STATUS_COLOR}{row}{RESET}")
                else:
                    lines.append(f"  {option}")
            footer = (
                f"{start + 1}-{end} of {len(options)} · "
                "↑↓ move · Enter select · Esc cancel"
            )
            lines.append(f"{DIM}{_fit(footer, max(cols - 1, 1))}{RESET}")
            _draw_lines(lines, drawn)
            drawn = len(lines)

            key = _read_key(fd)
            if key == "resize":
                reset_after_resize()
                continue
            if key == "up":
                selected = max(0, selected - 1)
            elif key == "down":
                selected = min(len(options) - 1, selected + 1)
            elif key == "pageup":
                selected = max(0, selected - visible)
            elif key == "pagedown":
                selected = min(len(options) - 1, selected + visible)
            elif key == "home":
                selected = 0
            elif key == "end":
                selected = len(options) - 1
            elif key == "enter":
                result = selected
                break
            elif key in ("esc", "q", "Q", "eof", "ctrl-c"):
                break
    finally:
        _clear_lines(drawn)
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\x1b[?25h")
        sys.stdout.flush()
    return result


def hooks_menu(items, on_toggle):
    """Review hook trust. t trusts, u untrusts the selected hook."""
    if not items:
        return
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        for item in items:
            status = "trusted" if item.get("trusted") else "untrusted"
            print(
                f"[{status}] {item.get('event')} "
                f"{item.get('matcher') or '*'} "
                f"{item.get('command')} ({item.get('scope')})"
            )
        return

    selected = 0
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    drawn = 0

    def reset_after_resize():
        nonlocal drawn
        drawn = 0
        _handle_resize()

    try:
        tty.setcbreak(fd)
        sys.stdout.write("\x1b[?25l")
        sys.stdout.flush()
        while True:
            if _resize_pending:
                reset_after_resize()
            cols, rows = _terminal_size()
            visible = max(1, min(len(items), rows - 4))
            width = max(cols - 4, 8)
            start = max(
                0, min(selected - visible // 2, len(items) - visible)
            )
            end = start + visible
            lines = [f"{BOLD}Hooks{RESET}"]
            for pos in range(start, end):
                item = items[pos]
                mark = "t" if item.get("trusted") else " "
                text = (
                    f"{item.get('event', ''):<14} "
                    f"{(item.get('matcher') or '*')[:12]:<12} "
                    f"{item.get('command', '')} ({item.get('scope', '')})"
                )
                text = _fit(text, max(width - 8, 1))
                if pos == selected:
                    row = f"❯ [{mark}] {text}".ljust(width + 2)
                    lines.append(f"{STATUS_COLOR}{row}{RESET}")
                else:
                    lines.append(f"  {DIM}[{mark}] {text}{RESET}")
            footer = (
                f"{start + 1}-{end} of {len(items)} · "
                "↑↓ move · t trust · u untrust · Enter close"
            )
            lines.append(f"{DIM}{_fit(footer, max(cols - 1, 1))}{RESET}")
            _draw_lines(lines, drawn)
            drawn = len(lines)

            key = _read_key(fd)
            if key == "resize":
                reset_after_resize()
                continue
            if key == "up":
                selected = max(0, selected - 1)
            elif key == "down":
                selected = min(len(items) - 1, selected + 1)
            elif key == "pageup":
                selected = max(0, selected - visible)
            elif key == "pagedown":
                selected = min(len(items) - 1, selected + visible)
            elif key == "home":
                selected = 0
            elif key == "end":
                selected = len(items) - 1
            elif key in ("t", "T"):
                trusted = on_toggle(selected, True)
                if trusted is not None:
                    items[selected]["trusted"] = bool(trusted)
            elif key in ("u", "U"):
                trusted = on_toggle(selected, False)
                if trusted is not None:
                    items[selected]["trusted"] = bool(trusted)
            elif key in ("enter", "esc", "q", "Q", "eof", "ctrl-c"):
                break
    finally:
        _clear_lines(drawn)
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
        sys.stdout.write("\x1b[?25h")
        sys.stdout.flush()


def _input_window(text, cursor, width):
    if width <= 0:
        return "", 0
    if _text_width(text) <= width:
        return text, _text_width(text[:cursor])
    start = 0
    while start < cursor and _text_width(text[start:cursor]) > width - 2:
        start += 1
    prefix = "…" if start > 0 else ""
    avail = max(width - len(prefix), 1)
    end = start
    used = 0
    while end < len(text):
        w = _char_width(text[end])
        if used + w > avail:
            break
        used += w
        end += 1
    return (
        prefix + text[start:end],
        len(prefix) + _text_width(text[start:cursor]),
    )


def read_input(commands, prompt):
    """Fixed bottom prompt with live slash-command suggestions."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        return input(prompt)

    cols, rows = _terminal_size()
    if rows < 4:
        return input(prompt)

    output_bottom = rows - 2 if rows > 3 else max(rows - 1, 1)
    input_row = max(rows - 1, 1)
    palette_rows = max(0, min(len(commands) + 1, max(rows - 4, 0)))
    prompt_width = _text_width(_strip_ansi(prompt))
    fd = sys.stdin.fileno()
    old = termios.tcgetattr(fd)
    text = ""
    cursor = 0
    selected = 0
    filter_text = None
    matches = []
    palette_active = False
    out_row = out_col = None
    result = ""

    def clear_input_row():
        sys.stdout.write(f"\x1b[{input_row};1H\x1b[2K")

    def clear_palette():
        nonlocal palette_active
        if not palette_active or not palette_rows:
            palette_active = False
            return
        top = output_bottom - palette_rows + 1
        for row in range(top, output_bottom + 1):
            sys.stdout.write(f"\x1b[{row};1H\x1b[2K")
        palette_active = False

    def restore_output_cursor():
        if out_row is not None:
            sys.stdout.write(f"\x1b[{out_row};{out_col}H")
        else:
            sys.stdout.write("\x1b8")
        sys.stdout.flush()

    def open_palette():
        nonlocal palette_active, out_row
        if palette_active or not palette_rows:
            return
        palette_active = True
        if out_row is not None:
            limit = output_bottom - palette_rows
            shift = max(0, out_row - limit)
            if shift:
                sys.stdout.write(
                    f"\x1b[{output_bottom};1H" + "\n" * shift
                )
                out_row -= shift

    def apply_resize():
        nonlocal cols, rows, output_bottom, input_row, palette_rows
        nonlocal palette_active, out_row, out_col
        palette_active = False
        _handle_resize()
        cols, rows = _terminal_size()
        output_bottom = rows - 2 if rows > 3 else max(rows - 1, 1)
        input_row = max(rows - 1, 1)
        palette_rows = max(0, min(len(commands) + 1, max(rows - 4, 0)))
        sys.stdout.write("\x1b7")
        sys.stdout.flush()
        position = _cursor_position(fd)
        if position:
            out_row, out_col = position
        else:
            out_row = out_col = None

    try:
        tty.setcbreak(fd)
        if _resize_pending:
            _handle_resize()
            cols, rows = _terminal_size()
            output_bottom = rows - 2 if rows > 3 else max(rows - 1, 1)
            input_row = max(rows - 1, 1)
            palette_rows = max(
                0, min(len(commands) + 1, max(rows - 4, 0))
            )
        sys.stdout.write("\x1b7")
        sys.stdout.flush()
        position = _cursor_position(fd)
        if position:
            out_row, out_col = position

        while True:
            max_text_width = max(cols - prompt_width - 1, 1)

            if filter_text != text:
                filter_text = text
                matches = [
                    (name, desc)
                    for name, desc in commands
                    if text.startswith("/")
                    and " " not in text
                    and name.startswith(text)
                ]
                names = [name for name, _ in matches]
                selected = names.index(text) if text in names else 0
            matches_active = bool(matches)
            if matches_active:
                selected = min(max(selected, 0), len(matches) - 1)

            want_palette = (
                text.startswith("/") and " " not in text and palette_rows > 0
            )
            if want_palette:
                open_palette()
            elif palette_active:
                clear_palette()

            if text:
                shown, cursor_width = _input_window(
                    text, cursor, max_text_width
                )
                prompt_line = f"{prompt}{shown}"
                cursor_col = prompt_width + cursor_width + 1
            else:
                prompt_line = (
                    f"{prompt}{DIM}Type a message, or / for commands{RESET}"
                )
                cursor_col = prompt_width + 1

            if palette_active:
                top = output_bottom - palette_rows + 1
                for row in range(top, output_bottom + 1):
                    sys.stdout.write(f"\x1b[{row};1H\x1b[2K")
                hint = "↑↓ select · Tab complete · Enter run · Esc clear"
                slots = max(0, palette_rows - 1)
                if matches:
                    visible = min(len(matches), max(slots, 1))
                    start = max(
                        0,
                        min(selected - visible // 2, len(matches) - visible),
                    )
                    end = start + visible
                    name_w = max(len(name) for name, _ in matches)
                    for i, pos in enumerate(range(start, end)):
                        if i >= slots:
                            break
                        name, desc = matches[pos]
                        plain = _fit(
                            f"  {name:<{name_w}}  {desc}", max(cols - 1, 1)
                        )
                        row = top + i
                        if pos == selected:
                            pad = max(cols - 1 - _text_width(plain), 0)
                            line = (
                                f"{STATUS_COLOR}{plain}{' ' * pad}{RESET}"
                            )
                        else:
                            line = f"{DIM}{plain}{RESET}"
                        sys.stdout.write(f"\x1b[{row};1H{line}")
                    if len(matches) > visible:
                        hint = (
                            f"{start + 1}-{end} of {len(matches)} · " + hint
                        )
                else:
                    msg = _fit("  No matching commands", max(cols - 1, 1))
                    sys.stdout.write(f"\x1b[{top};1H{DIM}{msg}{RESET}")
                if palette_rows > 1:
                    sys.stdout.write(
                        f"\x1b[{output_bottom};1H"
                        f"{DIM}{_fit('  ' + hint, max(cols - 1, 1))}{RESET}"
                    )

            clear_input_row()
            sys.stdout.write(
                f"{prompt_line}\x1b[{input_row};{cursor_col}H"
            )
            sys.stdout.flush()

            key = _read_key(fd)
            if key == "resize":
                apply_resize()
                continue
            if key == "enter":
                if matches_active and selected < len(matches):
                    text = matches[selected][0]
                result = text
                clear_palette()
                clear_input_row()
                restore_output_cursor()
                break
            if key == "ctrl-c":
                clear_palette()
                clear_input_row()
                restore_output_cursor()
                raise KeyboardInterrupt
            if key == "ctrl-d":
                if not text:
                    clear_palette()
                    clear_input_row()
                    restore_output_cursor()
                    raise EOFError
                if cursor < len(text):
                    text = text[:cursor] + text[cursor + 1 :]
                continue
            if key in ("esc", "clear-line"):
                text = ""
                cursor = 0
                continue
            if key == "tab":
                if matches_active and selected < len(matches):
                    text = matches[selected][0]
                    cursor = len(text)
                continue
            if key == "up":
                if matches_active:
                    selected = (selected - 1) % len(matches)
                continue
            if key == "down":
                if matches_active:
                    selected = (selected + 1) % len(matches)
                continue
            if key == "left":
                cursor = max(0, cursor - 1)
            elif key == "right":
                cursor = min(len(text), cursor + 1)
            elif key == "home":
                cursor = 0
            elif key == "end":
                cursor = len(text)
            elif key == "backspace":
                if cursor > 0:
                    text = text[: cursor - 1] + text[cursor:]
                    cursor -= 1
            elif key == "delete":
                if cursor < len(text):
                    text = text[:cursor] + text[cursor + 1 :]
            elif key == "kill-line":
                text = text[:cursor]
            elif key == "delete-word":
                start = cursor
                while start > 0 and text[start - 1].isspace():
                    start -= 1
                while start > 0 and not text[start - 1].isspace():
                    start -= 1
                text = text[:start] + text[cursor:]
                cursor = start
            elif len(key) == 1 and key.isprintable():
                text = text[:cursor] + key + text[cursor:]
                cursor += 1
    except KeyboardInterrupt:
        clear_palette()
        clear_input_row()
        restore_output_cursor()
        raise
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return result
