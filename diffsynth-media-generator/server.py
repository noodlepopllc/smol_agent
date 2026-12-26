import asyncio
import json
import os
import re
import sys
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from pydantic import BaseModel, Field
from mcp.server.fastmcp import FastMCP, Context

SERVER_DIR = Path(__file__).resolve().parent
REPO_ROOT = SERVER_DIR.parent
UTILS_DIR = REPO_ROOT / "utils"  # located from this file, never from cwd
# Where generated files belong. The orchestrator points this at its run directory; a manual
# invocation without the variable just writes next to wherever it was started.
ARTIFACT_ROOT = Path(os.environ.get("SMOL_ARTIFACT_ROOT") or Path.cwd()).resolve()
LOG_FILE = SERVER_DIR / "diffsynth_worker.log"

IMAGE_SCRIPT = UTILS_DIR / "sensenova.py"
MAX_REFERENCES = 4

# One GPU. A second render running beside the first does not double throughput, it halves
# both until the client's read timeout kills every call in the group, so renders are issued
# one at a time and the rest wait in a queue short enough that waiting is always cheaper
# than the client's read timeout: GPU_TIMEOUT_S * (1 + MAX_QUEUE) = 840 s < 900 s there.
GPU_TIMEOUT_S = int(os.environ.get("SMOL_GPU_TIMEOUT_S", 420))
MAX_QUEUE = int(os.environ.get("SMOL_GPU_MAX_QUEUE", 1))
KILL_NOTE = "killed after"  # shared by the worker log and the error, so tests can match it
_GPU = asyncio.Semaphore(1)
_waiting = 0

# Which backdrop the model is told to paint decides which matte can be trusted with the result.
# A chroma field keys cleanly and never reaches into the subject, but it leaves a coloured fringe:
# measured on a portrait, 15.0% of the kept edge pixels carry the magenta and the soft band is
# 1.56% of the frame. A prompted-white field is flat to 0.2, halves the soft band to 0.80%, and
# leaves a neutral edge -- but it must never be keyed by colour (that agreed with the salience
# model on 54.6% of pixels, i.e. it holes every highlight), so white means "rembg decides".
CHROMA_FIELD = ", isolated on a solid flat #FF00FF magenta background, uniform colour, no gradient"
WHITE_FIELD = ", isolated on a plain solid #FFFFFF white background, uniform colour, no gradient"
# Icons are drawn in black on white and *thresholded*, not keyed. Keying a painted icon is what
# produced the bad trims: a real render measured 2321 distinct colours with 19% of its kept pixels
# wearing the field colour, so every edge was a guess. Black on white is the pair with the most
# luminance room a DiT can manage, and a threshold has one answer, so the stencil discards the
# model's RGB entirely and repaints the ink in the colour the slide needs.
ICON_TEMPLATE = (", simple flat icon drawn in solid black on a plain solid #FFFFFF white background, "
                 "thick clean outlines, high contrast, no grey tones, no shading, no gradients, "
                 "no coloured fills, no drop shadow, no text")
ICON_COLOUR = "#FFFFFF"
# Anything the model is otherwise likely to paint instead of a field: a "transparent background"
# request comes back as flat white (spread 0.2), and a checkerboard never appears at all.
FIELD_RE = re.compile(r",?\s*(?:isolated on|on) (?:a )?(?:solid|plain|transparent|white|transparent-preview)"
                      r"[^,.;]*?(?:background|field)[^,.;]*", re.I)
WHITEISH_RE = re.compile(r"\b(white|ivory|cream|pale|silver|transparent|clear|glass|snow|cloud|smoke)\b", re.I)

mcp = FastMCP("diffsynth-media")


class MediaResult(BaseModel):
    type: str
    path: str
    report: str = ""  # what the matte measured, plus warnings: see _review

