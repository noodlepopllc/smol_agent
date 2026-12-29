"""Read-only facts about a production board: one snapshot, two renderers.

Both the terminal dump (`kanban_dump.py`) and the web dashboard (`kanban_dashboard.py`) read
through this module, so they cannot disagree about what a stage means or where a slide's files
live. Every connection is opened read-only through `kanban.connect`, which is the whole point of
keeping the state in WAL-mode SQLite: a watcher takes no write lock, cannot repair or damage a
board, and never sees a torn write.

Nothing here writes to the board, and nothing here starts a pipeline.
"""

import json
import os
import struct
import sys
import wave
from datetime import datetime
from pathlib import Path
from stat import S_ISREG
from urllib.parse import quote

REPO = Path(__file__).resolve().parents[1]
if str(REPO) not in sys.path:  # runnable as a script from any directory
    sys.path.insert(0, str(REPO))

import kanban

# 'rejected' sits outside the left-to-right flow, so it is not part of the progress bar.
STAGE_ORDER = tuple(s for s in kanban.STATUSES if s != "rejected")
STAGE_INDEX = {name: i for i, name in enumerate(STAGE_ORDER)}

WINDOW_S = 15.0        # the deck's per-slide window: 20 x 15.0 s
WORDS_PER_S = 2.5      # measured pace of this narration voice (2.4-2.6 words/s)
SCRIPT_MAX_WORDS = 32  # a longer script than this overruns the window (see AGENTS.md)

# (path, mtime_ns, size) -> measured duration, so a page polling every two seconds does not
# re-read the same MP4 header forty times a minute.
_PROBE_CACHE: dict = {}


class BoardNotFound(RuntimeError):
    """No board to watch. The message says what to do about it, because that is the only
    thing a person staring at a failed dashboard has to go on."""


def resolve_db(arg: str | None = None) -> Path:
    """Where the board is: an explicit path (relative to the repo, so `--db=run/kanban.db`
    works from any directory), else $SMOL_ARTIFACT_DIR, else this checkout's `run/`."""
    if arg:
        path = Path(arg)
        return path if path.is_absolute() else REPO / path
    if env := os.environ.get("SMOL_ARTIFACT_DIR"):
        base = Path(env)
        return (base if base.is_absolute() else REPO / base) / "kanban.db"
    for candidate in (REPO / "run" / "kanban.db", Path("run/kanban.db")):
        if candidate.is_file():
            return candidate
    return REPO / "run" / "kanban.db"


def open_board(db: Path):
    """Open read-only, or raise BoardNotFound with something actionable to read."""
    if not db.is_file():
        raise BoardNotFound(
            f"no board at {db}\n"
            "start the pipeline once (it creates run/kanban.db), or pass --db=PATH"
        )
    try:
        return kanban.connect(db, readonly=True)
    except Exception as exc:
        raise BoardNotFound(
            f"cannot open {db} read-only: {exc}\n"
            "if the last run died mid-write, run the pipeline once to recover the WAL"
        ) from exc


# --------------------------------------------------------------------- media facts

def probe_duration(path: Path) -> float | None:
    """Seconds of media in a WAV or MP4, read from its own header.

    Cheaper and more honest than ffprobe: no subprocess per slide per poll. Cached on
    (path, mtime, size), which is also exactly the invalidation key -- a re-rendered slide is
    a different key."""
    try:
        stat = path.stat()
    except OSError:
        return None
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if key not in _PROBE_CACHE:
        if len(_PROBE_CACHE) > 400:
            _PROBE_CACHE.clear()
        _PROBE_CACHE[key] = _read_duration(path, stat)
    return _PROBE_CACHE[key]


def _read_duration(path: Path, stat) -> float | None:
    try:
        if path.suffix.lower() == ".wav":
            with wave.open(str(path), "rb") as w:
                return round(w.getnframes() / float(w.getframerate()), 2)
        if path.suffix.lower() in (".mp4", ".m4a", ".mov"):
            return _mp4_duration(path, stat.st_size)
    except Exception:  # noqa: BLE001 - a half-written file is a missing duration, not an error
        return None
    return None


