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
import kanban

import io
import json
import re
import shutil
import subprocess
from math import gcd
from pathlib import Path
import numpy as np
import soundfile as sf
from PIL import Image
from scipy.signal import resample_poly

WORKSPACE = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd().resolve()

# Every file the pipeline generates -- slide MP4s and WAVs, generated art, ffmpeg scratch,
# the deck manifest and the final lightning_talk.mp4 -- lives in ONE directory so wiping a
# run means deleting one folder. The MCP image server gets the same path via the environment
# so both halves of the pipeline write in step.
ARTIFACT_DIR = os.environ.get("SMOL_ARTIFACT_DIR", "run")
ARTIFACT_ROOT = (WORKSPACE / ARTIFACT_DIR).resolve()
ARTIFACT_ROOT.mkdir(parents=True, exist_ok=True)
# The working directory stays the project root on purpose: only OUTPUT paths are redirected,
# by resolving them through _resolve_art and by rewriting ffmpeg's file arguments.


def _resolve_ws(rel_path: str) -> Path:
    p = (WORKSPACE / rel_path).resolve()
    if not p.is_relative_to(WORKSPACE):
        raise ValueError(f"Path escapes workspace: {rel_path}")
    return p


_ARTIFACT_PREFIX = (
    tuple(ARTIFACT_ROOT.relative_to(WORKSPACE).parts) if ARTIFACT_ROOT.is_relative_to(WORKSPACE) else ()
)


def _resolve_art(rel_path: str) -> Path:
    """Where a generated file goes: always inside the artifact directory."""
    p = Path(str(rel_path))
    # 'run/slide_03.wav' and 'slide_03.wav' are the same file: don't double the prefix. Match
    # the whole path from the repo root, so a nested SMOL_ARTIFACT_DIR is stripped too.
    if not p.is_absolute() and _ARTIFACT_PREFIX and p.parts[: len(_ARTIFACT_PREFIX)] == _ARTIFACT_PREFIX:
        p = Path(*p.parts[len(_ARTIFACT_PREFIX) :])
    p = p.resolve() if p.is_absolute() else (ARTIFACT_ROOT / p).resolve()
    if not p.is_relative_to(ARTIFACT_ROOT):
        raise ValueError(
            f"Generated files must stay inside {ARTIFACT_DIR}/: '{rel_path}' escapes it. "
            "Pass a plain relative name such as 'slide_03.wav' or 'assets/icon.png'."
        )
    return p


def _read_art(rel_path: str) -> Path:
    """Read a generated file: the artifact directory first, then anywhere else in the
    repo, so absolute paths and leftovers from an earlier run still resolve."""
    try:
        target = _resolve_art(rel_path)
    except ValueError:
        return _resolve_ws(str(rel_path))
    return target if target.exists() else _resolve_ws(str(rel_path))


# Which ffmpeg options eat the next argument, so the walk knows what it is looking at.
_FILE_OPTIONS = {"-i", "-filter_script", "-filter_script:v", "-filter_script:a", "-textfile"}
_VALUE_OPTIONS = {
    "-f", "-c", "-c:v", "-c:a", "-codec", "-vcodec", "-acodec", "-map", "-vf", "-af",
    "-filter", "-filter_complex", "-pix_fmt", "-preset", "-crf", "-profile:a", "-profile:v",
    "-b", "-b:a", "-b:v", "-ar", "-ac", "-r", "-fpsmax", "-s", "-t", "-ss", "-to", "-t:a",
    "-safe", "-movflags", "-loglevel", "-frames:v", "-loop", "-thread_count", "-tpad",
    "-apad", "-shortest_buf", "-sample_aspect_ratio", "-aspect", "-sn", "-dual_mono_mode",
}
_PSEUDO_INPUT = ("pipe:", "fd:", "http:", "https:", "rtmp:", "rtp:", "udp:", "tcp:", "concat:")


