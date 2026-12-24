import asyncio
import os
import sys
from pathlib import Path
from pydantic import BaseModel
from mcp.server.fastmcp import FastMCP, Context

SERVER_DIR = Path(__file__).resolve().parent
PROJECT_DIR = Path.cwd().resolve()
UTILS_DIR = PROJECT_DIR / "utils"
LOG_FILE = SERVER_DIR / "diffsynth_worker.log"

IMAGE_SCRIPT = UTILS_DIR / "sensenova.py"
MAX_REFERENCES = 4

mcp = FastMCP("diffsynth-media")

class MediaResult(BaseModel):
    type: str
    path: str

def _resolve_in_project(rel_or_abs_path: str, label: str) -> Path:
    path = Path(rel_or_abs_path)
    path = path if path.is_absolute() else (PROJECT_DIR / path)
    path = path.resolve()
    if not path.is_relative_to(PROJECT_DIR):
        raise ValueError(f"{label} escapes the project directory: {rel_or_abs_path}")
    if not path.is_file():
        raise FileNotFoundError(f"{label} not found: {path}")
    return path


async def _run_worker_async(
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
            cwd=str(PROJECT_DIR),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=log_f,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )

        # Ping progress every 5s so the MCP client never hits a read timeout
        elapsed = 0
        while proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                elapsed += 5
                await ctx.report_progress(
                    progress=elapsed,
                    total=120,
                    message=f"Rendering {script_path.name} ({elapsed}s elapsed)...",
                )

        log_f.write(f"\n=== END {script_path.name} | exit={proc.returncode} ===\n")
        log_f.flush()

    if proc.returncode != 0:
        tail = LOG_FILE.read_text(encoding="utf-8", errors="replace")[-2000:]
        raise RuntimeError(f"{script_path.name} failed (exit {proc.returncode}):\n{tail}")

@mcp.tool()
async def generate_media(
    prompt: str,
    output: str,
    ctx: Context,
    references: list[str] | None = None,
    width: int | None = None,
    height: int | None = None,
    alpha: bool = False,
    seed: int | None = None,
) -> MediaResult:
    """Generate or edit a PNG with the SenseNova U1 image pipeline.

    Args:
        prompt: Description of the image. Name any on-image wording in quotes
            (SenseNova renders short headlines, signs and labels well); keep the
            rest of the scene text-free. For icons and overlays that must sit on
            a chart, add "isolated on a solid flat #FF00FF magenta background,
            uniform colour, no gradient", state the subject's own colours, and
            set alpha=True.
        output: Output path without extension, saved as <output>.png.
        references: Existing PNG/JPG paths to edit or draw style from (character,
            brand look, a previously generated icon). Omit for a fresh image.
        width: Pixel width, rounded up to a multiple of 32 (default 832).
        height: Pixel height, rounded up to a multiple of 32 (default 480). Ask
            1280x736 for a full-slide backdrop; 720 silently becomes 736 and the
            assembly crops to 16:9 either way.
        alpha: Key the chroma backdrop to a real alpha channel for icons,
            cutouts and overlays. Name the subject's own colours too, or the
            backdrop hue bleeds into it.
        seed: Fix the seed to re-render a variant of an approved composition.
    """
    clean_output = str(Path(output).with_suffix(""))
    out_base = str((PROJECT_DIR / clean_output).resolve()) if not os.path.isabs(clean_output) else clean_output

    extra_args: list[str] = []
    if references and len(references) > MAX_REFERENCES:
        raise ValueError(f"at most {MAX_REFERENCES} reference images are supported, got {len(references)}")
    for ref in references or []:
        extra_args += ["-I", str(_resolve_in_project(ref, "reference image"))]
    if width:
        extra_args += ["-W", str(int(width))]
    if height:
        extra_args += ["-H", str(int(height))]
    if seed is not None:
        extra_args += ["-E", str(int(seed))]
    if alpha:
        extra_args.append("-A")

    await _run_worker_async(IMAGE_SCRIPT, prompt, out_base, ctx, extra_args)
    return MediaResult(type="image", path=f"{out_base}.png")

if __name__ == "__main__":
    mcp.run()
