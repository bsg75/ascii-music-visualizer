# SPDX-FileCopyrightText: 2026 sg75
# SPDX-License-Identifier: MIT

#!/usr/bin/env python3

"""Interactive ASCII-art visualizer for ANSI terminals (e.g. cool-retro-term).

The main content is a long UTF-8 text file. Optional panels render video as
ASCII or block glyphs; mouse, function keys, and timed JSON events add glitches
and scrolling. FFmpeg handles video conversion, mpv can provide an audio master
clock, and decoded frames are cached between runs. No Python packages needed.

Usage:
    python3 visualizer.py --demo
    python3 visualizer.py --demo --config visualizer.example.json
    python3 visualizer.py --config visualizer.json
    python3 visualizer.py --config visualizer.json --start-at 86.28
    python3 visualizer.py screens.txt --config visualizer.json

The JSON config is the canonical place for panel layout, scrolling, effects,
audio and wheel sensitivity. See README.md for the full configuration reference.

Controls:
    Mouse wheel / Up / Down / j / k     Scroll
    Left click / drag                   Glitch word / select rectangle
    Right click / m                     Cycle mouse glitch effect
    F1–F4                               Select highlight/rotate/splitflap/corruption
    F5–F12                              Trigger configured hotkey effects
    Page Up / Page Down                 Scroll one screen
    Home / End / g / G                  Beginning / end
    r                                   Reload ASCII file
    Space                               Pause/resume clock and audio
    q                                   Quit

Uses the alternate terminal screen; normal scrollback is not modified.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import random
import re
import select
import shutil
import socket
import subprocess
import sys
import tempfile
import termios
import time
import tty
import unicodedata
import zlib


ESC = "\x1b"
SGR_MOUSE = re.compile(rb"^\x1b\[<(\d+);(\d+);(\d+)([Mm])")
CSI = re.compile(rb"^\x1b\[([0-9;?]*)([A-Za-z~])")
DEFAULT_PALETTE = " .:-=+*#%@"
BLOCK_PALETTE = " ░▒▓█"
FX_MODES = ("highlight", "rotate", "splitflap", "corruption")
FX_DEFAULT_DURATIONS = {
    "highlight": 0.65,
    "rotate": 1.0,
    "splitflap": 2.0,
    "corruption": 1.5,
}
FX_HOTKEY_DEFAULTS = {
    "F5": {"mode": "highlight", "target": "screen"},
    "F6": {"mode": "rotate", "target": "screen"},
    "F7": {"mode": "splitflap", "target": "screen"},
    "F8": {"mode": "corruption", "target": "screen"},
    "F9": {"mode": "rotate", "target": "random", "w": [12, 36], "h": [2, 8]},
    "F10": {"mode": "splitflap", "target": "random", "w": [12, 36], "h": [2, 8]},
    "F11": {"mode": "corruption", "target": "random", "w": [12, 36], "h": [2, 8]},
    "F12": {"mode": "highlight", "target": "random", "w": [12, 36], "h": [2, 8]},
}
FLAP_GLYPHS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 -"
GLITCH_GLYPHS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789#@%!?░▒▓█"
VIDEO_CACHE_FORMAT = 1


class SongClock:
    """Format the shared audio/video timeline for an in-terminal status overlay."""

    @staticmethod
    def time_label(seconds: float) -> str:
        # Centiseconds help while scripting events at e.g. 86.28 seconds.
        ticks = max(0, int(max(0.0, seconds) * 100))
        secs, centiseconds = divmod(ticks, 100)
        return f"{secs}.{centiseconds:02d}"

    @classmethod
    def label(cls, seconds: float, *, audio: bool, paused: bool = False,
              ready: bool = False) -> str:
        prefix = "AUDIO" if audio else "TIME"
        if ready:
            prefix += " READY"
        elif paused:
            prefix += " PAUSED"
        return f"{prefix} {cls.time_label(seconds)}"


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


def default_video_cache_dir() -> Path:
    """Use the standard persistent user cache when no JSON path is supplied."""
    xdg = os.environ.get("XDG_CACHE_HOME")
    root = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".cache"
    return root / "visualizer"


def video_cache_path(
    cache_dir: Path, source: Path, width: int, height: int, fps: int,
    palette: str, invert: bool, style: str, edge_threshold: int,
) -> Path:
    """Hash source metadata and every conversion setting for safe invalidation."""
    stat = source.stat()
    settings = {
        "version": VIDEO_CACHE_FORMAT,
        "source": str(source.resolve()),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
        "ctime_ns": stat.st_ctime_ns,
        "width": width, "height": height, "fps": fps,
        "palette": palette, "invert": invert, "style": style,
        "block_edge": edge_threshold,
    }
    digest = hashlib.sha256(json.dumps(settings, sort_keys=True).encode("utf-8")).hexdigest()
    return cache_dir / f"{digest}.json.gz"


def read_video_cache(path: Path, width: int, height: int) -> tuple[tuple[str, ...], ...] | None:
    """Load a validated cache. Bad/incomplete files are simply cache misses."""
    try:
        with gzip.open(path, "rt", encoding="utf-8") as stream:
            payload = json.load(stream)
    except (OSError, EOFError, UnicodeError, json.JSONDecodeError, zlib.error):
        return None
    if not isinstance(payload, dict) or payload.get("version") != VIDEO_CACHE_FORMAT:
        return None
    saved = payload.get("frames")
    if not isinstance(saved, list) or not saved:
        return None
    if any(not isinstance(frame, list) or len(frame) != height or
           any(not isinstance(row, str) or len(row) != width for row in frame)
           for frame in saved):
        return None
    return tuple(tuple(frame) for frame in saved)


def write_video_cache(path: Path, frames: tuple[tuple[str, ...], ...]) -> None:
    """Write atomically, so an interrupted conversion cannot corrupt the cache."""
    temporary: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="wb", prefix=".visualizer-", suffix=".tmp",
            dir=path.parent, delete=False,
        ) as stream:
            temporary = Path(stream.name)
            with gzip.GzipFile(fileobj=stream, mode="wb", compresslevel=1) as compressed:
                compressed.write(json.dumps(
                    {"version": VIDEO_CACHE_FORMAT, "frames": frames},
                    ensure_ascii=False, separators=(",", ":"),
                ).encode("utf-8"))
        os.replace(temporary, path)
    except OSError as error:
        print(f"Warning: could not save video cache: {error}", file=sys.stderr)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def decode_video(
    source: Path, width: int, height: int, fps: int, palette: str, invert: bool,
    style: str = "ascii", edge_threshold: int = 70, cache_dir: Path | None = None,
) -> tuple[tuple[str, ...], ...]:
    """Decode video into terminal frames; reuse persistent frames if available."""
    if not source.is_file():
        raise ValueError(f"Video file not found: {source}")
    if style not in ("ascii", "blocks"):
        raise ValueError(f"Unknown video style: {style}")
    cache_path = (video_cache_path(cache_dir, source, width, height, fps, palette,
                                   invert, style, edge_threshold)
                  if cache_dir is not None else None)
    if cache_path is not None:
        cached = read_video_cache(cache_path, width, height)
        if cached is not None:
            print(f"Video-Cache: {source.name} ({fps} fps, {style})", file=sys.stderr)
            return cached
    if shutil.which("ffmpeg") is None:
        raise ValueError("FFmpeg is missing. On Arch: sudo pacman -S ffmpeg")
    print(f"Decoding: {source.name} ({fps} fps, {style}) ...", file=sys.stderr, flush=True)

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
        raise ValueError(f"FFmpeg could not decode the video: {error}")

    stride = width * sample_height
    raw = completed.stdout
    if not raw or len(raw) % stride:
        raise ValueError("FFmpeg did not produce complete video frames")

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
    result = tuple(frames)
    if cache_path is not None:
        write_video_cache(cache_path, result)
    return result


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


@dataclass(frozen=True)
class Glitch:
    """One temporary effect in global (zero-based) document coordinates."""

    x: int
    y: int
    w: int
    h: int
    start: float
    duration: float
    mode: str

    def active(self, elapsed: float) -> bool:
        return self.start <= elapsed < self.start + self.duration


@dataclass(frozen=True)
class ScreenGlitch:
    """Scheduled glitch covering the currently visible terminal viewport."""

    start: float
    duration: float
    mode: str

    def active(self, elapsed: float) -> bool:
        return self.start <= elapsed < self.start + self.duration


@dataclass(frozen=True)
class ScrollStep:
    """One scheduled relative scroll step, on the same clock as the effects."""

    at: float
    delta_y: int


@dataclass(frozen=True)
class HotkeyAction:
    """A prepared F5-F12 action, in viewport or document coordinates."""

    mode: str
    target: str
    duration: float | None = None
    w_range: tuple[int, int] = (12, 36)
    h_range: tuple[int, int] = (2, 8)
    count: int = 1
    rect: tuple[int, int, int, int] | None = None


def stable_noise(x: int, y: int, frame: int, salt: int = 0) -> int:
    """Deterministic flicker; no global RNG state or Python hash randomization."""
    n = ((x + 1) * 73856093) ^ ((y + 1) * 19349663) ^ ((frame + 1) * 83492791) ^ salt
    n &= 0xFFFFFFFF
    n ^= n >> 15
    n = (n * 2246822519) & 0xFFFFFFFF
    return n ^ (n >> 13)


class GlitchEngine:
    def __init__(
        self, durations: dict[str, float], scripted: list[Glitch],
        initial_mode: str = "splitflap", fps: int = 15, show_mode: bool = True,
        rotate_restore_fraction: float = 0.5, rotate_fade_in_fraction: float = 0.0,
        hotkeys: dict[str, HotkeyAction] | None = None,
        scripted_screen: list[ScreenGlitch] | None = None,
    ):
        self.durations = durations
        self.scripted = scripted
        self.scripted_screen = scripted_screen or []
        self.interactive: list[Glitch] = []
        self.mode = initial_mode
        self.fps = fps
        self.show_mode = show_mode
        self.rotate_restore_fraction = rotate_restore_fraction
        self.rotate_fade_in_fraction = rotate_fade_in_fraction
        self.hotkeys = hotkeys or {}
        self.mode_changed_at = float("-inf")
        self.preview: tuple[int, int, int, int] | None = None

    def cycle_mode(self, elapsed: float) -> None:
        self.set_mode(FX_MODES[(FX_MODES.index(self.mode) + 1) % len(FX_MODES)], elapsed)

    def set_mode(self, mode: str, elapsed: float) -> None:
        self.mode = mode
        self.mode_changed_at = elapsed

    def trigger(self, rect: tuple[int, int, int, int], elapsed: float) -> None:
        self.trigger_effect(rect, elapsed, self.mode)

    def trigger_effect(
        self, rect: tuple[int, int, int, int], elapsed: float,
        mode: str, duration: float | None = None,
    ) -> None:
        x, y, w, h = rect
        self.interactive.append(Glitch(x, y, w, h, elapsed,
                                       self.durations[mode] if duration is None else duration,
                                       mode))
        # Keep only current events so long recordings do not grow unbounded.
        self.interactive = [g for g in self.interactive if g.active(elapsed)]

    def trigger_hotkey(
        self, key: str, top: int, columns: int, rows: int, elapsed: float,
        rng: random.Random | None = None,
    ) -> list[tuple[int, int, int, int]]:
        """Fire an action against the current viewport or a configured region."""
        action = self.hotkeys.get(key)
        if action is None or columns < 1 or rows < 1:
            return []
        rects: list[tuple[int, int, int, int]] = []
        if action.target == "screen":
            rects.append((0, top, columns, rows))
        elif action.target == "rect":
            assert action.rect is not None
            rects.append(action.rect)
        else:
            generator = rng if rng is not None else random
            for _ in range(action.count):
                w = generator.randint(min(columns, action.w_range[0]),
                                      min(columns, action.w_range[1]))
                h = generator.randint(min(rows, action.h_range[0]),
                                      min(rows, action.h_range[1]))
                x = generator.randint(0, columns - w)
                y = top + generator.randint(0, rows - h)
                rects.append((x, y, w, h))
        for rect in rects:
            self.trigger_effect(rect, elapsed, action.mode, action.duration)
        return rects

    def active(self, elapsed: float, top: int = 0,
               columns: int = 0, rows: int = 0) -> list[Glitch]:
        self.interactive = [g for g in self.interactive if g.active(elapsed)]
        # Screen-target events follow the *visible* viewport rather than
        # document coordinates. This works even after --start-at or scrolling.
        screen_events = [
            Glitch(0, top, columns, rows, g.start, g.duration, g.mode)
            for g in self.scripted_screen if g.active(elapsed)
        ] if columns > 0 and rows > 0 else []
        return ([g for g in self.scripted if g.active(elapsed)]
                + screen_events + self.interactive)

    def paint_row(
        self, cells: list[str], styles: list[str], y: int,
        elapsed: float, events: list[Glitch],
    ) -> None:
        for effect in events:
            if not effect.y <= y < effect.y + effect.h:
                continue
            progress = (elapsed - effect.start) / effect.duration
            tick = int((elapsed - effect.start) * self.fps)
            for x in range(max(0, effect.x), min(len(cells), effect.x + effect.w)):
                original = cells[x]
                if not original and effect.mode != "corruption":
                    continue  # Second cell of a double-width Unicode glyph.
                seed = stable_noise(x, y, tick)
                if effect.mode == "highlight":
                    styles[x] = "\x1b[1;7m" if tick % 4 == 0 else "\x1b[1m"
                elif effect.mode == "rotate":
                    if original.strip():
                        # Stable, per-cell thresholds make both fades gradual:
                        # once a character starts/stops rotating, it stays so.
                        intro = self.rotate_fade_in_fraction
                        intro_progress = (max(0.0, min(1.0,
                            progress / (intro * 0.9))) if intro else 1.0)
                        intro_order = stable_noise(x, y, 0, salt=0x6C8E9CF5) / 0x100000000
                        fade = self.rotate_restore_fraction
                        restore_progress = 0.0
                        if fade:
                            restore_progress = max(0.0, min(1.0,
                                (progress - (1.0 - fade)) / (fade * 0.9)))
                        order = stable_noise(x, y, 0, salt=0xA5A5A5A5) / 0x100000000
                        if intro_progress >= intro_order and restore_progress < order:
                            first = (FLAP_GLYPHS.index(original.upper())
                                     if original.upper() in FLAP_GLYPHS
                                     else stable_noise(x, y, 0) % len(FLAP_GLYPHS))
                            cells[x] = FLAP_GLYPHS[(first + tick) % len(FLAP_GLYPHS)]
                elif effect.mode == "splitflap":
                    # Each column settles at a slightly different time.
                    column_progress = (x - effect.x) / max(1, effect.w - 1)
                    settle_at = 0.60 + 0.35 * column_progress
                    if progress < settle_at:
                        first = stable_noise(x, y, 0) % len(FLAP_GLYPHS)
                        cells[x] = FLAP_GLYPHS[(first + tick) % len(FLAP_GLYPHS)]
                elif effect.mode == "corruption":
                    # Noise builds up and fades out; different cells flicker independently.
                    strength = math.sin(math.pi * progress)
                    if seed % 100 < 80 * strength:
                        cells[x] = GLITCH_GLYPHS[seed % len(GLITCH_GLYPHS)]

        if self.preview is not None:
            x0, y0, w, h = self.preview
            if y0 <= y < y0 + h:
                for x in range(max(0, x0), min(len(cells), x0 + w)):
                    left, right = x == x0, x == x0 + w - 1
                    top, bottom = y == y0, y == y0 + h - 1
                    if not (left or right or top or bottom):
                        continue  # Keep all interior ASCII art visible.
                    if w == 1 and h == 1:
                        frame = "┼"
                    elif w == 1:
                        frame = "│"
                    elif h == 1:
                        frame = "─"
                    elif top and left:
                        frame = "┌"
                    elif top and right:
                        frame = "┐"
                    elif bottom and left:
                        frame = "└"
                    elif bottom and right:
                        frame = "┘"
                    else:
                        frame = "─" if top or bottom else "│"
                    cells[x] = frame
                    styles[x] = "\x1b[1m"


def styled_cells(cells: list[str], styles: list[str]) -> str:
    """Group contiguous ANSI styles, restoring normal text after each region."""
    result: list[str] = []
    current = ""
    for character, style in zip(cells, styles):
        if style != current:
            if current:
                result.append("\x1b[0m")
            if style:
                result.append(style)
            current = style
        result.append(character)
    if current:
        result.append("\x1b[0m")
    return "".join(result).rstrip(" ")


def rectangle(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int, int, int]:
    x0, y0 = min(a[0], b[0]), min(a[1], b[1])
    return x0, y0, abs(a[0] - b[0]) + 1, abs(a[1] - b[1]) + 1


def word_rectangle(lines: list[str], x: int, y: int, columns: int) -> tuple[int, int, int, int]:
    """Click a normal word; use a single character for non-word ASCII graphics."""
    if not 0 <= y < len(lines):
        return (x, y, 1, 1)
    cells = expand_cells(lines[y], columns)
    if not 0 <= x < len(cells) or not (cells[x].isalnum() or cells[x] == "_"):
        return (x, y, 1, 1)
    left, right = x, x + 1
    while left > 0 and (cells[left - 1].isalnum() or cells[left - 1] == "_"):
        left -= 1
    while right < len(cells) and (cells[right].isalnum() or cells[right] == "_"):
        right += 1
    return left, y, right - left, 1


def hotkey_size_range(value: object, key: str, name: str) -> tuple[int, int]:
    """Accept a fixed cell size or an inclusive [minimum, maximum] range."""
    if type(value) is int and value > 0:
        return value, value
    if (isinstance(value, list) and len(value) == 2
            and all(type(number) is int and number > 0 for number in value)
            and value[0] <= value[1]):
        return value[0], value[1]
    raise ValueError(f"Hotkey {key}: '{name}' must be positive or [min, max]")


def configured_hotkeys(section: dict) -> dict[str, HotkeyAction]:
    """Merge optional per-key JSON overrides with the eight built-in actions."""
    overrides = section.get("hotkeys", {})
    if not isinstance(overrides, dict):
        raise ValueError("'effects.hotkeys' must be a JSON object")
    for key in overrides:
        if key not in FX_HOTKEY_DEFAULTS:
            raise ValueError(f"Unknown hotkey '{key}' (allowed: F5–F12)")
    actions: dict[str, HotkeyAction] = {}
    for key, defaults in FX_HOTKEY_DEFAULTS.items():
        override = overrides.get(key, {})
        if override is None or override is False:
            continue
        if not isinstance(override, dict):
            raise ValueError(f"Hotkey {key}: expected a JSON object or null")
        if not isinstance(override.get("enabled", True), bool):
            raise ValueError(f"Hotkey {key}: 'enabled' must be true or false")
        if not override.get("enabled", True):
            continue
        spec = {**defaults, **override}
        mode = spec.get("mode")
        if mode not in FX_MODES:
            raise ValueError(f"Hotkey {key}: unknown effect '{mode}'")
        target = spec.get("target")
        if target not in ("screen", "random", "rect"):
            raise ValueError(f"Hotkey {key}: 'target' must be screen, random or rect")
        duration = spec.get("duration")
        if duration is not None and (type(duration) not in (int, float)
                                     or not math.isfinite(duration) or duration <= 0):
            raise ValueError(f"Hotkey {key}: 'duration' must be a positive number of seconds")
        count = spec.get("count", 1)
        if type(count) is not int or not 1 <= count <= 16:
            raise ValueError(f"Hotkey {key}: 'count' must be between 1 and 16")
        if target != "random" and count != 1:
            raise ValueError(f"Hotkey {key}: 'count' applies only to random targets")
        width_range, height_range = (12, 36), (2, 8)
        rect = None
        if target == "random":
            width_range = hotkey_size_range(spec.get("w", [12, 36]), key, "w")
            height_range = hotkey_size_range(spec.get("h", [2, 8]), key, "h")
        elif target == "rect":
            numeric = {}
            for name in ("x", "y", "w", "h"):
                value = spec.get(name)
                if type(value) is not int or value < 1:
                    raise ValueError(f"Hotkey {key}: '{name}' must be a positive integer")
                numeric[name] = value
            rect = (numeric["x"] - 1, numeric["y"] - 1, numeric["w"], numeric["h"])
        actions[key] = HotkeyAction(mode, target, float(duration) if duration is not None else None,
                                    width_range, height_range, count, rect)
    return actions


def configured_effects(data: dict) -> GlitchEngine:
    section = data.get("effects", {})
    if not isinstance(section, dict):
        raise ValueError("'effects' must be a JSON object")
    durations = FX_DEFAULT_DURATIONS.copy()
    overrides = section.get("durations", {})
    if not isinstance(overrides, dict):
        raise ValueError("'effects.durations' must be a JSON object")
    for mode, value in overrides.items():
        if mode not in FX_MODES:
            raise ValueError(f"Unknown effect in 'durations': {mode}")
        if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
            raise ValueError(f"Duration for '{mode}' must be a positive number of seconds")
        durations[mode] = float(value)
    initial = section.get("default_mode", "splitflap")
    if initial not in FX_MODES:
        raise ValueError(f"Unknown 'default_mode': {initial}")
    fps = section.get("fps", 15)
    if type(fps) is not int or fps < 1:
        raise ValueError("'effects.fps' must be a positive integer")
    show_mode = section.get("show_mode", True)
    if not isinstance(show_mode, bool):
        raise ValueError("'effects.show_mode' must be true or false")
    restore_fraction = section.get("rotate_restore_fraction", 0.5)
    if (type(restore_fraction) not in (int, float) or not math.isfinite(restore_fraction)
            or not 0 <= restore_fraction <= 1):
        raise ValueError("'effects.rotate_restore_fraction' must be between 0 and 1")
    fade_in_fraction = section.get("rotate_fade_in_fraction", 0.0)
    if (type(fade_in_fraction) not in (int, float) or not math.isfinite(fade_in_fraction)
            or not 0 <= fade_in_fraction <= 1):
        raise ValueError("'effects.rotate_fade_in_fraction' must be between 0 and 1")
    raw_events = section.get("events", [])
    if not isinstance(raw_events, list):
        raise ValueError("'effects.events' must be a list")
    events = []
    screen_events: list[ScreenGlitch] = []
    for index, item in enumerate(raw_events, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Effect event {index} must be a JSON object")
        if not isinstance(item.get("enabled", True), bool):
            raise ValueError(f"Effect event {index}: 'enabled' must be a boolean")
        if not item.get("enabled", True):
            continue
        event_type = item.get("type", "glitch")
        if event_type not in ("glitch", "scroll"):
            raise ValueError(f"Effect event {index}: unknown type '{event_type}'")
        if event_type == "scroll":
            continue
        mode = item.get("mode", initial)
        if mode not in FX_MODES:
            raise ValueError(f"Effect event {index}: unknown mode {mode}")
        target = item.get("target", "document")
        if target not in ("document", "screen"):
            raise ValueError(f"Effect event {index}: 'target' must be 'document' or 'screen'")
        at = item.get("at")
        duration = item.get("duration", durations[mode])
        if type(at) not in (int, float) or not math.isfinite(at) or at < 0:
            raise ValueError(f"Effect event {index}: 'at' must be a nonnegative number of seconds")
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
            raise ValueError(f"Effect event {index}: 'duration' must be positive")
        if target == "screen":
            # The entire visible viewport; no fixed document x/y/w/h needed.
            screen_events.append(ScreenGlitch(float(at), float(duration), mode))
        else:
            numeric = {}
            for name in ("x", "y", "w", "h"):
                value = item.get(name)
                if type(value) is not int or value < 1:
                    raise ValueError(f"Effect event {index}: '{name}' must be a positive integer")
                numeric[name] = value
            events.append(Glitch(numeric["x"] - 1, numeric["y"] - 1,
                                 numeric["w"], numeric["h"],
                                 float(at), float(duration), mode))
    return GlitchEngine(durations, events, initial, fps, show_mode,
                        float(restore_fraction), float(fade_in_fraction),
                        configured_hotkeys(section), screen_events)


def exact_scroll_steps(at: float, duration: float, distance: int) -> list[ScrollStep]:
    """Distribute an *exact* signed row distance over a fixed duration.

    Use a gentle ease-in/ease-out, with one small scroll impulse per ~3 rows.
    Integer cumulative targets avoid rounding drift; the last step always
    reaches precisely `distance`, regardless of dropped rendering frames.
    """
    direction = 1 if distance > 0 else -1
    magnitude = abs(distance)
    impulses = min(math.ceil(magnitude / 3), max(1, math.ceil(duration * 30)))
    steps: list[ScrollStep] = []
    previous = 0
    for tick in range(1, impulses + 1):
        fraction = tick / impulses
        # Smoothstep (0, 0) to (1, 1): slow start, fast middle, slow end.
        eased = fraction * fraction * (3 - 2 * fraction)
        position = min(magnitude, math.floor(magnitude * eased + 0.5))
        increment = position - previous
        if increment:
            # Schedule the final step at at+duration (and not a frame sooner).
            steps.append(ScrollStep(at + duration * fraction, direction * increment))
        previous = position
    return steps


def configured_scroll_steps(data: dict) -> tuple[ScrollStep, ...]:
    """Compile scroll events into exact, deterministic time-stamped impulses.

    Preferred format: {"type":"scroll", "at": 86, "duration": 1,
                       "distance": 40}.
    Legacy frequency_hz/delta_y events remain supported for old JSON files.
    """
    section = data.get("effects", {})
    if not isinstance(section, dict):
        raise ValueError("'effects' must be a JSON object")
    raw_events = section.get("events", [])
    if not isinstance(raw_events, list):
        raise ValueError("'effects.events' must be a list")
    steps: list[ScrollStep] = []
    for index, item in enumerate(raw_events, start=1):
        if not isinstance(item, dict) or item.get("type") != "scroll":
            continue  # Glitches are parsed by configured_effects().
        if not isinstance(item.get("enabled", True), bool):
            raise ValueError(f"Scroll event {index}: 'enabled' must be a boolean")
        if not item.get("enabled", True):
            continue
        at = item.get("at")
        duration = item.get("duration")
        if type(at) not in (int, float) or not math.isfinite(at) or at < 0:
            raise ValueError(f"Scroll event {index}: 'at' must be >= 0")
        if type(duration) not in (int, float) or not math.isfinite(duration) or duration <= 0:
            raise ValueError(f"Scroll event {index}: 'duration' must be positive")

        if "distance" in item:
            legacy_fields = {"frequency_hz", "delta_y", "jitter", "delta_jitter"} & item.keys()
            if legacy_fields:
                raise ValueError(f"Scroll event {index}: 'distance' cannot be combined with legacy "
                                 f"parameters: {', '.join(sorted(legacy_fields))}")
            distance = item["distance"]
            if type(distance) is not int or distance == 0:
                raise ValueError(f"Scroll event {index}: 'distance' must be a nonzero integer")
            steps.extend(exact_scroll_steps(float(at), float(duration), distance))
            continue

        # Backwards compatibility for already-scripted frequency/delta events.
        frequency = item.get("frequency_hz")
        delta = item.get("delta_y")
        jitter = item.get("jitter", 0.0)
        delta_jitter = item.get("delta_jitter", 0)
        if (type(frequency) not in (int, float) or not math.isfinite(frequency)
                or not 0 < frequency <= 60):
            raise ValueError(f"Scroll event {index}: 'frequency_hz' must be > 0 and <= 60")
        if type(delta) is not int or delta == 0:
            raise ValueError(f"Scroll event {index}: 'delta_y' must be a nonzero integer")
        if (type(jitter) not in (int, float) or not math.isfinite(jitter)
                or not 0 <= jitter <= 0.45):
            raise ValueError(f"Scroll event {index}: 'jitter' must be between 0 and 0.45")
        if type(delta_jitter) is not int or not 0 <= delta_jitter <= 20:
            raise ValueError(f"Scroll event {index}: 'delta_jitter' must be between 0 and 20")
        total_steps = duration * frequency
        if not math.isfinite(total_steps) or total_steps > 200000:
            raise ValueError(f"Scroll event {index}: too many steps (> 200000)")
        count = math.ceil(total_steps)
        rng = random.Random(0x5C7011 ^ index)
        direction = 1 if delta > 0 else -1
        for tick in range(count):
            nominal = tick / frequency
            perturbation = rng.uniform(-jitter, jitter) / frequency if tick else 0.0
            relative_time = nominal + perturbation
            magnitude = max(1, abs(delta) + rng.randint(-delta_jitter, delta_jitter))
            if relative_time < duration:
                steps.append(ScrollStep(float(at + relative_time), direction * magnitude))
    return tuple(sorted(steps, key=lambda step: step.at))


def load_config(path: Path) -> dict:
    """Load a panel layout; all paths inside it are relative to its directory."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Could not load configuration: {error}") from error
    if not isinstance(data, dict):
        raise ValueError("Configuration must be a JSON object")
    if not isinstance(data.get("panels", []), list):
        raise ValueError("'panels' must be a list")
    return data


