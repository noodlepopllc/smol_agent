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

IMAGE_SCRIPT = UTILS_DIR / "zimage.py"
VIDEO_SCRIPT = UTILS_DIR / "wanvideo.py"  # Match your video script filename

mcp = FastMCP("diffsynth-media")

class MediaResult(BaseModel):
    type: str
    path: str

async def _run_worker_async(script_path: Path, prompt: str, output: str, ctx: Context) -> None:
    if not script_path.is_file():
        raise FileNotFoundError(f"Worker script not found: {script_path}")

    cmd = [
        sys.executable,
        "-u",
        str(script_path),
        "-P", prompt,
        "-O", output,
    ]

    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["TQDM_DISABLE"] = "1"
    env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    env["DIFFSYNTH_SKIP_DOWNLOAD"] = "True"

    with open(LOG_FILE, "a", encoding="utf-8", errors="replace") as log_f:
        log_f.write(f"\n=== START {script_path.name} | prompt={prompt!r} ===\n")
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
async def generate_media(prompt: str, media_type: str, output: str, ctx: Context) -> MediaResult:
    clean_output = str(Path(output).with_suffix(""))
    out_base = str((PROJECT_DIR / clean_output).resolve()) if not os.path.isabs(clean_output) else clean_output

    if media_type == "image":
        await _run_worker_async(IMAGE_SCRIPT, prompt, out_base, ctx)
        return MediaResult(type="image", path=f"{out_base}.jpg")
    elif media_type == "video":
        await _run_worker_async(VIDEO_SCRIPT, prompt, out_base, ctx)
        return MediaResult(type="video", path=f"{out_base}.mp4")
    else:
        raise ValueError("media_type must be 'image' or 'video'")

if __name__ == "__main__":
    mcp.run()
