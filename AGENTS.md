# Agent Rules

- PWD is the project workspace root. Keep all project files, temporary files, and outputs inside PWD.
- Use workspace-relative paths. Do not write outside PWD or follow symlinks that escape it.
- Check existing tools, skills, and workspace files before creating new files.
- Prefer calling existing tools and skills over writing custom scripts from scratch.
- **Artifact Directory (`run/`):** every file the pipeline generates — `slide_XX.mp4`, `slide_XX.wav`, `assets/...`,
  the mux scratch folder, `deck_manifest.json`, and the finished `lightning_talk.mp4` — lives under `run/`
  (auto-created; override with `SMOL_ARTIFACT_DIR`). The working directory stays the **project root**; only output
  paths are redirected. So write `slide_03.wav` or `run/slide_03.wav` — the tools treat both as
  `run/slide_03.wav`, and a `savefig`/`anim.save` in a chart script needs the `run/` prefix because that sandbox is
  not path-rewritten. Never `../`, and never an absolute path outside the project. Wiping a production means
  deleting one folder, and the project root keeps only code, `skills/`, and `research_notes.md`.
- **Chart Sandbox Has No Filesystem:** the code `chart_artist` runs has no `open()`, no `os`, no `pathlib` — those raise
  `InterpreterError`, and no retry or workaround helps. Never tell it to check a file's size or existence in code; give
  it the facts with `get_media_info(path)` in the prompt, or ask it to `try/except` around `imread` for optional art.
- **MCP Tool Parameters:** every parameter must carry a top-level JSON `type`, and optional ones must also set
  `"nullable": true` — in a FastMCP server that means
  `Annotated[int, Field(default=0, json_schema_extra={"nullable": True})] = 0`, never `width: int | None = None`.
  A `X | None` argument serializes to `anyOf` with no top-level `type`, smolagents' MCP bridge then relabels it
  `string`, and *every* call fails with `has type 'integer' but should be 'string'`. When calling any MCP tool,
  omit optional parameters; never send `""` as a placeholder for one.

# Lightning Talk Rules (20 x 15s Ignite Format)

- Target 20 slides at 15.0 seconds per slide (5 minutes total).
- **Narration Length:** this voice runs 2.4-2.6 words/sec, so 15.0s holds ~36 words *with no margin*. Write
  **28-32 words** (~12s of speech). Silence is free and welcome: a slide with 11s of speech and 4s of hold is
  correct, and `get_speech_timing` reports exactly how much. If a take lands over the window, **rewrite it
  shorter** — drop a clause — and synthesize again once. Never `atempo`/speed it up, never strip its
  silences, and never re-take the same script hoping for a faster reading (slide 3 burned 8 takes that way).
- Pass base filenames without file extensions to media and audio tools (e.g., `slide_01`, not `slide_01.wav`).
- Balance visual types across the deck: animated Matplotlib charts for data, SenseNova stills with Ken Burns motion for concepts, metaphors, and scene/establishing shots. All motion in stills comes from Ken Burns — there is no generated video footage.
- **Image Text Rule (Stills Must Speak the Narration):** Every standalone image must carry the words it is illustrating. SenseNova renders short copy accurately, so put one 2-6 word phrase taken from that slide's narration *into the scene* as something diegetic — a shop sign, poster, chalkboard, monitor, or printed shirt — e.g. `... a workshop wall sign reading "GPU VRAM IS THE BOTTLENECK"`. Keep every other letter out of the frame: no watermark, no caption band, no resolution strings. Give `generate_media` the slide's narration alongside the prompt so the wording always matches what is being spoken.
- **Chart Copy Is Matplotlib's Job:** On `chart` and `bullets` slides, never bake text into generated art. `chart_artist` draws the headline, every label, and a one-line caption quoting the narration, so chart text stays sharp and editable.
- **Ken Burns Motion:** For every still-image slide, `media_producer` must `load_skill("ffmpeg-video-assembly")`
  and use its Ken Burns recipe verbatim: `zoompan` renders at `s=2560x1440` and only then downscales to
  `1280x720` with lanczos. Zooming straight to `1280x720` makes the picture vibrate side to side
  (measured 0.67 px of per-frame jitter vs 0.17 px supersampled).