def configured_video_cache(data: dict, config_path: Path) -> Path | None:
    """Optional project-local cache; all relative paths use the JSON directory."""
    section = data.get("video_cache", {})
    if not isinstance(section, dict):
        raise ValueError("'video_cache' must be a JSON object")
    enabled = section.get("enabled", True)
    if not isinstance(enabled, bool):
        raise ValueError("'video_cache.enabled' must be true or false")
    directory = section.get("directory")
    if directory is not None and (not isinstance(directory, str) or not directory.strip()):
        raise ValueError("'video_cache.directory' must be a nonempty path")
    if not enabled:
        return None
    if directory is None:
        return default_video_cache_dir()
    path = Path(directory).expanduser()
    return (path if path.is_absolute() else config_path.parent / path).resolve()


@dataclass(frozen=True)
class AudioConfig:
    file: Path
    volume: int = 80
    countdown: int = 3
    offset_ms: float = 0.0


def configured_audio(data: dict, config_path: Path | None) -> AudioConfig | None:
    """Read optional mpv playback settings (paths relative to JSON)."""
    section = data.get("audio", {})
    if not isinstance(section, dict):
        raise ValueError("'audio' must be a JSON object")
    enabled = section.get("enabled", False)
    if not isinstance(enabled, bool):
        raise ValueError("'audio.enabled' must be true or false")
    if not enabled:
        return None
    filename = section.get("file")
    if not isinstance(filename, str) or not filename.strip():
        raise ValueError("'audio.file' must specify an audio file")
    volume = section.get("volume", 80)
    if type(volume) is not int or not 0 <= volume <= 100:
        raise ValueError("'audio.volume' must be between 0 and 100")
    countdown = section.get("countdown", 3)
    if type(countdown) is not int or not 0 <= countdown <= 30:
        raise ValueError("'audio.countdown' must be between 0 and 30")
    offset = section.get("offset_ms", 0)
    if type(offset) not in (int, float) or not math.isfinite(offset):
        raise ValueError("'audio.offset_ms' must be a finite number of milliseconds")
    source = Path(filename).expanduser()
    if not source.is_absolute():
        source = (config_path.parent if config_path is not None else Path.cwd()) / source
    source = source.resolve()
    if not source.is_file():
        raise ValueError(f"Audio file not found: {source}")
    return AudioConfig(source, volume, countdown, float(offset))