def _is_file_value(arg: str) -> bool:
    """A real filename rather than a codec, a pixel format, a lavfi descriptor
    ('color=c=...:s=...') or a pseudo input ('pipe:0', 'http://...')."""
    return bool(arg) and "=" not in arg and not arg.startswith(_PSEUDO_INPUT)


def _classify_args(args: list[str]) -> list[str]:
    """Label every argument: 'flag', 'value' (consumed by an option), 'input' (a file
    consumed by an option) or 'file' (a positional path, so the last one is the output).

    Options have to be consumed by name, because the argument that matters is often a bare
    filename like 'slide_07.mp4' with no separator to spot it by -- and 'libx264' or
    'yuv420p' must never be mistaken for one.
    """
    kinds, i = ["flag" if (a.startswith("-") and len(a) > 1) else "" for a in args], 0
    while i < len(args):
        if kinds[i] == "flag":
            nxt, consumed = (args[i + 1] if i + 1 < len(args) else None), ""
            if nxt is not None and args[i] in _FILE_OPTIONS:
                kinds[i + 1] = consumed = "input"
            elif nxt is not None and args[i] in _VALUE_OPTIONS:
                kinds[i + 1] = consumed = "value"
            i += 2 if consumed else 1  # a bare flag like -shortest eats nothing
            continue
        # In ffmpeg's CLI a positional argument is always an output file, so anything left
        # over that is not a descriptor ('pipe:1', 'x=y') is one. Listing extensions here is
        # how '.m4a' ended up writing into the project root.
        kinds[i] = "file" if _is_file_value(args[i]) and args[i] != "-" else "value"
        i += 1
    return kinds


def _route_ffmpeg_args(args: list[str]) -> list[str]:
    """Point ffmpeg's file arguments at the artifact directory."""
    routed = []
    for arg, kind in zip(args, _classify_args(args)):
        if kind == "input":
            routed.append(_artifact_arg(arg, input_arg=True) if _is_file_value(arg) else arg)
        elif kind == "file":
            routed.append(_artifact_arg(arg))
        else:
            routed.append(arg)
    return routed


_CAPTION_FONT_NAME = "caption.ttf"
_FONT_FALLBACKS = (
    Path("C:/Windows/Fonts/arial.ttf"),
    Path("C:/Windows/Fonts/tahoma.ttf"),
)


def _caption_font() -> str:
    """The font drawtext should use, written so it needs no escaping in a filter graph.

    A Windows path means 'C\\:' inside every recipe, and one wrong backslash turns into an
    'Invalid argument' from the filter parser. Copying the font under the artifact dir lets
    every recipe say fontfile=run/fonts/caption.ttf -- no colon, nothing to escape.
    """
    dest = ARTIFACT_ROOT / "fonts" / _CAPTION_FONT_NAME
    if not dest.is_file():
        dest.parent.mkdir(parents=True, exist_ok=True)
        src = next((f for f in _FONT_FALLBACKS if f.is_file()), None)
        if src is None:
            import matplotlib
            src = Path(matplotlib.__file__).parent / "mpl-data" / "fonts" / "ttf" / "DejaVuSans.ttf"
        if not src.is_file():
            raise FileNotFoundError(f"No usable TrueType font found for drawtext captions: {src}")
        shutil.copy2(src, dest)
    if dest.is_relative_to(WORKSPACE):
        return dest.relative_to(WORKSPACE).as_posix()
    return str(dest).replace(":", "\\:")


_FILTER_OPTIONS = ("-vf", "-af", "-filter:v", "-filter:a", "-filter", "-filter_complex")
_FONTFILE_RE = re.compile(r"fontfile=(?:'((?:\\.|[^'])*)'|((?:\\.|[^'\s:,])*))")
_AUDIO_ONLY_SUFFIX = {".wav", ".mp3", ".aac", ".m4a", ".ogg", ".flac", ".opus"}


