smol_agent — Research-to-Ignite Lightning Talk Pipeline

A practical local/self-hosted multi-agent demo built with smolagents that turns structured research notes (research_notes.md) into a narrated, animated 20-slide × 15-second (5-minute) Ignite lightning talk (lightning_talk.mp4).
This project demonstrates how to combine @tool primitives, SkillLibrary (SKILL.md), MCP servers (stdio), and shared state in a SQLite kanban board (run/kanban.db) without hitting stdio pipe corruption, VRAM leaks, or context explosion.

Key Engineering Patterns Demonstrated

1. Subprocess-Isolated MCP Server (diffsynth-media-generator/server.py)
	• Diffusion libraries (DiffSynth-Studio, tqdm, CUDA logs) write directly to stdout/stderr, which corrupts MCP's JSON-RPC stdio transport.
	• server.py invokes utils/sensenova.py (SenseNova U1.6-8B-MoT) as an isolated child process with output redirected directly to a log file—preventing pipe deadlocks and releasing 100% of GPU VRAM upon exit. One tool does both text-to-image and reference-guided editing, which is how the deck keeps a single look across icons, illustrations and 1280x720 chart backdrops. SenseNova renders short on-image copy accurately, so stills carry the words they illustrate while Matplotlib owns every word on a chart. Slide motion comes from FFmpeg Ken Burns passes over these stills, not from a text-to-video model.
	• Alpha is produced, not inherited: the pipeline is a 3-channel pixel DiT, so the model can only *paint* a backdrop, and its edit path flattens RGBA onto white. Two generators handle it, because the two kinds of asset need opposite treatment. generate_icon renders the icon in solid black on white and threshold-mattes it as a stencil, so the alpha has exactly two levels and the kept pixels are repainted in the colour you asked for — the model's own colour never reaches the output and there is nothing to fringe. generate_media(alpha=true) picks the field itself: a white field segmented by rembg for photographic subjects (measured half the soft edge of a chroma field and a neutral fringe instead of a 15% magenta cast), or chroma when the subject is itself white and a white field leaves the model nothing to segment. Assets whose colours can't be constrained use the hybrid — an edge-stopped colour key with rembg correcting it where they disagree, 0.95-0.99 IoU against drawn ground truth (tests/check_matte.py). Every alpha result reports what the matte measured and warns when the render ignored the prompt.
2. Skills (SKILL.md) vs. Deterministic @tool Boundaries
	• CodeAgent + SKILL.md (skills/infographic-video-builder/): Used where creative code generation shines—rendering custom, animated Matplotlib data charts (1280x720, 16 fps) from verified figures.
	• Deterministic @tool Wrappers: Used for repeatable media plumbing (text_to_speech, ken_burns_slide, assemble_lightning_talk) to avoid multi-step token explosion on boilerplate FFmpeg/audio commands.
3. Shared Progress State (run/kanban.db)
	• All three agents read and write one WAL-mode SQLite board instead of a flat JSON file only the manager could touch. A slide moves through real stages (todo → assets_ready → audio_ready → rendered → qa_review → done, or rejected with feedback), so progress is visible while a sub-agent is still working, not only when it hands control back.
	• get_slide_card gives each agent the exact narration, on-image wording, Whisper cue times and approved asset paths, so those values are read from the board rather than copied between prompts — which is how they used to get misquoted. The card also reports which files are really on disk, so a resumed run never re-renders finished audio or art.
	• An append-only events table feeds the dashboard and post-mortems. Agents write to it and never read it, so verbose history stays out of every context window. Poll it from outside with python dashboard/kanban_dump.py --watch=2 (read-only connection: it cannot block the run or see a torn write).

Setup & Usage

Prerequisites

• Python 3.12 (managed with uv)
• NVIDIA GPU with CUDA support (tested with 16 GB–24 GB VRAM using EntroPack INT8 quantization)
• ffmpeg installed and available on PATH
• An OpenAI-compatible LLM endpoint (e.g., Qwen3.8-Flash-Next or Qwen4-35B-A3B via vLLM, SGLang, or llama.cpp)
• Internet on first run only, to fetch the faster-whisper "small" model (~460 MB into ~/.cache/huggingface) used by get_speech_timing. It runs on CPU, so it never competes with SenseNova for VRAM, and aligns a 15s narration in ~2.5s.

Install Dependencies

bash
uv sync
Use code with caution.

Run the Pipeline

1. Update api_base and model_id in orchestrator.py to point to your OpenAI-compatible model server.
2. Ensure local model weights for SenseNova/SenseNova-U1.6-8B-MoT and its 8-step LoRA are available under ./models (or enable downloads in utils/). utils/zimage.py (Tongyi-MAI/Z-Image-Turbo) is kept for manual runs but is no longer wired into the MCP server. The worker pins DIFFSYNTH_MODEL_BASE_PATH to this ./models directory, so weights resolve no matter which directory the pipeline runs from.
3. Run the orchestrator:
bash
uv run python orchestrator.py
Use code with caution.

Output

Everything the pipeline generates goes into a single directory — run/ by default, or whatever SMOL_ARTIFACT_DIR points at: the 20 slide MP4s and WAVs, generated art under run/assets/, the mux scratch folder, the run/kanban.db production board, and the finished 5-minute run/lightning_talk.mp4. The process working directory stays at the project root — only output paths are redirected — so the root keeps only code, dashboard/, skills/ and research_notes.md, and starting a fresh production is just deleting run/ (including kanban.db, which is what makes the next run start from scratch rather than resume).

Watch a run from another terminal:

bash
python dashboard/kanban_dashboard.py          # web board on http://127.0.0.1:8080/
python dashboard/kanban_dump.py               # stage table + latest events, in this terminal
python dashboard/kanban_dump.py --watch=2     # refresh until the deck is done
python dashboard/kanban_dump.py --json        # one snapshot as JSON
Use code with caution.

The machine-readable view is `GET /api/board`, and the page itself takes `?events=200` to read
further back in the log, `?refresh=5` to retune its poll, and `?db=smoking_vs_vaping/kanban.db` to
watch a board in another artifact directory (`--db=PATH` in a terminal). Both tools open the
database read-only, so watching a run cannot block or repair it.
[docs/dashboard.md](docs/dashboard.md) documents the page, the HTTP API and every flag.

The board is plain SQLite, so any tool works: sqlite3 run/kanban.db "SELECT slide_num, status FROM slides ORDER BY slide_num".