class MpvAudioPlayer:
    """Prepared, paused audio playback with mpv's position as master clock.

    Communicates through mpv JSON IPC, never its terminal output. The socket is
    private to this invocation and the child is terminated when we exit.
    """

    def __init__(self, config: AudioConfig):
        if shutil.which("mpv") is None:
            raise ValueError("mpv is missing. On Arch: sudo pacman -S mpv")
        self.config = config
        self.temporary = tempfile.TemporaryDirectory(prefix="visualizer-mpv-")
        self.process: subprocess.Popen | None = None
        self.connection: socket.socket | None = None
        self.inbox = bytearray()
        self.request_id = 0
        self.paused = True
        self.last_position = 0.0
        try:
            self._start()
        except Exception:
            self.close()
            raise

    def _start(self) -> None:
        socket_path = str(Path(self.temporary.name) / "ipc.sock")
        command = [
            "mpv", "--no-config", "--no-video", "--force-window=no",
            "--terminal=no", "--input-terminal=no", "--pause", "--idle=yes",
            f"--volume={self.config.volume}", f"--input-ipc-server={socket_path}",
            str(self.config.file),
        ]
        self.process = subprocess.Popen(
            command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE, start_new_session=True,
        )
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            if self.process.poll() is not None:
                detail = self.process.stderr.read().decode("utf-8", "replace").strip()
                raise ValueError(f"mpv could not start audio: {detail}")
            client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                client.connect(socket_path)
            except (FileNotFoundError, ConnectionRefusedError, OSError):
                client.close()
                time.sleep(0.05)
            else:
                self.connection = client
                break
        if self.connection is None:
            raise ValueError("mpv IPC socket is unreachable (timeout)")

        # Wait for the media to be opened before entering the live timeline.
        while time.monotonic() < deadline:
            try:
                response = self._request(["get_property", "time-pos"], timeout=0.5)
            except TimeoutError:
                continue
            position = response.get("data")
            if response.get("error") == "success" and type(position) in (int, float):
                self.last_position = max(0.0, float(position))
                return
            time.sleep(0.05)
        raise ValueError("mpv did not load the audio file in time")

    def _request(self, command: list, timeout: float = 0.3) -> dict:
        connection = self.connection
        if connection is None:
            raise RuntimeError("mpv IPC is not connected")
        self.request_id += 1
        identifier = self.request_id
        message = json.dumps({"command": command, "request_id": identifier}) + "\n"
        connection.sendall(message.encode("utf-8"))
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while b"\n" in self.inbox:
                line, _, remaining = self.inbox.partition(b"\n")
                self.inbox = bytearray(remaining)
                try:
                    response = json.loads(line)
                except (UnicodeError, json.JSONDecodeError):
                    continue
                if isinstance(response, dict) and response.get("request_id") == identifier:
                    return response
            readable, _, _ = select.select([connection], [], [], max(0, deadline - time.monotonic()))
            if not readable:
                break
            received = connection.recv(65536)
            if not received:
                raise RuntimeError("mpv closed the control connection")
            self.inbox.extend(received)
        raise TimeoutError("mpv did not respond to a control request in time")

    def seek(self, seconds: float) -> None:
        """Seek the prepared, still-paused player before the visual timeline starts."""
        if not math.isfinite(seconds) or seconds < 0:
            raise ValueError("Audio start position must be a nonnegative number of seconds")
        if seconds == 0:
            return
        response = self._request(["seek", seconds, "absolute+exact"], timeout=2.0)
        if response.get("error") != "success":
            raise RuntimeError(f"mpv could not seek to {seconds:.3f}s: {response.get('error')}")
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline:
            position_response = self._request(["get_property", "time-pos"], timeout=1.0)
            status_response = self._request(["get_property", "seeking"], timeout=1.0)
            position = position_response.get("data")
            if (position_response.get("error") == "success"
                    and type(position) in (int, float)
                    and abs(float(position) - seconds) < 0.15
                    and status_response.get("data") is False):
                self.last_position = max(0.0, float(position))
                return
            time.sleep(0.03)
        raise TimeoutError(f"mpv seek to {seconds:.3f}s not confirmed")

    def set_paused(self, paused: bool) -> None:
        response = self._request(["set_property", "pause", paused], timeout=1.0)
        if response.get("error") != "success":
            raise RuntimeError(f"mpv could not toggle pause: {response.get('error')}")
        self.paused = paused

    def position(self) -> float:
        if self.process is None or self.process.poll() is not None:
            raise RuntimeError("mpv exited unexpectedly")
        response = self._request(["get_property", "time-pos"])
        value = response.get("data")
        if response.get("error") == "success" and type(value) in (int, float):
            self.last_position = max(0.0, float(value))
        # At EOF with --idle=yes time-pos becomes unavailable. Freeze then.
        return self.last_position

    def close(self) -> None:
        if self.connection is not None:
            try:
                self._request(["quit"], timeout=0.2)
            except (OSError, RuntimeError, TimeoutError):
                pass
            self.connection.close()
            self.connection = None
        if self.process is not None:
            if self.process.poll() is None:
                self.process.terminate()
                try:
                    self.process.wait(timeout=1.0)
                except subprocess.TimeoutExpired:
                    self.process.kill()
                    self.process.wait()
            if self.process.stderr is not None:
                self.process.stderr.close()
            self.process = None
        self.temporary.cleanup()


