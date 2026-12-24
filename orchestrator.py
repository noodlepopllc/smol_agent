import os
os.environ["MPLBACKEND"] = "Agg"

import sys
from pathlib import Path
from mcp import StdioServerParameters
from smolagents import (
    ToolCallingAgent,
    ToolCollection,
    tool,
    OpenAIServerModel, 
    ChatMessage, 
    MessageRole
)
from skills import SkillLibrary, build_agent

import io
import json
import subprocess
from pathlib import Path
import soundfile as sf
from PIL import Image

WORKSPACE = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd().resolve()

def _resolve_ws(rel_path: str) -> Path:
    p = (WORKSPACE / rel_path).resolve()
    if not p.is_relative_to(WORKSPACE):
        raise ValueError(f"Path escapes workspace: {rel_path}")
    return p

@tool
def get_audio_duration(wav_path: str) -> float:
    """Return the duration in seconds of a WAV audio file in the workspace.
    Args:
        wav_path: Workspace-relative path to the WAV file (e.g., 'slide_01.wav').
    """
    src = _resolve_ws(wav_path)
    if not src.is_file():
        raise FileNotFoundError(f"Audio file not found: {src}")
    return float(sf.info(str(src)).duration)

@tool
def write_workspace_file(rel_path: str, content: str) -> str:
    """Write text content (such as an FFmpeg concat list) to a file inside the workspace.
    Args:
        rel_path: Workspace-relative file path (e.g., '_mux_tmp/concat.txt').
        content: Text content to write.
    """
    target = _resolve_ws(rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return str(target.relative_to(WORKSPACE))

@tool
def run_ffmpeg(args_json: str) -> str:
    """Execute ffmpeg with a JSON list of CLI arguments inside the workspace.
    Args:
        args_json: JSON list of string arguments passed after 'ffmpeg -y',
                   e.g. '["-i", "slide_01.jpg", "-vf", "scale=1280:720", "slide_01.mp4"]'.
    """
    args = json.loads(args_json)
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ValueError("args_json must be a JSON list of strings")

    # Guard against path traversal in file arguments
    for arg in args:
        if ("/" in arg or "\\" in arg) and not arg.startswith("[") and "=" not in arg:
            _resolve_ws(arg)

    proc = subprocess.run(
        ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *args],
        cwd=str(WORKSPACE),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    if proc.returncode != 0:
        raise RuntimeError(f"FFmpeg failed:\n{proc.stderr[-1500:]}")
    return "FFmpeg command completed successfully."


class QwenSafeServerModel(OpenAIServerModel):
    def generate(self, messages, *args, **kwargs):
        fixed = list(messages)
        has_user = any(
            (m.get("role") if isinstance(m, dict) else m.role) in ("user", MessageRole.USER)
            for m in fixed
        )
        if not has_user:
            fixed.append(
                ChatMessage(
                    role=MessageRole.USER,
                    content=[{"type": "text", "text": "Execute the task described above."}],
                )
            )
        return super().generate(fixed, *args, **kwargs)


model = QwenSafeServerModel(
    model_id="qwen",
    api_base="http://192.168.1.178:8000/v1",
    api_key="EMPTY",
    max_tokens=65536,
    temperature=1.0,  # Qwen's recommended temp when thinking is enabled
    reasoning_effort="medium",  # "xhigh" (default) | "medium" | "low"
    extra_body={
        "top_p": 0.95,
        "top_k": 20,
        "chat_template_kwargs": {
            "enable_thinking": True,
            "preserve_thinking": False,
        },
    },
)

MANIFEST_PATH = WORKSPACE / "deck_manifest.json"

@tool
def save_deck_plan(plan_json: str) -> str:
    """Save or resume the ordered 20-slide production plan in deck_manifest.json.
    Preserves slides marked 'done' and re-queues any 'pending' or 'rejected' slides.
    Args:
        plan_json: JSON list of 20 slide objects, each with keys:
                   'slide' (1..20), 'title', 'visual_type' ('chart'|'image'|'bullets'),
                   'narration', and 'status'. Image slides also take 'on_image_text':
                   the 2-6 words from the narration the art must display.
    """
    slides = json.loads(plan_json)
    if len(slides) != 20:
        raise ValueError(f"Expected 20 slides, got {len(slides)}")

    existing = {}
    if MANIFEST_PATH.exists():
        for s in json.loads(MANIFEST_PATH.read_text(encoding="utf-8")):
            existing[int(s["slide"])] = s

    for s in slides:
        num = int(s["slide"])
        prev = existing.get(num)
        if prev and prev.get("status") == "done":
            s.update(prev)
        elif prev and prev.get("status") == "rejected":
            s["status"] = "rejected"
            if prev.get("feedback"):
                s["feedback"] = prev["feedback"]
        else:
            s.setdefault("status", "pending")

    MANIFEST_PATH.write_text(json.dumps(slides, indent=2), encoding="utf-8")
    todo = [
        {"slide": s["slide"], "status": s["status"], "feedback": s.get("feedback", "")}
        for s in slides
        if s.get("status") != "done"
    ]
    return f"Manifest updated. Slides to process in order: {json.dumps(todo)}"

@tool
def get_pending_slides() -> str:
    """Read deck_manifest.json and return all slides whose status is 'pending' or 'rejected' (including any user feedback)."""
    if not MANIFEST_PATH.exists():
        return "No deck_manifest.json found yet. Read research_notes.md and call save_deck_plan first."
    slides = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    slides.sort(key=lambda s: int(s["slide"]))
    todo = [s for s in slides if s.get("status") != "done"]
    if not todo:
        return "All 20 slides are marked 'done'. Ready for final assembly."
    return json.dumps(todo, indent=2)


@tool
def mark_slide_done(slide_num: int, video_file: str, audio_file: str) -> str:
    """Record completed visual and audio files for a slide in deck_manifest.json and show remaining pending/rejected slides.
    Args:
        slide_num: Slide number (1 to 20).
        video_file: Path to the finished slide MP4 (e.g., 'slide_01.mp4').
        audio_file: Path to the slide narration WAV (e.g., 'slide_01.wav').
    """
    slides = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    found = False
    for s in slides:
        if int(s["slide"]) == int(slide_num):
            s["status"] = "done"
            s["video_file"] = video_file
            s["audio_file"] = audio_file
            s.pop("feedback", None)
            found = True
    if not found:
        raise ValueError(f"Slide {slide_num} not found in deck_manifest.json")
    MANIFEST_PATH.write_text(json.dumps(slides, indent=2), encoding="utf-8")
    remaining = [
        {"slide": s["slide"], "status": s["status"], "feedback": s.get("feedback", "")}
        for s in slides
        if s.get("status") != "done"
    ]
    return f"Slide {slide_num} marked done. Remaining slides: {json.dumps(remaining)}"

@tool
def read_research(file_path: str) -> str:
    """Read a local markdown or text research document from the workspace.
    Args:
        file_path: Relative path to the research file (e.g., 'research_notes.md').
    """
    target = (WORKSPACE / file_path).resolve()
    if not target.is_relative_to(WORKSPACE):
        raise ValueError(f"Path escapes workspace: {file_path}")
    if not target.is_file():
        available = [p.name for p in WORKSPACE.iterdir() if p.is_file()]
        raise FileNotFoundError(
            f"Could not find '{target}'. Files in {WORKSPACE}: {available}"
        )
    return target.read_text(encoding="utf-8")


# --- Visual QA: look at the pixels with the same vision model the deck is served by ---

_DECK_BG_RGB = (11, 16, 32)
_MAX_FRAMES = 8


def _describe_images(parts: list, prompt: str) -> str:
    """Ask the vision model about one or more prepared frames. `parts` is (label, PIL.Image)."""
    content: list = [{"type": "text", "text": prompt}]
    for label, img in parts:
        if label:
            content.append({"type": "text", "text": label})
        content.append({"type": "image", "image": img})
    response = model.generate(
        [ChatMessage(role=MessageRole.USER, content=content)], max_tokens=2048, temperature=0.1
    )
    return response.content or ""


def _flatten(img) -> "Image.Image":
    """Show alpha the way the slide will show it: composited on the deck background."""
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        plate = Image.new("RGBA", rgba.size, _DECK_BG_RGB + (255,))
        plate.alpha_composite(rgba)
        return plate.convert("RGB")
    return img.convert("RGB")


@tool
def inspect_image(image_path: str, prompt: str = "Describe what you see and check for visual issues.") -> str:
    """Inspect a generated PNG/JPG with the vision model before it reaches a slide.
    Use it to confirm the on-image wording matches the narration, that no chroma
    backdrop or watermark survived keying, and that a backdrop stays dark enough
    to hold white text. Alpha assets are reported as composited on the deck
    background, which is what the audience will see.
    Args:
        image_path: Workspace-relative path to the image (.png or .jpg).
        prompt: What to check, e.g. 'Quote any text visible in the image verbatim.'
    """
    src = _resolve_ws(image_path)
    if not src.is_file():
        raise FileNotFoundError(f"Image file not found: {image_path}")
    if src.suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".bmp"):
        raise ValueError(f"Not an image file: {image_path}")
    with Image.open(src) as im:
        im.thumbnail((768, 768))
        frame = _flatten(im)
    return _describe_images([(None, frame)], f"Image under review: {image_path}\n\n{prompt}")


