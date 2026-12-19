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

import json
import subprocess
from pathlib import Path
import soundfile as sf

WORKSPACE = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd().resolve()

def _resolve_ws(rel_path: str) -> Path:
    p = (WORKSPACE / rel_path).resolve()
    if not p.is_relative_to(WORKSPACE):
        raise ValueError(f"Path escapes workspace: {rel_path}")
    return p

@tool
def ken_burns_slide(image_path: str, title: str, output: str, duration: float = 15.0) -> str:
    """Turn a static image (e.g. from generate_media) into a 1280x720, 16fps MP4 slide with subtle Ken Burns zoom and title banner.
    Args:
        image_path: Workspace-relative path to the source image (e.g., 'slide_07.jpg').
        title: Headline text displayed in a lower-third banner.
        output: Base output filename without extension (e.g., 'slide_07').
        duration: Clip duration in seconds (default 15.0).
    """
    src = _resolve_ws(image_path)
    if not src.is_file():
        raise FileNotFoundError(f"Source image not found: {src}")

    out_mp4 = _resolve_ws(str(Path(output).with_suffix(".mp4")))
    fps = 16
    frames = max(int(round(duration * fps)), fps)
    safe_title = title.replace(":", r"\:").replace("'", "").replace('"', "")

    vf = (
        "scale=1600:900:force_original_aspect_ratio=increase,crop=1600:900,"
        f"zoompan=z='min(zoom+0.0008,1.12)':d={frames}:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps={fps},"
        "drawbox=x=0:y=ih-84:w=iw:h=84:color=#0B1020@0.78:t=fill,"
        f"drawtext=text='{safe_title}':fontcolor=#F2F5FA:fontsize=28:x=36:y=h-56"
    )

    subprocess.run(
        [
            "ffmpeg", "-y",
            "-i", str(src),
            "-vf", vf,
            "-c:v", "libx264", "-pix_fmt", "yuv420p",
            str(out_mp4),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return out_mp4.name

@tool
def assemble_lightning_talk(output_mp4: str = "lightning_talk.mp4", slide_seconds: float = 15.0) -> str:
    """Mux each slide's video and WAV narration from deck_manifest.json into exact 15.0s clips and concatenate into the final talk.
    Args:
        output_mp4: Final output video filename (default 'lightning_talk.mp4').
        slide_seconds: Exact duration per slide in seconds (default 15.0).
    """
    manifest = json.loads((WORKSPACE / "deck_manifest.json").read_text(encoding="utf-8"))
    manifest.sort(key=lambda s: int(s["slide"]))

    build_dir = WORKSPACE / "_mux_tmp"
    build_dir.mkdir(exist_ok=True)
    muxed_files = []

    for s in manifest:
        num = int(s["slide"])
        vid_rel = s.get("video_file") or f"slide_{num:02d}.mp4"
        aud_rel = s.get("audio_file") or f"slide_{num:02d}.wav"

        vid_path = _resolve_ws(vid_rel)
        aud_path = _resolve_ws(aud_rel)
        if not vid_path.is_file():
            raise FileNotFoundError(f"Missing video for slide {num}: {vid_path}")
        if not aud_path.is_file():
            raise FileNotFoundError(f"Missing audio for slide {num}: {aud_path}")

        # Gently speed up audio only if narration slightly exceeds 14.5s
        dur = float(sf.info(str(aud_path)).duration)
        max_speech = slide_seconds - 0.5
        atempo = min(max(dur / max_speech, 1.0), 1.25) if dur > max_speech else 1.0
        af = (
            f"atempo={atempo:.3f},apad=whole_dur={slide_seconds}"
            if atempo > 1.0
            else f"apad=whole_dur={slide_seconds}"
        )

        muxed = build_dir / f"slide_{num:02d}_muxed.mp4"
        subprocess.run(
            [
                "ffmpeg", "-y",
                "-stream_loop", "-1", "-i", str(vid_path),
                "-i", str(aud_path),
                "-vf", "scale=1280:720:flags=lanczos:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=16",
                "-af", af,
                "-t", str(slide_seconds),
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-ar", "44100", "-ac", "2",
                str(muxed),
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        muxed_files.append(muxed.resolve())

    concat_txt = build_dir / "concat.txt"
    concat_txt.write_text(
        "\n".join(f"file '{p.as_posix()}'" for p in muxed_files),
        encoding="utf-8",
    )

    final_out = _resolve_ws(str(Path(output_mp4).with_suffix(".mp4")))
    subprocess.run(
        [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0",
            "-i", str(concat_txt),
            "-c", "copy",
            str(final_out),
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    return final_out.name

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
    temperature=0.2,
)

MANIFEST_PATH = WORKSPACE / "deck_manifest.json"

@tool
def save_deck_plan(plan_json: str) -> str:
    """Save the ordered 20-slide production plan to deck_manifest.json before generating any media.
    Args:
        plan_json: JSON list of 20 slide objects, each with keys:
                   'slide' (1..20), 'title', 'visual_type' ('chart'|'image'|'bullets'|'broll'),
                   'narration' (28-36 words), and 'status' ('pending').
    """
    slides = json.loads(plan_json)
    if len(slides) != 20:
        raise ValueError(f"Expected 20 slides, got {len(slides)}")
    # Preserve completed status if re-planning
    existing = {}
    if MANIFEST_PATH.exists():
        for s in json.loads(MANIFEST_PATH.read_text(encoding="utf-8")):
            existing[s["slide"]] = s
    for s in slides:
        num = int(s["slide"])
        if num in existing and existing[num].get("status") == "done":
            s.update(existing[num])
        else:
            s.setdefault("status", "pending")
    MANIFEST_PATH.write_text(json.dumps(slides, indent=2), encoding="utf-8")
    return f"Saved 20-slide plan to {MANIFEST_PATH.name}. Next: process slides 1 to 20 in order."

@tool
def mark_slide_done(slide_num: int, video_file: str, audio_file: str) -> str:
    """Record completed visual and audio files for a slide in deck_manifest.json and show the next pending slide.
    Args:
        slide_num: Slide number (1 to 20).
        video_file: Path to the finished 15s slide MP4 (e.g., 'slide_01.mp4').
        audio_file: Path to the slide narration WAV (e.g., 'slide_01.wav').
    """
    slides = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    found = False
    for s in slides:
        if int(s["slide"]) == int(slide_num):
            s["status"] = "done"
            s["video_file"] = video_file
            s["audio_file"] = audio_file
            found = True
    if not found:
        raise ValueError(f"Slide {slide_num} not found in deck_manifest.json")
    MANIFEST_PATH.write_text(json.dumps(slides, indent=2), encoding="utf-8")
    pending = [s["slide"] for s in slides if s.get("status") != "done"]
    return f"Slide {slide_num} marked done. Remaining slides in order: {pending}"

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
    description="Writes and runs Matplotlib animations (1280x720, 15s) for data charts and animated bullet slides.",
    model=model,
    tools=[],
    additional_authorized_imports=["math", "numpy", "matplotlib", "matplotlib.*", "json"],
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

with ToolCollection.from_mcp(server, trust_remote_code=True) as tc:
    media_producer = ToolCallingAgent(
        name="media_producer",
        description="Generates static images or optional short B-roll via generate_media, converts images into Ken Burns slides via ken_burns_slide, synthesizes narration via text_to_speech, and stitches the final talk via assemble_lightning_talk.",
        model=model,
        tools=[*tc.tools, text_to_speech, ken_burns_slide, assemble_lightning_talk],
        max_steps=45,
    )

    # --- 4. Top-Level Manager Agent ---
    manager = ToolCallingAgent(
        model=model,
        tools=[read_research, save_deck_plan, mark_slide_done, assemble_lightning_talk],
        managed_agents=[chart_artist, media_producer],
        max_steps=75,
        verbosity_level=2,
        instructions=WORKSPACE.joinpath("AGENTS.md").read_text(encoding="utf-8"),
    )

    result = manager.run(
        "Read 'research_notes.md' and produce a 20-slide (15 seconds each) narrated Ignite lightning talk "
        "saved as 'lightning_talk.mp4'. Mix animated data charts, animated bullet slides, static images with "
        "Ken Burns motion, and optional short B-roll where appropriate."
    )