def _resolve_in_project(rel_or_abs_path: str, label: str) -> Path:
    """Find an input image: the artifact directory first, then anywhere in the repo."""
    path = Path(rel_or_abs_path)
    for root in (ARTIFACT_ROOT, REPO_ROOT):
        resolved = (path if path.is_absolute() else root / path).resolve()
        if not resolved.is_relative_to(REPO_ROOT):
            continue
        if resolved.is_file():
            return resolved
    if not path.is_absolute() and (ARTIFACT_ROOT / path).resolve().is_relative_to(REPO_ROOT):
        raise FileNotFoundError(f"{label} not found: {(ARTIFACT_ROOT / path).resolve()}")
    raise ValueError(f"{label} not found inside the project: {rel_or_abs_path}")


def _output_base(output: str) -> str:
    p = Path(str(Path(output).with_suffix("")))
    if not p.is_absolute() and p.parts[:1] == (ARTIFACT_ROOT.name,):
        p = Path(*p.parts[1:])  # already artifact-relative; don't double the prefix
    out_base = str((p if p.is_absolute() else ARTIFACT_ROOT / p).resolve())
    Path(out_base).parent.mkdir(parents=True, exist_ok=True)
    return out_base


def _backdrop_clause(prompt: str, field: str) -> tuple[str, str]:
    """State the backdrop exactly once, and report which one was chosen.

    An agent that already wrote a field gets its wording replaced rather than appended to: two
    promises is one too many, and which field was promised decides which matte runs.
    """
    body = FIELD_RE.sub("", prompt)
    if field == "auto":
        field = "chroma" if WHITEISH_RE.search(prompt) else "white"
    return body.rstrip(" ,.;") + (CHROMA_FIELD if field == "chroma" else WHITE_FIELD), field


