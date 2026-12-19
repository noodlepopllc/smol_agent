---
name: infographic-video-builder
description: Render an animated Matplotlib infographic MP4 (832x480, 16 fps) for a given dataset and duration.
---

# Rules
1. **Timing:** `total_frames = math.ceil(duration_sec * 16)` (`fps=16`). Ease animation over first 85% of frames; hold final 15%.
2. **Canvas & Typography (`832x480`):** Call `matplotlib.use("Agg")` BEFORE importing `matplotlib.pyplot`. Use `figsize=(8.32, 4.80), dpi=100` (exact `832x480`). Keep font sizes compact for 480p: `fig.suptitle(..., fontsize=15, fontweight="bold")`, `ax.set_title(..., loc="left", fontsize=11)`, axis ticks `fontsize=9`, direct data labels `fontsize=9`. Use `fig.subplots_adjust(left=0.12, right=0.94, top=0.78, bottom=0.14)` so titles and labels never clip.
3. **Style:** Pick chart type to fit data (line/area for time series, horizontal bars for rankings, scatter for correlation). Use `#0F172A` figure and axes background, `#F8FAFC` headline, `#94A3B8` subtitle, `#38BDF8`/`#F59E0B` accents, direct data labels, hidden top/right spines. Never call `plt.show()`, always `plt.close(fig)`.
4. **Export:** Save directly with `matplotlib.animation.FFMpegWriter(fps=16, codec="libx264", extra_args=["-pix_fmt", "yuv420p"])` via `anim.save(output_path, writer=writer)` and pass `output_path` to `final_answer()`.
5. **Return:** Call `final_answer(output_path)` as a function call at the very end. NEVER assign `final_answer = ...` or name any variable `final_answer`.
