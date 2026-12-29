#!/usr/bin/env python
"""A quick look at the production board, from a terminal.

One read-only query and one table: which slide is in which stage, who owns it, what media
actually exists, and what the agents logged last. No server, no browser, no dependencies beyond
the project's own `kanban.py` -- so it works on a machine that is busy rendering.

  uv run python dashboard/kanban_dump.py                    # one snapshot of run/kanban.db
  uv run python dashboard/kanban_dump.py --watch=2          # reprint until the deck is done
  uv run python dashboard/kanban_dump.py --json             # the same facts, machine-readable
  uv run python dashboard/kanban_dump.py --db=other/kanban.db --events=200

`--json` is the same snapshot the web dashboard serves, so a shell one-liner and the page can
never report different numbers.
"""

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import kanban_read as kr


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="kanban_dump.py", description=__doc__.splitlines()[0],
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", metavar="PATH", help="board to read (default: $SMOL_ARTIFACT_DIR or run/kanban.db)")
    ap.add_argument("--json", action="store_true", help="print the snapshot as JSON instead of a table")
    ap.add_argument("--events", type=int, default=200, metavar="N", help="event rows to read (default 200)")
    ap.add_argument("--shown", type=int, default=12, metavar="N", help="event rows to print (default 12)")
    ap.add_argument("--watch", type=float, const=2.0, default=None, metavar="SECS", nargs="?",
                    help="reprint every SECS (default 2) until every slide is done")
    args = ap.parse_args(argv)

    db = kr.resolve_db(args.db)
    try:
        conn = kr.open_board(db)
    except kr.BoardNotFound as exc:
        print(exc, file=sys.stderr)
        return 2

    loop = max(0.5, args.watch) if args.watch else None
    try:
        while True:
            board = kr.read_board(conn, db.parent, args.events)
            if args.json:
                print(json.dumps(board, indent=2, default=str))
            else:
                print(kr.render_text(board, args.shown), flush=True)
            if board["finished"] or loop is None:
                return 0
            time.sleep(loop)
    except KeyboardInterrupt:
        return 130
    finally:
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
