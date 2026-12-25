"""The kanban tools, extracted from orchestrator.py and driven end to end.

Run: uv run python tests/check_kanban_tools.py
"""
import importlib.util
import json
import os
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))  # the slice under test imports skills.py from the repo root
SCRATCH = REPO / "run" / "_kanban_tools_test"
if SCRATCH.exists():
    shutil.rmtree(SCRATCH)
SCRATCH.mkdir(parents=True)
os.environ["SMOL_ARTIFACT_DIR"] = SCRATCH.relative_to(REPO).as_posix()

source = (REPO / "orchestrator.py").read_text(encoding="utf-8")
head = source[: source.index("class QwenSafeServerModel")]
body = source[source.index('KANBAN_PATH = ARTIFACT_ROOT'): source.index("@tool\ndef read_research")]
# The slice lives in tests/, but it must behave as if it were the project-root module: the
# WORKSPACE it derives from __file__ drives ARTIFACT_ROOT and every path check below.
decl = 'WORKSPACE = Path(__file__).resolve().parent if "__file__" in globals() else Path.cwd().resolve()'
assert decl in head, "orchestrator.py no longer derives WORKSPACE where this test expects"
head = head.replace(decl, f"WORKSPACE = Path({str(REPO)!r})", 1)
tmp_mod = REPO / "tests" / "_orchestrator_slice.py"
tmp_mod.write_text(head + "\n\n" + body + "\n", encoding="utf-8")

import importlib.util

spec = importlib.util.spec_from_file_location("_orchestrator_slice", tmp_mod)
m = importlib.util.module_from_spec(spec)
import sys

sys.modules[spec.name] = m  # so the module can be re-executed to test start-up migration
spec.loader.exec_module(m)
R = m.ARTIFACT_ROOT
FAILED = []


def check(label, cond, extra=""):
    print(f"  {'ok  ' if cond else 'FAIL'} {label}{(' -> ' + str(extra)[:120]) if extra else ''}")
    if not cond:
        FAILED.append(label)


def call(tool, **kwargs):
    return tool.forward(**kwargs)


# a run that predates the board gets imported and the JSON retired
legacy = [{"slide": n, "title": f"Legacy {n}", "visual_type": "chart",
           "narration": f"old narration {n}", "status": "done" if n == 1 else "pending"}
          for n in range(1, 21)]
R.joinpath("deck_manifest.json").write_text(json.dumps(legacy), encoding="utf-8")
fresh = importlib.reload(m)
check("legacy manifest imported on start", fresh.board.counts()["done"] == 1)
check("stale json retired, not left behind",
      not (R / "deck_manifest.json").exists() and (R / "deck_manifest.legacy.json").is_file())

plan = [{"slide": n, "title": f"Slide {n}", "visual_type": "image" if n % 3 else "chart",
         "narration": f"Narration number {n} with plenty of words to make it realistic.",
         "on_image_text": f"slide {n} matters", "status": "todo"} for n in range(1, 21)]
out = call(m.save_deck_plan, plan_json=json.dumps(plan))
check("save_deck_plan lists what is left", out.startswith("Plan saved") and "Slides to process in order" in out, out[:60])
check("all 20 queued", fresh.board.counts()["total"] == 20)
check("done slide kept its old narration", fresh.board.get(1)["narration"] == "old narration 1")

board_view = json.loads(call(m.list_board))
check("list_board gives counts + rows", set(board_view) == {"counts", "slides"} and len(board_view["slides"]) == 20)
check("list_board omits narration", "narration" not in json.dumps(board_view))
check("list_board filters", [r["slide_num"] for r in json.loads(call(m.list_board, status="done"))["slides"]] == [1])

card = json.loads(call(m.get_slide_card, slide_num=7))
check("card carries narration and on_image_text", card["narration"].startswith("Narration number 7") and card["on_image_text"] == "slide 7 matters")
check("card reports what is missing", card["missing"] == ["audio_file", "video_file", "cues_json", "assets"], card["missing"])
check("card suggests where to resume", "text_to_speech" in card["resume_hint"], card["resume_hint"])

# audio recorded from the artifact dir
(R / "slide_07.wav").write_bytes(b"RIFFfake")
res = json.loads(call(m.update_slide_card, slide_num=7, agent="media_producer",
                      fields_json=json.dumps({"status": "audio_ready", "audio_file": "slide_07.wav",
                                              "cues_json": {"slide seven matters": 2.4}}),
                      event_type="stage", message="narration timed with whisper"))
