# Changelog

## Unreleased

### The dashboard is Python and HTML now

- **PHP dropped for Bottle** (`dashboard/kanban_dashboard.py`). `python dashboard/kanban_dashboard.py`
  serves a real page instead of a `<pre>` dump: per-slide cards with the rendered video, the narration
  timed against the 15.0 s window, cue ticks, art thumbnails, a deck player, and the event feed. The
  database is re-read read-only on every request, so the page is the board -- there is no second copy
  of the state to drift, and wiping `run/` mid-run shows up as a "no board" page rather than a crash.
- **A text view for terminals** (`dashboard/kanban_dump.py`). The same snapshot without a server:
  stage funnel, per-slide rows saying exactly what is missing, `--watch`, `--json`, `--events`.
- **Media is served, not copied.** `/media/...` hands `run/` to Bottle's `static_file`, which gives
  byte-range requests for free -- 206 on seek, 403 above the artifact root, ETag on everything. Slides
  play in the page; nothing has to be exported for the dashboard to show them.
- **One read path for both tools** (`dashboard/kanban_read.py`), including durations measured from
  the file itself (WAV header, MP4 `mvhd` box) rather than trusted from the card. Measured against
  `ffprobe` on 15.00 s slides and a 300.02 s deck: identical. A card that claims a file the disk does
  not have is shown as a lie, not as progress.
- Removed `dashboard/kanban_poll.php`. `bottle>=0.13.5` is now a dependency.
- **A busy port no longer stops a run** -- if `8080` is taken the app says so, binds a free one and
  prints the URL that works; an explicit `--port` still fails loudly rather than moving quietly, and
  `--port 0` always asks the OS.
- **Documented in [`docs/dashboard.md`](docs/dashboard.md)**: the page, the HTTP API, every flag,
  how each number on screen is measured, and what to do when the board says something alarming.
- `tests/check_kanban_dashboard.py` no longer shells out to PHP; it starts the app, writes the board
  from three threads while polling the page for 6 s, and checks HTML, JSON, byte ranges, path
  traversal, a 404, an event cursor, and the board vanishing and reappearing.

## 1.0.0 - 2026-12-26

First release. `research_notes.md` in, `lightning_talk.mp4` out: a 20-slide Ignite talk
(20 x 15.0 s, 1280x720) built by a small team of local agents, with no step that a human could not
check by hand.

### New since the previous `main`

- **Icons are stencilled, not keyed** (`ae49063`). `generate_icon` draws the icon in solid black on
  white, measures the two levels, thresholds at their midpoint and discards the rendered colour --
  the kept pixels are repainted in the colour the slide needs. A fresh render measures field 254 /
  ink 0, alpha levels exactly `[0, 255]`, and composites over navy to exactly two colours. This
  replaced keying, which could not work: one icon came back with 2321 distinct colours and 19.1% of
  kept pixels tinted, so every per-pixel decision was a guess through the shading.
- **Icon generation split from image generation** (`d3d8b7d`). `generate_icon` for glyphs and
  cut-outs, `generate_media(alpha=True)` for anything painted or photographed; the latter picks its
  own backdrop -- white for a photographic subject (0.80% of frame in soft edge against 1.56% for a
  chroma field, and a neutral fringe instead of a 15.0% magenta cast), chroma when the subject is
  itself white. Every alpha result carries a `report` of what the matte measured, and warns when the
  render ignored the prompt.
- **One render at a time, and an honest timeout** (`105802a`). The MCP server had no queue: three
  renders issued in one step shared the GPU, each stalled, and each blew the client read deadline --
  which is how a slide lost all three icons at once. Renders are now serialized behind a
  `Semaphore(1)` with a one-deep queue, a 420 s kill, and a 900 s client deadline
  (`420 x (1 + 1) = 840 < 900`), so a call either runs or is refused with instructions.
- **`deck_manifest.json` replaced by a SQLite kanban board** (`0ef0668`). Per-slide cards with
  status, owner and lease, plus an append-only event log, so two agents and the dashboard read the
  same truth. `mark_slide_done` reports the remaining slides in order, which is what enforces the
  1 -> 20 rule.
- **Dashboard works under `php -S`** (`ce77945`), the way it is actually watched. Router mode has no
  command line: `$argv` is unset, `getopt()` returns false and `STDERR` is undefined, so options now
  arrive in `$_GET` and each check points at its own `?db=`.
- Earlier on `main`: SenseNova stills with Ken Burns motion in place of WanVideo b-roll, vision QA
  (`inspect_image` / `inspect_video`) as a required gate before a slide is marked done, word-level
  speech timing, all artifacts under `run/`, MCP parameter typing, and FFmpeg output located by
  argument position rather than by extension.

### What the release is

- **Two agents under a manager.** A `ToolCallingAgent` manager owns the plan and the board and
  manages `chart_artist` (animated Matplotlib in a filesystem-free sandbox) and `media_producer`
  (SenseNova renders, Ken Burns, narration). `AGENTS.md` is the contract both agents read.
- **SenseNova U1.6-8B-MoT** behind one MCP server for stills, reference-guided edits and icons.
  Alpha is always *produced*, never inherited: it is a 3-channel pixel model whose edit path
  flattens RGBA onto white. All motion is FFmpeg Ken Burns over stills, supersampled at 2560x1440
  and downscaled with lanczos, because zooming straight to 720p made stills visibly vibrate.
- **Narration by the clock.** This voice runs 2.4-2.6 words/s, so a slide script is 28-32 words and
  `get_speech_timing` says exactly how much of the 15.0 s window the take used and where the words
  land. Over-length is fixed by rewriting shorter, never by `atempo`.
- **Board-driven production.** `run/kanban.db` holds the deck state, `dashboard/kanban_poll.php`
  watches it, and every artifact (`slide_XX.mp4`, `slide_XX.wav`, `assets/...`) lives under `run/`,
  so wiping a production means deleting one folder.

### Verification

Six GPU-free suites in `tests/`: `check_matte.py` (mattes against drawn ground truth, 0.95-0.99
IoU), `check_alpha_tools.py` (all four matte paths and both media tools, including the warning
matrix), `check_media_server.py` (the GPU queue bound), and three kanban suites for the board, its
tools and the dashboard. Anything measured in this file came from one of those suites or from a
sidecar written by `utils/sensenova.py` (`<output>.matte.json`) -- not from a look at a checkerboard.

### Known limitations

- FFmpeg `drawtext` with `textfile=` renders **zero ink silently**, and `%` never parses in a
  `text=` argument. Text goes through Matplotlib or in-scene copy instead.
- A stencilled icon is a silhouette or line art. A shaded render cannot be stencilled faithfully --
  the tool says so in `report` rather than chewing the artwork, and the asset must be re-rolled.
- Renders are serialized on one GPU: a slide with three icons costs three renders plus queue time.
- `utils/zimage.py` (Z-Image-Turbo) is kept for manual runs but is not wired into the MCP server.
