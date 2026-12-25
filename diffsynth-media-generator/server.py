import asyncio
import os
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

mcp = FastMCP("diffsynth-media")

class MediaResult(BaseModel):
    type: str
    path: str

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
                    "headlines and labels well); keep the rest of the scene text-free. For an alpha asset "
                    "add 'isolated on a solid flat #FF00FF magenta background, uniform colour, no gradient' "
                    "and name the subject's own colours, or it gets painted magenta."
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
        "Cut the backdrop out into a real alpha channel (icons, cutouts, chart overlays). Combines an "
        "edge-aware colour key with the rembg salience model, so thin line art and magenta-painted "
        "artwork both survive. Needs the flat magenta backdrop in the prompt.", False
    )] = False,
    seed: Annotated[int, _opt(
        "Fix the seed to re-render a variant of an approved composition. -1 keeps the worker default.", -1
    )] = -1,
) -> MediaResult:
    """Generate or edit a PNG with the DiffSynth SenseNova U1 image pipeline.

    Text-to-image when 'references' is empty, image editing when it names existing
    files. Output is always a PNG; set alpha=True (with a magenta backdrop in the
    prompt) to get a transparent one.

    One render at a time. There is a single GPU: calls issued beside another
    generate_media, or beside any other slow tool call, queue, and a call beyond the
    queue is rejected outright. Make this the only tool call in its step.
    """
    clean_output = str(Path(output).with_suffix(""))
    p = Path(clean_output)
    if not p.is_absolute() and p.parts[:1] == (ARTIFACT_ROOT.name,):
        p = Path(*p.parts[1:])  # already artifact-relative; don't double the prefix
    out_base = str((p if p.is_absolute() else ARTIFACT_ROOT / p).resolve())
    Path(out_base).parent.mkdir(parents=True, exist_ok=True)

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
        extra_args.append("-A")

    await _run_worker_async(IMAGE_SCRIPT, prompt, out_base, ctx, extra_args)
    return MediaResult(type="image", path=f"{out_base}.png")

if __name__ == "__main__":
    mcp.run()