def _read_facts(out_base: str) -> dict:
    sidecar = Path(f"{out_base}.matte.json")
    try:
        return json.loads(sidecar.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _review(facts: dict, mode: str) -> str:
    """What the matte measured, in one line, with anything that should be re-rolled named."""
    if not facts:
        return ""

    def pct(k):
        return f"{float(facts.get(k, 0)) * 100:.1f}%"

    line = [f"mode={facts.get('mode', mode)}"] + (
        [f"threshold={facts.get('threshold')}", f"field_lum={facts.get('field_lum')}",
         f"ink_lum={facts.get('ink_lum')}", f"bichrome={pct('bichrome')}", f"grey={pct('ambiguous')}"]
        if facts.get("mode", mode) == "stencil" else
        [f"backdrop={facts.get('backdrop')}", f"spread={facts.get('backdrop_spread')}",
         f"off_target={facts.get('backdrop_off_target')}", f"colours={facts.get('colours')}"]) + [
        f"subject={pct('subject')}", f"soft_edge={pct('soft_edge')}"]
    warn = []
    if mode == "stencil":
        if float(facts.get("bichrome", 1)) < 0.9:
            warn.append(f"only {pct('bichrome')} of the frame sits on either level: the model shaded the icon "
                        "instead of drawing it in flat black, and the stencil will eat the detail")
        if float(facts.get("ambiguous", 0)) > 0.06:
            warn.append(f"{pct('ambiguous')} of the drawing sits near the threshold: it came back shaded "
                        "rather than black-on-white, so re-roll it -- the stencil will eat the detail")
        if float(facts.get("subject", 0)) > 0.6:
            warn.append(f"{pct('subject')} of the frame became ink: the model painted a dark background "
                        "instead of a black drawing on white")
        if float(facts.get("field_lum", 255)) < 180:
            warn.append(f"the background measured {facts['field_lum']} luminance, not white: the field "
                        "cannot be told from the ink, so re-roll")
        return " | ".join(line) + (" | WARNING: " + "; ".join(warn) if warn else "")
    if float(facts.get("backdrop_spread", 0)) > 12:
        warn.append(f"the field is not flat (spread {facts['backdrop_spread']}), so the matte is guessing")
    if mode == "flat" and float(facts.get("backdrop_off_target", 0)) > 60:
        warn.append(f"the field came back tinted as {facts['backdrop']} instead of #FF00FF, so the model mixed the "
                    "backdrop into the art: name the subject's own colours explicitly and re-roll")
    if mode == "flat" and int(facts.get("colours", 0)) > 600:
        warn.append(f"{facts['colours']} distinct colours found: the two-colour prompt was not obeyed "
                    "-- re-roll it or use generate_media")
    if float(facts.get("chroma_cast", 0)) > 0.02:
        warn.append(f"{pct('chroma_cast')} of the kept pixels carry the field colour")
    if float(facts.get("subject_near_backdrop", 0)) > 0.05:
        warn.append(f"{pct('subject_near_backdrop')} of the subject is nearly the field colour and will "
                    "key into holes -- switch the field")
    if float(facts.get("subject", 1)) < 0.01:
        warn.append("almost nothing was kept: the subject may have merged into the field")
    return " | ".join(line) + (" | WARNING: " + "; ".join(warn) if warn else "")


@asynccontextmanager
async def _gpu_slot(ctx: Context, action: str):
    """Let one render through at a time, and tell a waiting caller where it stands."""
    global _waiting
    queued = _GPU.locked()
    if queued and _waiting >= MAX_QUEUE:
        plural = "" if _waiting == 1 else "s"
        raise RuntimeError(
            f"{action} did not start: the GPU is busy and already has {_waiting} render{plural} waiting. "
            "Issue one generate_media call per step, on its own, and retry this one once the others return."
        )
    if queued:
        _waiting += 1
    try:
        if queued:
            await ctx.report_progress(0, 1, f"Queued for the GPU ({_waiting} ahead)...")
        await _GPU.acquire()
    finally:
        if queued:
            _waiting -= 1
    try:
        yield
    finally:
        _GPU.release()


async def _run_worker_async(
    script_path: Path, prompt: str, output: str, ctx: Context, extra_args: list[str] | None = None
) -> None:
    async with _gpu_slot(ctx, f"Rendering {Path(output).name or output}"):
        await _run_worker_process(script_path, prompt, output, ctx, extra_args)


async def _run_worker_process(
    script_path: Path, prompt: str, output: str, ctx: Context, extra_args: list[str] | None = None
) -> None:
    if not script_path.is_file():
        raise FileNotFoundError(f"Worker script not found: {script_path}")

    cmd = [
        sys.executable,
        "-u",
        str(script_path),
        "-P", prompt,
        "-O", output,
        *(extra_args or []),
    ]

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["TQDM_DISABLE"] = "1"
    env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    env["DIFFSYNTH_SKIP_DOWNLOAD"] = "True"

    with open(LOG_FILE, "a", encoding="utf-8", errors="replace") as log_f:
        log_f.write(f"\n=== START {script_path.name} | args={cmd[3:]!r} ===\n")
        log_f.flush()

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(REPO_ROOT),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=log_f,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )

        # Ping progress every 5s so the client and dashboard can see the render is alive.
        # Progress does not extend the client's read timeout: that deadline is absolute.
        started = time.monotonic()
        while proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                elapsed = int(time.monotonic() - started)
                if elapsed > GPU_TIMEOUT_S:
                    proc.kill()
                    await proc.wait()
                    log_f.write(f"\n=== END {script_path.name} | {KILL_NOTE} {elapsed}s "
                                f"(limit {GPU_TIMEOUT_S}s) ===\n")
                    log_f.flush()
                    raise RuntimeError(
                        f"{script_path.name} was {KILL_NOTE} {elapsed}s (limit {GPU_TIMEOUT_S}s; "
                        "SMOL_GPU_TIMEOUT_S). Check the tail of the worker log above."
                    )
                await ctx.report_progress(
                    progress=elapsed,
                    total=GPU_TIMEOUT_S,
                    message=f"Rendering {script_path.name} ({elapsed}s elapsed)...",
                )

        log_f.write(f"\n=== END {script_path.name} | exit={proc.returncode} ===\n")
        log_f.flush()

    if proc.returncode != 0:
        tail = LOG_FILE.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise RuntimeError(f"{script_path.name} failed (exit {proc.returncode}):\n{tail}")