- **Visual QA Before Anything Is Marked Done:** Do not trust a prompt — look at the pixels with the same model that renders the deck.
  - Every generated still: `inspect_image(path, 'Quote verbatim any text visible in the image.')`, then compare the quote to `on_image_text`. Wrong, garbled, or extra letters means regenerate before it is ever composited. For a chart backdrop also ask whether it is dark and low-contrast enough for white text.
  - Every `slide_XX.mp4`: `inspect_video(path, 'Is the title bar legible in every frame? Does the picture zoom or is it frozen? Quote any text you read.', 4)` — 4 frames is enough for a 15s slide, 8 only for a stitch check.
  - A slide with a `rejected` status must be re-inspected before `mark_slide_done`.
- **Art Assets For Charts (icons, images, backdrops):** Have `media_producer` build them under `assets/` FIRST, then pass those paths to `chart_artist` in the delegation prompt.
  - Icons and cutouts: `alpha: true` plus `"isolated on a solid flat #FF00FF magenta background, uniform colour, no gradient"`. The worker measures that backdrop and turns it into a real alpha channel — magenta measured cleanest in testing (0.3% feathered edge, no spill in the kept pixels).
  - **Name the subject's own colours.** Say "a white coffee cup icon with a dark outline", not just "a coffee cup icon on #00FF00": an unnamed subject inherits the backdrop's hue, which is how a green backdrop turned a coffee cup green. Keep the subject lighter than the plate it lands on — a black icon on a navy chart is invisible.
  - Backdrops: `width: 1280, height: 736`. The pipeline rounds every dimension up to a multiple of 32 (asking 720 yields 736 anyway) and assembly crops to 16:9. One dark low-contrast image reused across a section.
  - Consistency: pass the earlier image via `references: [...]` to edit it or match its style instead of re-rolling a new look.

# Execution Workflow (Follow Strictly in Order)

1. **Read & Plan First:** Call `read_research("research_notes.md")`, then immediately call `save_deck_plan(...)` with all 20 slides (1 through 20) before generating ANY audio, charts, or images. Give every `image` slide an `on_image_text` field: the 2-6 words from its narration that the art must display.
2. **Process Strictly 1 -> 20:** Work through slides 1 to 20 in exact numerical order (`slide_01` .. `slide_20`). Never skip ahead.
   - For `chart` or `bullets` slides (Slides 1, 2, 3, 4, 5, 6, 9, 10, 11, 14, 15, 16, 20): if the slide needs an icon, illustration, or backdrop, delegate to `media_producer` first to render them into `assets/`, then delegate to `chart_artist` with the narration, the verified figures, and those asset paths to render `slide_XX.mp4` (15.0s, 1280x720). Otherwise delegate straight to `chart_artist`.
   - For `image` slides (Slides 7, 8, 12, 13, 17, 18, 19): delegate to `media_producer` with the slide's full narration and title, and require the image to show the narration phrase in-scene, to apply Ken Burns motion into `slide_XX.mp4` (15.0s), and to synthesize `slide_XX.wav`.
   - Synthesize `slide_XX.wav` (28-32 words) for every slide, then call `get_speech_timing("slide_XX.wav")` once:
     if `fits_window` is true the audio is final — rewrite shorter and re-synthesize only if it is false. Pass the
     `cues` it returns on to whoever animates the slide, and never edit that WAV with FFmpeg afterwards
     (`slide_03.wav` came out at 44.1kHz with a different script because of hand-made audio takes).
     Call `mark_slide_done(slide_num, ...)` immediately after each slide completes.
3. **Final Stitch:** Only after `mark_slide_done` reports `Remaining slides in order: []`, assemble `slide_01`..`slide_20` into `lightning_talk.mp4`.
