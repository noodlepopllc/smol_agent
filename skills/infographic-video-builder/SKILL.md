---
name: infographic-video-builder
description: Render an animated 1280x720, 16 fps Matplotlib chart or bullet/stat card MP4 for a given duration, compositing generated PNG icons/backdrops and drawing every word of chart text.
---

# Rules

1. **Timing (Use Cue Times When You Get Them):** `total_frames = math.ceil(duration_sec * 16)` (`fps=16`, `240` frames for `15.0s`). If the prompt contains a `CUES` map of on-screen lines to seconds, reveal each line at `int(round(cue_sec * 16))` so text lands on the spoken word; animate whatever has no cue over the first 75% of frames and hold the completed slide static for the final 25%.
2. **Canvas & Dark Theme (Mandatory):** Call `matplotlib.use("Agg")` BEFORE importing `matplotlib.pyplot`. Always use `figsize=(12.8, 7.2), dpi=100` (`1280x720`). Explicitly set BOTH `fig.patch.set_facecolor("#0B1020")` and `ax.set_facecolor("#0B1020")` so no slide ever renders with a white background.
3. **Mode A — Data Charts:** Pick chart type to fit data (line/area for time series, horizontal bars for rankings, timeline for milestones). Style with `#F2F5FA` headline, `#8FA0C4` subtitle, `#38BDF8` / `#FF6B6B` / `#FFD166` accents, direct data labels, hidden top/right spines, and `fig.subplots_adjust(left=0.10, right=0.93, top=0.80, bottom=0.14)`.
4. **Bar Chart Visibility Check:** When animating vertical or horizontal bars, set `ax.set_ylim(...)` / `ax.set_xlim(...)` BEFORE `FuncAnimation`, update bars via `bar.set_height(val)` or `bar.set_width(val)` inside `update(frame)`, and ensure `frame == total_frames - 1` sets every bar to 100% of its target value.
5. **Mode B — Bullet & Stat Cards (Non-Chart Slides):** Hide axes (`ax.axis("off")`, `ax.set_xlim(0, 1)`, `ax.set_ylim(0, 1)`). Wrap every bullet string with `textwrap.fill(text, width=64)` so text NEVER overflows the right edge. Render a bold headline at `(0.06, 0.88)` (`fontsize=26`), subtitle at `(0.06, 0.79)` (`fontsize=16`), and up to 4 staggered bullets starting at `y=0.65` spaced by `0.14` (`fontsize=17`).
6. **Generated Art (icons, illustrations, backdrops):** Load every PNG named in your prompt with `matplotlib.image.imread(path)`—NEVER `open()`. RGBA loads as a float RGBA array, so `imshow` composites the transparency for free. Put the art BEHIND the data and never let it fight the numbers:
   ```python
   import matplotlib.image as mpimg
   bg = mpimg.imread("assets/slide_09_backdrop.png")          # 1280x720 SenseNova backdrop
   ax_bg = fig.add_axes([0, 0, 1, 1], zorder=0); ax_bg.axis("off")
   ax_bg.imshow(bg, extent=(0, 1, 1, 1), aspect="auto")
   ax_bg.axhspan(0, 1, color="#0B1020", alpha=0.62, zorder=1)  # scrim: NEVER skip it
   ```
   Icons/cutouts (alpha PNGs) go in their own inset axes, e.g. `fig.add_axes([0.055, 0.70, 0.075, 0.115], zorder=3)` then `ax_ic.imshow(mpimg.imread("assets/icon_latency.png"))` with `ax_ic.axis("off")`. Hold the z-order ladder: backdrop 0, scrim 1, icons 3, data 4, text 5. If a named asset is missing or unreadable, render the slide without art—never fail it.
7. **You Own All Text (Including The Narration Line):** Chart copy is never baked into a generated image; you draw it. Headline and subtitle per Rule 3, plus one caption line quoting what the narrator is saying on this slide: `ax.text(0.06, 0.055, textwrap.fill(NARRATION_LINE, width=100), transform=ax.transAxes, fontsize=14, color="#8FA0C4", style="italic", zorder=5)` using the `NARRATION_LINE` given in your prompt (6-12 words lifted from the slide's narration). Artwork must contribute zero letters.
8. **Sandbox Rule (No Filesystem):** This is a restricted interpreter, not a shell. `open()`, `__import__()`, `import os`, `import pathlib` and `from pathlib import Path` all raise `InterpreterError` — there is no `os.path`, no `Path.exists`, no `getcwd`, and a retry never helps. Authorized imports are exactly: `math`, `numpy`, `matplotlib`, `PIL`, `json`, `textwrap`. Work only from the data and paths in your prompt; read images with `matplotlib.image.imread` (wrap it in `try/except` and drop the art if it raises); export solely via `anim.save(output_path, writer=writer)`. When you need a fact about a file — does it exist, how long is it, what are its dimensions — call `get_media_info(path)`, never sniff bytes with `numpy.fromfile` or guess from a filename.
9. **Export & Return:** Save with `matplotlib.animation.FFMpegWriter(fps=16, codec="libx264", extra_args=["-pix_fmt", "yuv420p"])` via `anim.save(output_path, writer=writer)` and `plt.close(fig)`. Use `output_path` exactly as your prompt gives it, `run/` prefix included — this sandbox does not rewrite paths, so a bare `slide_01.mp4` would land in the project root. Call `final_answer(output_path)` as a function—NEVER assign `final_answer = ...`.
