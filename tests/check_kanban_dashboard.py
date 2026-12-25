"""The PHP poll against a live board: syntax, output, and reads during heavy writes.

Run: uv run python tests/check_kanban_dashboard.py
"""
import json
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import kanban

PHP = shutil.which("php")
SCRIPT = REPO / "dashboard" / "kanban_poll.php"
TMP = REPO / "run" / "_php_test"
if not PHP:
    print("php not on PATH -- skipping the dashboard checks")
    raise SystemExit(0)
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)
DB = TMP / "kanban.db"
FAILED = []


def check(label, cond, extra=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {label}{(' -> ' + str(extra)[:200]) if extra else ''}")
    if not cond:
        FAILED.append(label)


def php(*args):
    return subprocess.run([PHP, str(SCRIPT), *args], capture_output=True, text=True, cwd=str(REPO))


def http_get(url):
    """(status, content-type, body) -- an HTTP error still has a body worth checking."""
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read().decode("utf-8", "replace")


def serve():
    """Start the board as a php -S router, exactly as a person watching a run would."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    proc = subprocess.Popen([PHP, "-S", f"127.0.0.1:{port}", str(SCRIPT)], cwd=str(REPO),
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                            encoding="utf-8", errors="replace")
    deadline = time.time() + 10.0
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.25):
                return proc, port
        except OSError:
            if proc.poll() is not None:
                return None
            time.sleep(0.1)
    return None


syntax = subprocess.run([PHP, "-l", str(SCRIPT)], capture_output=True, text=True)
check("php -l clean", syntax.returncode == 0, (syntax.stdout + syntax.stderr).strip())

b = kanban.Board(DB)
b.upsert_plan([{"slide": n, "title": f"Slide {n}: the numbers behind the surge",
                "visual_type": "image" if n % 3 else "chart",
                "narration": f"narration {n}", "on_image_text": f"slide {n} matters",
                "status": "todo"} for n in range(1, 21)])
stages = ["todo", "assets_ready", "audio_ready", "rendered", "qa_review", "done"]
for n in range(1, 21):
    stage = stages[min(n - 1, 5)] if n <= 6 else ("rejected" if n == 7 else "todo")
    b.update(n, {"status": stage, "assigned_to": "media_producer" if stage != "todo" else "",
                 "qa_notes": "caption legible, zoom smooth" if stage == "qa_review" else "",
                 "feedback": "cup is invisible on navy" if stage == "rejected" else "",
                 "assets_json": [{"name": "backdrop", "path": "assets/bg_dark.png", "kind": "backdrop"}],
                 "audio_file": f"slide_{n:02d}.wav" if n >= 3 else "",
                 "video_file": f"slide_{n:02d}.mp4" if n >= 4 else ""},
             agent="media_producer", event_type="stage", message=f"reached {stage}")
b.log(None, "manager", "planned", "deck of 20 slides queued")

text = php(f"--db={DB.as_posix()}")
check("text poll exits 0", text.returncode == 0, (text.stdout + text.stderr)[-200:])
check("no php notices leak into stdout", "Deprecated" not in text.stdout and "Warning" not in text.stdout,
      text.stdout.splitlines()[0] if text.stdout else "")
check("text poll shows the board", "Lightning talk production" in text.stdout and "20" in text.stdout.splitlines()[0],
      text.stdout.splitlines()[0] if text.stdout else "")
check("text poll shows progress bars", text.stdout.count("[#") >= 6 or "#..." in text.stdout)
check("text poll surfaces the rejection", "REJECTED" in text.stdout and "invisible" in text.stdout)
check("text poll lists events", "latest events" in text.stdout and "stage" in text.stdout)

js = php(f"--db={DB.as_posix()}", "--json")
data = json.loads(js.stdout)
check("json poll parses", js.returncode == 0 and data["total"] == 20, data.get("total"))
check("json poll totals every stage",
      sum(data["totals"].values()) == 20 and data["totals"]["done"] == 1 and data["totals"]["rejected"] == 1,
      {k: v for k, v in data["totals"].items() if v})
check("deck-level event reaches the json",
      any(e["slide_num"] is None and e["event_type"] == "planned" for e in data["events"]),
      [e["event_type"] for e in data["events"]][:6])
check("json poll lists many events", len(data["events"]) > 10, len(data["events"]))
check("json poll names the database", data["database"].endswith("kanban.db"), data["database"][-30:])
check("json poll exposes cues/assets", "cues_json" in data["slides"][0] and "assets_json" in data["slides"][0])

missing = php("--db=run/nope/kanban.db")
check("missing board is a clean error", missing.returncode == 2 and "no board at" in missing.stderr,
      missing.stderr.strip()[:90])

# --- router mode: `php -S localhost:9000 dashboard/kanban_poll.php`, how the board is watched
# from a browser. There is no command line in that SAPI: argc/argv are unset, getopt() returns
# false, STDERR is undefined -- so every CLI assumption here shows up as a fatal in the browser.
srv = serve()
if srv is None:
    check("php -S started", False, "could not bind a local port")
else:
    proc, port = srv
    # These checks name their board with ?db= rather than falling back to run/kanban.db: a
    # dashboard test must not depend on somebody having started a run on this machine.
    board = f"db={DB.as_posix()}"
    try:
        status, ctype, body = http_get(f"http://127.0.0.1:{port}/?{board}")
        check("router page renders", status == 200 and "Lightning talk production" in body, f"{status} {body[:90]}")
        check("router page has no php error in the body", "Fatal" not in body and "Warning" not in body, body[:120])
        check("router page reloads itself", "http-equiv=\"refresh\"" in body)
        status, ctype, body = http_get(f"http://127.0.0.1:{port}/?{board}&json=1")
        ok = False
        try:
            ok = json.loads(body)["total"] == 20
        except Exception as e:  # noqa: BLE001
            body = f"{e}: {body[:120]}"
        check("router json serves json", status == 200 and "application/json" in ctype and ok, f"{status} {ctype} {body[:90]}")
        status, _, body = http_get(f"http://127.0.0.1:{port}/?{board}")
        check("router honours ?db=", status == 200 and "Lightning talk" in body, body[:90])
        status, _, body = http_get(f"http://127.0.0.1:{port}/?json=1")
        check("router with no ?db= resolves to the repo's own run/kanban.db",
              status in (200, 503) and "kanban.db" in body, f"{status} {body[:90]}")
        status, _, body = http_get(f"http://127.0.0.1:{port}/?db=nope/kanban.db")
        check("router reports a missing board instead of another one",
              status == 503 and "no board at" in body, f"{status} {body[:90]}")
        started = time.time()
        status, _, body = http_get(f"http://127.0.0.1:{port}/?{board}&watch=9")
        check("watch reloads the page instead of blocking the request",
              status == 200 and time.time() - started < 3.0 and "refresh" in body,
              f"{time.time() - started:.1f}s {body[:80]}")
    finally:
        proc.terminate()
        server_log = proc.communicate(timeout=10)[1] or ""  # php -S logs to stderr
    check("router server logged no fatal", "Fatal error" not in server_log and "Uncaught" not in server_log,
          next((l for l in server_log.splitlines() if "error" in l.lower()), "")[:160])

# the acceptance case: poll repeatedly while agents write
errors = []
stop = time.time() + 6.0


def writer(worker):
    n = 1 + (worker % 6)
    while time.time() < stop:
        try:
            b.update(n, {"qa_notes": f"frame check by worker {worker}"},
                     agent=f"media_producer", event_type="note", message="mid-render progress")
        except Exception as e:  # noqa: BLE001
            errors.append(f"write {type(e).__name__}: {e}")
            break


threads = [threading.Thread(target=writer, args=(i,)) for i in range(3)]
for t in threads:
    t.start()
polls = 0
while time.time() < stop:
    r = php(f"--db={DB.as_posix()}", "--json", "--events=200")
    if r.returncode != 0:
        errors.append(f"php exit {r.returncode}: {r.stderr.strip()[:120]}")
        break
    try:
        board = json.loads(r.stdout)
        assert board["total"] == 20 and len(board["events"]) > 0
    except Exception as e:  # noqa: BLE001
        errors.append(f"bad payload: {e} {r.stdout[:120]}")
        break
    polls += 1
    time.sleep(0.25)
for t in threads:
    t.join()
check(f"{polls} php polls while 3 writers ran, no lock errors or torn json", not errors, errors[:2])
check("polls actually overlapped the writes", polls >= 8, polls)

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{len(FAILED)} failed" if FAILED else "\nall dashboard checks passed")
raise SystemExit(1 if FAILED else 0)