check("update reports the new status", res["status"] == "audio_ready" and res["remaining"] == 19, res)
check("cues round-trip through the card", json.loads(call(m.get_slide_card, slide_num=7))["cues_json"] == {"slide seven matters": 2.4})

# a file written loose in the project root gets pulled into run/ as it is recorded
(REPO / "slide_07.mp4").write_bytes(b"ftypfake")
res = json.loads(call(m.update_slide_card, slide_num=7, agent="chart_artist",
                      fields_json=json.dumps({"status": "rendered", "video_file": "run/slide_07.mp4"}),
                      event_type="stage", message="chart rendered"))
check("stray root file settled into run/", (R / "slide_07.mp4").is_file() and not (REPO / "slide_07.mp4").exists())
check("path stored artifact-relative", res["status"] == "rendered" and fresh.board.get(7)["video_file"] == "slide_07.mp4")

assets = [{"name": "backdrop", "path": "assets/bg_dark.png", "kind": "backdrop"}, "assets/icon_missing.png"]
(R / "assets").mkdir(exist_ok=True)
(R / "assets" / "bg_dark.png").write_bytes(b"png")
res = json.loads(call(m.update_slide_card, slide_num=7, agent="media_producer",
                      fields_json=json.dumps({"status": "assets_ready", "assets_json": assets})))
card = json.loads(call(m.get_slide_card, slide_num=7))
check("assets recorded with presence counted", card["artifacts"]["assets_present"] == 1 and card["artifacts"]["assets_total"] == 2, card["artifacts"])
check("resume_hint sees a finished visual", "visual QA" in json.loads(call(m.get_slide_card, slide_num=7))["resume_hint"])

# a slide never recorded at 'rendered' should not silently reach 'done'
out = call(m.mark_slide_done, slide_num=10, video_file="slide_10.mp4", audio_file="slide_10.wav")
check("done with no render/qa stage warns", "WARNING" in out and "qa_review" in out, out[-130:])

# a rejected slide keeps its feedback until it is finally accepted
call(m.update_slide_card, slide_num=9, agent="manager",
     fields_json=json.dumps({"status": "rejected", "qa_notes": "text unreadable", "feedback": "regenerate with lighter cup"}))
check("rejected slide carries feedback to the next attempt",
      fresh.board.get(9)["feedback"] == "regenerate with lighter cup"
      and any(r["feedback"] for r in fresh.board.remaining()))

out = call(m.mark_slide_done, slide_num=9, video_file="slide_09.mp4", audio_file="slide_09.wav")
check("done with files that are not on disk warns", "missing on disk" in out, out[-130:])
(R / "slide_09.mp4").write_bytes(b"ftyp")
(R / "slide_09.wav").write_bytes(b"RIFF")
out = call(m.mark_slide_done, slide_num=9, video_file="slide_09.mp4", audio_file="slide_09.wav")
check("clean done has no warning", "WARNING" not in out, out[-90:])
check("feedback cleared once accepted", all(r["feedback"] == "" for r in fresh.board.remaining()))
check("stitch condition drops accepted slides",
      all(r["slide_num"] != 9 for r in json.loads(out.split("Remaining slides in order: ")[1].rstrip("."))))

try:
    call(m.update_slide_card, slide_num=8, agent="chart_artist", fields_json=json.dumps({"status": "suggested"}))
    check("bad status rejected with the valid list", False)
except Exception as e:
    check("bad status rejected with the valid list", "assets_ready" in str(e), str(e)[:80])
try:
    call(m.update_slide_card, slide_num=8, fields_json=json.dumps({"colour": "red"}))
    check("unknown column rejected", False)
except Exception as e:
    check("unknown column rejected", "assets_json" in str(e), str(e)[:80])
check("run-level event accepted", call(m.update_slide_card, slide_num=0, agent="manager",
                                       event_type="stitch", message="deck assembled") == "Run-level event logged.")
check("run-level event has no slide", len(fresh.board.events(event_type="stitch")) == 1)
try:
    call(m.get_slide_card, slide_num=99)
    check("unknown slide raises", False)
except ValueError as e:
    check("unknown slide raises", "save_deck_plan" in str(e))

m.board.read().close()
tmp_mod.unlink(missing_ok=True)
shutil.rmtree(SCRATCH, ignore_errors=True)
print(f"\n{len(FAILED)} failed" if FAILED else "\nall tool checks passed")
raise SystemExit(1 if FAILED else 0)
