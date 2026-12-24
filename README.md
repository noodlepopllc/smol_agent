smol_agent — Research-to-Ignite Lightning Talk Pipeline

A practical local/self-hosted multi-agent demo built with smolagents that turns structured research notes (research_notes.md) into a narrated, animated 20-slide × 15-second (5-minute) Ignite lightning talk (lightning_talk.mp4).
This project demonstrates how to combine @tool primitives, SkillLibrary (SKILL.md), MCP servers (stdio), and externalized state (deck_manifest.json) without hitting stdio pipe corruption, VRAM leaks, or context explosion.

Key Engineering Patterns Demonstrated

1. Subprocess-Isolated MCP Server (diffsynth-media-generator/server.py)
	• Diffusion libraries (DiffSynth-Studio, tqdm, CUDA logs) write directly to stdout/stderr, which corrupts MCP's JSON-RPC stdio transport.
	• server.py invokes utils/sensenova.py (SenseNova U1.6-8B-MoT) as an isolated child process with output redirected directly to a log file—preventing pipe deadlocks and releasing 100% of GPU VRAM upon exit. One tool does both text-to-image and reference-guided editing, which is how the deck keeps a single look across icons, illustrations and 1280x720 chart backdrops. SenseNova renders short on-image copy accurately, so stills carry the words they illustrate while Matplotlib owns every word on a chart. Slide motion comes from FFmpeg Ken Burns passes over these stills, not from a text-to-video model.
	• Alpha for icons and cutouts is produced, not inherited: the pipeline is a 3-channel pixel DiT, so the model paints a backdrop instead of emitting a transparent PNG, and the edit path flattens RGBA inputs onto white. Assets are therefore prompted onto a flat chroma colour (green #00FF00 works best; blue when the subject contains green) and the worker measures that colour from the frame edge, keys only the backdrop that touches the border, and un-blends the fringe, yielding a genuine RGBA alpha channel that Matplotlib and FFmpeg composite directly.
2. Skills (SKILL.md) vs. Deterministic @tool Boundaries
	• CodeAgent + SKILL.md (skills/infographic-video-builder/): Used where creative code generation shines—rendering custom, animated Matplotlib data charts (1280x720, 16 fps) from verified figures.
	• Deterministic @tool Wrappers: Used for repeatable media plumbing (text_to_speech, ken_burns_slide, assemble_lightning_talk) to avoid multi-step token explosion on boilerplate FFmpeg/audio commands.
3. Externalized Progress State (deck_manifest.json)
	• save_deck_plan and mark_slide_done checkpoint each slide's .mp4 and .wav on disk, keeping context small across 20 sequential slides and allowing interrupted runs to resume cleanly.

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

Everything the pipeline generates goes into a single directory — run/ by default, or whatever SMOL_ARTIFACT_DIR points at: the 20 slide MP4s and WAVs, generated art under run/assets/, the mux scratch folder, run/deck_manifest.json, and the finished 5-minute run/lightning_talk.mp4. The process working directory stays at the project root — only output paths are redirected — so the root keeps only code, skills/ and research_notes.md, and starting a fresh production is just deleting run/.