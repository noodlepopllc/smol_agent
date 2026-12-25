"""Do renders share the GPU politely, or do they still kill each other?

Three `generate_media` calls in one step used to come back as three timeouts: they all want
the one GPU, so they ran at a third speed each and every call in the group blew the client's
read deadline (slide 3 lost all three icons that way). The server must now admit exactly one
render at a time, queue at most MAX_QUEUE callers while telling them so, refuse the rest with
instructions the agent can act on, and kill a worker that overruns GPU_TIMEOUT_S rather than
let it hold the GPU for ever.

Run: python tests/check_media_server.py    (~15s, no GPU, no model, no network)
"""
import asyncio
import importlib.util
import os
import re
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FAILED = []


def check(label, cond, extra=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {label}{(' -> ' + str(extra)[:170]) if extra else ''}")
    if not cond:
        FAILED.append(label)


TMP = Path(tempfile.mkdtemp(prefix="media_server_"))
os.environ["SMOL_ARTIFACT_ROOT"] = str(TMP)
spec = importlib.util.spec_from_file_location("diffsynth_server", REPO / "diffsynth-media-generator" / "server.py")
server = importlib.util.module_from_spec(spec)
spec.loader.exec_module(server)
server.LOG_FILE = TMP / "worker.log"  # keep the repo's real log clean
REAL_WORKER = server._run_worker_process  # the probe below replaces this attribute


class Ctx:
    """Duck-typed MCP Context that records what a waiting caller was told."""

    def __init__(self):
        self.messages = []

    async def report_progress(self, progress=0, total=0, message=""):
        self.messages.append(message)


def render(prompt, output, ctx=None):
    return server.generate_media(prompt=prompt, output=output, ctx=ctx or Ctx())


# --- probe worker: the subprocess is replaced by a record of who held the GPU, in order ----
live = peak = 0
done: list[str] = []


def use_probe_worker(delay=0.05, boom=False):
    global live, peak, done
    live, peak, done = 0, 0, []

    async def worker(script_path, prompt, output, ctx, extra_args=None):
        global live, peak
        if boom:
            raise RuntimeError("worker died")
        live += 1
        peak = max(peak, live)
        await asyncio.sleep(delay)
        live -= 1
        out = Path(output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.with_suffix(".png").write_bytes(b"png")
        done.append(out.stem)

    server._run_worker_process = worker


def gpu_free():
    return not server._GPU.locked() and server._waiting == 0


def end_lines():
    if not server.LOG_FILE.is_file():
        return []
    text = server.LOG_FILE.read_text(encoding="utf-8", errors="replace")
    return [l for l in text.splitlines() if "=== END" in l]


async def main():
    print("media server: one GPU, many callers")

    # 1. two calls in one step must not overlap on the GPU, and both must succeed
    use_probe_worker()
    a, b = await asyncio.gather(render("first", "assets/a"), render("second", "assets/b"))
    check("two concurrent renders are serialized, not parallel", peak == 1 and live == 0, f"peak={peak}")
    check("both callers got a file back", done == ["a", "b"] and (TMP / "assets/b.png").is_file(), done)

    # 2. three callers: still one at a time, the third refused with something actionable,
    #    the middle one queued and eventually rendered
    use_probe_worker(0.25)
    ctx2, ctx3 = Ctx(), Ctx()
    got = await asyncio.gather(
        render("one", "assets/1"), render("two", "assets/2", ctx2), render("three", "assets/3", ctx3),
        return_exceptions=True,
    )
    err = next((g for g in got if isinstance(g, BaseException)), None)
    check("three callers still never overlap on the GPU", peak == 1, f"peak={peak}")
    check("the first two rendered, the third was refused", done == ["1", "2"] and isinstance(err, RuntimeError),
          f"done={done} err={err!r}")
    check("the refusal says to send one call per step",
          isinstance(err, RuntimeError) and "per step" in str(err), str(err)[:170])
    check("the refused render left no file behind", not (TMP / "assets/3.png").exists())
    check("the queued caller was told it was waiting", any("Queued" in m for m in ctx2.messages), ctx2.messages)
    check("the queue drains in order", done == ["1", "2"], done)
    check("nothing is left holding the GPU or the queue", gpu_free(),
          f"locked={server._GPU.locked()} waiting={server._waiting}")

    # 3. a worker that raises must not wedge the GPU for the rest of the run
    use_probe_worker(boom=True)
    died = await asyncio.gather(render("boom", "assets/boom"), return_exceptions=True)
    check("a failed render raises through the tool", isinstance(died[0], RuntimeError), repr(died[0])[:120])
    check("a failed render releases the GPU", gpu_free(), f"waiting={server._waiting}")
    use_probe_worker(0.0)
    after = await render("after the failure", "assets/after")
    check("the next render still works after a failure", after.path.endswith("after.png"), after.path)

    # 4. a hung worker is killed and logged, not waited on for ever
    server._run_worker_process = REAL_WORKER  # this step needs the real subprocess runner
    sleeper = TMP / "sleeper.py"
    sleeper.write_text("import sys, time\nprint('started', flush=True)\ntime.sleep(120)\n")
    limit, before = server.GPU_TIMEOUT_S, len(end_lines())
    server.GPU_TIMEOUT_S = 1  # the loop polls every 5s, so the kill lands on the second poll
    try:
        await server._run_worker_process(sleeper, "p", str(TMP / "hung"), Ctx(), [])
        check("an overrun worker is killed", False, "returned without raising")
    except RuntimeError as e:
        check("an overrun worker is killed with a clear message", "killed after" in str(e), str(e)[:170])
    finally:
        server.GPU_TIMEOUT_S = limit
    check("the kill is recorded in the worker log", any(server.KILL_NOTE in l for l in end_lines()[before:]),
          end_lines()[before:])
    use_probe_worker(0.0)
    recovered = await render("after the kill", "assets/recovered")
    check("renders continue after a killed worker", recovered.path.endswith("recovered.png") and gpu_free())

    # 5. the bound the server promises must fit inside the deadline the client sets
    srv = (REPO / "diffsynth-media-generator" / "server.py").read_text(encoding="utf-8")
    orc = (REPO / "orchestrator.py").read_text(encoding="utf-8")
    gpu = int(re.search(r'SMOL_GPU_TIMEOUT_S",\s*(\d+)', srv).group(1))
    queue = int(re.search(r'SMOL_GPU_MAX_QUEUE",\s*(\d+)', srv).group(1))
    hit = re.search(r'read_timeout_seconds"\] = timedelta\(seconds=(\d+)\)', orc)
    client = int(hit.group(1)) if hit else 0
    check(f"worst queued wait ({gpu * (1 + queue)}s) fits the client read deadline ({client}s)",
          gpu * (1 + queue) < client, f"gpu={gpu}s queue={queue} client={client}s")

    print("\nall media server checks passed" if not FAILED else f"\n{len(FAILED)} failed: {FAILED}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
