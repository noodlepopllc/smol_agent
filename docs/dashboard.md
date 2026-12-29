# Watching a Run — the Kanban Dashboard

A production of this deck is 20 slides moving through six stages while three agents write to one
SQLite board. The dashboard is how a human keeps up with that without opening a database prompt.

There are two tools and one read path between them:

| Tool | Command | Use it when |
| :--- | :--- | :--- |
| **Web board** | `python dashboard/kanban_dashboard.py` | you want to *see* the deck: renders, narration, art, timings |
| **Terminal view** | `python dashboard/kanban_dump.py` | you are already in a shell and want the state in two seconds |

Both call the same functions in [dashboard/kanban_read.py](../dashboard/kanban_read.py), so a shell
one-liner and the page can never report different numbers. Both open `run/kanban.db` **read-only**,
once per request, so watching a run cannot block it, damage it, or "repair" it.

---

## Quick start

```bash
# with the project's environment active
python dashboard/kanban_dashboard.py            # http://127.0.0.1:8080/
python dashboard/kanban_dashboard.py --open     # and pop a browser tab
python dashboard/kanban_dashboard.py --db=other_run/kanban.db   # a board elsewhere in the repo
```

It prints the four facts worth having on the console:

```text
kanban dashboard  http://127.0.0.1:8080/
  board   C:\Users\drift\smol_agents\run\kanban.db
  media   C:\Users\drift\smol_agents\run
  api     http://127.0.0.1:8080/api/board   (Ctrl-C to stop)
```

Starting does not need the pipeline to have begun. `run/kanban.db` appears with the first
`save_deck_plan`, so you can open the dashboard before the run and it will say "no board at …"
until it does — then it starts working without a restart.

**Ports.** The default is `8080`. If something else already owns it, the app says so and binds an
ephemeral port instead, then prints the URL that actually works:

```text
note: 127.0.0.1:8080 is busy (Only one usage of each socket address…), using a free port instead
```

A port you ask for explicitly is a port you get — `--port 15000` onto a busy 15000 exits with an
error rather than quietly moving. `--port 0` always asks the OS.

---

## The page

| Section | The question it answers |
| :--- | :--- |
| **Headline** | how far along the deck is: percent done, one block per slide coloured by stage (click a block to jump to that slide), and a funnel over the stages |
| **Tiles** | what needs attention: in flight, queued, rejected, media missing, over 15.0 s, run length, idle, bytes produced. A tile turns red when it is a problem, not when it is merely non-zero |
| **Deck player** | `lightning_talk.mp4` as soon as the stitch exists, so the finished talk is one click away |
| **Pipeline rail** | the whole deck as numbered segments — its shape tells you whether one agent is stuck or everyone is |
| **Slide cards** | everything about one slide (below) |
| **Event log** | the append-only `events` table, newest first, filterable by text, slide and type |

### A slide card

- the stage, as a stepped bar, plus who last wrote it and when
- its rendered MP4, streamed from the artifact directory — seekable, because `/media/` answers
  `Range` requests
- **two bars against the 15.0-second window**: how long the slide is *shown* and how long it is
  *spoken*, each measured from the file's own header, on a 0/5/10/15 s ruler
- the narration WAV, and the script it came from with its word count
- **cue ticks**: where each scripted phrase lands in the audio, with `n/m cue times matched` —
  a cue the audio never spoke is marked
- the art it used, as thumbnails (a `missing` tile for an asset the card names but the disk lacks)
- banners for a QA note, rejection feedback, or a file the card claims and the disk does not have
- *what the agents see*: the exact card JSON, because the agent's view of a slide and your view of
  it should never quietly differ

### Toolbar and keys

| Control | Does |
| :--- | :--- |
| `every 1s…60s` | how often to re-read the board |
| `pause` / `p` | stop polling (survives a reload; the board keeps updating for everyone else) |
| `theme` / `t` | dark ⇄ light |
| `/` | focus the event-log filter |
| `json` | the same snapshot as JSON |
| `#slide-7` in the URL | open the page at a slide, e.g. to paste a link into a chat |

Polling stops when the tab is hidden and fires immediately when you come back. With JavaScript
switched off the page falls back to a `<meta http-equiv="refresh">`, so the information is still
live — the JS layer exists only to keep a playing video from being replaced mid-playback.

---

## The terminal view

```bash
python dashboard/kanban_dump.py               # one snapshot of run/kanban.db
python dashboard/kanban_dump.py --watch=2     # reprint until every slide is done
python dashboard/kanban_dump.py --json | jq .totals
python dashboard/kanban_dump.py --db=other_run/kanban.db --events=200
```

