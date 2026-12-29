#!/usr/bin/env python
"""The production dashboard: a read-only Bottle app over the kanban board.

One page, live. Every slide shows the stage it reached, who owns it, the narration it is
supposed to be speaking, and -- because a status line cannot tell you whether a slide actually
looks right -- the rendered MP4 and the narration WAV themselves, streamed straight out of the
artifact directory with HTTP Range support so scrubbing works.

  uv run python dashboard/kanban_dashboard.py                 # http://127.0.0.1:8080
  uv run python dashboard/kanban_dashboard.py --port 9000 --open
  uv run python dashboard/kanban_dashboard.py --db=other_run/kanban.db --refresh 3

Routes
  /                    the dashboard (HTML)
  /board               just the board fragment -- what the page re-fetches every refresh
  /api/board           the same snapshot as JSON
  /api/events          the event log: ?since_id=N for a tail, ?slide=N, ?type=qa_fail
  /media/<path>        a file from the artifact directory (Range, ETag, traversal-proof)
  /static/<path>       this dashboard's own css/js
  /healthz             'ok', for a supervisor

The board is opened read-only on every request, so watching a run can neither block it nor
repair it, and a deleted-and-recreated `run/` is picked up without restarting the page.
"""

import argparse
import hashlib
import json
import os
import sys
import webbrowser
from datetime import datetime
from pathlib import Path
from socketserver import ThreadingMixIn
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
import bottle
import kanban_read as kr

bottle.TEMPLATE_PATH.insert(0, str(BASE / "views"))

REPO = kr.REPO
DEFAULT_PORT = 8080
DEFAULT_REFRESH = 2.0
MAX_EVENTS = 5000
STAGE_LABEL = {
    "todo": "queued", "assets_ready": "assets", "audio_ready": "audio",
    "rendered": "rendered", "qa_review": "in QA", "done": "done", "rejected": "rejected",
}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}


class ThreadedServer(bottle.ServerAdapter):
    """The stdlib server bottle defaults to handles one request at a time, so a browser tab
    pulling a 14 MB MP4 would hold every 2 s poll behind it. One thread per connection keeps
    the live board responsive while the deck streams."""

    def run(self, handler):
        adapter = self

        class Handler(WSGIRequestHandler):
            def address_string(self):  # no reverse DNS on every request
                return self.client_address[0]

            def log_message(self, fmt, *args):
                if adapter.quiet or self.path.startswith(("/media/", "/static/", "/board")):
                    return
                print(f"{self.client_address[0]} {fmt % args}", file=sys.stderr)

        class Server(ThreadingMixIn, WSGIServer):
            daemon_threads = True  # a stalled video player must not hold shutdown hostage

        self.srv = make_server(self.host, self.port, handler, Server, Handler)
        self.port = self.srv.server_port  # 0 means "any free port"; tell the caller which
        try:
            self.srv.serve_forever()
        except KeyboardInterrupt:
            self.srv.server_close()
            raise


# --------------------------------------------------------------------- view model

