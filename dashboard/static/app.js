/* The live half of the production board.
 *
 * The server renders every byte of the board; this file only re-fetches the /board fragment on
 * an interval and swaps in the pieces whose signature changed. Nothing is duplicated from the
 * templates, so the page and `curl /board` can never drift apart, and an untouched card is never
 * reloaded out from under someone watching it.
 */
(() => {
  "use strict";

  const root = document.getElementById("board-root");
  const SECTIONS = ["summary", "pipeline", "feed"];
  const CFG = {
    ms: Math.max(500, parseInt(root.dataset.refresh || "2000", 10)),
    timer: null,
    paused: false,
    next: Date.now(),
    fetched: Date.now(),
  };

  const $ = (sel, scope = document) => scope.querySelector(sel);
  const $$ = (sel, scope = document) => [...scope.querySelectorAll(sel)];

  /* ------------------------------------------------------------------ polling */

  async function refresh() {
    CFG.next = Date.now() + CFG.ms;
    if (CFG.paused || document.hidden) return;
    try {
      const res = await fetch("/board" + location.search, { cache: "no-store" });
      if (!res.ok) throw new Error("HTTP " + res.status);
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      const next = doc.getElementById("board-root");
      if (!next) throw new Error("not a board fragment");
      if (next.dataset.slides !== root.dataset.slides) return location.reload(); // deck reshaped
      for (const id of SECTIONS) patchSection(id, doc);
      patchCards(doc);
      afterPatch();
      CFG.fetched = Date.now();
      setStatus("live", "live");
    } catch (err) {
      // The board can vanish mid-run (a wiped run/); say so instead of freezing a stale picture.
      setStatus("stale", "stale · " + (err && err.message ? err.message : "fetch"));
    }
  }

  function setStatus(state, text) {
    const pill = $("#status");
    if (!pill) return;
    pill.dataset.state = state;
    $("#statusText").textContent = text;
  }

  function patchSection(id, doc) {
    const next = doc.getElementById(id), cur = $("#" + id);
    if (!next || !cur) return location.reload();
    if (next.dataset.sig === cur.dataset.sig) return;
    if (playingInside(cur)) return; // never interrupt a clip that is playing
    const keep = captureInputs(cur);
    cur.replaceWith(document.importNode(next, true));
    restoreInputs($("#" + id), keep);
  }

  function patchCards(doc) {
    const nextWrap = doc.getElementById("cards"), curWrap = $("#cards");
    if (!nextWrap || !curWrap) return location.reload();
    if (nextWrap.dataset.sig === curWrap.dataset.sig) return;
    const open = new Set($$("details[open]", curWrap).map((d) => d.dataset.key));
    for (const next of $$(".card", nextWrap)) {
      const cur = $(`.card[data-slide="${next.dataset.slide}"]`, curWrap);
      if (!cur) { curWrap.appendChild(document.importNode(next, true)); continue; }
      if (cur.dataset.sig === next.dataset.sig || playingInside(cur)) continue;
      cur.replaceWith(document.importNode(next, true));
    }
    curWrap.dataset.sig = nextWrap.dataset.sig;
    for (const d of $$(".card details", curWrap)) {
      d.open = open.has(d.dataset.key);
    }
  }

  const playingInside = (el) =>
    $$("video, audio", el).some((m) => m.currentTime > 0 && !m.paused && !m.ended);

  // Re-rendering a section would otherwise blow away a filter someone typed mid-run.
  function captureInputs(scope) {
    const out = {};
    for (const el of $$("input, select, textarea", scope)) {
      if (el.id) out[el.id] = el.type === "checkbox" ? el.checked : el.value;
    }
    return out;
  }

  function restoreInputs(scope, keep) {
    for (const [id, value] of Object.entries(keep)) {
      const el = $("#" + id, scope);
      if (el) el.value = value;
    }
  }

  function afterPatch() {
    applyFilters();
    const older = $("#older");
    if (older) older.href = withParams({ events: 2000 });
    const json = $("#jsonLink");
    if (json) json.href = "/api/board" + location.search;
  }

  /* ------------------------------------------------------------------ filters */

  function applyFilters() {
    const text = ($("#q")?.value || "").toLowerCase().trim();
    const slide = $("#fSlide")?.value || "";
    const type = $("#fType")?.value || "";
    const hideDone = body().classList.contains("hide-done");
    let shown = 0;
    for (const row of $$(".log tbody tr")) {
      const ok =
        (!text || row.dataset.text.includes(text)) &&
        (!slide || row.dataset.slide === slide) &&
        (!type || row.dataset.type === type);
      row.classList.toggle("hidden", !ok);
      shown += ok ? 1 : 0;
    }
    for (const card of $$(".card")) {
      card.classList.toggle("hidden", hideDone && card.dataset.status === "done");
    }
    const count = $(".feed-head h2 .dim");
    if (count) count.textContent = shown + " rows";
  }

  const body = () => document.body;

  function withParams(params) {
    const url = new URL(location.href);
    for (const [k, v] of Object.entries(params)) url.searchParams.set(k, v);
    return url.pathname + "?" + url.searchParams.toString();
  }

  /* ------------------------------------------------------------------ chrome */

  function setPaused(paused) {
    CFG.paused = paused;
    document.body.classList.toggle("paused", paused);
    const label = $("#pauseLabel");
    if (label) label.textContent = paused ? "resume" : "pause";
    setStatus(paused ? "paused" : "live", paused ? "paused" : "live");
    localStorage.setItem("kanban.paused", paused ? "1" : "");
  }

  function setTheme(theme) {
    document.documentElement.dataset.theme = theme;
    localStorage.setItem("kanban.theme", theme);
  }

  function jumpTo(num) {
    const card = $(`.card[data-slide="${num}"]`);
    if (!card) return false;
    card.scrollIntoView({ behavior: "smooth", block: "center" });
    card.classList.remove("flash");
    void card.offsetWidth; // restart the animation
    card.classList.add("flash");
    history.replaceState(null, "", "#slide-" + num);
    return true;
  }

  function tickClock() {
    const now = new Date();
    const clock = $("#now");
    if (clock) {
      clock.textContent = now.toTimeString().slice(0, 8);
    }
    const fetched = $("#fetched");
    if (fetched) {
      const s = Math.round((Date.now() - CFG.fetched) / 1000);
      fetched.textContent = s < 2 ? "now" : s + "s ago";
      if (!CFG.paused && !document.hidden) {
        const left = Math.max(0, Math.round((CFG.next - Date.now()) / 1000));
        fetched.title = "next poll in " + left + "s";
      }
    }
  }

  /* ------------------------------------------------------------------ wiring */

  document.documentElement.dataset.theme =
    localStorage.getItem("kanban.theme") || "dark";

  for (const el of $$("#interval, #pauseBtn, #themeBtn, #q, #fSlide, #fType, #hideDone, .feed-tools input")) {
    el.addEventListener("input", (e) => {
      if (e.target.id === "interval") {
        CFG.ms = Math.max(500, parseInt(e.target.value, 10) * 1000);
        clearInterval(CFG.timer);
        CFG.timer = setInterval(refresh, CFG.ms);
      }
      applyFilters();
    });
  }

  $("#pauseBtn").addEventListener("click", () => setPaused(!CFG.paused));
  $("#themeBtn").addEventListener("click", () =>
    setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light"));

  document.addEventListener("click", (e) => {
    const link = e.target.closest("[data-goto]");
    if (link && jumpTo(link.dataset.goto)) e.preventDefault();
  });

  document.addEventListener("keydown", (e) => {
    if (e.target.matches("input, select, textarea")) return;
    if (e.key === "p") setPaused(!CFG.paused);
    if (e.key === "t") setTheme(document.documentElement.dataset.theme === "light" ? "dark" : "light");
    if (e.key === "/") { e.preventDefault(); $("#q")?.focus(); }
  });

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });

  setPaused(localStorage.getItem("kanban.paused") === "1");
  const slide = (location.hash.match(/^#slide-(\d+)/) || [])[1];
  if (slide) setTimeout(() => jumpTo(slide), 60);
  afterPatch();
  applyFilters();
  tickClock();
  setInterval(tickClock, 1000);
  CFG.timer = setInterval(refresh, CFG.ms);
})();
