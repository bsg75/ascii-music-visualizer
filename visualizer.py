#!/usr/bin/env python3
"""Scroll a long UTF-8 ASCII-art file inside a terminal, using the mouse wheel.

Designed as a first prototype for cool-retro-term on KDE/Wayland.  No external
Python packages are required.  All drawing stays inside the terminal, so its
existing CRT effects apply to the entire display.

Usage:
    python3 ascii_scroll.py screens.txt
    python3 ascii_scroll.py --demo

Controls:
    Mouse wheel / Up / Down / j / k  Scroll
    Page Up / Page Down             Scroll one screen
    Home / End / g / G              Beginning / end
    r                               Reload the source file
    q                               Quit

The program uses the *alternate screen* and its own scroll position.  It does
not change the terminal's ordinary scrollback.  Terminal input modes and the
cursor are restored when it exits, including after Ctrl+C.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
import select
import sys
import termios
import tty
import unicodedata


ESC = "\x1b"
SGR_MOUSE = re.compile(rb"^\x1b\[<(\d+);(\d+);(\d+)([Mm])")
CSI = re.compile(rb"^\x1b\[([0-9;?]*)([A-Za-z~])")


def character_width(character: str) -> int:
    """Approximate terminal-cell width without a third-party dependency."""
    if unicodedata.combining(character) or character in ("\u200c", "\u200d"):
        return 0
    if unicodedata.east_asian_width(character) in ("W", "F"):
        return 2
    if unicodedata.category(character).startswith("C"):
        return 0
    return 1


def display_width(line: str) -> int:
    return sum(character_width(character) for character in line)


def fit_line(line: str, max_columns: int) -> str:
    """Crop on terminal-cell boundaries, never in the middle of a wide glyph."""
    result: list[str] = []
    used = 0
    for character in line:
        width = character_width(character)
        if used + width > max_columns:
            break
        if character >= " " or width > 0:
            result.append(character)
        used += width
    return "".join(result)


def load_lines(path: Path) -> list[str]:
    # Preserve all alignment spaces; expand tabs at the normal eight-column stops.
    return [line.expandtabs(8) for line in path.read_text(encoding="utf-8").splitlines()]


def demo_lines() -> list[str]:
    lines = []
    for index in range(600):
        if index % 45 == 0:
            lines.append("+" + "=" * 108 + "+")
            lines.append(f"|  ASCII SCREEN {index // 45 + 1:02d}".ljust(109) + "|")
            lines.append("+" + "=" * 108 + "+")
        else:
            bars = "#" * ((index * 7) % 43)
            lines.append(f"{index + 1:04d}  |  {bars}")
    return lines


class ScrollView:
    def __init__(self, lines: list[str], maximum_columns: int, wheel_lines: int):
        self.lines = lines
        self.maximum_columns = maximum_columns
        self.wheel_lines = wheel_lines
        self.top = 0
        self.columns = 0
        self.rows = 0
        self.previous: list[str] = []

    @property
    def last_top(self) -> int:
        return max(0, len(self.lines) - self.rows)

    def scroll(self, amount: int) -> bool:
        new_top = max(0, min(self.top + amount, self.last_top))
        if new_top == self.top:
            return False
        self.top = new_top
        return True

    def refresh(self, force: bool = False) -> None:
        size = os.get_terminal_size(sys.stdout.fileno())
        columns = max(1, min(size.columns, self.maximum_columns))
        rows = max(1, size.lines)

        if (columns, rows) != (self.columns, self.rows):
            self.columns, self.rows = columns, rows
            self.top = min(self.top, self.last_top)
            self.previous = []
            force = True

        view = [
            fit_line(self.lines[self.top + row], columns)
            if self.top + row < len(self.lines)
            else ""
            for row in range(rows)
        ]

        output = [ESC + "[2J"] if force else []
        for row, line in enumerate(view):
            if force or row >= len(self.previous) or line != self.previous[row]:
                # The clear-to-end also removes remnants of the previous line.
                output.append(f"{ESC}[{row + 1};1H{line}{ESC}[K")
        if output:
            os.write(sys.stdout.fileno(), "".join(output).encode("utf-8"))
        self.previous = view


def parse_events(buffer: bytearray) -> list[tuple[str, int]]:
    """Extract terminal input; leave unfinished escape sequences buffered."""
    events: list[tuple[str, int]] = []
    while buffer:
        if buffer.startswith(b"\x1b[<"):
            match = SGR_MOUSE.match(buffer)
            if match:
                button = int(match.group(1)) & 0b11000011
                if match.group(4) == b"M" and button in (64, 65):
                    events.append(("wheel", -1 if button == 64 else 1))
                del buffer[: match.end()]
            elif len(buffer) > 64:
                del buffer[0]
            else:
                break
        elif buffer.startswith(b"\x1b[M"):
            # Legacy X10 mouse encoding, in case SGR mode is ignored.
            if len(buffer) < 6:
                break
            button = buffer[3] - 32
            if button in (64, 65):
                events.append(("wheel", -1 if button == 64 else 1))
            del buffer[:6]
        elif buffer.startswith(b"\x1b["):
            match = CSI.match(buffer)
            if match:
                sequence = (match.group(1), match.group(2))
                commands = {
                    (b"", b"A"): ("scroll", -1),
                    (b"", b"B"): ("scroll", 1),
                    (b"5", b"~"): ("page", -1),
                    (b"6", b"~"): ("page", 1),
                    (b"", b"H"): ("home", 0),
                    (b"", b"F"): ("end", 0),
                    (b"1", b"~"): ("home", 0),
                    (b"4", b"~"): ("end", 0),
                }
                if sequence in commands:
                    events.append(commands[sequence])
                del buffer[: match.end()]
            elif len(buffer) > 64:
                del buffer[0]
            else:
                break
        elif buffer[0] == 27:
            # Unknown escape sequence, or a lone Escape key.
            if len(buffer) == 1:
                break
            del buffer[0]
        else:
            key = chr(buffer.pop(0))
            if key in ("q", "Q"):
                events.append(("quit", 0))
            elif key in ("j", "k"):
                events.append(("scroll", 1 if key == "j" else -1))
            elif key == "g":
                events.append(("home", 0))
            elif key == "G":
                events.append(("end", 0))
            elif key == "r":
                events.append(("reload", 0))
    return events


def run(view: ScrollView, source: Path | None) -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("Bitte direkt in cool-retro-term ausfuehren (TTY erforderlich).")

    stdin_fd = sys.stdin.fileno()
    stdout_fd = sys.stdout.fileno()
    old_mode = termios.tcgetattr(stdin_fd)
    input_buffer = bytearray()

    try:
        tty.setcbreak(stdin_fd)
        # Alternate screen, hide cursor, disable autowrap, enable SGR mouse.
        os.write(stdout_fd, (
            ESC + "[?1049h" + ESC + "[?25l" + ESC + "[?7l"
            + ESC + "[?1006h" + ESC + "[?1000h"
        ).encode())
        view.refresh(force=True)

        while True:
            # Polling also detects terminal resizes without signal handlers.
            readable, _, _ = select.select([stdin_fd], [], [], 0.15)
            if not readable:
                view.refresh()
                continue
            chunk = os.read(stdin_fd, 4096)
            if not chunk:
                break
            input_buffer.extend(chunk)

            for command, amount in parse_events(input_buffer):
                if command == "quit":
                    return
                if command == "wheel":
                    view.scroll(amount * view.wheel_lines)
                elif command == "scroll":
                    view.scroll(amount)
                elif command == "page":
                    view.scroll(amount * max(1, view.rows - 2))
                elif command == "home":
                    view.scroll(-view.last_top)
                elif command == "end":
                    view.scroll(view.last_top)
                elif command == "reload" and source is not None:
                    try:
                        view.lines = load_lines(source)
                        view.top = min(view.top, view.last_top)
                    except OSError:
                        pass  # Keep the last successfully loaded version.
            view.refresh()
    finally:
        # Always restore mouse handling and the original terminal screen.
        os.write(stdout_fd, (
            ESC + "[?1000l" + ESC + "[?1006l" + ESC + "[?7h"
            + ESC + "[?25h" + ESC + "[0m" + ESC + "[?1049l"
        ).encode())
        termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_mode)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("file", nargs="?", type=Path, help="UTF-8 text file with screens arranged vertically")
    parser.add_argument("--demo", action="store_true", help="Use 600 generated test lines")
    parser.add_argument("--columns", type=int, default=120, help="Maximum canvas width (default: 120 terminal cells)")
    parser.add_argument("--wheel-lines", type=int, default=3, help="Lines per wheel step (default: 3)")
    args = parser.parse_args()

    if args.columns < 1 or args.wheel_lines < 1:
        parser.error("--columns and --wheel-lines must be positive")
    if not args.demo and args.file is None:
        parser.error("Pass a text file or use --demo")

    try:
        lines = demo_lines() if args.demo else load_lines(args.file)
    except (OSError, UnicodeError) as error:
        parser.error(str(error))

    widest = max(map(display_width, lines), default=0)
    terminal_width = os.get_terminal_size(sys.stdout.fileno()).columns if sys.stdout.isatty() else 0
    if terminal_width and widest > min(args.columns, terminal_width):
        print(
            f"Hinweis: Breite der Datei {widest} Spalten, angezeigt werden nur "
            f"{min(args.columns, terminal_width)}. Fenster/Schrift ggf. anpassen.",
            file=sys.stderr,
        )
    try:
        run(ScrollView(lines, args.columns, args.wheel_lines), None if args.demo else args.file)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