def decorate(board: dict, refresh: float) -> dict:
    """Add the presentation facts the templates should not have to derive."""
    slides = [slide_view(s) for s in board["slides"]]
    totals = board["totals"]
    total = board["total"] or 1
    by_agent, by_type = {}, {}
    events = []
    for e in board["events"]:
        by_agent[e["agent"] or "-"] = by_agent.get(e["agent"] or "-", 0) + 1
        by_type[e["event_type"]] = by_type.get(e["event_type"], 0) + 1
        events.append({
            **e,
            "time": kr.clock(e["created_at"]),
            "ago": kr.ago(e["created_at"]),
            "where": "deck" if e["slide_num"] is None else f"slide {e['slide_num']}",
            "slide_num": e["slide_num"],
            "agent": e["agent"] or "-",
            "cls": f"ev-{e['event_type']}" + ("" if e["slide_num"] is not None else " ev-deck"),
        })

    artifact_bytes = sum(
        f["bytes"] for s in board["slides"]
        for f in (s["audio"], s["video"]) if f
    ) + (board["deck_video"]["bytes"] if board["deck_video"] else 0)

    board["vm"] = {
        "stages": list(kr.STAGE_ORDER),
        "stage_label": STAGE_LABEL,
        "slides": slides,
        "segments": [
            {"num": s["slide_num"], "cls": stage_class(s["status"]), "status": s["status"],
             "sig": s["sig"], "label": f"{s['slide_num']:02d} · {STAGE_LABEL[s['status']]}"}
            for s in slides
        ],
        "funnel": [
            {"stage": st, "cls": stage_class(st), "count": totals.get(st, 0),
             "pct": round(totals.get(st, 0) * 100 / total)}
            for st in list(kr.STAGE_ORDER) + ["rejected"] if totals.get(st)
        ],
        "stats": {
            "pct_done": round(totals["done"] * 100 / (board["total"] or 1)),
            "active": sum(totals.get(st, 0) for st in kr.STAGE_ORDER
                          if st not in ("todo", "done")),
            "rejected": totals.get("rejected", 0),
            "queued": totals.get("todo", 0),
            "elapsed": _elapsed(board["first_event"], board["last_event"]),
            "idle": kr.ago(board["last_event"]),
            "idle_s": board["idle_s"],
            "artifact_bytes": kr.size_h(artifact_bytes),
            "deck": board["deck_video"],
            "deck_length": kr.hhmmss(board["deck_video"]["duration_s"]) if board["deck_video"] else None,
            "over_window": sum(1 for s in slides if s["over_window"]),
            "media_missing": sum(1 for s in slides if s["media_missing"]),
        },
        "events": events,
        "filters": {"agents": sorted(by_agent), "types": sorted(by_type)},
        "refresh_ms": int(refresh * 1000),
        "refresh_s": max(1, round(refresh)),
        "finished": board["finished"],
        "clock": datetime.now().astimezone().strftime("%H:%M:%S"),
        "database": board["database"],
        "artifact_root": board["artifact_root"],
        "total": board["total"],
        "progress": board["progress"],
        "generated_at": board["generated_at"],
        "asset_v": asset_version(),
    }
    board["vm"]["sigs"] = {
        name: _sig(part) for name, part in (
            ("summary", board["vm"]["stats"]),
            ("pipeline", board["vm"]["segments"]),
            ("cards", slides),
            ("feed", board["vm"]["events"]),
        )
    }
    return board


def slide_view(slide: dict) -> dict:
    status = slide["status"]
    cues = [
        {"phrase": c["phrase"], "missing": c["start_s"] is None,
         "start_s": c["start_s"] or 0.0,
         "left": round(min(100.0, max(0.0, (c["start_s"] or 0.0) * 100 / kr.WINDOW_S)), 2)}
        for c in slide["cues"]
    ]
    audio_s = slide["audio"]["duration_s"] if slide["audio"] else None
    video_s = slide["video"]["duration_s"] if slide["video"] else None
    return {
        **slide,
        "num": f"{slide['slide_num']:02d}",
        "cls": stage_class(status),
        "stage_label": STAGE_LABEL[status],
        "owner": slide["assigned_to"] or ("done" if status == "done" else "unassigned"),
        "updated_ago": kr.ago(slide["updated_at"]),
        "updated_at_full": kr.datestamp(slide["updated_at"]),
        "audio_size": kr.size_h(slide["audio"]["bytes"]) if slide["audio"] else "",
        "video_size": kr.size_h(slide["video"]["bytes"]) if slide["video"] else "",
        "audio_hms": kr.hhmmss(audio_s),
        "video_hms": kr.hhmmss(video_s),
        "audio_pct": _pct(audio_s),
        "video_pct": _pct(video_s),
        "speech_pct": _pct(slide["est_speech_s"]),
        "cues": cues,
        "thumbs": [a for a in slide["assets"] if a.get("url")
                   and Path(str(a["path"])).suffix.lower() in IMAGE_SUFFIXES],
        "assets_missing": [a for a in slide["assets"] if not a["present"]],
        "media_missing": [entry for entry in (
            {"kind": "narration", "path": slide["audio_file"]}
            if slide["audio_claimed"] and not slide["audio_present"] else None,
            {"kind": "video", "path": slide["video_file"]}
            if slide["video_claimed"] and not slide["video_present"] else None,
        ) if entry],
        "banner": ({"kind": "rejected", "text": slide["feedback"] or slide["qa_notes"]}
                   if status == "rejected" else
                   ({"kind": "qa", "text": slide["qa_notes"]} if slide["qa_notes"] else None)),
        "sig": _sig([slide["status"], slide["updated_at"], slide["audio"], slide["video"],
                     slide["assets"], slide["feedback"], slide["qa_notes"]]),
    }