def _mp4_duration(path: Path, size: int) -> float | None:
    """Duration from the mvhd box. Only box headers are read and then the one box that matters,
    so a 14 MB deck MP4 costs four seeks -- ffmpeg parks `moov` at the end without +faststart,
    which is why the walk goes by offset and never by scanning the file."""
    with path.open("rb") as fh:
        offset, depth = 0, 0
        while offset + 8 <= size and depth < 64:
            fh.seek(offset)
            head = fh.read(8)
            if len(head) < 8:
                return None
            box_len, body_at = int.from_bytes(head[:4], "big"), offset + 8
            if box_len == 1:  # the real size follows as a 64-bit field, after the header
                box_len = int.from_bytes(fh.read(8), "big")
                body_at += 8
            elif box_len == 0:  # runs to end of file
                box_len = size - offset
            if head[4:8] == b"moov":
                return _mvhd_duration(fh, body_at, offset + box_len)
            if box_len < 8:  # 8 is a legal empty box (free/skip); smaller is garbage
                return None
            offset += box_len
            depth += 1
    return None


def _mvhd_duration(fh, at: int, end: int) -> float | None:
    """mvhd sits among moov's children; only its first 48 bytes matter."""
    if not 8 <= end - at <= (1 << 30):  # a container claiming a gigabyte is a parse bug, not a fact
        return None
    fh.seek(at)
    children = fh.read(min(end - at, 8 << 20))  # mvhd is always moov's first child; never read a giant moov for one number
    pos = 0
    while pos + 8 <= len(children):
        child_len = int.from_bytes(children[pos:pos + 4], "big")
        if children[pos + 4:pos + 8] == b"mvhd":
            # version 0: creation(4) modification(4) timescale(4) duration(4)
            # version 1: creation(8) modification(8) timescale(4) duration(8)
            body = children[pos:pos + 48]
            if len(body) < 32:
                return None
            if body[8] == 1:
                timescale, duration = struct.unpack(">IQ", body[28:40])
            else:
                timescale, duration = struct.unpack(">II", body[20:28])
            return round(duration / timescale, 2) if timescale else None
        if child_len < 8:
            return None
        pos += child_len
    return None


def file_facts(root: Path, rel: str) -> dict | None:
    """What a card claims to have produced, verified against the disk.

    A card is an intention; the filesystem is a fact. `get_slide_card` compares them for the
    agents and this compares them for the human -- a slide whose `video_file` never landed is
    shown as missing rather than as 'rendered'."""
    if not rel:
        return None
    path = root / rel
    try:
        info = path.stat()
    except OSError:
        return None
    if not S_ISREG(info.st_mode):
        return None
    rel_posix = path.relative_to(root).as_posix() if path.is_relative_to(root) else Path(rel).as_posix()
    return {
        "path": rel_posix,
        "bytes": info.st_size,
        "modified": datetime.fromtimestamp(info.st_mtime).astimezone().isoformat(timespec="seconds"),
        "url": "/media/" + quote(rel_posix),  # the page only ever builds URLs, never file paths
        "duration_s": probe_duration(path),
    }


# --------------------------------------------------------------------- snapshot