def configured_panels(data: dict, config_path: Path, columns: int) -> list[AnimatedPanel]:
    """Build independently animated panels from a JSON configuration."""
    result: list[AnimatedPanel] = []
    cache_dir = configured_video_cache(data, config_path)
    for index, spec in enumerate(data.get("panels", []), start=1):
        prefix = f"Panel {index}"
        if not isinstance(spec, dict):
            raise ValueError(f"{prefix}: entry must be a JSON object")
        if not isinstance(spec.get("enabled", True), bool):
            raise ValueError(f"{prefix}: 'enabled' must be true or false")
        if not spec.get("enabled", True):
            continue

        dimensions = {}
        for key in ("x", "y", "w", "h", "fps"):
            value = spec.get(key)
            if type(value) is not int or value < 1:
                raise ValueError(f"{prefix}: '{key}' must be a positive integer")
            dimensions[key] = value
        x, y, w, h, fps = (dimensions[key] for key in ("x", "y", "w", "h", "fps"))
        if x + w - 1 > columns:
            raise ValueError(f"{prefix}: extends beyond {columns} columns")

        mode = spec.get("mode", "ascii")
        if mode not in ("ascii", "blocks"):
            raise ValueError(f"{prefix}: 'mode' must be 'ascii' or 'blocks'")
        palette = spec.get("palette", DEFAULT_PALETTE if mode == "ascii" else BLOCK_PALETTE)
        if not isinstance(palette, str) or len(palette) < 2 or any(
            character_width(ch) != 1 for ch in palette
        ):
            raise ValueError(f"{prefix}: 'palette' needs at least two single-cell characters")
        edge = spec.get("block_edge", 70)
        if type(edge) is not int or not 1 <= edge <= 255:
            raise ValueError(f"{prefix}: 'block_edge' must be between 1 and 255")
        invert = spec.get("invert", False)
        if not isinstance(invert, bool):
            raise ValueError(f"{prefix}: 'invert' must be true or false")
        demo = spec.get("demo", False)
        if not isinstance(demo, bool):
            raise ValueError(f"{prefix}: 'demo' must be true or false")
        filename = spec.get("video")
        if demo and filename:
            raise ValueError(f"{prefix}: use either 'demo' or 'video', not both")
        if not demo and (not isinstance(filename, str) or not filename):
            raise ValueError(f"{prefix}: 'video' is missing")

        if demo:
            frames = synthetic_frames(w, h, fps)
        else:
            source = (config_path.parent / filename).resolve()
            try:
                frames = decode_video(source, w, h, fps, palette, invert, mode, edge,
                                      cache_dir=cache_dir)
            except ValueError as error:
                raise ValueError(f"{prefix}: {error}") from error
        result.append(AnimatedPanel(x - 1, y - 1, w, h, fps, frames))
    return result