def _opt(description: str, default: Any) -> Any:
    """Field() for an optional MCP parameter that smolagents can actually read.

    The mcpadapt bridge stamps ``"type": "string"`` onto any property without a
    top-level ``type``, and ``int | None`` serializes to ``anyOf`` only -- which made
    every call with a real int fail as "has type 'integer' but should be 'string'".
    A plain type plus ``nullable`` keeps both the type and the optionality.
    """
    return Field(default=default, description=description, json_schema_extra={"nullable": True})


@mcp.tool()
async def generate_media(
    prompt: Annotated[str, Field(
        description="Image description. Name any on-image wording in quotes (SenseNova renders short "
                    "headlines and labels well); keep the rest of the scene text-free. Describe the "
                    "subject's own colours. Do not write a backdrop for it when alpha=True -- the tool "
                    "adds the one field the matte needs."
    )],
    output: Annotated[str, Field(
        description="Output path without extension, saved as <output>.png (e.g. 'assets/bg_dark')."
    )],
    ctx: Context,
    references: Annotated[list[str], _opt(
        "Existing PNG/JPG paths to edit or draw style from (a previously approved look, an icon to vary). "
        "Omit for a fresh image.", []
    )] = [],
    width: Annotated[int, _opt(
        "Pixel width; rounds up to a multiple of 32. 0 keeps the worker default (832). Use 1280 for a "
        "full-slide backdrop.", 0
    )] = 0,
    height: Annotated[int, _opt(
        "Pixel height; rounds up to a multiple of 32. 0 keeps the worker default (480). Use 736 for a "
        "full-slide backdrop -- 720 becomes 736 anyway and assembly crops to 16:9 either way.", 0
    )] = 0,
    alpha: Annotated[bool, _opt(
        "Cut the backdrop out into a real alpha channel (icons, cutouts, chart overlays, transparent "
        "stills). The tool paints the right kind of field for the subject and picks the matte that "
        "goes with it -- white field + salience for photographic subjects, chroma for anything white.", False
    )] = False,
    field: Annotated[str, _opt(
        "Which backdrop to promise the model when alpha=True: 'auto' picks chroma for a subject "
        "described as white/clear/glass and white for everything else; 'white' is best for photographic "
        "subjects (half the soft edge, neutral fringe); 'chroma' is for subjects that are themselves "
        "white. Ignored when alpha is false.", "auto"
    )] = "auto",
    seed: Annotated[int, _opt(
        "Fix the seed to re-render a variant of an approved composition. -1 keeps the worker default.", -1
    )] = -1,
) -> MediaResult:
    """Generate or edit a PNG with the DiffSynth SenseNova U1 image pipeline.

    Text-to-image when 'references' is empty, image editing when it names existing
    files. Output is always a PNG; set alpha=True for a transparent one and the tool
    chooses the backdrop field and the matte that matches it. For a hard-edged icon or
    glyph with flat fills, use generate_icon instead -- it prompts and keys differently.

    The `report` says what the matte measured (field, spread, colour count, kept share)
    and warns when the render did not obey the prompt. Believe the report, not the prompt.

    One render at a time. There is a single GPU: calls issued beside another
    generate_media, or beside any other slow tool call, queue, and a call beyond the
    queue is rejected outright. Make this the only tool call in its step.
    """
    out_base = _output_base(output)
    mode = ""
    if alpha:
        prompt, mode = _backdrop_clause(prompt, field or "auto")

    extra_args: list[str] = []
    refs = references or []
    if len(refs) > MAX_REFERENCES:
        raise ValueError(f"at most {MAX_REFERENCES} reference images are supported, got {len(refs)}")
    for ref in refs:
        extra_args += ["-I", str(_resolve_in_project(ref, "reference image"))]
    if width and width > 0:
        extra_args += ["-W", str(int(width))]
    if height and height > 0:
        extra_args += ["-H", str(int(height))]
    if seed is not None and seed >= 0:
        extra_args += ["-E", str(int(seed))]
    if alpha:
        extra_args += ["--alpha-mode", "white" if mode == "white" else "chroma"]

    await _run_worker_async(IMAGE_SCRIPT, prompt, out_base, ctx, extra_args)
    facts = _read_facts(out_base)
    return MediaResult(type="image", path=f"{out_base}.png", report=_review(facts, mode or "none"))