def stage_class(status: str) -> str:
    return "stage-" + (status if status in STAGE_LABEL else "unknown")


def _pct(seconds) -> int:
    return 0 if not seconds else int(min(100.0, seconds * 100 / kr.WINDOW_S))


def asset_version() -> str:
    """A hash of the css/js currently on disk, put in the asset URLs.

    A dashboard watched for hours is a page that could be running old css against a new
    template, which miscolours a board silently. Changing a file changes the URL, so the browser
    cannot serve a stale one."""
    digest = hashlib.sha1()
    for path in sorted((BASE / "static").iterdir()):
        stat = path.stat()
        digest.update(f"{path.name}:{stat.st_mtime_ns}:{stat.st_size}".encode())
    return digest.hexdigest()[:10]


def json_dumps(obj) -> str:
    """Pretty JSON for the 'what the agents see' panel, with the same escaping everywhere."""
    return json.dumps(obj, indent=2, default=str, ensure_ascii=False)


def _sig(part) -> str:
    return hashlib.sha1(repr(part).encode("utf-8", "replace")).hexdigest()[:12]


def as_int(raw, name: str) -> int:
    """A query-string integer, or a 400 that says which one was wrong."""
    try:
        return int(raw)
    except (TypeError, ValueError):
        bottle.abort(400, f"?{name}= must be a number, got {raw!r}")
        raise


def _elapsed(first, last) -> str:
    a, b = kr.parse_iso(first), kr.parse_iso(last)
    if not a or not b:
        return "-"
    return f"{int((b - a).total_seconds() // 60)}m"


# --------------------------------------------------------------------- app