class ScrollView:
    def __init__(
        self, lines: list[str], maximum_columns: int, wheel_lines: int,
        panels: list[AnimatedPanel] | None = None,
        effects: GlitchEngine | None = None,
        scroll_steps: tuple[ScrollStep, ...] = (),
    ):
        self.lines = lines
        self.maximum_columns = maximum_columns
        self.wheel_lines = wheel_lines
        self.panels = panels or []
        self.effects = effects
        self.scroll_steps = scroll_steps
        self.next_scroll_step = 0
        self.top = 0
        self.columns = 0
        self.rows = 0
        self.previous: list[str] = []

    @property
    def last_top(self) -> int:
        document_end = max(
            len(self.lines),
            max((panel.row + panel.height for panel in self.panels), default=0),
            max((effect.y + effect.h for effect in self.effects.scripted), default=0)
            if self.effects is not None else 0,
        )
        return max(0, document_end - self.rows)

    def scroll(self, amount: int) -> bool:
        new_top = max(0, min(self.top + amount, self.last_top))
        if new_top == self.top:
            return False
        self.top = new_top
        return True

    def advance_scripted_scroll(self, elapsed: float) -> None:
        """Apply each due step exactly once, even when frames are dropped."""
        while (self.next_scroll_step < len(self.scroll_steps)
               and self.scroll_steps[self.next_scroll_step].at <= elapsed):
            self.scroll(self.scroll_steps[self.next_scroll_step].delta_y)
            self.next_scroll_step += 1

    def start_at(self, elapsed: float, terminal_rows: int) -> None:
        """Reconstruct the scheduled viewport before starting a later passage.

        Only scripted scroll steps can be replayed. Interactive mouse-wheel
        movements from an earlier take are intentionally not reconstructed.
        """
        self.rows = max(1, terminal_rows)
        self.top = 0
        self.next_scroll_step = 0
        self.advance_scripted_scroll(elapsed)
        self.previous = []

    def refresh(self, force: bool = False, elapsed: float = 0.0,
                clock_label: str | None = None) -> None:
        size = os.get_terminal_size(sys.stdout.fileno())
        columns = max(1, min(size.columns, self.maximum_columns))
        rows = max(1, size.lines)

        if (columns, rows) != (self.columns, self.rows):
            self.columns, self.rows = columns, rows
            self.top = min(self.top, self.last_top)
            self.previous = []
            force = True

        self.advance_scripted_scroll(elapsed)

        active = [(panel, panel.frame_at(elapsed)) for panel in self.panels
                  if panel.row < self.top + rows and panel.row + panel.height > self.top]
        active_effects = (self.effects.active(elapsed, self.top, columns, rows)
                          if self.effects is not None else [])
        hud_active = (self.effects is not None and self.effects.show_mode
                      and 0 <= elapsed - self.effects.mode_changed_at < 1.3)
        view = []
        for screen_row in range(rows):
            world_row = self.top + screen_row
            line = self.lines[world_row] if world_row < len(self.lines) else ""
            overlays = [(panel, frame[world_row - panel.row]) for panel, frame in active
                        if panel.row <= world_row < panel.row + panel.height]
            has_effect = any(effect.y <= world_row < effect.y + effect.h
                             for effect in active_effects)
            has_preview = (self.effects is not None and self.effects.preview is not None
                           and self.effects.preview[1] <= world_row
                           < self.effects.preview[1] + self.effects.preview[3])
            has_hud = hud_active and screen_row == 0
            has_clock = bool(clock_label) and screen_row == 0
            if not (overlays or has_effect or has_preview or has_hud or has_clock):
                view.append(fit_line(line, columns))
                continue

            cells = expand_cells(line, columns)
            for panel, frame_line in overlays:
                # An overlay replaces its box interior, including black pixels.
                if panel.column < columns:
                    start = max(0, panel.column)
                    end = min(columns, panel.column + panel.width)
                    cells[start:end] = list(frame_line[start - panel.column:end - panel.column])
            styles = [""] * columns
            if self.effects is not None:
                self.effects.paint_row(cells, styles, world_row, elapsed, active_effects)
                if has_hud:
                    label = f" FX: {self.effects.mode.upper()} "
                    start = max(0, columns - len(label))
                    for column, character in enumerate(label[:columns - start], start):
                        cells[column] = character
                        styles[column] = "\x1b[1;7m"
            if has_clock:
                # Same first-row overlay as the old "AUDIO START" countdown.
                # Render in the normal diffed frame so redraws and scrolling
                # cannot erase the clock. Do not insert a new document row.
                clock_text = f" {clock_label} "[:columns]
                first_col = max(0, (columns - len(clock_text)) // 2)
                for column, character in enumerate(clock_text, first_col):
                    cells[column] = character
                    styles[column] = "\x1b[1;7m"
            view.append(styled_cells(cells, styles))

        output = [ESC + "[2J"] if force else []
        for row, line in enumerate(view):
            if force or row >= len(self.previous) or line != self.previous[row]:
                # The clear-to-end also removes remnants of the previous line.
                output.append(f"{ESC}[{row + 1};1H{line}{ESC}[K")
        if output:
            os.write(sys.stdout.fileno(), "".join(output).encode("utf-8"))
        self.previous = view


def parse_events(buffer: bytearray) -> list[tuple[str, int | tuple[int, int]]]:
    """Extract terminal input; leave unfinished escape sequences buffered."""
    events: list[tuple[str, int | tuple[int, int]]] = []
    while buffer:
        if buffer.startswith(b"\x1b[<"):
            match = SGR_MOUSE.match(buffer)
            if match:
                code = int(match.group(1))
                button = code & 0b11000011
                pos = (int(match.group(2)) - 1, int(match.group(3)) - 1)
                if match.group(4) == b"M" and button in (64, 65):
                    events.append(("wheel", -1 if button == 64 else 1))
                elif code & 32 and code & 3 == 0:
                    events.append(("left_drag", pos))
                elif match.group(4) == b"m" and code & 3 == 0:
                    events.append(("left_up", pos))
                elif match.group(4) == b"M" and code & 3 == 0:
                    events.append(("left_down", pos))
                elif match.group(4) == b"M" and code & 3 == 2:
                    events.append(("right_down", pos))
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
                    (b"", b"P"): ("fx_key", 0),
                    (b"", b"Q"): ("fx_key", 1),
                    (b"", b"R"): ("fx_key", 2),
                    (b"", b"S"): ("fx_key", 3),
                    (b"11", b"~"): ("fx_key", 0),
                    (b"12", b"~"): ("fx_key", 1),
                    (b"13", b"~"): ("fx_key", 2),
                    (b"14", b"~"): ("fx_key", 3),
                    (b"15", b"~"): ("hotkey", 5),
                    (b"17", b"~"): ("hotkey", 6),
                    (b"18", b"~"): ("hotkey", 7),
                    (b"19", b"~"): ("hotkey", 8),
                    (b"20", b"~"): ("hotkey", 9),
                    (b"21", b"~"): ("hotkey", 10),
                    (b"23", b"~"): ("hotkey", 11),
                    (b"24", b"~"): ("hotkey", 12),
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
        elif buffer.startswith(b"\x1bO"):
            # Xterm SS3 function keys, used by many terminal emulators.
            if len(buffer) < 3:
                break
            key = buffer[2]
            if key in b"PQRS":
                events.append(("fx_key", b"PQRS".index(key)))
            del buffer[:3]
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
            elif key == "m":
                events.append(("mode", 0))
    return events


def run(view: ScrollView, source: Path | None, audio_config: AudioConfig | None = None,
        start_at: float = 0.0, clock: bool = True) -> None:
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("Run directly in a compatible terminal (TTY required).")

    stdin_fd = sys.stdin.fileno()
    stdout_fd = sys.stdout.fileno()
    old_mode = termios.tcgetattr(stdin_fd)
    # Videos are already decoded. Prepare audio *paused* before changing the
    # terminal screen, so slow media loading cannot affect song synchronization.
    audio = MpvAudioPlayer(audio_config) if audio_config is not None else None
    try:
        # The requested time is expressed in the *visual* timeline. Preserve
        # audio.offset_ms by seeking the physical audio timeline accordingly.
        if audio is not None and start_at > 0:
            audio.seek(max(0.0, start_at - audio.config.offset_ms / 1000.0))
    except Exception:
        if audio is not None:
            audio.close()
        raise
    # Replay prior scheduled scroll events before painting the first screen.
    view.start_at(start_at, os.get_terminal_size(stdout_fd).lines)
    input_buffer = bytearray()
    clock_started = time.monotonic() - start_at
    frozen_at: float | None = None
    maximum_fps = max([panel.fps for panel in view.panels]
                      + ([view.effects.fps] if view.effects is not None else [1]))
    frame_timeout = min(0.15, 0.5 / maximum_fps)
    drag_anchor: tuple[int, int] | None = None
    drag_current: tuple[int, int] | None = None
    def refresh_at_song_time(*, force: bool = False) -> None:
        # Read mpv's master clock only once for both the overlay and picture.
        elapsed = animation_time()
        label = (SongClock.label(elapsed, audio=audio is not None,
                                 paused=audio.paused if audio is not None else frozen_at is not None)
                 if clock else None)
        view.refresh(force=force, elapsed=elapsed, clock_label=label)

    def document_position(pos: tuple[int, int]) -> tuple[int, int]:
        col = max(0, min(pos[0], view.columns - 1))
        row = max(0, min(pos[1], view.rows - 1)) + view.top
        return col, row

    def animation_time() -> float:
        if audio is not None:
            return max(0.0, audio.position() + audio.config.offset_ms / 1000.0)
        return frozen_at if frozen_at is not None else time.monotonic() - clock_started

    try:
        tty.setcbreak(stdin_fd)
        # Alternate screen, hide cursor, disable autowrap; SGR mouse with drag.
        os.write(stdout_fd, (
            ESC + "[?1049h" + ESC + "[?25l" + ESC + "[?7l"
            + ESC + "[?1006h" + ESC + "[?1000h" + ESC + "[?1002h"
        ).encode())
        view.refresh(force=True, elapsed=-1.0 if audio is not None else animation_time(),
                     clock_label=(SongClock.label(start_at, audio=audio is not None,
                                                  ready=audio is not None)
                                  if clock else None))

        if audio is not None:
            # Count down only after media initialization and first terminal paint.
            # The first recorded seconds can be trimmed in Kdenlive if desired.
            for remaining in range(audio.config.countdown, 0, -1):
                start = time.monotonic()
                view.refresh(elapsed=-1.0,
                             clock_label=f"AUDIO START IN {remaining}")
                time.sleep(max(0.0, 1.0 - (time.monotonic() - start)))
            view.refresh(force=True, elapsed=-1.0,
                         clock_label="AUDIO START" if clock else None)
            audio.set_paused(False)
            refresh_at_song_time()

        while True:
            # Polling also detects terminal resizes without signal handlers.
            readable, _, _ = select.select([stdin_fd], [], [], frame_timeout)
            if not readable:
                refresh_at_song_time()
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
                    if audio is not None:
                        audio.set_paused(not audio.paused)
                    elif frozen_at is None:
                        frozen_at = time.monotonic() - clock_started
                    else:
                        clock_started = time.monotonic() - frozen_at
                        frozen_at = None
                elif command == "mode" or command == "right_down":
                    if view.effects is not None:
                        view.effects.cycle_mode(animation_time())
                elif command == "fx_key" and isinstance(amount, int):
                    if view.effects is not None:
                        view.effects.set_mode(FX_MODES[amount], animation_time())
                elif command == "hotkey" and isinstance(amount, int):
                    if view.effects is not None:
                        view.effects.trigger_hotkey(f"F{amount}", view.top,
                                                    view.columns, view.rows, animation_time())
                elif command == "left_down" and isinstance(amount, tuple):
                    if view.effects is not None:
                        drag_anchor = document_position(amount)
                        drag_current = drag_anchor
                        view.effects.preview = rectangle(drag_anchor, drag_anchor)
                elif command == "left_drag" and isinstance(amount, tuple):
                    if view.effects is not None and drag_anchor is not None:
                        drag_current = document_position(amount)
                        view.effects.preview = rectangle(drag_anchor, drag_current)
                elif command == "left_up" and isinstance(amount, tuple):
                    if view.effects is not None and drag_anchor is not None:
                        drag_current = document_position(amount)
                        if drag_anchor == drag_current:
                            target = word_rectangle(view.lines, drag_anchor[0], drag_anchor[1], view.columns)
                        else:
                            target = rectangle(drag_anchor, drag_current)
                        view.effects.preview = None
                        view.effects.trigger(target, animation_time())
                    drag_anchor = None
                    drag_current = None
            refresh_at_song_time()
    finally:
        # Always restore mouse handling and the original terminal screen.
        try:
            os.write(stdout_fd, (
                ESC + "[?1002l" + ESC + "[?1000l" + ESC + "[?1006l" + ESC + "[?7h"
                + ESC + "[?25h" + ESC + "[0m" + ESC + "[?1049l"
            ).encode())
        finally:
            try:
                termios.tcsetattr(stdin_fd, termios.TCSADRAIN, old_mode)
            finally:
                if audio is not None:
                    audio.close()


def main() -> None:
    """Keep the CLI intentionally small; use JSON for the actual production."""
    parser = argparse.ArgumentParser(
        description="ASCII-art music visualizer (see README.md for JSON settings)",
    )
    parser.add_argument("file", nargs="?", type=Path,
                        help="UTF-8 art file; overrides ascii_file in JSON")
    parser.add_argument("--config", type=Path,
                        help="JSON project configuration (paths relative to this file)")
    parser.add_argument("--demo", action="store_true",
                        help="Show generated screens instead of loading an ASCII file")
    parser.add_argument("--start-at", type=float, metavar="SECONDS",
                        help="Start at this song time, overriding JSON start_at")
    parser.add_argument("--columns", type=int, default=120,
                        help="Canvas width when not set in JSON (default: 120)")
    args = parser.parse_args()

    try:
        config = load_config(args.config) if args.config is not None else {}
    except ValueError as error:
        parser.error(str(error))

    columns = config.get("columns", args.columns)
    wheel_lines = config.get("wheel_lines", 3)
    for key, value in (("columns", columns), ("wheel_lines", wheel_lines)):
        if type(value) is not int or value < 1:
            parser.error(f"'{key}' must be a positive integer")

    start_at = args.start_at if args.start_at is not None else config.get("start_at", 0.0)
    if type(start_at) not in (int, float) or not math.isfinite(start_at) or start_at < 0:
        parser.error("--start-at / 'start_at' must be a finite number >= 0")

    # Old 'title_clock' remains a compatibility alias. The clock actually
    # appears in the first terminal row, never in the window decoration.
    clock = config.get("clock", config.get("title_clock", True))
    if not isinstance(clock, bool):
        parser.error("'clock' must be true or false")

    source = args.file
    if source is None and not args.demo and "ascii_file" in config:
        name = config["ascii_file"]
        if not isinstance(name, str) or not name.strip():
            parser.error("'ascii_file' must be a non-empty path")
        source = args.config.parent / name
    if source is None and not args.demo:
        parser.error("Provide an ASCII file or use --demo")

    try:
        lines = demo_lines() if args.demo else load_lines(source)
        if args.config is not None:
            panels = configured_panels(config, args.config, columns)
        elif args.demo:
            # Keep the no-config demo self-contained (no media files needed).
            width = min(24, columns)
            col = min(8, columns - width + 1)
            panels = [AnimatedPanel(col - 1, 27, width, 9, 10,
                                    synthetic_frames(width, 9, 10))]
        else:
            panels = []
        effects = configured_effects(config)
        scroll_steps = configured_scroll_steps(config)
        audio_config = configured_audio(config, args.config)
    except (OSError, UnicodeError, ValueError) as error:
        parser.error(str(error))

    widest = max(map(display_width, lines), default=0)
    terminal_width = os.get_terminal_size(sys.stdout.fileno()).columns if sys.stdout.isatty() else 0
    if terminal_width and widest > min(columns, terminal_width):
        print(
            f"Note: source spans {widest} cells; only "
            f"{min(columns, terminal_width)} will be shown. Adjust the terminal.",
            file=sys.stderr,
        )
    try:
        run(ScrollView(lines, columns, wheel_lines, panels, effects, scroll_steps),
            None if args.demo else source, audio_config, float(start_at), clock)
    except KeyboardInterrupt:
        pass
    except (ValueError, RuntimeError, TimeoutError, OSError) as error:
        parser.exit(1, f"Visualizer/audio: {error}\n")


if __name__ == "__main__":
    main()
