#!/usr/bin/env python3
"""Scroll ASCII-art screens with optional animated video/ASCII overlay.

Designed for cool-retro-term on KDE/Wayland. All drawing stays inside the
terminal, so its CRT effects apply equally to static art and animated panels.
Only the Python standard library is required; FFmpeg is used for video input.

Usage:
    python3 visualizer.py --demo
    python3 visualizer.py screens.txt --demo-panel --panel-col 8 --panel-row 28
    python3 visualizer.py screens.txt --video spectrum.mp4 \
        --panel-col 8 --panel-row 28 --panel-width 24 --panel-height 9 --fps 10
    python3 visualizer.py screens.txt --video spectrum.mp4 --video-style blocks

Controls:
    Mouse wheel / Up / Down / j / k  Scroll
    Page Up / Page Down             Scroll one screen
    Home / End / g / G              Beginning / end
    r                               Reload the source file
    Space                           Pause / resume the animation
    q                               Quit

The program uses the *alternate screen* and its own scroll position.  It does
not change the terminal's ordinary scrollback.  Terminal input modes and the
cursor are restored when it exits, including after Ctrl+C.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import select
import shutil
import subprocess
import sys
import termios
import time
import tty
import unicodedata


ESC = "\x1b"
SGR_MOUSE = re.compile(rb"^\x1b\[<(\d+);(\d+);(\d+)([Mm])")
CSI = re.compile(rb"^\x1b\[([0-9;?]*)([A-Za-z~])")
DEFAULT_PALETTE = " .:-=+*#%@"
BLOCK_PALETTE = " ░▒▓█"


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


def expand_cells(line: str, columns: int) -> list[str]:
    """Represent a terminal row as cells so overlays use *cell* coordinates."""
    cells: list[str] = []
    for character in line:
        cell_width = character_width(character)
        if cell_width == 0:
            if cells:
                # Combining marks belong to the previous visible character.
                index = len(cells) - 1
                while index > 0 and not cells[index]:
                    index -= 1
                cells[index] += character
        elif cell_width == 1:
            cells.append(character)
        elif cell_width == 2:
            if len(cells) + 2 > columns:
                break
            cells.extend((character, ""))
        if len(cells) >= columns:
            break
    return (cells + [" "] * columns)[:columns]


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


def synthetic_frames(width: int, height: int, fps: int) -> tuple[tuple[str, ...], ...]:
    """A small moving equalizer for testing before real video clips exist."""
    result: list[tuple[str, ...]] = []
    for frame_no in range(8 * fps):
        t = frame_no / fps
        levels = [
            round(height * (0.08 + 0.87 * (
                0.5 + 0.5 * math.sin(column * 0.57 + t * 4.8)
            ) * (0.65 + 0.35 * math.sin(t * 2.3 + column * 0.11) ** 2)))
            for column in range(width)
        ]
        result.append(tuple(
            "".join("█" if height - row <= level else " " for level in levels)
            for row in range(height)
        ))
    return tuple(result)


def block_character(upper: int, lower: int, palette: str, edge_threshold: int) -> str:
    """Map two vertically stacked pixels to one shaded or half-block glyph.

    Similar upper/lower intensities become ░▒▓█ shades. Strong vertical
    differences become ▀ or ▄, preserving horizontal edges at half-row
    resolution. The terminal still receives exactly one glyph per cell.
    """
    difference = upper - lower
    if abs(difference) >= edge_threshold and max(upper, lower) >= edge_threshold:
        return "▀" if difference > 0 else "▄"
    brightness = (upper + lower) // 2
    return palette[brightness * (len(palette) - 1) // 255]


def decode_video(
    source: Path, width: int, height: int, fps: int, palette: str, invert: bool,
    style: str = "ascii", edge_threshold: int = 70,
) -> tuple[tuple[str, ...], ...]:
    """Decode video once into ASCII or shaded/half-block terminal frames."""
    if not source.is_file():
        raise ValueError(f"Videodatei nicht gefunden: {source}")
    if shutil.which("ffmpeg") is None:
        raise ValueError("FFmpeg fehlt. Unter Arch: sudo pacman -S ffmpeg")
    if style not in ("ascii", "blocks"):
        raise ValueError(f"Unbekannter Video-Stil: {style}")

    # Block mode samples the upper and lower half of every terminal row.
    sample_height = height * 2 if style == "blocks" else height

    command = [
        "ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(source),
        "-map", "0:v:0", "-an", "-sn", "-dn", "-vf",
        f"fps={fps},scale={width}:{sample_height}:flags=area,format=gray",
        "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1",
    ]
    completed = subprocess.run(command, capture_output=True, check=False)
    if completed.returncode:
        error = completed.stderr.decode("utf-8", errors="replace").strip()
        raise ValueError(f"FFmpeg konnte das Video nicht lesen: {error}")

    stride = width * sample_height
    raw = completed.stdout
    if not raw or len(raw) % stride:
        raise ValueError("FFmpeg hat keine vollstaendigen Videoframes geliefert")

    frames: list[tuple[str, ...]] = []
    if style == "ascii":
        # Identical mapping to the first version of visualizer.py.
        lookup = [palette[((255 - i) if invert else i) * (len(palette) - 1) // 255]
                  for i in range(256)]
        for start in range(0, len(raw), stride):
            frame = raw[start:start + stride]
            frames.append(tuple(
                "".join(lookup[value] for value in frame[row * width:(row + 1) * width])
                for row in range(height)
            ))
    else:
        # Two grayscale samples per cell give ▀/▄ meaningful geometry.
        levels = bytes.maketrans(
            bytes(range(256)), bytes(255 - i if invert else i for i in range(256))
        )
        for start in range(0, len(raw), stride):
            frame = raw[start:start + stride].translate(levels)
            rows = []
            for row in range(height):
                upper = frame[(2 * row) * width:(2 * row + 1) * width]
                lower = frame[(2 * row + 1) * width:(2 * row + 2) * width]
                rows.append("".join(
                    block_character(a, b, palette, edge_threshold)
                    for a, b in zip(upper, lower)
                ))
            frames.append(tuple(rows))
    return tuple(frames)


@dataclass(frozen=True)
class AnimatedPanel:
    """Panel coordinates are zero-based and relative to the entire document."""

    column: int
    row: int
    width: int
    height: int
    fps: int
    frames: tuple[tuple[str, ...], ...]

    def frame_at(self, elapsed: float) -> tuple[str, ...]:
        return self.frames[int(max(0.0, elapsed) * self.fps) % len(self.frames)]


class ScrollView:
    def __init__(
        self, lines: list[str], maximum_columns: int, wheel_lines: int,
        panels: list[AnimatedPanel] | None = None,
    ):
        self.lines = lines
        self.maximum_columns = maximum_columns
        self.wheel_lines = wheel_lines
        self.panels = panels or []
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

    def refresh(self, force: bool = False, elapsed: float = 0.0) -> None:
        size = os.get_terminal_size(sys.stdout.fileno())
        columns = max(1, min(size.columns, self.maximum_columns))
        rows = max(1, size.lines)

        if (columns, rows) != (self.columns, self.rows):
            self.columns, self.rows = columns, rows
            self.top = min(self.top, self.last_top)
            self.previous = []
            force = True

        active = [(panel, panel.frame_at(elapsed)) for panel in self.panels
                  if panel.row < self.top + rows and panel.row + panel.height > self.top]
        view = []
        for screen_row in range(rows):
            world_row = self.top + screen_row
            line = self.lines[world_row] if world_row < len(self.lines) else ""
            overlays = [(panel, frame[world_row - panel.row]) for panel, frame in active
                        if panel.row <= world_row < panel.row + panel.height]
            if not overlays:
                view.append(fit_line(line, columns))
                continue

            cells = expand_cells(line, columns)
            for panel, frame_line in overlays:
                # An overlay replaces its box interior, including black pixels.
                if panel.column < columns:
                    start = max(0, panel.column)
                    end = min(columns, panel.column + panel.width)
                    cells[start:end] = list(frame_line[start - panel.column:end - panel.column])
            view.append("".join(cells).rstrip(" "))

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
            elif key == " ":
                events.append(("pause", 0))
    return events


def run(view: ScrollView, source: Path | None) -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("Bitte direkt in cool-retro-term ausfuehren (TTY erforderlich).")

    stdin_fd = sys.stdin.fileno()
    stdout_fd = sys.stdout.fileno()
    old_mode = termios.tcgetattr(stdin_fd)
    input_buffer = bytearray()
    clock_started = time.monotonic()
    frozen_at: float | None = None
    frame_timeout = min(0.15, 0.5 / max((p.fps for p in view.panels), default=1))

    def animation_time() -> float:
        return frozen_at if frozen_at is not None else time.monotonic() - clock_started

    try:
        tty.setcbreak(stdin_fd)
        # Alternate screen, hide cursor, disable autowrap, enable SGR mouse.
        os.write(stdout_fd, (
            ESC + "[?1049h" + ESC + "[?25l" + ESC + "[?7l"
            + ESC + "[?1006h" + ESC + "[?1000h"
        ).encode())
        view.refresh(force=True, elapsed=animation_time())

        while True:
            # Polling also detects terminal resizes without signal handlers.
            readable, _, _ = select.select([stdin_fd], [], [], frame_timeout)
            if not readable:
                view.refresh(elapsed=animation_time())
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
                elif command == "pause":
                    if frozen_at is None:
                        frozen_at = time.monotonic() - clock_started
                    else:
                        clock_started = time.monotonic() - frozen_at
                        frozen_at = None
            view.refresh(elapsed=animation_time())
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
    parser.add_argument("--video", type=Path, help="Video file for the animated ASCII panel (requires FFmpeg)")
    parser.add_argument("--demo-panel", action="store_true", help="Animated test equalizer without a video file")
    parser.add_argument("--panel-col", type=int, default=8, help="Panel left edge, 1-based column (default: 8)")
    parser.add_argument("--panel-row", type=int, default=28, help="Panel top edge, 1-based document line (default: 28)")
    parser.add_argument("--panel-width", type=int, default=24, help="Panel width in character cells (default: 24)")
    parser.add_argument("--panel-height", type=int, default=9, help="Panel height in character rows (default: 9)")
    parser.add_argument("--fps", type=int, default=10, help="ASCII animation frame rate (default: 10)")
    parser.add_argument("--video-style", choices=("ascii", "blocks"), default="ascii",
                        help="Video-to-text rendering: original ASCII or shaded/half blocks")
    parser.add_argument("--palette", default=None,
                        help="Dark-to-light character palette (default depends on --video-style)")
    parser.add_argument("--block-edge", type=int, default=70, metavar="N",
                        help="Brightness difference needed for ▀/▄, 1–255 (default: 70)")
    parser.add_argument("--invert-video", action="store_true", help="Invert video brightness before ASCII conversion")
    args = parser.parse_args()

    if args.columns < 1 or args.wheel_lines < 1:
        parser.error("--columns and --wheel-lines must be positive")
    if args.panel_col < 1 or args.panel_row < 1 or args.panel_width < 1 or args.panel_height < 1 or args.fps < 1:
        parser.error("Panel positions, dimensions and --fps must be positive")
    if args.panel_col + args.panel_width - 1 > args.columns:
        parser.error("The panel extends beyond the configured number of columns")
    if not 1 <= args.block_edge <= 255:
        parser.error("--block-edge must be between 1 and 255")
    palette = args.palette if args.palette is not None else (
        DEFAULT_PALETTE if args.video_style == "ascii" else BLOCK_PALETTE
    )
    if len(palette) < 2 or any(character_width(ch) != 1 for ch in palette):
        parser.error("--palette needs at least two one-cell characters")
    if args.video is not None and args.demo_panel:
        parser.error("Use either --video or --demo-panel, not both")
    if not args.demo and args.file is None:
        parser.error("Pass a text file or use --demo")

    try:
        lines = demo_lines() if args.demo else load_lines(args.file)
    except (OSError, UnicodeError) as error:
        parser.error(str(error))

    panels = []
    if args.demo and args.video is None:
        args.demo_panel = True
    if args.demo_panel or args.video is not None:
        try:
            frames = (synthetic_frames(args.panel_width, args.panel_height, args.fps)
                      if args.demo_panel else decode_video(args.video, args.panel_width,
                                                           args.panel_height, args.fps,
                                                           palette, args.invert_video,
                                                           args.video_style, args.block_edge))
        except ValueError as error:
            parser.error(str(error))
        panels.append(AnimatedPanel(args.panel_col - 1, args.panel_row - 1,
                                    args.panel_width, args.panel_height, args.fps, frames))

    widest = max(map(display_width, lines), default=0)
    terminal_width = os.get_terminal_size(sys.stdout.fileno()).columns if sys.stdout.isatty() else 0
    if terminal_width and widest > min(args.columns, terminal_width):
        print(
            f"Hinweis: Breite der Datei {widest} Spalten, angezeigt werden nur "
            f"{min(args.columns, terminal_width)}. Fenster/Schrift ggf. anpassen.",
            file=sys.stderr,
        )
    try:
        run(ScrollView(lines, args.columns, args.wheel_lines, panels), None if args.demo else args.file)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
