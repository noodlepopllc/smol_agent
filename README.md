smol_agent — Research-to-Ignite Lightning Talk Pipeline

A practical local/self-hosted multi-agent demo built with smolagents that turns structured research notes (research_notes.md) into a narrated, animated 20-slide × 15-second (5-minute) Ignite lightning talk (lightning_talk.mp4).
This project demonstrates how to combine @tool primitives, SkillLibrary (SKILL.md), MCP servers (stdio), and externalized state (deck_manifest.json) without hitting stdio pipe corruption, VRAM leaks, or context explosion.

Key Engineering Patterns Demonstrated

1. Subprocess-Isolated MCP Server (diffsynth-media-generator/server.py)
	• Diffusion libraries (DiffSynth-Studio, tqdm, CUDA logs) write directly to stdout/stderr, which corrupts MCP's JSON-RPC stdio transport.
	• server.py invokes utils/zimage.py (Z-Image-Turbo) and utils/wan_video.py (Wan2.1-T2V-1.3B) as isolated child processes with output redirected directly to a log file—preventing pipe deadlocks and releasing 100% of GPU VRAM upon exit.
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

Install Dependencies

bash
uv sync
Use code with caution.

Run the Pipeline

1. Update api_base and model_id in orchestrator.py to point to your OpenAI-compatible model server.
2. Ensure local model weights for Tongyi-MAI/Z-Image-Turbo and Wan-AI/Wan2.1-T2V-1.3B are available under ./models (or enable downloads in utils/).
3. Run the orchestrator:
bash
uv run python orchestrator.py
Use code with caution.
The completed 5-minute presentation is saved to lightning_talk.mp4 in the project root.