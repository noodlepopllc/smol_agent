"""Shared production state for the deck: a SQLite kanban board inside the artifact directory.

The deck used to be a single deck_manifest.json that only the manager could touch. A slide
therefore looked stalled for the whole time its sub-agent rendered it, and anything outside
the process risked reading a half-written file. With a WAL-mode database every agent updates
the same rows as it goes, and a dashboard can poll mid-run without ever seeing a torn write.

Connections are opened per operation rather than held: agents run in whatever thread the
framework put them in, and a short-lived handle cannot be shared badly.
"""

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

# A slide moves left to right across these; 'rejected' is where QA puts it for a re-take.
STATUSES = ("todo", "assets_ready", "audio_ready", "rendered", "qa_review", "done", "rejected")
STAGE = {name: i for i, name in enumerate(STATUSES)}
IS_TERMINAL = {"done", "rejected"}

# Values a pre-kanban deck_manifest.json used, for importing a run that is already in flight.
LEGACY_STATUS = {"pending": "todo", "in_progress": "todo", "rejected": "rejected", "done": "done"}

# Columns update_slide_card may write. Paths are stored relative to the artifact directory.
SLIDE_FIELDS = (
    "title", "visual_type", "narration", "on_image_text", "status", "assigned_to",
    "assets_json", "audio_file", "video_file", "cues_json", "qa_notes", "feedback",
)
JSON_FIELDS = {"assets_json": list, "cues_json": dict}
TEXT_FIELDS = tuple(f for f in SLIDE_FIELDS if f not in JSON_FIELDS)

SCHEMA = """
CREATE TABLE IF NOT EXISTS slides (
    slide_num     INTEGER PRIMARY KEY,
    title         TEXT    NOT NULL DEFAULT '',
    visual_type   TEXT    NOT NULL DEFAULT '',
    narration     TEXT    NOT NULL DEFAULT '',
    on_image_text TEXT    NOT NULL DEFAULT '',
    status        TEXT    NOT NULL DEFAULT 'todo',
    assigned_to   TEXT    NOT NULL DEFAULT '',
    assets_json   TEXT    NOT NULL DEFAULT '[]',
    cues_json     TEXT    NOT NULL DEFAULT '{}',
    audio_file    TEXT    NOT NULL DEFAULT '',
    video_file    TEXT    NOT NULL DEFAULT '',
    qa_notes      TEXT    NOT NULL DEFAULT '',
    feedback      TEXT    NOT NULL DEFAULT '',
    updated_at    TEXT    NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY,
    -- NULL for run-level entries (a plan save, an import, the final stitch).
    slide_num  INTEGER REFERENCES slides(slide_num) ON DELETE CASCADE,
    agent      TEXT    NOT NULL DEFAULT '',
    event_type TEXT    NOT NULL,
    message    TEXT    NOT NULL DEFAULT '',
    created_at TEXT    NOT NULL
);

CREATE INDEX IF NOT EXISTS events_slide_idx ON events (slide_num, id);
"""


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _uri(db_path: Path, mode: str) -> str:
    return f"{db_path.resolve().as_uri()}?mode={mode}"


def connect(db_path: Path | str, readonly: bool = False) -> sqlite3.Connection:
    """Open the board. The first read-write connection puts the file in WAL mode, which is
    what lets the dashboard read while a writer holds a transaction."""
    path = Path(db_path)
    if not readonly:
        path.parent.mkdir(parents=True, exist_ok=True)
    try:
        conn = sqlite3.connect(_uri(path, "ro" if readonly else "rwc"), uri=True, timeout=30)
    except sqlite3.OperationalError as exc:
        if readonly and "unable to open" in str(exc):
            raise sqlite3.OperationalError(
                f"{path} is not readable yet: start the pipeline once so it can create the file"
            ) from exc
        raise
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    if readonly:
        conn.execute("PRAGMA query_only = ON")
    else:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
    return conn