@tool
def inspect_video(video_path: str, prompt: str = "Describe what you see and check for visual issues.", frames: int = 4) -> str:
    """Inspect an MP4 by sampling frames spread across its whole length.
    Use it on the silent `slide_XX.mp4` to confirm the framing survives the Ken
    Burns zoom, that nothing is cut off or frozen, and again on the muxed slide.
    Args:
        video_path: Workspace-relative path to the video (.mp4 or .mov).
        prompt: What to check, e.g. 'Is the headline still inside frame at the end?'
        frames: How many frames to sample, evenly spread (1-8).
    """
    src = _resolve_ws(video_path)
    if not src.is_file():
        raise FileNotFoundError(f"Video file not found: {video_path}")
    if src.suffix.lower() not in (".mp4", ".mov", ".mkv", ".webm"):
        raise ValueError(f"Not a video file: {video_path}")

    count = max(1, min(int(frames), _MAX_FRAMES))
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", str(src)],
        capture_output=True, text=True,
    )
    try:
        duration = float(probe.stdout.strip())
    except ValueError:
        duration = 0.0
    interval = max(duration / count, 0.04) if duration > 0 else 0.25

    # One ffmpeg pass: even-spaced frames out of a single PNG stream, split on the signature.
    proc = subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", str(src),
         "-vf", f"fps=1/{interval:.6f},scale=768:-2", "-frames:v", str(count),
         "-f", "image2pipe", "-c:v", "png", "pipe:1"],
        cwd=str(WORKSPACE), capture_output=True,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"Frame extraction failed for {video_path}:\n{proc.stderr.decode('utf-8', 'replace')[-800:]}")

    data, sig = proc.stdout, b"\x89PNG\r\n\x1a\n"
    starts: list[int] = []
    pos = 0
    while True:
        nxt = data.find(sig, pos)
        if nxt < 0:
            break
        starts.append(nxt)
        pos = nxt + len(sig)
    if not starts:
        raise RuntimeError(f"No frames could be decoded from {video_path}.")

    parts = []
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(data)
        with Image.open(io.BytesIO(data[start:end])) as frame_img:
            frame_img.load()
            parts.append((f"Frame {i + 1} of {len(starts)}, t={i * interval:.2f}s", _flatten(frame_img)))
    return _describe_images(parts, f"Video under review: {video_path} ({duration:.1f}s).\n\n{prompt}")


