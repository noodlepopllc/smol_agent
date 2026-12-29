<!doctype html>
%# Shown when there is no board (yet), or a wrong endpoint. A dashboard that fails silently is
%# worse than no dashboard, so this page says exactly what is missing and retries.
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="dark light">
<title>Lightning Talk · no board</title>
<link rel="stylesheet" href="/static/app.css?v={{asset_v}}">
% if refresh:
<meta http-equiv="refresh" content="{{refresh}}">
% end
</head>
<body class="solo">
<main class="empty">
  <h1><span class="bolt">⚡</span> nothing to show yet</h1>
  <pre class="mono">{{message}}</pre>
  <p>The dashboard reads <code class="mono">&lt;artifact dir&gt;/kanban.db</code>, which the pipeline
     creates the first time it plans a deck. Point it somewhere else with
     <code class="mono">--db=PATH</code> on the command line or <code class="mono">?db=PATH</code>
     in the address bar.</p>
% if refresh:
  <p class="dim">This page retries every {{refresh}}s, so it will fill in on its own.</p>
% end
  <p class="dim"><a href="/healthz">health</a> · <a href="/api/board">api</a></p>
</main>
</body>
</html>
