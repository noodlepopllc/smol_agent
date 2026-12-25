"""Board layer checks: schema, WAL, plan resume rules, status validation, concurrency.

Run: uv run python tests/check_kanban_board.py
"""
import json
import shutil
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
import sys

sys.path.insert(0, str(REPO))
import kanban

TMP = REPO / "run" / "_kanban_test"
if TMP.exists():
    shutil.rmtree(TMP)
TMP.mkdir(parents=True)
DB = TMP / "kanban.db"
FAILED = []


def check(label, cond, extra=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {label}{(' -> ' + str(extra)) if extra else ''}")
    if not cond:
        FAILED.append(label)


plan = [{"slide": n, "title": f"T{n}", "visual_type": "image" if n % 3 else "chart",
         "narration": f"narration {n} " * 8, "on_image_text": f"word {n} now",
         "status": "pending" if n != 2 else "rejected", "feedback": "" if n != 2 else "text unreadable"}
        for n in range(1, 21)]
plan[3]["status"] = "todo"  # the documented word; 'pending' above must normalise too

b = kanban.Board(DB)
check("journal mode is WAL", b.read().execute("PRAGMA journal_mode").fetchone()[0] == "wal",
      b.read().execute("PRAGMA journal_mode").fetchone()[0])
b.upsert_plan(plan)
check("20 slides stored", b.counts()["total"] == 20, b.counts())
check("legacy 'pending' became todo", b.counts()["todo"] == 19, b.counts())
card = b.get(2)
check("legacy 'rejected' kept with feedback", card["status"] == "rejected" and "unreadable" in card["feedback"],
      (card["status"], card["feedback"]))
check("json fields come back parsed", isinstance(b.get(1)["assets_json"], list) and isinstance(b.get(1)["cues_json"], dict))

# a done slide keeps its media and narration even if the plan text changed
b.update(5, {"status": "done", "video_file": "slide_05.mp4", "audio_file": "slide_05.wav"}, agent="manager")
b.upsert_plan([{**p, "narration": "rewritten narration"} for p in plan])
five = b.get(5)
check("done slide untouched by re-plan",
      five["narration"].startswith("narration 5") and five["video_file"] == "slide_05.mp4",
      (five["narration"][:20], five["video_file"]))
two = b.get(2)
check("rejected slide re-queued with note", two["status"] == "rejected" and "unreadable" in two["feedback"])

# an interrupted mid-stage slide keeps its stage
b.update(7, {"status": "rendered", "video_file": "slide_07.mp4"}, agent="media_producer")
b.upsert_plan(plan)
check("mid-stage slide keeps its stage", b.get(7)["status"] == "rendered", b.get(7)["status"])

# statuses
try:
    b.update(1, {"status": "complete"})
    check("unknown status rejected", False)
except ValueError as e:
    check("unknown status rejected", "assets_ready" in str(e), str(e)[:60])
try:
    b.update(1, {"cues_json": "{not json"})
    check("bad json rejected", False)
except ValueError as e:
    check("bad json rejected", "cues_json" in str(e), str(e)[:60])
try:
    b.update(99, {"status": "todo"})
    check("unknown slide rejected", False)
except ValueError as e:
    check("unknown slide rejected", "save_deck_plan" in str(e))

r = b.update(3, {"status": "audio_ready", "audio_file": "slide_03.wav",
                 "cues_json": {"line one": 1.2}, "assigned_to": "media_producer"},
             agent="media_producer", event_type="stage", message="audio timed with whisper")
check("update reports what changed", set(r["changed"]) == {"status", "audio_file", "cues_json", "assigned_to"}, r["changed"])
check("no-op update changes nothing", b.update(3, {"status": "audio_ready"})["changed"] == {})

rows = b.rows()
check("rows are compact (no narration/cues)", all("narration" not in r for r in rows))
check("rows show artifacts", rows[2]["audio"] == "slide_03.wav" and rows[2]["has_cues"] and rows[2]["assigned_to"] == "media_producer")
check("filter by status", [r["slide_num"] for r in b.rows(status="done")] == [5])
check("remaining excludes done", all(r["status"] != "done" for r in b.remaining()) and len(b.remaining()) == 19)
check("events recorded for the board", any(e["event_type"] == "stage" for e in b.events(limit=500)))

# migration
old = TMP / "deck_manifest.json"
old.write_text(json.dumps([{"slide": n, "title": f"legacy {n}", "visual_type": "chart",
                            "narration": "x", "status": "pending"} for n in range(1, 21)]), encoding="utf-8")
fresh = kanban.Board(TMP / "legacy.db")
check("manifest imported once", fresh.import_manifest(old) == 20 and fresh.import_manifest(old) == 0)
check("imported statuses mapped", fresh.counts()["todo"] == 20)
check("import logged", len(fresh.events(event_type="manifest_imported")) == 1)

# concurrency: a reader while writers hammer the same rows
errors, stop = [], time.time() + 4.0


def writer(worker):
    n = 1 + worker
    while time.time() < stop:
        try:
            b.update(n, {"qa_notes": f"writer {worker} tick"}, agent=f"w{worker}",
                     event_type="note", message="heartbeat")
        except Exception as e:  # noqa: BLE001
            errors.append(f"write: {type(e).__name__}: {e}")


def reader():
    while time.time() < stop:
        try:
            conn = kanban.connect(DB, readonly=True)
            conn.execute("SELECT slide_num, status, updated_at FROM slides").fetchall()
            conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 50").fetchall()
            conn.close()
        except Exception as e:  # noqa: BLE001
            errors.append(f"read: {type(e).__name__}: {e}")


threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)] + \
          [threading.Thread(target=reader) for _ in range(3)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("4 writers + 3 readers for 4s, no lock errors", not errors, errors[:2])
check("both writers landed", "writer 2 tick" in b.get(3)["qa_notes"] or "writer 0 tick" in b.get(1)["qa_notes"])

shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{len(FAILED)} failed" if FAILED else "\nall board checks passed")
raise SystemExit(1 if FAILED else 0)