def create_app(db: Path, refresh: float = DEFAULT_REFRESH) -> bottle.Bottle:
    app = bottle.Bottle()
    started = datetime.now().astimezone()

    # ------------------------------------------------------------ board access

    def requested_db() -> Path:
        """?db= swaps the board for one request, for whoever is watching two runs at once.
        Restricted to this checkout: a query string must not turn the page into a viewer for
        any SQLite file the server's user can read."""
        arg = bottle.request.query.db
        if not arg:
            return db
        path = Path(arg)
        path = path if path.is_absolute() else REPO / path
        path = Path(os.path.normcase(os.path.abspath(path)))
        if not path.is_relative_to(os.path.normcase(os.path.abspath(REPO))):
            bottle.abort(400, "?db= must point inside the project directory")
        return path

    def load(limit: int) -> dict:
        target = requested_db()
        conn = kr.open_board(target)
        try:
            return kr.read_board(conn, target.parent, limit)
        finally:
            conn.close()

    def event_limit() -> int:
        raw = bottle.request.query.events
        try:
            return max(1, min(MAX_EVENTS, int(raw))) if raw else 200
        except ValueError:
            bottle.abort(400, f"?events= must be a number, got {raw!r}")

    @app.hook("before_request")
    def read_only_snapshot():
        # Per-request state goes in the WSGI environ: bottle refuses to shadow an attribute on
        # its request object, and an environ key is the documented place for exactly this.
        env = bottle.request.environ
        env["kanban.refresh"] = refresh
        raw = bottle.request.query.refresh
        if raw:  # the page must not be held open: the interval only ever tunes the reload
            try:
                env["kanban.refresh"] = min(600.0, max(0.5, float(raw)))
            except ValueError:
                bottle.abort(400, f"?refresh= must be seconds, got {raw!r}")
        if bottle.request.path.startswith(("/static/", "/media/", "/healthz")):
            return
        try:
            env["kanban.board"] = load(event_limit())
        except kr.BoardNotFound as exc:
            env["kanban.error"] = str(exc)
            bottle.abort(503, str(exc))

    # ------------------------------------------------------------ pages

    def as_json(payload, status: int = 200) -> str:
        """A JSON body with a JSON content type and no caching, for anything that reads the
        board from a script rather than a browser."""
        bottle.response.set_header("Content-Type", "application/json")
        bottle.response.set_header("Cache-Control", "no-store")
        return json.dumps(payload, indent=2, default=str)

    @app.get("/")
    def index():
        board = bottle.request.environ["kanban.board"]
        if bottle.request.query.json:
            return as_json(board)
        vm = decorate(board, bottle.request.environ["kanban.refresh"])["vm"]
        bottle.response.set_header("Cache-Control", "no-store")
        return bottle.template("page.tpl", json_dumps=json_dumps, **vm)

    @app.get("/board")
    def board_fragment():
        vm = decorate(bottle.request.environ["kanban.board"],
                      bottle.request.environ["kanban.refresh"])["vm"]
        bottle.response.set_header("Cache-Control", "no-store")
        return bottle.template("board.tpl", json_dumps=json_dumps, **vm)

    @app.get("/api/board")
    def api_board():
        return as_json(bottle.request.environ["kanban.board"])

    @app.get("/api/events")
    def api_events():
        q = bottle.request.query
        sql, args, where = "SELECT id, slide_num, agent, event_type, message, created_at FROM events", [], []
        if q.since_id:
            where.append("id > ?")
            args.append(as_int(q.since_id, "since_id"))
        if q.slide:
            where.append("slide_num IS ?")
            args.append(None if q.slide == "deck" else as_int(q.slide, "slide"))
        if q.type:
            where.append("event_type = ?")
            args.append(str(q.type))
        if where:
            sql += " WHERE " + " AND ".join(where)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(min(MAX_EVENTS, max(1, as_int(q.limit or 200, "limit"))))
        conn = kr.open_board(requested_db())
        try:
            rows = [dict(r) for r in conn.execute(sql, args)]
        finally:
            conn.close()
        return as_json({"events": list(reversed(rows))})

    @app.get("/healthz")
    def healthz():
        return "ok"

    # ------------------------------------------------------------ files

    @app.get("/media/<filepath:path>")
    def media(filepath):
        return bottle.static_file(filepath, root=str(requested_db().parent), mimetype=True)

    @app.get("/static/<filepath:path>")
    def static(filepath):
        # Must revalidate: a dashboard whose css is quietly stale shows a deck that is not real.
        bottle.response.set_header("Cache-Control", "no-cache")
        return bottle.static_file(filepath, root=str(BASE / "static"), mimetype=True)

    # ------------------------------------------------------------ errors

    @app.error(503)
    def no_board(err):
        message = bottle.request.environ.get("kanban.error") or "no board"
        if bottle.request.path.startswith("/api"):
            bottle.response.content_type = "application/json"
            return json.dumps({"error": message, "started_at": started.isoformat()})
        return bottle.template("error.tpl", message=message, refresh=5,
                               asset_v=asset_version(), query=bottle.request.query_string)

    @app.error(404)
    def not_found(err):
        if bottle.request.path.startswith("/api"):
            bottle.response.content_type = "application/json"
            return json.dumps({"error": f"no such endpoint: {bottle.request.path}"})
        return bottle.template(
            "error.tpl",
            message=f"nothing at {bottle.request.path}\n\n"
                    "the dashboard serves / , /board , /api/board , /api/events and /media/...",
            refresh=0, asset_v=asset_version(), query=bottle.request.query_string)

    @app.error(400)
    @app.error(500)
    def bad(err):
        bottle.response.content_type = "application/json" if bottle.request.path.startswith("/api") \
            else "text/html; charset=UTF-8"
        body = err.body.decode("utf-8", "replace") if isinstance(err.body, bytes) else str(err.body)
        if bottle.request.path.startswith("/api"):
            return json.dumps({"error": body})
        return f"<!doctype html><meta charset=utf-8><title>dashboard</title><pre>{bottle.html_escape(body)}"

    return app


