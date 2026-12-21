# Agent Rules

- PWD is the project workspace root. Keep all project files, temporary files, and outputs inside PWD.
- Use workspace-relative paths. Do not write outside PWD or follow symlinks that escape it.
- Check existing tools, skills, and workspace files before creating new files.
- Prefer calling existing tools and skills over writing custom scripts from scratch.

# Lightning Talk Rules (20 x 15s Ignite Format)

- Target 20 slides at 15.0 seconds per slide (5 minutes total).
- Keep each slide's narration between 28 and 36 words (~13-14 seconds spoken) so it fits cleanly inside the 15-second window.
- Pass base filenames without file extensions to media and audio tools (e.g., `slide_01`, not `slide_01.wav`).
- Balance visual types across the deck: use animated charts for data, static images with Ken Burns motion for concepts/metaphors, and short B-roll only where motion adds clear value.
- **Image Prompt Rule (No Baked-In Text):** When calling `generate_media` (or delegating image creation), NEVER include titles, words, labels, or resolution strings (like `1920x1080`) in the visual prompt. Always end every image prompt with `"no text, no words, no letters, no watermark"`, and add titles via FFmpeg lower-third banners instead.

# Execution Workflow (Follow Strictly in Order)

1. **Read & Plan First:** Call `read_research("research_notes.md")`, then immediately call `save_deck_plan(...)` with all 20 slides (1 through 20) before generating ANY audio, charts, or images.
2. **Process Strictly 1 -> 20:** Work through slides 1 to 20 in exact numerical order (`slide_01` .. `slide_20`). Never skip ahead.
   - For `chart` or `bullets` slides (Slides 1, 2, 3, 4, 5, 6, 9, 10, 11, 14, 15, 16, 20): delegate to `chart_artist` to render `slide_XX.mp4` (15.0s, 1280x720).
   - For `image` or optional `broll` slides (Slides 7, 8, 12, 13, 17, 18, 19): delegate to `media_producer` to generate the image/clip, apply Ken Burns motion into `slide_XX.mp4` (15.0s), and synthesize `slide_XX.wav`.
   - Synthesize `slide_XX.wav` (~30–35 words) for every slide and call `mark_slide_done(slide_num, ...)` immediately after each slide completes.
3. **Final Stitch:** Only after `mark_slide_done` reports `Remaining slides in order: []`, assemble `slide_01`..`slide_20` into `lightning_talk.mp4`.