_TTS_CACHE = None

@tool
def text_to_speech(text: str, output: str) -> str:
    """Synthesize spoken narration to a WAV file (filename without extension).
    Args:
        text: Spoken script for a single 15-second slide (~30-35 words).
        output: Base output path without .wav extension.
    """
    global _TTS_CACHE
    from pocket_tts import TTSModel
    import numpy as np

    if _TTS_CACHE is None:
        tts = TTSModel.load_model()
        voice = tts.get_state_for_audio_prompt("anna")
        _TTS_CACHE = (tts, voice)
    tts, voice = _TTS_CACHE

    out_wav = _resolve_ws(str(Path(output).with_suffix(".wav")))
    pcm = tts.generate_audio(voice, text).squeeze().cpu().numpy().astype(np.float32)
    sf.write(str(out_wav), pcm, tts.sample_rate)
    return out_wav.name


# (Plus your @tool wrappers for `ken_burns_slide` and `mux_and_stitch_deck`)

# --- 2. Skill-backed CodeAgent for Charts & Animated Slides ---
library = SkillLibrary(roots=["skills"])

import smolagents.local_python_executor as lpe
lpe.MAX_EXECUTION_TIME = 300  # Fallback if installed smolagents version reads module constant

chart_artist = build_agent(
    library,
    name="chart_artist",
    description=(
        "Writes and runs Matplotlib animations (1280x720, 16fps) for data charts and animated bullet "
        "slides, compositing any PNG icons/illustrations/backdrops named in the prompt and drawing all "
        "chart text (including the narration caption) itself."
    ),
    model=model,
    tools=[],
    additional_authorized_imports=["math", "numpy", "matplotlib", "matplotlib.*", "PIL", "PIL.*", "json", "textwrap"],
    executor_kwargs={"timeout_seconds": 300},
    max_steps=6,
)