The table, on a three-slide scratch run so the sample stays short:

```text
lightning talk production  1/3 done   C:\Users\drift\smol_agents\run\kanban.db  (2026-12-29T10:18:51-05:00)
----------------------------------------------------------------------------------------------------
  #  stage         progress                    owner            media      notes
  1  done          ########################    done             wav0:12.4 mp40:15.0
  2  qa_review     ####################....    unassigned       wav0:12.4 mp40:15.0  caption legible, zoom smooth
  3  rejected      !!!!!!!!!!!!!!!!!!!!!!!!    unassigned       wav MISSING  REJECTED: cup invisible on navy
----------------------------------------------------------------------------------------------------
by stage: qa_review=1   done=1   rejected=1
last event 21s ago (21s)

latest events
  10:18:30  deck       manager         planned        deck of 3 slides queued
  10:18:30  slide 3    manager         qa_fail        slide 03 rejected
  10:18:30  slide 2    media_producer  qa_pass        slide 02 passed visual QA
  10:18:30  slide 1    chart_artist    stage          rendered slide 01
```

| Flag | Meaning |
| :--- | :--- |
| `--db=PATH` | board to read (default `$SMOL_ARTIFACT_DIR/kanban.db`, else `run/kanban.db`) |
| `--json` | the same snapshot the web app serves, machine-readable |
| `--events=N` | event rows to read (default 200) |
| `--shown=N` | event rows to print (default 12) |
| `--watch[=SECS]` | reprint every SECS (default 2) and stop when the deck is done |

Exit codes: `0` a snapshot was printed, `2` there is no board at that path (the message says what to
do about it), `130` interrupted.

---

## Claims versus facts

A card is an intention; the filesystem is a fact. Every stage is written by an agent that could have
been interrupted, so the dashboard never takes a status at its word:

| What it checks | How | What you see |
| :--- | :--- | :--- |
| the named WAV/MP4 actually exists | `stat()` in the artifact directory | a red `media missing` tile, and a per-card banner naming the file |
| how long the media really is | the WAV `fmt`/`data` header and the MP4 `moov > mvhd` box — no FFmpeg, cached by `(path, mtime, size)` | the window bars, `wav0:12.4`, `OVER 15.0s WINDOW`. Measured durations match `ffprobe` on 15.00 s slides and a 300.02 s deck |
| the script will fit the window | word count against `WORDS_PER_S = 2.5` and `SCRIPT_MAX_WORDS = 32` | `script too long` beside the word count |
| the cues landed in the audio | the phrase times the pipeline measured, per cue | tick marks, and `n/m cue times matched` |
| the run is alive | time since the last event row | the `idle` tile, and `… ago` on every timestamp |

The window is 15.0 s because that is the format (20 × 15 s). Those constants live in
[dashboard/kanban_read.py](../dashboard/kanban_read.py), so both tools agree on what "over the
window" means.

---

## HTTP API

| Route | Returns |
| :--- | :--- |
| `/` | the page |
| `/board` | just the live board fragment — what the page re-fetches every refresh |
| `/api/board` | the same snapshot as JSON (`Cache-Control: no-store`) |
| `/api/events` | event rows: `?since_id=N` to tail, `?slide=N` (`deck` for deck-level), `?type=qa_fail`, `?limit=N` (default 200, max 5000) |
| `/media/<path>` | a file from the artifact directory — byte ranges, ETags, and `403` for anything above that root |
| `/static/<path>` | the dashboard's own css/js, `no-cache` plus a content hash in the URL |
| `/healthz` | `ok`, for a supervisor |

```bash
curl -s localhost:8080/api/board | jq '{progress, totals, remaining}'
curl -s 'localhost:8080/api/events?since_id=400&type=qa_fail' | jq '.events[]'
curl -s -r 0-1023 -o NUL -w '%{http_code}\n' localhost:8080/media/slide_01.mp4   # 206
```

`/api/board` looks like this, with one slide shown:

```json
{
  "generated_at": "2026-12-29T10:18:51-05:00",
  "database": "…\\run\\kanban.db",
  "artifact_root": "…\\run",
  "progress": "1/3", "total": 3, "done": 1, "remaining": 2,
  "finished": false, "idle_s": 21.0, "max_event_id": 6,
  "deck_video": null,
  "slides": [
    {
      "slide_num": 2, "title": "Attention is a budget", "visual_type": "chart",
      "status": "qa_review", "stage": 4, "assigned_to": "",
      "narration": "…", "words": 31, "est_speech_s": 12.4, "script_over_limit": false,
      "qa_notes": "caption legible, zoom smooth", "feedback": "",
      "audio_file": "slide_02.wav", "audio_claimed": true, "audio_present": true,
      "audio": {"path": "slide_02.wav", "bytes": 396878, "url": "/media/slide_02.wav",
                "duration_s": 12.4, "modified": "2026-12-29T10:18:31-05:00"},
      "video": { "…": "same shape" }, "over_window": false,
      "assets": [], "cues": [], "cues_missing": 0
    }
  ],
  "events": [
    {"id": 6, "slide_num": 3, "agent": "manager", "event_type": "qa_fail",
     "message": "slide 03 rejected", "created_at": "2026-12-29T10:18:30-05:00"}
  ]
}
```

