# Credits and acknowledgements

## Resonant Drops — SG75 (2026)

*Resonant Drops* was created for **Libre Music Challenge #43 (November 2026)**, featuring **Uhhyou Web Synthesizers**.

**Music, arrangement, visual concept, ASCII-screen composition, live visual performance, and video editing:** SG75.

The project brings together original music, a scrollable terminal-based visualizer, ASCII and Unicode art, audio-reactive animations, and live glitch effects. It was made using free and open-source creative tools.

## Sound creation and music production

- **[Uhhyou Web Synthesizers](https://ryukau.github.io/UhhyouWebSynthesizers/index.html)** — by Ryukau; used to generate source sounds for the music.
- **[Ardour](https://ardour.org/)** — digital audio workstation used for music production and plugin visualization.
- **[Airwindows](https://www.airwindows.com/)** — audio effects used in the production.
- **[Linux Studio Plugins (LSP)](https://lsp-plug.in/)** — audio plugins used in the production and for visual analysis.

## ASCII artwork and visual references

The opening screen of [`screens.txt`](examples/resonant-drops/screens.txt) acknowledges these resources used in making the project's ASCII-art elements:

- **[Text to ASCII Art Generator (TAAG), by Patorjk](https://patorjk.com/software/taag)** — creation of ASCII-text banners and lettering.
- **[ASCIIFlow](https://asciiflow.com/)** — creation and arrangement of text-based diagrams, boxes, arrows, and connections.

All ASCII screens were selected, laid out, and adapted for this project by SG75. Acknowledging a generator or editor does not imply that every underlying font or third-party asset is independently released under CC0.

## Video, terminal rendering, and editing

- **[cool-retro-term](https://github.com/Swordfish90/cool-retro-term)** — CRT-style terminal rendering, including the visual profiles used for the performance.
- **[OBS Studio](https://obsproject.com/)** — capture of the live visualizer performance.
- **[Kdenlive](https://kdenlive.org/)** — editing, compositing, and final video production.
- **[FFmpeg](https://ffmpeg.org/)** — video processing and conversion into terminal-character frames.
- **[mpv](https://mpv.io/)** — audio playback and the audio-synchronized timeline during performance.
- **[Python](https://www.python.org/)** — implementation language of the visualizer.

### FFT panel: third-party plugin capture

The project's **FFT panel** incorporates a screen recording of the **[LSP Spectrum Analyzer](https://lsp-plug.in/?page=plugins)** displayed in Ardour, transformed into terminal block graphics by the visualizer. **Credit for the original plugin and interface belongs to the Linux Studio Plugins project and its contributors.** The relevant third-party rights are not transferred or waived by this project's own licensing choices.

This is the only Ardour plugin screen capture retained in the visual project as currently assembled.

## Visualizer development

The ASCII music visualizer was developed collaboratively by **SG75 and OpenAI's ChatGPT**. SG75 defined the creative direction, requirements, artwork, recording workflow, testing, debugging feedback, and project maintenance; ChatGPT substantially assisted with Python implementation, troubleshooting, and documentation.

## Licenses for this repository

The project intentionally uses more than one license:

| Material | Intended license |
| --- | --- |
| Visualizer Python source code | **MIT License** |
| SG75's original `*.txt`, `*.json`, and independently created short video assets | **CC0 1.0 Universal**, to the extent SG75 holds the relevant rights |
| *Resonant Drops* music recording and completed music video | **Creative Commons Attribution–ShareAlike 4.0 International (CC BY-SA 4.0)** |

- [MIT License](https://opensource.org/license/mit)
- [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/)
- [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/)

**Third-party tools, plugin user interfaces, fonts, and other incorporated elements retain their own licenses and rights.** Listing a tool here does not relicense that tool or its interface. The CC0 dedication applies only to original material for which SG75 can grant those permissions.

Thank you to all the developers, artists, and maintainers who make free and open-source creative work possible.