server = StdioServerParameters(
    command=sys.executable,
    args=[str(WORKSPACE / "diffsynth-media-generator" / "server.py")],
    cwd=str(WORKSPACE),
)

import inspect
from datetime import timedelta
import mcp

_orig_session_init = mcp.ClientSession.__init__
_sig = inspect.signature(_orig_session_init)

def _patched_session_init(self, *args, **kwargs):
    bound = _sig.bind(self, *args, **kwargs)
    bound.apply_defaults()
    bound.arguments["read_timeout_seconds"] = timedelta(seconds=300)
    return _orig_session_init(*bound.args, **bound.kwargs)

mcp.ClientSession.__init__ = _patched_session_init

with ToolCollection.from_mcp(server, trust_remote_code=True, structured_output=False) as tc:
    media_producer = build_agent(
        library,
        agent_cls=ToolCallingAgent,
        name="media_producer",
        description=(
            "Generates and edits PNGs via generate_media (SenseNova U1: stills with in-scene wording, "
            "alpha icons/cutouts, 1280x720 chart backdrops, and reference-guided edits that reuse an "
            "approved look), synthesizes narration via text_to_speech, runs FFmpeg recipes "
            "(Ken Burns motion, muxing, stitching) from the 'ffmpeg-video-assembly' skill using "
            "run_ffmpeg, and visually QA's its output with inspect_image/inspect_video."
        ),
        model=model,
        tools=[*tc.tools, text_to_speech, get_audio_duration, write_workspace_file, run_ffmpeg,
               inspect_image, inspect_video],
        max_steps=60,
    )

    # --- 4. Top-Level Manager Agent ---
    manager = ToolCallingAgent(
        model=model,
        tools=[read_research, save_deck_plan, mark_slide_done, inspect_image, inspect_video],
        managed_agents=[chart_artist, media_producer],
        max_steps=75,
        verbosity_level=2,
        instructions=WORKSPACE.joinpath("AGENTS.md").read_text(encoding="utf-8"),
    )

    result = manager.run(
        "Read 'research_notes.md' and produce a 20-slide (15 seconds each) narrated Ignite lightning talk "
        "saved as 'lightning_talk.mp4'. Mix animated data charts, animated bullet slides, and still images "
        "given motion by Ken Burns. Every still image must display the words it is illustrating, and charts "
        "may use generated alpha icons and backdrops that media_producer prepares first."
    )