`audio` and `video` are `null` when the file never landed while `audio_claimed` / `video_claimed`
stay `true`, and an asset keeps its place in the list with `present: false` and `url: null`. That
difference *is* the "the agent said it rendered it" signal, and it is the same difference the card
banner shows a human.

### Query parameters

| Parameter | Effect |
| :--- | :--- |
| `?events=2000` | read further back in the log (the feed's `older` link uses this) |
| `?refresh=5` | this page's poll interval, clamped to 0.5–600 s |
| `?db=path` | watch a different board for this request; it must be inside the project directory, so a query string cannot turn the page into a viewer for any SQLite file the server can read |

---

## How it is put together

| Choice | Why |
| :--- | :--- |
| Read-only SQLite connection opened **per request** | a long-lived reader holds a snapshot; opening fresh means a deleted-and-recreated `run/` is picked up without restarting, and the app can never take the write lock the pipeline needs (`busy_timeout` of 5 s is a safety net, not the plan) |
| One thread per connection | the stdlib server handles one request at a time, so a browser tab pulling a 14 MB MP4 would stall every 2 s poll behind it |
| The page is rendered **server-side**; `/board` returns the same HTML the first request did | `curl /board` and the browser can never disagree. JS swaps in only the sections whose `data-sig` changed, and never inside a `<video>` that is playing |
| Polling, not SSE | the board changes at human speed and there is nothing to stream; a poll survives a server restart, a proxy, and a laptop closing its lid |
| `static_file()` for `/media/` | ranges, ETags, `304`s and the traversal check come from Bottle rather than from us |
| Assets addressed as `app.css?v=<sha1 of the files on disk>` | a dashboard left open for hours cannot end up running old css against a new template, which miscolours a board silently |
| Errors: JSON under `/api/*`, a styled page elsewhere | a 503 "no board" in `curl` should read like an error, and in a browser should say what to do next |

```text
dashboard/
  kanban_dashboard.py   the Bottle app: routes, view model, threaded server, CLI
  kanban_dump.py        the terminal view
  kanban_read.py        every read of the board, and every measured number
  views/page.tpl        the shell: toolbar, theme, noscript reload
  views/board.tpl       the live fragment: summary, rail, cards, feed
  views/error.tpl       the page for 404 / 503 / 400 / 500
  static/app.css        dark + light theme; one place where a stage gets its colour
  static/app.js         poll, patch, filters, pause, theme, jump-to-slide
```

---

## Troubleshooting

| Symptom | Cause, and what to do |
| :--- | :--- |
| `no board at C:\…\run\kanban.db` (page 503, dump exit 2) | the pipeline has not created it yet, or it lives elsewhere: start the run, or pass `--db=PATH` / set `SMOL_ARTIFACT_DIR` |
| `cannot listen on 127.0.0.1:PORT … try another --port` | you named a busy port. Pick another, or drop `--port` and take whatever is free |
| Page shows an old slide count after a rebuild | the tab is paused — check the toolbar pill, or press `p`. `?refresh=1` is the quick proof that the server is fine |
| Videos show a poster but will not play | the browser needs H.264/AAC, which is what the pipeline's FFmpeg writes; a hand-made MP4 in an exotic codec will not decode |
| `media missing` is red but statuses say `done` | a real finding, not a bug: a card names files that are not on disk. Open the card and read the banner |
| Everything looks stuck at `idle 12m` | nothing has written an event row — read the orchestrator's own console. The dashboard cannot make a stalled agent move |
| Only ASCII in the terminal dump | your console codepage: `set PYTHONIOENCODING=utf-8`, or use a Windows Terminal profile |

---

## Tests

```bash
python tests/check_kanban_dashboard.py
```

It compiles every template, checks the terminal render, then starts the real app and asserts on the
HTML, the JSON, byte ranges (`206`), traversal (`403`), a 404, an event cursor, six seconds of
polling while three writer threads hammer the same board, and a board that vanishes and comes back
under a running server. It builds its fixtures under `run/_dash_test/` and deletes them, so it needs
no GPU and no finished deck.