def read_board(conn, root: Path, event_limit: int = 200) -> dict:
    """One consistent read-only snapshot of the whole board."""
    slides = [
        _slide_facts(root, row)
        for row in conn.execute("SELECT * FROM slides ORDER BY slide_num")
    ]
    totals = {status: 0 for status in kanban.STATUSES}
    for row in conn.execute("SELECT status, COUNT(*) AS n FROM slides GROUP BY status"):
        totals[row["status"]] = row["n"]
    total = len(slides)

    events = [
        dict(row) for row in conn.execute(
            "SELECT id, slide_num, agent, event_type, message, created_at"
            " FROM events ORDER BY id DESC LIMIT ?", (max(1, int(event_limit)),)
        )
    ]
    last_id = conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]
    span = conn.execute("SELECT MIN(created_at), MAX(created_at) FROM events").fetchone()

    deck = file_facts(root, "lightning_talk.mp4")
    finished = total > 0 and totals["done"] == total
    now = datetime.now().astimezone()
    return {
        "generated_at": now.isoformat(timespec="seconds"),
        "database": str(conn.execute("PRAGMA database_list").fetchone()[2]),
        "artifact_root": str(root),
        "stages": list(STAGE_ORDER),
        "totals": totals,
        "total": total,
        "done": totals["done"],
        "remaining": total - totals["done"],
        "progress": f"{totals['done']}/{total}",
        "finished": finished,
        "first_event": span[0],
        "last_event": span[1],
        "idle_s": _seconds_between(span[1], now) if span[1] else None,
        "max_event_id": last_id,
        "deck_video": deck,
        "slides": slides,
        "events": events,
    }


def _slide_facts(root: Path, row) -> dict:
    assets = [_asset_facts(root, a) for a in _json(row["assets_json"], list)]
    cues = _json(row["cues_json"], dict)
    audio = file_facts(root, row["audio_file"])
    video = file_facts(root, row["video_file"])
    words = len(str(row["narration"] or "").split())
    spoken = audio["duration_s"] if audio else None
    shown = video["duration_s"] if video else None
    return {
        "slide_num": row["slide_num"],
        "title": row["title"],
        "visual_type": row["visual_type"],
        "status": row["status"],
        "stage": STAGE_INDEX.get(row["status"], -1),
        "assigned_to": row["assigned_to"],
        "narration": row["narration"],
        "on_image_text": row["on_image_text"],
        "words": words,
        "est_speech_s": round(words / WORDS_PER_S, 1) if words else 0.0,
        "script_over_limit": words > SCRIPT_MAX_WORDS,
        "qa_notes": row["qa_notes"],
        "feedback": row["feedback"],
        "updated_at": row["updated_at"],
        "assets": assets,
        "cues": [{"phrase": p, "start_s": t} for p, t in cues.items()],
        "cues_missing": sum(1 for t in cues.values() if t is None),
        # The card's claim and the disk's answer, both: 'slide_07.mp4, missing' is a different
        # problem from 'nothing rendered yet', and only one of them needs a re-take.
        "audio_file": row["audio_file"],
        "video_file": row["video_file"],
        "audio_claimed": bool(row["audio_file"]),
        "video_claimed": bool(row["video_file"]),
        "audio": audio,
        "video": video,
        "over_window": bool((spoken or 0) > WINDOW_S + 0.05 or (shown or 0) > WINDOW_S + 0.05),
        "audio_present": audio is not None,
        "video_present": video is not None,
    }


def _asset_facts(root: Path, raw) -> dict:
    entry = raw if isinstance(raw, dict) else {"path": str(raw)}
    rel = str(entry.get("path", ""))
    facts = file_facts(root, rel) or {"path": rel, "bytes": None, "url": None, "duration_s": None}
    return {
        "name": str(entry.get("name") or Path(rel).stem or "asset"),
        "kind": str(entry.get("kind") or ""),
        "present": facts.get("url") is not None,
        **facts,
    }


def _json(value, kind):
    """A JSON column, or the empty version of it: one corrupt cell must not blank a dashboard."""
    if isinstance(value, kind):
        return value
    try:
        parsed = json.loads(value) if isinstance(value, str) and value.strip() else kind()
    except json.JSONDecodeError:
        return kind()
    return parsed if isinstance(parsed, kind) else kind()


def _seconds_between(iso: str | None, then) -> float | None:
    try:
        return round((then - datetime.fromisoformat(iso)).total_seconds(), 1)
    except (TypeError, ValueError):
        return None


def parse_iso(iso: str | None):
    try:
        return datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None