class Board:
    """The slides table is agent state; the events table is for humans and dashboards."""

    def __init__(self, db_path: Path | str):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.write() as conn:
            conn.executescript(SCHEMA)

    # ---------------------------------------------------------------- connections

    @contextmanager
    def write(self):
        # BEGIN IMMEDIATE claims the write lock up front, so two agents finishing at the
        # same instant queue instead of one failing when it tries to upgrade mid-transaction.
        conn = connect(self.db_path)
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def read(self) -> sqlite3.Connection:
        return connect(self.db_path, readonly=True)

    # ---------------------------------------------------------------- events

    @staticmethod
    def _event(conn: sqlite3.Connection, slide_num, agent: str, event_type: str, message: str = "") -> None:
        conn.execute(
            "INSERT INTO events (slide_num, agent, event_type, message, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (None if slide_num is None else int(slide_num), agent or "", event_type or "note",
             message or "", now()),
        )

    def log(self, slide_num: int, agent: str, event_type: str, message: str = "") -> None:
        """Append to the dashboard log. Agents write here and never read it back, so verbose
        progress history stays out of their context windows."""
        with self.write() as conn:
            self._event(conn, slide_num, agent, event_type, message)

    def events(self, since_id: int = 0, slide_num: int | None = None,
               event_type: str | None = None, limit: int = 200) -> list:
        sql = "SELECT * FROM events WHERE id > ?"
        args: list = [int(since_id)]
        if slide_num is not None:
            sql += " AND slide_num IS ?"
            args.append(slide_num)
        if event_type:
            sql += " AND event_type = ?"
            args.append(event_type)
        sql += " ORDER BY id LIMIT ?"
        args.append(int(limit))
        conn = connect(self.db_path)
        try:
            return [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()

    # ---------------------------------------------------------------- reads

    def get(self, slide_num: int) -> dict | None:
        conn = connect(self.db_path)
        try:
            row = conn.execute("SELECT * FROM slides WHERE slide_num = ?", (int(slide_num),)).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        card = dict(row)
        for field, kind in JSON_FIELDS.items():
            card[field] = _load_json(card[field], field, kind)
        return card

    def rows(self, status: str | None = None, include_done: bool = True) -> list:
        """Compact rows, newest work first within each status: no narration or cues, which is
        what keeps list_board cheap enough to call every step."""
        sql, args = "SELECT * FROM slides", []
        filters = []
        if status:
            filters.append("status = ?")
            args.append(_check_status(status))
        if not include_done:
            filters.append("status NOT IN ('done')")
        if filters:
            sql += " WHERE " + " AND ".join(filters)
        sql += " ORDER BY slide_num"
        conn = connect(self.db_path)
        try:
            rows = [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()
        return [
            {
                "slide_num": r["slide_num"],
                "status": r["status"],
                "stage": STAGE.get(r["status"], -1),
                "title": r["title"],
                "visual_type": r["visual_type"],
                "assigned_to": r["assigned_to"],
                "assets": len(_load_json(r["assets_json"], "assets_json", list)),
                "audio": r["audio_file"],
                "video": r["video_file"],
                "has_cues": bool(_load_json(r["cues_json"], "cues_json", dict)),
                "feedback": r["feedback"],
                "updated_at": r["updated_at"],
            }
            for r in rows
        ]

    def remaining(self) -> list:
        conn = connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT slide_num, status, feedback FROM slides WHERE status != 'done' ORDER BY slide_num"
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def counts(self) -> dict:
        conn = connect(self.db_path)
        try:
            rows = conn.execute("SELECT status, COUNT(*) AS n FROM slides GROUP BY status").fetchall()
            total = conn.execute("SELECT COUNT(*) FROM slides").fetchone()[0]
        finally:
            conn.close()
        by_status = {r["status"]: r["n"] for r in rows}
        return {"total": total, **{s: by_status.get(s, 0) for s in STATUSES}}

    # ---------------------------------------------------------------- writes

    def upsert_plan(self, slides: list) -> None:
        """Insert or refresh the deck plan. A finished slide is left exactly as it is -- its
        narration and files describe media that already exists -- and a rejected one keeps its
        feedback so the next attempt knows what to fix."""
        with self.write() as conn:
            for raw in slides:
                num = int(raw["slide"])
                prev = conn.execute("SELECT * FROM slides WHERE slide_num = ?", (num,)).fetchone()
                new = _plan_row(raw, prev)
                if prev is None:
                    conn.execute(
                        "INSERT INTO slides (slide_num, title, visual_type, narration, on_image_text,"
                        " status, assets_json, cues_json, audio_file, video_file, qa_notes, feedback, updated_at)"
                        " VALUES (?, ?, ?, ?, ?, ?, '[]', '{}', '', '', '', ?, ?)",
                        (num, new["title"], new["visual_type"], new["narration"], new["on_image_text"],
                         new["status"], new["feedback"], now()),
                    )
                else:
                    conn.execute(
                        "UPDATE slides SET title=?, visual_type=?, narration=?, on_image_text=?,"
                        " status=?, feedback=?, updated_at=? WHERE slide_num=?",
                        (new["title"], new["visual_type"], new["narration"], new["on_image_text"],
                         new["status"], new["feedback"], now(), num),
                    )
                    if new["requeue"]:
                        conn.execute(
                            "UPDATE slides SET assigned_to='', qa_notes='', feedback=? WHERE slide_num=?",
                            (new["feedback"], num),
                        )
                if prev is None:
                    self._event(conn, num, "manager", "planned", f"queued as {new['status']}")
                elif new["requeue"]:
                    self._event(conn, num, "manager", "requeued", f"plan refreshed at stage {new['status']}")

    def update(self, slide_num: int, fields: dict | None = None, *, agent: str = "",
               event_type: str = "", message: str = "") -> dict:
        """Write whichever slide columns an agent has news about, and append one event row.

        Returns the fields that actually changed, so the caller can report what it did."""
        fields = dict(fields or {})
        unknown = [k for k in fields if k not in SLIDE_FIELDS]
        if unknown:
            raise ValueError(f"Unknown slide field(s) {unknown}. Writable: {list(SLIDE_FIELDS)}")
        clean: dict = {}
        for key, value in fields.items():
            if key in JSON_FIELDS:
                clean[key] = json.dumps(
                    _load_json(value, key, JSON_FIELDS[key]) if not isinstance(value, JSON_FIELDS[key]) else value,
                    separators=(",", ":"),
                )
            elif key == "status":
                clean[key] = _check_status(str(value))
            else:
                clean[key] = "" if value is None else str(value)

        with self.write() as conn:
            row = conn.execute("SELECT * FROM slides WHERE slide_num = ?", (int(slide_num),)).fetchone()
            if row is None:
                raise ValueError(
                    f"Slide {slide_num} is not on the board yet. The manager must call save_deck_plan first."
                )
            changed = {k: v for k, v in clean.items() if row[k] != v}
            if changed:
                assignments = ", ".join(f"{k} = ?" for k in changed)
                conn.execute(
                    f"UPDATE slides SET {assignments}, updated_at = ? WHERE slide_num = ?",
                    (*changed.values(), now(), int(slide_num)),
                )
            if event_type or message:
                self._event(conn, slide_num, agent, event_type, message)
        return {"slide_num": int(slide_num), "changed": changed, "previous": {k: row[k] for k in changed}}

    def import_manifest(self, manifest_path: Path | str) -> int:
        """Pull a deck_manifest.json into the board, once. Returns the number of slides taken;
        0 if the board already has rows, so a restarted run never clobbers live state."""
        path = Path(manifest_path)
        if not path.is_file():
            return 0
        with self.write() as conn:
            if conn.execute("SELECT COUNT(*) FROM slides").fetchone()[0]:
                return 0
            try:
                entries = json.loads(path.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                raise ValueError(f"{path} is not readable JSON, so it cannot be imported: {exc}") from exc
            taken = 0
            for raw in entries:
                num = int(raw["slide"])
                status = LEGACY_STATUS.get(str(raw.get("status", "")), "todo")
                conn.execute(
                    "INSERT OR IGNORE INTO slides (slide_num, title, visual_type, narration, on_image_text,"
                    " status, assets_json, cues_json, audio_file, video_file, qa_notes, feedback, updated_at)"
                    " VALUES (?, ?, ?, ?, ?, ?, '[]', '{}', ?, ?, ?, ?, ?)",
                    (num, str(raw.get("title", "")), str(raw.get("visual_type", "")),
                     str(raw.get("narration", "")), str(raw.get("on_image_text", "")), status,
                     str(raw.get("audio_file", "")), str(raw.get("video_file", "")),
                     str(raw.get("qa_notes", raw.get("feedback", ""))), str(raw.get("feedback", "")), now()),
                )
                taken += conn.execute("SELECT changes()").fetchone()[0]
            self._event(conn, None, "manager", "manifest_imported",
                        f"imported {taken} slide(s) from {path.name}")
        return taken


def _plan_row(raw: dict, prev) -> dict:
    """The row a plan entry wants, adjusted for whatever the board already holds."""
    row = {
        "title": str(raw.get("title", "")),
        "visual_type": str(raw.get("visual_type", "")),
        "narration": str(raw.get("narration", "")),
        "on_image_text": str(raw.get("on_image_text", "")),
        # An agent can still hand over the old 'pending' word, or one it read back out of an
        # imported manifest; only a genuinely unknown value is an error.
        "status": _check_status(LEGACY_STATUS.get(str(raw.get("status", "todo")), str(raw.get("status", "todo")))),
        "feedback": str(raw.get("feedback", "")),
        "requeue": False,
    }
    if prev is None:
        return row
    if prev["status"] == "done":
        return {**row, "title": prev["title"], "visual_type": prev["visual_type"],
                "narration": prev["narration"], "on_image_text": prev["on_image_text"],
                "status": "done", "feedback": prev["feedback"]}
    if prev["status"] == "rejected":
        # Still queued, still with the reviewer's note attached.
        return {**row, "status": "rejected", "feedback": prev["feedback"] or row["feedback"],
                "requeue": True}
    if prev["status"] not in ("todo",):
        # Half-built slide after an interruption: keep the stage it reached.
        return {**row, "status": prev["status"], "requeue": True}
    return row


def _load_json(value, field: str, kind) :
    if isinstance(value, kind):
        return value
    try:
        parsed = json.loads(value) if isinstance(value, str) and value.strip() else kind()
    except json.JSONDecodeError as exc:
        raise ValueError(f"'{field}' is not valid JSON: {exc}. Send e.g. {json.dumps(kind())}") from exc
    if not isinstance(parsed, kind):
        raise ValueError(f"'{field}' must be a JSON {kind.__name__}, got {type(parsed).__name__}.")
    return parsed


def _check_status(status: str) -> str:
    if status not in STAGE:
        raise ValueError(f"Unknown status '{status}'. Use one of: {', '.join(STATUSES)}.")
    return status