@mcp.tool()
async def generate_icon(
    subject: Annotated[str, Field(
        description="What the icon depicts, in a few words: 'a stack of three books', 'a push-down stack "
                    "with a downward arrow'. Say nothing about the backdrop -- the two-colour field is "
                    "added for you, and mentioning one fights the template."
    )],
    output: Annotated[str, Field(
        description="Output path without extension, saved as <output>.png (e.g. 'assets/icon_stack')."
    )],
    ctx: Context,
    colour: Annotated[str, _opt(
        "Hex colour to repaint the icon as, e.g. '#FFFFFF' for a chart on navy or '#F5C542' for an "
        "accent. The rendered black is discarded; only its shape survives.", ICON_COLOUR
    )] = ICON_COLOUR,
    references: Annotated[list[str], _opt(
        "Earlier icon(s) to inherit the style of, so a set matches. Omit for a fresh look.", []
    )] = [],
    size: Annotated[int, _opt(
        "Square edge in pixels, rounded up to a multiple of 32. 0 keeps 640.", 0
    )] = 0,
    seed: Annotated[int, _opt(
        "Fix the seed to re-render a variant of an approved icon. -1 keeps the worker default.", -1
    )] = -1,
) -> MediaResult:
    """Generate an icon or glyph as a clean 1-bit stencil on a real alpha channel.

    Use this for chart icons and glyphs; use generate_media for anything painted,
    shaded or photographed. The icon is drawn in solid black on white and then
    *thresholded*, not keyed: the shape survives and the RGB is thrown away and
    repainted as `colour`. That is deliberate. Keying a painted icon is what
    produced the bad trims — a real render measured 2321 distinct colours with 19%
    of its kept pixels wearing the field colour, so the edge was always a guess. A
    threshold has one answer, and nothing can fringe because no model colour reaches
    the output.

    So describe the SHAPE, and only the shape: "a stack of three books", "an arrow
    entering a tray". Interior detail must read as black lines, since the drawing
    becomes ink on a transparent field — a filled silhouette or a line drawing, never
    a shaded picture.

    `report` gives the threshold the drawing's own two levels produced and how much
    of it resisted being two levels. If it warns about grey, re-roll: a shaded render
    cannot be stencilled faithfully.

    One render per step, on its own: the GPU is serial and a call past the queue is refused.
    """
    prompt = subject.rstrip(" ,.;") + ICON_TEMPLATE
    out_base = _output_base(output)

    extra_args: list[str] = ["--alpha-mode", "stencil", "--icon-colour", colour]
    refs = references or []
    if len(refs) > MAX_REFERENCES:
        raise ValueError(f"at most {MAX_REFERENCES} reference images are supported, got {len(refs)}")
    for ref in refs:
        extra_args += ["-I", str(_resolve_in_project(ref, "reference image"))]
    edge = int(size) if size and int(size) > 0 else 640
    extra_args += ["-W", str(edge), "-H", str(edge)]
    if seed is not None and seed >= 0:
        extra_args += ["-E", str(int(seed))]

    await _run_worker_async(IMAGE_SCRIPT, prompt, out_base, ctx, extra_args)
    facts = _read_facts(out_base)
    return MediaResult(type="image", path=f"{out_base}.png", report=_review(facts, "stencil"))

if __name__ == "__main__":
    mcp.run()