def ago(iso: str | None, now=None) -> str:
    """'just now' / '12s ago' / '4m ago' / '2h 15m ago', or '' for a never-touched row."""
    when = parse_iso(iso)
    if when is None:
        return ""
    delta = max(0.0, ((now or datetime.now().astimezone()) - when).total_seconds())
    if delta < 10:
        return "just now"
    if delta < 60:
        return f"{int(delta)}s ago"
    if delta < 3600:
        return f"{int(delta // 60)}m ago"
    return f"{int(delta // 3600)}h {int(delta % 3600 // 60)}m ago"


def clock(iso: str | None) -> str:
    when = parse_iso(iso)
    return when.strftime("%H:%M:%S") if when else ""


def datestamp(iso: str | None) -> str:
    when = parse_iso(iso)
    return when.strftime("%Y-%m-%d %H:%M:%S") if when else ""


def hhmmss(seconds) -> str:
    if seconds is None:
        return "--:--"
    return f"{int(seconds // 60)}:{seconds % 60:04.1f}"


def size_h(bytes_) -> str:
    if bytes_ is None:
        return "-"
    for unit, div in (("GB", 3), ("MB", 2), ("kB", 1)):
        if bytes_ >= 1000 ** div:
            return f"{bytes_ / 1000 ** div:.1f} {unit}"
    return f"{bytes_} B"


# --------------------------------------------------------------------- terminal render

def render_text(board: dict, events_shown: int = 12, width: int = 100) -> str:
    """The compact table for a terminal: what stage every slide is in, right now."""
    out = [
        (f"lightning talk production  {board['progress']} done   "
         f"{board['database']}  ({board['generated_at']})"),
        "-" * width,
        f"{'#':>3}  {'stage':<12}  {'progress':<26}  {'owner':<15}  {'media':<9}  notes",
    ]
    for s in board["slides"]:
        notes = []
        if s["status"] == "rejected":
            notes.append("REJECTED: " + (s["feedback"] or s["qa_notes"]))
        elif s["qa_notes"]:
            notes.append(s["qa_notes"])
        if s["script_over_limit"]:
            notes.append(f"{s['words']} words (script > {SCRIPT_MAX_WORDS})")
        if s["over_window"]:
            notes.append("OVER 15.0s WINDOW")
        if s["cues_missing"]:
            notes.append(f"{s['cues_missing']} cue(s) unmatched")
        media = " ".join(x for x in (
            ("wav" + hhmmss(s["audio"]["duration_s"])) if s["audio"]
            else ("wav MISSING" if s["audio_claimed"] else ""),
            ("mp4" + hhmmss(s["video"]["duration_s"])) if s["video"]
            else ("mp4 MISSING" if s["video_claimed"] else ""),
        ) if x)
        out.append(
            f"{s['slide_num']:>3}  {s['status']:<12}  {bar(s['status']):<26}  "
            f"{(s['assigned_to'] or ('done' if s['status'] == 'done' else 'unassigned')):<15}  "
            f"{media:<9}  {'; '.join(notes)[:38]}"
        )
    out += ["-" * width, "by stage: " + "   ".join(
        f"{stage}={n}" for stage, n in board["totals"].items() if n
    )]
    if board.get("idle_s") is not None and not board["finished"]:
        out.append(f"last event {ago(board['last_event'])} ({board['idle_s']:.0f}s)")
    out += ["", "latest events"]
    for e in board["events"][:events_shown]:
        out.append(
            f"  {clock(e['created_at'])}  "
            f"{'deck' if e['slide_num'] is None else 'slide ' + str(e['slide_num']):<9}  "
            f"{(e['agent'] or '-'):<15} {e['event_type']:<14} {e['message']}"
        )
    return "\n".join(out)


def bar(status: str, columns: int = 24) -> str:
    if status == "rejected":  # outside the flow: no amount of filling in means progress
        return "!" * columns
    stage = STAGE_INDEX.get(status, -1)
    filled = 0 if stage < 0 else round((stage + 1) / len(STAGE_ORDER) * columns)
    return "#" * filled + "." * (columns - filled)
