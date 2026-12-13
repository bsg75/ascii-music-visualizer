# ASCII Music Visualizer

A scrollable, interactive **terminal-based music visualizer**. Compose your screens in a long UTF-8 text file, overlay one or more videos as ASCII or Unicode block characters, and perform live or scripted glitch effects. Run it in [cool-retro-term](https://github.com/Swordfish90/cool-retro-term) to apply its CRT look to **both** the static text and animated video panels.

Designed for making screen recordings with OBS and editing takes in Kdenlive. Developed and tested on Linux with KDE Plasma/Wayland and cool-retro-term. Other ANSI-compatible terminal emulators may work; mouse and function-key behavior varies by terminal.

Showcase video are here:
[sg75 - Resonsant Drops](https://youtu.be/EDQq5Q1_lCM)
[sg75 - Resonsant Drops - Teaser](https://youtube.com/shorts/6fpr6Nj_5zQ)

The examples in this repo were used to produce these two videos.

## Requirements

- **Python 3.10+** (standard library only; no `pip install` required)
- A **Unix-like terminal** with ANSI escape sequences, UTF-8/Unicode, and mouse-event support; this program uses `termios` and is not intended for native Windows terminals
- **FFmpeg** for real video panels (`video`); not needed for the built-in demo panel
- **mpv** for synchronized audio playback (`audio.enabled: true`); not needed when audio is disabled
- Optional: cool-retro-term for CRT glow, curvature, and phosphor effects; OBS Studio for recording

Arch Linux: `sudo pacman -S python ffmpeg mpv cool-retro-term obs-studio`

## Quick start

Place `visualizer.py` and `visualizer.example.json` in a working directory:

```bash
# Fully self-contained test (demo text and demo animation)
python3 visualizer.py --demo --config visualizer.example.json

# Your own ASCII screens, with configuration from visualizer.json
python3 visualizer.py --config visualizer.json

# Rehearse a particular musical passage; no need to replay the intro
python3 visualizer.py --config visualizer.json --start-at 86.28

# Explicitly supply the text file (overrides the JSON ascii_file)
python3 visualizer.py screens.txt --config visualizer.json
```

To start a project, copy `visualizer.example.json` to `visualizer.json`. Create `screens.txt`, a **single text file** with all your screens **stacked vertically**, including any blank lines between them. Adjust the panel coordinates and enable your own video files. Files referenced in the JSON are resolved **relative to the JSON file's directory**. If the file contains a long set of screens, only the terminal-sized viewport is rendered; use the mouse wheel to scroll.

The command line intentionally has only `file`, `--config`, `--demo`, `--start-at` and `--columns`. Panel/video parameters and wheel sensitivity belong in JSON. `--columns` is used when JSON does not define `columns`. Run `python3 visualizer.py --help` for details.

> **Safety note:** Some glitch modes create rapid flashes, especially when repeatedly triggered across a large area. Avoid or reduce intense flashing if you are publishing content for a broad audience; consider a photosensitivity warning when appropriate.

## Controls

| Input | Action |
| --- | --- |
| Mouse wheel | Scroll (`wheel_lines` document lines per wheel notch) |
| Up / Down, `k` / `j` | Scroll by one document line |
| Page Up / Page Down | Scroll by one viewport |
| Home / End, `g` / `G` | Jump to beginning / end |
| Left click | Glitch the clicked word; in ASCII graphics, a single character may be affected |
| Left drag | Draw a rectangular outline; release to glitch the selected rectangle |
| Right click or `m` | Cycle the mouse glitch mode |
| F1 / F2 / F3 / F4 | Select `highlight` / `rotate` / `splitflap` / `corruption` for mouse actions |
| F5–F12 | Trigger configured effects without changing the mouse mode |
| Space | Pause/resume the timeline (and mpv audio, when enabled) |
| `r` | Reload the text file (panels and JSON are not reloaded) |
| `q` | Exit and restore normal terminal input and screen |

All coordinates are in **terminal character cells**, not pixels. The app uses the alternate screen and restores terminal mouse mode and cursor when it exits. The timeline clock appears as a compact overlay in the **first visible terminal row**, not in the window decoration. Set `"clock": false` to hide it during a final recording.

## Configuration reference (`visualizer.json`)

### Top-level settings

| Key | Type / default | Meaning |
| --- | --- | --- |
| `ascii_file` | string; required unless CLI `file` or `--demo` | Path to UTF-8 screens file |
| `columns` | integer; `120` | Maximum document width in terminal cells (actual viewport cannot exceed terminal width) |
| `wheel_lines` | positive integer; `3` | Lines per mouse wheel step |
| `start_at` | number; `0.0` | Initial timeline position in seconds; overridden by CLI `--start-at` |
| `clock` | boolean; `true` | Show song time in the first terminal row (`AUDIO 86.28` / `TIME 86.28`) |
| `audio` | object; optional | Music player and time synchronization |
| `video_cache` | object; optional | Persistent decoded ASCII video frames |
| `effects` | object; optional | Effect settings, hotkeys and scripted events |
| `panels` | array; `[]` | Animated panels in document coordinates |

The legacy `title_clock` key is also recognized if `clock` is absent, but it **no longer controls the actual window title**.

### Audio (`audio`)

```json
"audio": {
  "enabled": true,
  "file": "media/song.wav",
  "volume": 80,
  "countdown": 3,
  "offset_ms": -50
}
```

| Key | Type / default | Meaning |
| --- | --- | --- |
| `enabled` | boolean; `false` | Start an mpv instance and use its playback position as master timeline |
| `file` | string; required when enabled | Audio file path, relative to JSON |
| `volume` | integer 0–100; `80` | mpv volume |
| `countdown` | integer 0–30; `3` | Seconds of pre-roll after loading; starts before audio is unpaused |
| `offset_ms` | finite number; `0` | Adds a visual timeline offset in milliseconds; e.g., `-50` shows panels/events 50 ms later relative to audio |

All video panels and scripted events use a shared **song time in seconds**. When audio is enabled, mpv is prepared **paused** before rendering/starting, and its reported position is the time source. With audio off, the app uses a monotonic timer. Pausing pauses both the audio and visual timeline. Use OBS to record optional reference audio, then use your final mastered audio in the editor.

**Important timing details:** Video panels select frames from the shared timeline, so dropping terminal redraws does not accumulate drift. A low panel `fps` still means coarse temporal sampling. Align exported source clips to song time 0 and use the same song-length clips where possible. After reaching a panel's last frame, it **loops**. A small fixed audiovisual output delay may remain and can be calibrated with `offset_ms`.

### Video cache (`video_cache`)

```json
"video_cache": {
  "enabled": true,
  "directory": ".visualizer-cache"
}
```

- When enabled (the default), decoded ASCII/Unicode frames are stored as compressed files. If `directory` is omitted, the normal user cache directory (`~/.cache/visualizer` or `$XDG_CACHE_HOME/visualizer`) is used.
- When the directory is relative, it is interpreted relative to the JSON file.
- Cache keys include file path/size/timestamps plus decode settings such as resolution, FPS, mode, palette and inversion. Changing any of these causes fresh decoding; existing cache files are not automatically deleted.
- Deleting the cache directory is safe: the next run rebuilds it. This cache speeds up **loading**, not playback.

### Animated panels (`panels`)

```json
"panels": [
  {
    "enabled": true,
    "video": "videos/fft.mp4",
    "x": 49, "y": 25,
    "w": 21, "h": 8,
    "fps": 15,
    "mode": "blocks",
    "block_edge": 10,
    "invert": true
  },
  {
    "enabled": true,
    "demo": true,
    "x": 3, "y": 25,
    "w": 20, "h": 8,
    "fps": 10,
    "mode": "ascii"
  }
]
```

| Key | Type / default | Meaning |
| --- | --- | --- |
| `enabled` | boolean; `true` | Disable a panel without removing its entry |
| `video` | string | Video path (required unless `demo` is true) |
| `demo` | boolean; `false` | Generate a synthetic equalizer; cannot be combined with `video` |
| `x`, `y` | positive integers | **1-based document** column/row of panel's upper-left corner |
| `w`, `h` | positive integers | Width and height in terminal cells; panel must fit inside `columns` |
| `fps` | positive integer | FFmpeg sampling rate / animation rate for this panel |
| `mode` | `ascii` (default) or `blocks` | Grayscale character ramp or shaded/half-block rendering |
| `palette` | string; mode-dependent default | Dark-to-light character palette; every glyph must occupy one terminal cell |
| `block_edge` | integer 1–255; `70` | In block mode, brightness difference threshold for `▀`/`▄` rather than shaded blocks |
| `invert` | boolean; `false` | Invert input video brightness |

For `ascii`, the default palette is `" .:-=+*#%@"`. For `blocks`, it is `" ░▒▓█"`. Block mode samples two vertical brightness values per terminal row to decide between `░▒▓█` and `▀▄`. Increasing `fps`, `w`, `h`, or the number of panels increases preprocessing time, memory use, and drawing load. Every panel is decoded before playback begins; decoded files may be large for long songs.

Panels **replace** characters within their rectangular region. Later effects are drawn on top, so both static art and animated panels receive the same glitch treatment and cool-retro-term appearance. The rest of the text document remains unchanged.

### Effects (`effects`)

```json
"effects": {
  "default_mode": "splitflap",
  "fps": 15,
  "show_mode": true,
  "rotate_fade_in_fraction": 0.1,
  "rotate_restore_fraction": 0.5,
  "durations": {
    "highlight": 0.65,
    "rotate": 1.5,
    "splitflap": 2.2,
    "corruption": 2.2
  },
  "hotkeys": {},
  "events": []
}
```

| Key | Type / default | Meaning |
| --- | --- | --- |
| `default_mode` | one of the four modes; `splitflap` | Initial mouse-action mode |
| `fps` | positive integer; `15` | Visual update rate for glitch animation |
| `show_mode` | boolean; `true` | Briefly show the selected mode in the top-right of the viewport |
| `rotate_fade_in_fraction` | number 0–1; `0.0` | Proportion of a rotate effect used for gradual activation; `0` = immediate |
| `rotate_restore_fraction` | number 0–1; `0.5` | Proportion of a rotate effect used for gradual restoration; `0` = abrupt |
| `durations` | object; defaults shown above | Default duration in seconds of each mode |
| `hotkeys` | object | Overrides for F5–F12; built-in defaults apply if omitted |
| `events` | array | Timeline events, both glitches and scripted scrolls |

The four glitch modes are `highlight` (bright/reverse-color pulses), `rotate` (character cycling), `splitflap` (staggered mechanical-looking character changes), and `corruption` (noise that builds and fades). If both rotate fractions are used, keeping their **sum at or below 1.0** gives a clear middle phase.

### Hotkeys (`effects.hotkeys`)

Keys `F1`–`F4` always select the mouse effect mode. `F5`–`F12` can be customized individually:

```json
"hotkeys": {
  "F5":  {"mode": "highlight", "target": "screen"},
  "F9":  {"mode": "rotate", "target": "random", "w": [12, 36], "h": [2, 8], "count": 3, "duration": 2.5},
  "F12": {"mode": "splitflap", "target": "rect", "x": 20, "y": 145, "w": 40, "h": 6}
}
```

- `mode`: any of the four effect modes.
- `target: "screen"`: entire visible viewport at trigger time.
- `target: "random"`: `count` random rectangles within the visible viewport (`count`: integer 1–16); `w`/`h` are positive integer sizes or `[min, max]` ranges.
- `target: "rect"`: fixed **document** rectangle with positive 1-based `x`, `y`, `w`, `h`.
- `duration`: optional positive number; overrides the mode's standard duration.
- `enabled: false` (or `null`) disables a key. Keys not listed retain built-in defaults: F5–F8 are the four full-screen modes; F9–F12 are random-region modes.

### Scripted glitches (`effects.events`)

An event without `type` defaults to a glitch. Times are **seconds since the start of the song**, not time since the current rehearsal start:

```json
"events": [
  {"at": 51.60, "mode": "corruption", "target": "screen"},
  {"at": 86.10, "mode": "splitflap", "target": "screen", "duration": 2.2},
  {"at": 110.00, "mode": "rotate", "target": "document",
   "x": 7, "y": 152, "w": 104, "h": 25}
]
```

| Key | Type / default | Meaning |
| --- | --- | --- |
| `enabled` | boolean; `true` | Include the event or skip it |
| `type` | `glitch` (default) | May be omitted for glitch events |
| `at` | nonnegative number | Timeline trigger position in seconds |
| `mode` | one of four effects; defaults to `default_mode` | Visual effect |
| `target` | `document` (default) or `screen` | Coordinate system |
| `x`, `y`, `w`, `h` | positive integers; required for `document` | Fixed document rectangle (1-based coordinates) |
| `duration` | positive number; default from `durations` | Effect length in seconds |

**Common pitfall:** `"y": 1` means **line 1 of `screens.txt`**, not the first *visible* line. After scrolling, a fixed document event at `y: 1` may trigger entirely offscreen. Use `"target": "screen"` when the entire currently visible screen should glitch. That effect follows the visible viewport while it is active.

### Scripted scrolling (`effects.events`)

Prefer the exact-distance format:

```json
"events": [
  {"type": "scroll", "at": 64.28, "duration": 1.4, "distance": 32},
  {"type": "scroll", "at": 86.28, "duration": 1.0, "distance": -12}
]
```

| Key | Type / default | Meaning |
| --- | --- | --- |
| `type` | **`scroll`** | Distinguishes scrolling from glitches |
| `enabled` | boolean; `true` | Enable or disable this transition |
| `at` | nonnegative number | When the transition begins, in song seconds |
| `duration` | positive number | Time over which the movement is distributed |
| `distance` | nonzero integer | Exact **signed number of lines** to move (+ down, − up) |

Scrolls use small stepped impulses with smoothstep ease-in/ease-out, not a jump. Missed redraws catch up with scheduled movement. Actual position is clamped at the start/end of the document, and manual scrolling can of course change the final viewport. The legacy `frequency_hz`, `delta_y`, `jitter`, `delta_jitter` format is still understood for older projects, but the simpler exact-distance format is recommended.

### Rehearsal and timeline seeking

Use `--start-at 86.28` for editing a single scene without replaying the full song. It sets the master clock, seeks the audio (if enabled), selects the corresponding video frames, and **replays prior scripted scrolling** to reconstruct the viewport. Glitch events already active at that moment are shown; completed ones are not. Earlier *manual* mouse-wheel movements and manual hotkeys cannot be reconstructed. If you need predictable rehearsals, script the important transitions.

### Recording / editing tips

- Set the terminal's character grid to the size you designed for, then capture that window or a cropped region in OBS. `120 × 34` cells are not a fixed pixel size: cool-retro-term profiles can have different glyph metrics and screen curvature.
- Keep the OBS canvas/output size matched to the actual captured area and disable unwanted source scaling or border cropping. For cuts between different terminal profiles, align/transform each take in the editor.
- Make synchronized panel clips in Ardour or Kdenlive with the **same origin** in the song. Record audio as an optional reference track, but replace it with the original audio master in the final edit.
- Test short passages with `--start-at`, then hide the clock with `"clock": false` for recording.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| Missing/lost characters on the right | Terminal narrower than `columns`, wide Unicode glyphs, or panel outside the text canvas |
| Mausrad doesn't navigate | Terminal must pass SGR mouse events to the foreground program |
| Scheduled glitch is invisible | Document coordinates (`x`, `y`) may be above/below current viewport; use `"target":"screen"` |
| An animated panel stops/loops unexpectedly | Video ends; panels automatically loop their available frames |
| Audio doesn't start | `mpv` executable present, audio file exists, output device available; try `"audio.enabled": false` for testing |
| Video decode fails | Install FFmpeg, verify video path, and ensure the first video stream is decodable |
| Reload (`r`) didn't update JSON | `r` reloads the **text file only**. Restart the app after editing JSON or media |

## Licensing

This repository uses a mixed-license model, documented in [`REUSE.toml`](REUSE.toml):

| Material | License |
| --- | --- |
| Python source code (`visualizer.py`) | [MIT](LICENSES/MIT.txt) |
| Original ASCII screens, JSON configuration, documentation and independently created source video clips | [CC0 1.0 Universal](LICENSES/CC0-1.0.txt) |
| *Resonant Drops* music recording (FLAC) and finished music video / teaser (distributed separately) | [CC BY-SA 4.0](LICENSES/CC-BY-SA-4.0.txt) |

**Third-party material remains subject to its own rights.** In particular, `FFT.mp4` incorporates a capture of the LSP Spectrum Analyzer interface; the CC0 dedication applies only to original contributions for which SG75 holds rights. The same qualification applies to third-party ASCII fonts, artwork, and other incorporated elements. See [`CREDITS.md`](CREDITS.md) for attribution and origins.

To check the licensing metadata, install [REUSE](https://reuse.software/) and run `reuse lint` from the repository root.