def _fix_filter_args(args: list[str]) -> list[str]:
    """Make hand-written filter graphs survive the round trip through JSON.

    Rewrites any fontfile to the escaping-free caption font, and drops the video stream
    when the output container cannot hold one ('... _probe.wav' from a video input
    otherwise dies with 'Default encoder for format wav')."""
    font = _caption_font()
    kinds = _classify_args(args)
    fixed = [
        _FONTFILE_RE.sub(lambda m: f"fontfile={font}", a) if prev in _FILTER_OPTIONS else a
        for a, prev in zip(args, ["", *args])
    ]
    out = [i for i, kind in enumerate(kinds) if kind == "file"]
    if out and Path(fixed[out[-1]]).suffix.lower() in _AUDIO_ONLY_SUFFIX and not {"-vn", "-an"} & set(args):
        fixed.insert(out[-1], "-vn")  # a WAV cannot hold the video stream it would map
    return fixed


def _artifact_arg(arg: str, input_arg: bool = False) -> str:
    """Turn an ffmpeg file argument into an absolute path. Needed because the process
    cwd stays at the project root: outputs always land in the artifact dir (otherwise an
    older file of the same name would silently keep being overwritten in the root), while
    inputs are read from wherever they actually are."""
    given = Path(arg)
    if given.is_absolute():
        return str(given.resolve())
    if input_arg:
        existing = _read_art(arg)
        if existing.exists():
            return str(existing)
    out = _resolve_art(arg)
    if not input_arg:
        out.parent.mkdir(parents=True, exist_ok=True)
    return str(out)

@tool
def get_audio_duration(media_path: str) -> float:
    """Return the duration in seconds of any audio or video file.
    Args:
        media_path: Path to a WAV or video file, relative to the artifact directory
                    (e.g., 'slide_01.wav', 'slide_06_final.mp4').
    """
    src = _read_art(media_path)
    if not src.is_file():
        raise FileNotFoundError(f"Media file not found: {src}")
    if src.suffix.lower() in (".wav", ".flac", ".aiff"):
        return float(sf.info(str(src)).duration)
    # soundfile only reads PCM containers, but a slide's timing is just as often
    # measured from the muxed MP4.
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=nw=1:nk=1", str(src)],
        capture_output=True, text=True,
    )
    try:
        return float(probe.stdout.strip())
    except ValueError:
        streams = subprocess.run(
            ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type",
             "-of", "default=nw=1:nk=1", str(src)],
            capture_output=True, text=True,
        ).stdout.split()
        raise ValueError(f"Could not read the duration of {src}. Streams: {streams or 'none'}")

@tool
def get_media_info(media_path: str) -> str:
    """Report what a generated file actually is: size, duration and stream layout.
    Code run inside the Matplotlib sandbox cannot touch the filesystem (no os, no pathlib,
    no open), so that is how you check a file rather than guessing from its bytes.
    Args:
        media_path: Path relative to the artifact directory (e.g., 'slide_06_final.mp4').
    """
    src = _read_art(media_path)
    if not src.is_file():
        return json.dumps({"exists": False, "path": str(src.relative_to(WORKSPACE))})
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "format=duration:stream=index,codec_name,codec_type,width,height,r_frame_rate,sample_rate,channels,nb_frames",
         "-of", "json", str(src)],
        capture_output=True, text=True,
    )
    try:
        info = json.loads(probe.stdout)
    except json.JSONDecodeError:
        raise ValueError(f"ffprobe could not read {src}:\n{probe.stderr[-400:]}")
    fmt = info.get("format", {})
    return json.dumps({
        "exists": True,
        "path": str(src.relative_to(WORKSPACE)),
        "bytes": src.stat().st_size,
        "duration": float(fmt["duration"]) if fmt.get("duration") else None,
        "streams": info.get("streams", []),
    })

_WHISPER = None
SLIDE_WINDOW_S = 15.0