# --------------------------------------------------------------------- entry point

def pick_port(host: str, port: int, strict: bool = False) -> int:
    """The port to listen on: `port` if it is free, otherwise one the OS picks.

    Binding a probe socket first means the URL printed on the console is the URL that works,
    instead of an error two lines after a banner that already promised it."""
    import socket

    if port:
        try:
            with socket.socket() as probe:
                probe.bind((host, port))
            return port
        except OSError as exc:
            if strict:
                raise SystemExit(f"cannot listen on {host}:{port} -- "
                                 f"{exc.strerror or exc}\ntry another --port") from exc
            print(f"note: {host}:{port} is busy ({exc.strerror or exc}), using a free port instead",
                  file=sys.stderr)
    with socket.socket() as probe:
        probe.bind((host, 0))
        return probe.getsockname()[1]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="kanban_dashboard.py",
        description=__doc__.splitlines()[0] + "\n\n" + __doc__.splitlines()[2],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", metavar="PATH", help="board to watch (default: $SMOL_ARTIFACT_DIR or run/kanban.db)")
    ap.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=DEFAULT_PORT,
                    help=f"port (default {DEFAULT_PORT}; if it is busy the OS picks a free one, "
                         f"0 = always ask for one)")
    ap.add_argument("--refresh", type=float, default=DEFAULT_REFRESH, metavar="SECS",
                    help=f"browser refresh interval (default {DEFAULT_REFRESH:g})")
    ap.add_argument("--open", action="store_true", help="open the page in a browser once it is up")
    ap.add_argument("--quiet", action="store_true", help="do not log requests")
    args = ap.parse_args(argv)

    # An explicit --port must be the port you get; the default is a courtesy, so if something
    # else already owns 8080 (the usual story on a machine that also runs dev servers) take a
    # free one and say so, rather than dying with a socket error on someone's first try.
    args.port = pick_port(args.host, args.port, strict=args.port != ap.get_default("port"))

    db = kr.resolve_db(args.db)
    if not db.is_file():
        print(f"warning: no board at {db}\n"
              f"         the page will say so and start working the moment the pipeline creates "
              f"it\n         (or point --db at another run)", file=sys.stderr)
    app = create_app(db, args.refresh)
    server = ThreadedServer(host=args.host, port=args.port, quiet=args.quiet)
    url = f"http://{args.host}:{args.port}/"
    print(f"kanban dashboard  {url}\n  board   {db}\n  media   {db.parent}\n"
          f"  api     {url}api/board   (Ctrl-C to stop)")
    if args.open:
        threading_open(url)
    try:
        bottle.run(app, server=server, quiet=True)
    except OSError as exc:
        print(f"cannot listen on {args.host}:{args.port}: {exc}\ntry another --port", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


def threading_open(url: str) -> None:
    """Open a browser tab without letting a slow browser hold up the server's first request."""
    import threading

    def later():
        import time

        time.sleep(0.7)
        try:
            webbrowser.open(url)
        except Exception:  # noqa: BLE001 - no browser available is not a server failure
            print(f"could not open a browser; browse to {url}", file=sys.stderr)

    threading.Thread(target=later, daemon=True).start()


if __name__ == "__main__":
    raise SystemExit(main())
