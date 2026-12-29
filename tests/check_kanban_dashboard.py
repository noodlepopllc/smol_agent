"""The dashboard against a live board: routes, media, errors, and reads during heavy writes.

Two processes watch one board the way a person does: the terminal dump for a quick look and the
Bottle app for the page. Both are pointed at a fixture board under `run/_dash_test/` -- never at
whoever's `run/` happens to be on this machine, which would make the numbers depend on a run
nobody started here.

Run: uv run python tests/check_kanban_dashboard.py
"""
import base64
import json
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "dashboard"))
import bottle

import kanban

APP = REPO / "dashboard" / "kanban_dashboard.py"
DUMP = REPO / "dashboard" / "kanban_dump.py"
TMP = REPO / "run" / "_dash_test"
DB = TMP / "kanban.db"
FFMPEG = shutil.which("ffmpeg")
FAILED: list = []

# A 1x1 transparent PNG, so the asset thumbnails have something real to point at.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "YPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)

if TMP.exists():
    shutil.rmtree(TMP)
(TMP / "assets").mkdir(parents=True)


def check(label, cond, extra=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {label}{(' -> ' + str(extra)[:220]) if extra else ''}")
    if not cond:
        FAILED.append(label)


def build_fixture(board: kanban.Board) -> None:
    """20 slides caught mid-flight: every stage represented, one rejected, one lying about its
    media, and real WAV/MP4/PNG files so the page has real media to serve."""
    with wave.open(str(TMP / "slide_01.wav"), "wb") as w:  # 3.0 s of silence, header is real
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\x00\x00" * 48000)
    (TMP / "assets" / "icon_pouch.png").write_bytes(PNG)
    if FFMPEG:  # a real 15.0 s clip, so the 15-second-window maths is measured, not assumed
        subprocess.run([FFMPEG, "-v", "error", "-y", "-f", "lavfi",
                        "-i", "testsrc2=size=320x180:rate=16", "-t", "15", "-pix_fmt", "yuv420p",
                        str(TMP / "slide_02.mp4")], check=True, timeout=180)

    board.upsert_plan([
        {"slide": n, "title": f"Slide {n}: the numbers behind the surge",
         "visual_type": "image" if n % 3 else "chart",
         "narration": f"narration {n} runs twenty eight to thirty two words, which is all a "
                      f"fifteen second slide can carry",
         "on_image_text": f"slide {n} matters", "status": "todo"} for n in range(1, 21)])
    stages = ["todo", "assets_ready", "audio_ready", "rendered", "qa_review", "done"]
    for n in range(1, 21):
        stage = stages[min(n - 1, 5)] if n <= 6 else ("rejected" if n == 7 else "todo")
        board.update(n, {
            "status": stage, "assigned_to": "media_producer" if stage != "todo" else "",
            "qa_notes": "caption legible, zoom smooth" if stage == "qa_review" else "",
            "feedback": "the cup is invisible on navy" if stage == "rejected" else "",
            "assets_json": [{"name": "icon_pouch", "path": "assets/icon_pouch.png", "kind": "icon"},
                            {"name": "never_rendered", "path": "assets/never_rendered.png",
                             "kind": "icon"}],
            "cues_json": {f"slide {n} matters": 2.5, "never matched": None},
            "audio_file": "slide_01.wav" if n >= 3 else "",
            "video_file": f"slide_{n:02d}.mp4" if n >= 2 else "",
        }, agent="media_producer", event_type="stage", message=f"reached {stage}")
    board.log(None, "manager", "planned", "deck of 20 slides queued")


def dump(*args) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(DUMP), *args], capture_output=True,
                          text=True, cwd=str(REPO), encoding="utf-8", errors="replace", check=False)


