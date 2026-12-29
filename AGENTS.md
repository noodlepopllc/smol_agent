# Agent Rules

- PWD is the project workspace root. Keep all project files, temporary files, and outputs inside PWD.
- Use workspace-relative paths. Do not write outside PWD or follow symlinks that escape it.
- Check existing tools, skills, and workspace files before creating new files.
- Prefer calling existing tools and skills over writing custom scripts from scratch.
- **Artifact Directory (`run/`):** every file the pipeline generates — `slide_XX.mp4`, `slide_XX.wav`, `assets/...`,
  the mux scratch folder, `kanban.db`, and the finished `lightning_talk.mp4` — lives under `run/`
  (auto-created; override with `SMOL_ARTIFACT_DIR`). The working directory stays the **project root**; only output
  paths are redirected. So write `slide_03.wav` or `run/slide_03.wav` — the tools treat both as
  `run/slide_03.wav`, and a `savefig`/`anim.save` in a chart script needs the `run/` prefix because that sandbox is
  not path-rewritten. Never `../`, and never an absolute path outside the project. Wiping a production means
  deleting one folder, and the project root keeps only code, `skills/`, and `research_notes.md`.
- **Kanban Board Is The Only State (`run/kanban.db`):** all three agents share one SQLite board; there is no
  `deck_manifest.json` any more. Every slide moves `todo → assets_ready → audio_ready → rendered → qa_review → done`
  (or `rejected`, which carries the reviewer's `feedback`).
  - `get_slide_card(slide_num)` is how any agent learns what a slide is: exact `narration`, `on_image_text`,
    `cues_json`, approved `assets_json` — plus `artifacts`/`missing`, which say what is already on disk. Call it before
    generating anything: if `audio_present` is true the WAV exists, so re-synthesising it is wasted GPU time.
  - `update_slide_card(slide_num, fields_json, agent, event_type, message)` records each stage the moment it finishes,
    so a dashboard shows live progress and an interrupted run resumes at the right stage. Write it, do not narrate it.
  - Delegate by **slide number and a one-line brief**, not by copying state: the sub-agent reads the card itself.
    Copying narration or cue JSON into a prompt is how wording and timings get misquoted.
  - `list_board()` is the cheap overview (statuses, owner, which files exist — no narrations). `events` is the
    append-only log for the dashboard and for post-mortems; agents write to it and never read it back, so verbose
    history never enters a context window. Watch it from outside with `python dashboard/kanban_dump.py --watch=2`
    in a terminal, or `python dashboard/kanban_dashboard.py` for the HTML board in a browser
    (`docs/dashboard.md` documents both, and the HTTP API they share).
- **Chart Sandbox Has No Filesystem:** the code `chart_artist` runs has no `open()`, no `os`, no `pathlib` — those raise
  `InterpreterError`, and no retry or workaround helps. Never tell it to check a file's size or existence in code; give
  it the facts with `get_media_info(path)` in the prompt, or ask it to `try/except` around `imread` for optional art.
- **MCP Tool Parameters:** every parameter must carry a top-level JSON `type`, and optional ones must also set
  `"nullable": true` — in a FastMCP server that means
  `Annotated[int, Field(default=0, json_schema_extra={"nullable": True})] = 0`, never `width: int | None = None`.
  A `X | None` argument serializes to `anyOf` with no top-level `type`, smolagents' MCP bridge then relabels it
  `string`, and *every* call fails with `has type 'integer' but should be 'string'`. When calling any MCP tool,
  omit optional parameters; never send `""` as a placeholder for one.
- **One Render At A Time:** every `generate_media` or `generate_icon` call must be the only tool call in its step —
  never two renders together, and never alongside `text_to_speech` or anything else slow. The MCP server has no queue
  of its own and all renders share one GPU: three renders issued together each stall and each blows the client's read
  deadline, which is how a slide lost all three icons at once. The server now serializes them and refuses a call
  beyond a one-deep queue, so a refusal means: send it again on its own next step.
- **Two Generators, Two Kinds Of Transparency:** use `generate_icon` for icons, glyphs and cut-outs, and
  `generate_media` for anything painted, shaded or photographed. They prompt and cut differently, and the difference
  is measured, not stylistic:
  - `generate_icon(subject, output, colour="#FFFFFF")` appends *"the icon itself in solid black, on a plain pure white
    background, no shading, no gradients, no shadows"* to your subject and cuts it as a **stencil**: it measures the
    two levels, thresholds at their midpoint and throws the rendered colour away — alpha is 0 or 255 only, and the kept
    pixels are repainted as `colour`. There is nothing left to trim wrong: a fresh render measured field 254 / ink 0,
    alpha levels exactly `[0, 255]`, and a composite over navy contained exactly two colours. Describe the **shape**;
    interior detail must read as black lines. Say nothing about the background: the template adds it.
  - Why a stencil and not a key: a diffusion icon is never two-colour. An icon from the last deck came back with
    **2321 distinct colours and 19.1% of the kept pixels tinted** — the key was guessing through shading, which is the
    "bad trim". Re-cutting those old magenta renders as a stencil keeps only 8.6–12.2% of the frame (their luminance
    gap is 40-60, not 255-0, so thin strokes fall), so render icons fresh as black-on-white rather than re-cutting.
  - `generate_media(alpha=True)` chooses the field itself — white for a photographic subject, chroma when the subject
    is itself white — and adds the wording, so **do not write a backdrop into the prompt**. A white field beats a
    chroma one for photographs: half the soft edge (0.80% of frame against 1.56%) and a neutral fringe instead of a
    15.0% magenta cast. A white *subject* needs chroma, because a white field gives the model nothing to segment.
  - **Read `report`, not your prompt.** For a stencil it states the two levels and the threshold, and warns when the
    model shaded the icon (`bichrome` under 90%, `grey` over 6%), inverted it (`ink_lum` over 90), put it on a dark
    field, or merged it into that field. A `WARNING` means re-roll the asset — do not composite it and hope.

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
  - A slide with a `rejected` status must be re-inspected before `mark_slide_done`. Record what you saw on the card:
    `update_slide_card(n, '{"status":"qa_review","qa_notes":"caption legible, zoom smooth"}')` when it passes, or
    `update_slide_card(n, '{"status":"rejected","feedback":"cup invisible on navy"}')` when it does not — the feedback
    is what the next attempt reads, and `mark_slide_done` warns if nothing was ever recorded at `qa_review`.
- **Art Assets For Charts (icons, images, backdrops):** Have `media_producer` build them under `assets/` FIRST and
  record them with `update_slide_card(n, '{"status":"assets_ready","assets_json":[...]}')`; `chart_artist` reads those
  exact paths from the card, so nothing has to be retyped into a prompt.
  - Icons and cutouts: `generate_icon("a stack of three books", "assets/icon_books")`, or
    `generate_icon("a warning triangle", "assets/icon_warn", colour="#F5C542")` for an accent. It draws the icon in
    solid black on white and thresholds it, so the alpha is hard and the colour is whatever you asked for. Describe the
    shape; detail has to be black lines, not shading. Pass an earlier icon in `references` to keep a set's style
    together — and if a chart needs a *look* rather than a glyph, use `generate_media(alpha=True)` instead.
  - Transparent stills and illustrations: `generate_media(..., alpha=True)` — no backdrop wording in the prompt, the
    tool picks white or chroma and says which in `report`.
  - **Why the hybrid still exists.** For a subject that may legitimately contain other colours — a scene with props,
    artwork painted in the field colour — neither signal alone works: rembg kept 0.1% of a thin-line icon, and a colour
    key floods through a faint seam and leaves a prop behind. `matte()` runs the edge-stopped key first and lets the
    model correct it only where the two disagree, scoring 0.95-0.99 IoU against ground truth. That path is what
    `alpha=True` with a chroma field runs.
  - **Name the subject's own colours.** Say "a white coffee cup icon with a dark outline", not just "a coffee cup icon":
    an unnamed subject inherits the backdrop's hue, which is how a green backdrop once turned a coffee cup green. Keep
    the subject lighter than the plate it lands on — a black icon on a navy chart is invisible.
  - Backdrops: `width: 1280, height: 736`. The pipeline rounds every dimension up to a multiple of 32 (asking 720 yields 736 anyway) and assembly crops to 16:9. One dark low-contrast image reused across a section.
  - Consistency: pass the earlier image via `references: [...]` to edit it or match its style instead of re-rolling a new look.

# Execution Workflow (Follow Strictly in Order)

1. **Read & Plan First:** Call `list_board()` — a board with rows already in it means this run is resuming, so do not
   re-plan over finished work. Then `read_research("research_notes.md")` and call `save_deck_plan(...)` with all 20
   slides (1 through 20) before generating ANY audio, charts, or images. Give every `image` slide an `on_image_text`
   field: the 2-6 words from its narration that the art must display. `save_deck_plan` keeps finished slides as they
   are, re-queues `rejected` ones with their feedback, and leaves a half-built slide at the stage it reached.
2. **Process Strictly 1 -> 20:** Work through slides 1 to 20 in exact numerical order (`slide_01` .. `slide_20`),
   checking `list_board()` rather than your own memory of what is finished. Never skip ahead.
   - For `chart` or `bullets` slides (Slides 1, 2, 3, 4, 5, 6, 9, 10, 11, 14, 15, 16, 20): if the slide needs an icon,
     illustration, or backdrop, delegate to `media_producer` to render them into `assets/` and record them on the card,
     then delegate to `chart_artist` to render `slide_XX.mp4` (15.0s, 1280x720). Otherwise delegate straight to
     `chart_artist`. Say "render slide 11" plus anything the card cannot hold (the figures to plot, a stylistic note) —
     the card already carries the narration, the cue times and the approved asset paths.
   - For `image` slides (Slides 7, 8, 12, 13, 17, 18, 19): delegate to `media_producer` for slide N, and require the
     image to show the card's `on_image_text` phrase in-scene, to apply Ken Burns motion into `slide_XX.mp4` (15.0s),
     and to synthesize `slide_XX.wav`.
   - Whoever synthesizes runs `text_to_speech` with the card's narration (28-32 words), then `get_speech_timing("slide_XX.wav")`
     once: if `fits_window` is true the audio is final — rewrite shorter and re-synthesize only if it is false. Record
     `audio_file` and the `cues` map with `update_slide_card` in the same call as the `audio_ready` status, so the agent
     animating the slide reads cue times from the board instead of from a prompt. Never edit that WAV with FFmpeg
     afterwards (`slide_03.wav` came out at 44.1kHz with a different script because of hand-made audio takes).
     Call `mark_slide_done(slide_num, ...)` as soon as a slide passes visual QA.
3. **Final Stitch:** Only after `mark_slide_done` reports `Remaining slides in order: []`, assemble `slide_01`..`slide_20`
   into `lightning_talk.mp4`, then log it: `update_slide_card(0, event_type="stitch", message="lightning_talk.mp4 assembled")`.
