<!doctype html>
%# The shell: chrome that stays put while a run is watched, plus the live board fragment.
%# /board re-renders only what is inside <main>, which is what app.js polls.
<html lang="en" data-refresh="{{refresh_ms}}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>{{'deck ready · ' if finished else ''}}Lightning Talk · production board</title>
<link rel="stylesheet" href="/static/app.css?v={{asset_v}}">
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 32 32'%3E%3Ctext y='26' font-size='26'%3E%E2%9A%A1%3C/text%3E%3C/svg%3E">
<noscript><meta http-equiv="refresh" content="{{refresh_s}}"></noscript>
</head>
<body>
<a class="skip" href="#cards">skip to slides</a>

<header class="topbar">
  <div class="brand">
    <span class="bolt" aria-hidden="true">⚡</span>
    <div class="brand-text">
      <h1>Lightning Talk <span>production board</span></h1>
      <p class="mono dim truncate" title="{{database}}">{{database}}</p>
    </div>
  </div>

  <div class="toolbar" role="toolbar" aria-label="dashboard controls">
    <span class="pill live" id="status" title="polling the board every few seconds">
      <i class="dot"></i><span id="statusText">live</span>
    </span>
    <label class="pill field" title="how often to re-read the board">
      every
      <select id="interval">
%   for secs in (1, 2, 5, 15, 60):
        <option value="{{secs}}"{{' selected' if secs == refresh_s else ''}}>{{secs}}s</option>
%   end
      </select>
    </label>
    <button class="pill btn" id="pauseBtn" title="pause polling (shortcut: p)">
      <span id="pauseLabel">pause</span>
    </button>
    <a class="pill link" id="jsonLink" href="/api/board" title="the same snapshot as JSON">json</a>
    <button class="pill btn" id="themeBtn" title="light or dark (shortcut: t)">theme</button>
  </div>

  <div class="clockbox mono dim">
    <span id="now">{{clock}}</span>
    <span class="sep">·</span>
    read <span id="fetched">now</span>
  </div>
</header>

<main id="board">
% include('board.tpl')
</main>

<footer class="footbar">
  <span>Read-only SQLite over a WAL journal: watching this page cannot block, damage or repair a run.</span>
  <span class="mono">{{artifact_root}}</span>
  <span><a href="/api/board">api</a> · <a href="/api/events">events</a> · <a href="/healthz">health</a></span>
</footer>

<script src="/static/app.js?v={{asset_v}}"></script>
</body>
</html>