def _get_whisper():
    """Whisper runs on CPU: the GPU is SenseNova's, and 'small'/int8 aligns 15s of
    speech in ~3s, which is all this needs."""
    global _WHISPER
    if _WHISPER is None:
        os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
        from faster_whisper import WhisperModel
        _WHISPER = WhisperModel("small", device="cpu", compute_type="int8")
    return _WHISPER


def _cue_times(phrases: list, words: list) -> dict:
    """Start time of each on-screen line, by sliding it across the recognised words."""
    from difflib import SequenceMatcher

    tokens = [re.sub(r"[^a-z0-9]", "", w["w"].lower()) for w in words]
    cues = {}
    for phrase in phrases:
        want = [t for t in (re.sub(r"[^a-z0-9]", "", t.lower()) for t in phrase.split()) if t]
        if not want:
            continue
        best, best_ratio = None, 0.0
        for i in range(max(1, len(tokens) - len(want) + 1)):
            ratio = SequenceMatcher(None, want, tokens[i:i + len(want)]).ratio()
            if ratio > best_ratio:
                best, best_ratio = i, ratio
        cues[phrase] = round(words[best]["start"], 2) if best_ratio >= 0.5 else None
    return cues


@tool
def get_speech_timing(wav_path: str, phrases_json: str = "[]") -> str:
    """Measure exactly WHEN a narration WAV is spoken, word by word (Whisper alignment).
    Use this instead of estimating timing from word counts: it reports the true
    duration, where speech starts and ends, the measured speaking rate, and the cue
    time for each on-screen line you pass. Timing a slide means placing visuals at
    these times; it never means altering the audio.
    Args:
        wav_path: Path to the narration WAV inside the artifact directory (e.g. 'slide_03.wav').
        phrases_json: JSON list of on-screen lines (bullets, caption lines) whose
            start times you want, e.g. '["Nicotine rewires the brain", "90% drop"]'.
    """
    src = _read_art(wav_path)
    if not src.is_file():
        return f"Error: Audio file not found: {wav_path}"

    audio, sr = sf.read(str(src), always_2d=True)
    mono = audio.mean(axis=1).astype(np.float32)
    if sr != 16000:  # decode here rather than letting faster-whisper open the file
        g = gcd(16000, sr)
        mono = resample_poly(mono, 16000 // g, sr // g).astype(np.float32)

    segments, _ = _get_whisper().transcribe(mono, word_timestamps=True, language="en", beam_size=5)
    words = [{"w": w.word.strip(), "start": round(float(w.start), 2), "end": round(float(w.end), 2)}
             for seg in segments for w in seg.words]
    if not words:
        return "Error: no speech recognised in this WAV - resynthesize the narration."

    duration = round(len(mono) / 16000, 2)
    speech_end = words[-1]["end"]
    rate = len(words) / max(0.01, words[-1]["end"] - words[0]["start"])
    try:
        phrases = json.loads(phrases_json) if phrases_json else []
    except json.JSONDecodeError:  # agents sometimes paste a plain list of lines
        phrases = [p.strip() for p in re.split(r"[\n;]+", phrases_json)]
    phrases = [p for p in phrases if isinstance(p, str) and p.strip()]

    if speech_end > SLIDE_WINDOW_S:
        excess = speech_end - SLIDE_WINDOW_S
        advice = (f"OVER the {SLIDE_WINDOW_S}s window by {excess:.1f}s: cut about "
                  f"{max(1, round(excess * rate))} words and rewrite the script shorter, then synthesize "
                  f"once more. Never speed the audio up and never re-take the same script.")
    else:
        advice = (f"Fits: {SLIDE_WINDOW_S - speech_end:.1f}s of silence is normal and allowed - hold the "
                  f"slide static to fill the window. Do not re-take this audio.")
    return json.dumps({
        "file": wav_path,
        "duration": duration,
        "speech_start": words[0]["start"],
        "speech_end": speech_end,
        "word_count": len(words),
        "words_per_second": round(rate, 2),
        "fits_window": speech_end <= SLIDE_WINDOW_S,
        "advice": advice,
        "cues": _cue_times(phrases, words) if phrases else {},
        "words": words,
    })


@tool
def write_workspace_file(rel_path: str, content: str) -> str:
    """Write text content (such as an FFmpeg concat list) to a file in the artifact directory.
    Args:
        rel_path: File path relative to the artifact directory (e.g., '_mux_tmp/concat.txt').
        content: Text content to write.
    """
    target = _resolve_art(rel_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    return str(target.relative_to(WORKSPACE))

@tool
def run_ffmpeg(args_json: str) -> str:
    """Execute ffmpeg from the project root. File arguments are routed into the artifact
    directory, so writing 'slide_01.mp4' creates '<artifact_dir>/slide_01.mp4' and reading
    'assets/icon.png' finds the generated icon there; paths already carrying the artifact
    prefix are left alone.
    Args:
        args_json: JSON list of string arguments passed after 'ffmpeg -y',
                   e.g. '["-i", "slide_01.jpg", "-vf", "scale=1280:720", "slide_01.mp4"]'.
    """
    args = json.loads(args_json)
    if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
        raise ValueError("args_json must be a JSON list of strings")

    args = _fix_filter_args(_route_ffmpeg_args(args))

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
        resp = super().generate(fixed, *args, **kwargs)
        # Guard against vLLM returning finish_reason='tool_calls' with empty content & tool_calls=None
        if not (resp.content or "").strip() and not getattr(resp, "tool_calls", None):
            retry_kwargs = dict(kwargs)
            extra = dict(retry_kwargs.get("extra_body") or getattr(self, "extra_body", {}) or {})
            extra["chat_template_kwargs"] = {"enable_thinking": False}
            retry_kwargs["extra_body"] = extra
            resp = super().generate(fixed, *args, **retry_kwargs)
        return resp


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

# Production state lives in one SQLite board that all three agents read and write, so a
# slide's progress is visible the moment a sub-agent makes it -- and a dashboard can poll it
# without ever seeing a half-written file. See kanban.py.
KANBAN_PATH = ARTIFACT_ROOT / "kanban.db"
LEGACY_MANIFEST = ARTIFACT_ROOT / "deck_manifest.json"
board = kanban.Board(KANBAN_PATH)

# A run started before the board existed has its plan in deck_manifest.json: pull it in once,
# then retire the file so nothing can read a stale copy of live state.
if board.import_manifest(LEGACY_MANIFEST):
    shutil.move(str(LEGACY_MANIFEST), str(LEGACY_MANIFEST.with_name("deck_manifest.legacy.json")))


def _settle_artifact(path: str) -> str:
    """The path as it belongs on the board: relative to the artifact dir, and moved there if
    it ended up loose in the project root."""
    path = str(path or "").strip()
    if not path:
        return ""
    target = _resolve_art(path)
    if target.exists():
        return target.relative_to(ARTIFACT_ROOT).as_posix()
    # Not where it belongs, so look where a stray write actually lands: the project root,
    # under either the given path or just its basename ('run/slide_07.mp4' -> '<root>/slide_07.mp4').
    for guess in (path, Path(path).name):
        stray = _resolve_ws(guess)
        if stray.is_file():
            home = _resolve_art(str(stray.relative_to(WORKSPACE)))
            home.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(stray), str(home))
            return home.relative_to(ARTIFACT_ROOT).as_posix()
    return target.relative_to(ARTIFACT_ROOT).as_posix()


def _artifact_state(slide: dict) -> dict:
    """What the board claims exists for a slide, checked against the disk: lets an agent
    resume a half-finished slide instead of re-rendering work already done."""
    assets = slide["assets_json"]
    return {
        "audio_present": bool(slide["audio_file"]) and _read_art(slide["audio_file"]).is_file(),
        "video_present": bool(slide["video_file"]) and _read_art(slide["video_file"]).is_file(),
        "assets_present": sum(1 for a in assets if _read_art(str(a.get("path", "")) if isinstance(a, dict) else a).is_file()),
        "assets_total": len(assets),
        "cues": bool(slide["cues_json"]),
    }


def _resume_hint(slide: dict, state: dict) -> str:
    if not state["audio_present"]:
        return "no narration yet: text_to_speech, then get_speech_timing and record audio_file/cues_json"
    if slide["visual_type"] in ("chart", "bullets") and not state["assets_present"]:
        return "narration is ready; build chart art in assets/ first if the slide needs any"
    if not state["video_present"]:
        return "narration is ready; render the visual and record video_file"
    if slide["status"] != "done":
        return "visual and audio exist: run visual QA, then qa_review or mark_slide_done"
    return "complete"


@tool
def save_deck_plan(plan_json: str) -> str:
    """Save or resume the ordered 20-slide production plan on the kanban board.
    Slides already 'done' keep their recorded media and narration; a 'rejected' slide stays
    queued with its feedback; a half-built slide keeps the stage it reached.
    Args:
        plan_json: JSON list of 20 slide objects, each with keys:
                   'slide' (1..20), 'title', 'visual_type' ('chart'|'image'|'bullets'),
                   'narration', and 'status' ('todo' or 'rejected'). Image slides also take
                   'on_image_text': the 2-6 words from the narration the art must display.
    """
    slides = json.loads(plan_json)
    if len(slides) != 20:
        raise ValueError(f"Expected 20 slides, got {len(slides)}")
    board.upsert_plan(slides)
    return (f"Plan saved to the kanban board at {KANBAN_PATH.name}. "
            f"Slides to process in order: {json.dumps(board.remaining())}")


@tool
def list_board(status: str = "") -> str:
    """Compact live view of the board -- statuses, who has each slide, and whether its audio,
    video and assets are on disk. No narrations or cue maps, so it is cheap to call often.
    Args:
        status: Optional stage to filter by, e.g. 'todo', 'rendered' or 'rejected'.
    """
    rows = board.rows(status=status or None)
    if not rows:
        return (f"No slides with status '{status}'. Board totals: {json.dumps(board.counts())}"
                if status else "All 20 slides are marked 'done'. Ready for final assembly.")
    return json.dumps({"counts": board.counts(), "slides": rows}, indent=None)


@tool
def get_slide_card(slide_num: int) -> str:
    """Everything one slide needs: its exact narration and on-image wording, the Whisper cue
    times, the approved asset paths, plus which of those files are really on disk. Read this
    instead of repeating a slide's details from memory or from an earlier conversation.
    Args:
        slide_num: Slide number (1 to 20).
    """
    slide = board.get(int(slide_num))
    if slide is None:
        raise ValueError(f"Slide {slide_num} is not on the board. The manager must call save_deck_plan first.")
    state = _artifact_state(slide)
    missing = [k for k, present in (("audio_file", state["audio_present"]),
                                    ("video_file", state["video_present"]),
                                    ("cues_json", state["cues"]),
                                    ("assets", state["assets_present"] == state["assets_total"] and state["assets_total"] > 0))
               if not present]
    return json.dumps({**slide, "artifacts": state, "missing": missing,
                       "resume_hint": _resume_hint(slide, state)})


@tool
def update_slide_card(slide_num: int, fields_json: str = "{}", agent: str = "",
                      event_type: str = "", message: str = "") -> str:
    """Record progress on a slide so the board, the dashboard and the other agents see it.
    Log to the board as each stage finishes rather than waiting until the slide is finished.
    Args:
        slide_num: Slide number (1 to 20), or 0 for a run-level event.
        fields_json: JSON object of the columns that changed. Allowed keys: 'status'
            ('todo'|'assets_ready'|'audio_ready'|'rendered'|'qa_review'|'done'|'rejected'),
            'assigned_to', 'audio_file', 'video_file', 'cues_json' (phrase -> seconds),
            'assets_json' ([{'name','path','kind'}]), 'qa_notes', 'feedback', 'title',
            'narration', 'on_image_text'. Paths are stored relative to the artifact dir.
        agent: Who is writing, e.g. 'media_producer' or 'chart_artist'.
        event_type: Short log label, e.g. 'stage', 'asset', 'qa_pass', 'qa_fail', 'retry'.
        message: One line for the dashboard about what just happened.
    """
    fields = json.loads(fields_json or "{}")
    if not isinstance(fields, dict):
        raise ValueError("fields_json must be a JSON object, e.g. '{\"status\": \"audio_ready\"}'.")
    if int(slide_num) == 0:  # run-level note: the stitch, a restart, a deck-wide decision
        board.log(None, agent, event_type, message)
        return "Run-level event logged."
    for key in ("audio_file", "video_file"):
        if key in fields:
            fields[key] = _settle_artifact(fields[key])
    if "assets_json" in fields:
        assets = fields["assets_json"]
        if isinstance(assets, str):
            assets = json.loads(assets)
        fields["assets_json"] = [
            {**a, "path": _settle_artifact(a.get("path", ""))} if isinstance(a, dict)
            else {"path": _settle_artifact(a)}
            for a in assets
        ]
    result = board.update(int(slide_num), fields, agent=agent, event_type=event_type, message=message)
    card = board.get(int(slide_num))
    return json.dumps({
        "slide_num": card["slide_num"],
        "status": card["status"],
        "updated": sorted(result["changed"]),
        "remaining": len(board.remaining()),
        "artifacts": _artifact_state(card),
    })


@tool
def mark_slide_done(slide_num: int, video_file: str, audio_file: str) -> str:
    """Record a slide's finished visual and audio on the kanban board and show what is left.
    Only call this after visual QA has actually passed.
    Args:
        slide_num: Slide number (1 to 20).
        video_file: Path to the finished slide MP4 (e.g., 'slide_01.mp4').
        audio_file: Path to the slide narration WAV (e.g., 'slide_01.wav').
    """
    before = board.get(int(slide_num))
    if before is None:
        raise ValueError(f"Slide {slide_num} is not on the board. Call save_deck_plan first.")
    board.update(
        int(slide_num),
        {"status": "done", "video_file": _settle_artifact(video_file),
         "audio_file": _settle_artifact(audio_file), "feedback": ""},
        agent="manager", event_type="done", message="slide accepted",
    )
    state = _artifact_state(board.get(int(slide_num)))
    warn = ""
    if before["status"] in ("todo", "assets_ready", "audio_ready"):
        warn = (f" WARNING: nothing was ever recorded at 'rendered' or 'qa_review' for slide "
               f"{slide_num}, so no visual QA pass was logged.")
    if not (state["video_present"] and state["audio_present"]):
        warn += f" WARNING: recorded files are missing on disk: {json.dumps(state)}."
    return f"Slide {slide_num} marked done. Remaining slides in order: {json.dumps(board.remaining())}.{warn}"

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
        image_path: Path to the image (.png or .jpg), relative to the artifact directory.
        prompt: What to check, e.g. 'Quote any text visible in the image verbatim.'
    """
    src = _read_art(image_path)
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
        video_path: Path to the video (.mp4 or .mov), relative to the artifact directory.
        prompt: What to check, e.g. 'Is the headline still inside frame at the end?'
        frames: How many frames to sample, evenly spread (1-8).
    """
    src = _read_art(video_path)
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

    out_wav = _resolve_art(str(Path(output).with_suffix(".wav")))
    out_wav.parent.mkdir(parents=True, exist_ok=True)
    pcm = tts.generate_audio(voice, text).squeeze().cpu().numpy().astype(np.float32)
    sf.write(str(out_wav), pcm, tts.sample_rate)
    return out_wav.name


# (Plus your @tool wrappers for `ken_burns_slide` and `mux_and_stitch_deck`)

# --- 2. Skill-backed CodeAgent for Charts & Animated Slides ---
library = SkillLibrary(roots=[str(WORKSPACE / "skills")])

import smolagents.local_python_executor as lpe
lpe.MAX_EXECUTION_TIME = 300  # Fallback if installed smolagents version reads module constant

chart_artist = build_agent(
    library,
    name="chart_artist",
    description=(
        "Writes and runs Matplotlib animations (1280x720, 16fps) for data charts and animated bullet "
        "slides, compositing the PNG icons/illustrations/backdrops on the slide's kanban card and drawing "
        "all chart text (including the narration caption) itself. Start with get_slide_card(slide_num) for "
        "the exact narration line, cue times and approved asset paths -- never from memory -- and finish "
        "with update_slide_card recording video_file and status 'rendered'."
    ),
    model=model,
    tools=[get_slide_card, update_slide_card, get_media_info],
    additional_authorized_imports=["math", "numpy", "matplotlib", "matplotlib.*", "PIL", "PIL.*", "json", "textwrap"],
    executor_kwargs={"timeout_seconds": 300},
    max_steps=6,
)

server = StdioServerParameters(
    command=sys.executable,
    args=[str(WORKSPACE / "diffsynth-media-generator" / "server.py")],
    cwd=str(WORKSPACE),
    env={**os.environ, "SMOL_ARTIFACT_ROOT": str(ARTIFACT_ROOT)},
)

import inspect
from datetime import timedelta
import mcp

_orig_session_init = mcp.ClientSession.__init__
_sig = inspect.signature(_orig_session_init)

def _patched_session_init(self, *args, **kwargs):
    bound = _sig.bind(self, *args, **kwargs)
    bound.apply_defaults()
    # The read deadline is absolute: progress notifications do not push it back. The media
    # server serializes renders on its one GPU, so a queued call legitimately takes longer
    # than one render -- keep that bound (see MAX_QUEUE / GPU_TIMEOUT_S in server.py) inside
    # this timeout, otherwise a queue is indistinguishable from a hang and every call in the
    # group dies together.
    bound.arguments["read_timeout_seconds"] = timedelta(seconds=900)
    return _orig_session_init(*bound.args, **bound.kwargs)

mcp.ClientSession.__init__ = _patched_session_init

with ToolCollection.from_mcp(server, trust_remote_code=True, structured_output=False) as tc:
    media_producer = build_agent(
        library,
        agent_cls=ToolCallingAgent,
        name="media_producer",
        description=(
            "Generates and edits PNGs via generate_media (SenseNova U1: stills with in-scene wording, "
            "alpha cutouts, 1280x720 chart backdrops, and reference-guided edits that reuse an "
            "approved look) and generate_icon (hard-edged two-colour icons and glyphs on a real alpha "
            "channel; report says whether the render obeyed the prompt), synthesizes narration via text_to_speech and times it with "
            "get_speech_timing (word-level cue times; never stretch or re-take audio), runs FFmpeg recipes "
            "(Ken Burns motion, muxing, stitching) from the 'ffmpeg-video-assembly' skill using "
            "run_ffmpeg, and visually QA's its output with inspect_image/inspect_video. Work from the "
            "slide's kanban card: get_slide_card(slide_num) first (it says what is already on disk, so "
            "finished audio and art are never re-rendered) and update_slide_card after every stage -- "
            "assets_ready, audio_ready with cues, rendered, qa_review with notes."
        ),
        model=model,
        tools=[*tc.tools, text_to_speech, get_audio_duration, get_media_info, get_speech_timing, write_workspace_file,
               run_ffmpeg, inspect_image, inspect_video, get_slide_card, update_slide_card],
        max_steps=60,
    )

    # --- 4. Top-Level Manager Agent ---
    manager = ToolCallingAgent(
        model=model,
        tools=[read_research, save_deck_plan, list_board, get_slide_card, update_slide_card,
               mark_slide_done, inspect_image, inspect_video],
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