def serve():
    """Start the app exactly as a person watching a run would, and wait for it to answer.

    The log goes to a file rather than a pipe: nothing reads a pipe until the server is already
    stopped, so one long traceback could fill the OS buffer and hang the request that wrote it."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    with open(TMP / "server.log", "w", encoding="utf-8", errors="replace") as log:
        # The child inherits its own copy of the handle, so the parent can close immediately.
        proc = subprocess.Popen([sys.executable, str(APP), "--db", str(DB), "--port", str(port),
                                 "--quiet"], cwd=str(REPO), stdout=log, stderr=log, text=True,
                                encoding="utf-8", errors="replace")
    deadline = time.time() + 15.0
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), 0.25):
                return proc, port
        except OSError:
            if proc.poll() is not None:
                return None
            time.sleep(0.1)
    return None


def http_get(port, path, headers=None):
    """(status, content-type, body) -- an error response still has a body worth checking."""
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read()
    except Exception as e:  # noqa: BLE001
        return 0, "", str(e).encode()


def text(port, path, headers=None):
    status, ctype, body = http_get(port, path, headers)
    return status, ctype, body.decode("utf-8", "replace")


# Compile every template up front. A bad `{{x if y}}` is a SyntaxError raised at render time,
# which would otherwise look like a broken board rather than a broken page.
for tpl in sorted((REPO / "dashboard" / "views").glob("*.tpl")):
    try:
        compiled = bottle.SimpleTemplate(source=tpl.read_text(encoding="utf-8"), name=tpl.name,
                                         lookup=[str(REPO / "dashboard" / "views")])
        check(f"template {tpl.name} compiles", compiled.co is not None)
    except SyntaxError as exc:
        check(f"template {tpl.name} compiles", False, f"line {exc.lineno}: {exc.msg}")

board = kanban.Board(DB)
build_fixture(board)

# ---------------------------------------------------------------- terminal dump

one = dump(f"--db={DB.as_posix()}")
head = one.stdout.splitlines()[:1]
check("dump exits 0", one.returncode == 0, (one.stdout + one.stderr)[-200:])
check("dump has no traceback", "Traceback" not in one.stdout + one.stderr, one.stderr[-200:])
check("dump names the board and the tally", "lightning talk production" in one.stdout and "1/20" in head[0],
      head[0] if head else "")
check("dump shows every stage of the flow", "assets_ready" in one.stdout and "qa_review" in one.stdout)
check("dump surfaces the rejection", "REJECTED" in one.stdout and "invisible" in one.stdout)
check("dump flags media the card claims but never wrote", "mp4 MISSING" in one.stdout,
      [ln for ln in one.stdout.splitlines() if "MISSING" in ln][:1])
check("dump measures a real wav from its header", "wav0:03.0" in one.stdout,
      [ln for ln in one.stdout.splitlines() if "wav0" in ln][:1])
check("dump lists the event log", "latest events" in one.stdout and "planned" in one.stdout)

js = json.loads(dump(f"--db={DB.as_posix()}", "--json").stdout)
check("dump --json parses", js["total"] == 20 and js["totals"]["done"] == 1, js.get("total"))
check("dump --json totals every stage", sum(js["totals"].values()) == 20,
      {k: v for k, v in js["totals"].items() if v})
check("dump --json reports artifacts as verified, not claimed",
      js["slides"][2]["audio"]["duration_s"] == 3.0
      and js["slides"][2]["video"] is None and js["slides"][2]["video_claimed"],
      js["slides"][2].get("video_file"))
check("dump --json keeps the deck-level events", any(e["slide_num"] is None for e in js["events"]))
check("dump --json separates a named asset from a rendered one",
      js["slides"][4]["assets"][0]["present"] and not js["slides"][4]["assets"][1]["present"]
      and js["slides"][4]["cues_missing"] == 1)

missing = dump("--db=run/nope/kanban.db")
check("a missing board is a clean error", missing.returncode == 2 and "no board at" in missing.stderr,
      missing.stderr.strip()[:120])

# ---------------------------------------------------------------- the page

srv = serve()
if srv is None:
    check("dashboard server started", False, "could not bind a local port")
else:
    proc, port = srv
    board_arg = f"db={DB.as_posix()}"
    try:
        status, ctype, body = text(port, f"/?{board_arg}")
        check("page renders", status == 200 and "text/html" in ctype and "production board" in body,
              f"{status} {ctype} {body[:90]}")
        check("page has no template error in it", "Traceback" not in body and "NameError" not in body, body[:160])
        check("page carries the slide titles", "the numbers behind the surge" in body)
        check("page reloads itself without js", 'http-equiv="refresh"' in body)
        check("page ships the live updater", "/static/app.js" in body and 'data-refresh="' in body)
        check("page shows the rejection to whoever is watching", "rejected" in body and "invisible" in body)
        check("page names media the board claims but the disk lacks", "not on disk" in body)
        check("page shows the narration each slide is supposed to speak", "fifteen second slide" in body)
        check("page links the real media", "/media/slide_01.wav" in body and "/media/assets/icon_pouch.png" in body)
        check("page marks an unmatched cue", "cue-track" in body and "not matched" in body)

        status, ctype, frag = text(port, f"/board?{board_arg}")
        check("fragment endpoint serves just the board",
              status == 200 and 'id="board-root"' in frag and "<html" not in frag, f"{status} {frag[:80]}")
        check("fragment is patchable section by section", frag.count('data-sig="') >= 4,
              frag.count('data-sig="'))

        status, ctype, body = text(port, f"/api/board?{board_arg}")
        api = json.loads(body) if status == 200 else {}
        check("api serves json", status == 200 and "application/json" in ctype and api.get("total") == 20,
              f"{status} {ctype}")
        check("api names the artifact root beside the board",
              api.get("artifact_root", "").endswith("_dash_test"), api.get("artifact_root"))
        check("api totals the stages without double counting",
              sum(api.get("totals", {}).values()) == 20 and api["totals"]["rejected"] == 1)
        if FFMPEG:
            check("api measures the 15.0s window from the file itself",
                  api["slides"][1]["video"]["duration_s"] == 15.0 and not api["slides"][1]["over_window"],
                  api["slides"][1].get("video"))
        check("api gives the page a cursor for incremental events", api.get("max_event_id", 0) > 0)

        status, _, body = text(port, "/api/board?db=run/nope/kanban.db")
        check("api reports a missing board as json, not a page",
              status == 503 and "no board at" in body and '"error"' in body, f"{status} {body[:90]}")
        status, _, body = text(port, "/?db=run/nope/kanban.db")
        check("page reports a missing board and retries on its own",
              status == 503 and "no board at" in body, f"{status} {body[:90]}")
        status, _, body = text(port, "/?db=../../Windows/win.ini")
        check("?db= cannot escape the project", status == 400 and "inside the project" in body,
              f"{status} {body[:110]}")

        status, ctype, raw = http_get(port, "/media/slide_01.wav")
        check("media serves the wav", status == 200 and raw[:4] == b"RIFF", f"{status} {ctype} {len(raw)}")
        status, _, raw = http_get(port, "/media/slide_01.wav", {"Range": "bytes=0-99"})
        check("media honours a byte range, so scrubbing works", status == 206 and len(raw) == 100,
              f"{status} {len(raw)}")
        status, _, raw = http_get(port, "/media/%2e%2e/%2e%2e/Windows/win.ini")
        check("media cannot be walked out of the artifact dir", status in (400, 403), f"{status}")
        status, _, raw = http_get(port, "/media/not_there.mp4")
        check("a missing render is a 404, not a stack trace", status == 404, f"{status}")
        status, _, raw = http_get(port, "/static/app.css")
        check("static assets are served", status == 200 and b"--rejected" in raw, f"{status}")

        status, _, body = text(port, f"/api/events?limit=5&{board_arg}")
        events = json.loads(body)["events"]
        check("event api honours limit", status == 200 and 0 < len(events) <= 5, len(events))
        since = events[-1]["id"]
        status, _, body = text(port, f"/api/events?since_id={since}&{board_arg}")
        newer = json.loads(body)["events"]
        check("event api tails from a cursor", status == 200 and all(e["id"] > since for e in newer),
              [e["id"] for e in newer][:4])
        status, _, body = text(port, f"/api/events?type=qa_fail&{board_arg}")
        check("event api filters by type", status == 200
              and all(e["event_type"] == "qa_fail" for e in json.loads(body)["events"]))
        status, _, body = text(port, "/api/events?since_id=abc")
        check("a bad api query says which part is bad", status == 400 and "since_id" in body, f"{status} {body[:90]}")

        status, _, body = text(port, "/not/a/page")
        check("an unknown page path 404s politely", status == 404 and "nothing at" in body, f"{status}")

        started = time.time()
        status, _, body = text(port, f"/?{board_arg}&refresh=30")
        check("a request is answered, never held open to refresh",
              status == 200 and time.time() - started < 4.0 and 'data-refresh="30000"' in body,
              f"{time.time() - started:.1f}s {body[:60]}")

        # the acceptance case: the page polls while three agents are writing
        errors: list = []
        stop = time.time() + 6.0

        def writer(worker):
            n = 1 + (worker % 6)
            while time.time() < stop:
                try:
                    board.update(n, {"qa_notes": f"frame check by worker {worker}"},
                                 agent="media_producer", event_type="note",
                                 message="mid-render progress")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"write {type(exc).__name__}: {exc}")
                    break

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(3)]
        for t in threads:
            t.start()
        polls = 0
        while time.time() < stop:
            status, _, body = http_get(port, f"/api/board?{board_arg}")
            try:
                snap = json.loads(body)
                assert status == 200 and snap["total"] == 20 and snap["events"]
            except Exception as exc:  # noqa: BLE001
                errors.append(f"poll {status}: {exc} {body[:120]}")
                break
            polls += 1
            time.sleep(0.15)
        for t in threads:
            t.join()
        check(f"{polls} page polls while 3 agents wrote, no lock errors or torn json", not errors, errors[:2])
        check("polls actually overlapped the writes", polls >= 8, polls)

        # a wiped run/ is a normal Tuesday: say so, then work again once it comes back
        DB.rename(TMP / "kanban.db.hidden")
        status, _, body = text(port, f"/api/board?{board_arg}")
        check("a board that vanishes mid-watch is reported, not crashed",
              status == 503 and "no board" in body, f"{status} {body[:90]}")
        (TMP / "kanban.db.hidden").rename(DB)
        status, _, body = text(port, f"/api/board?{board_arg}")
        check("and the same server recovers without a restart", status == 200 and '"total": 20' in body,
              f"{status}")
    finally:
        proc.terminate()
        proc.wait(timeout=15)
        server_log = (TMP / "server.log").read_text(encoding="utf-8", errors="replace")
    check("server logged no traceback", "Traceback" not in server_log,
          next((ln for ln in server_log.splitlines() if "error" in ln.lower()), "")[:180])

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{len(FAILED)} failed" if FAILED else "\nall dashboard checks passed")
raise SystemExit(1 if FAILED else 0)
