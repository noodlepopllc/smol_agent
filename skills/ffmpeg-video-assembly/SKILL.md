---
name: ffmpeg-video-assembly
description: Render Ken Burns clips from still images, mux variable-length Ignite slides (>=15s matched to audio duration) with a freeze-frame on the final frame, and concatenate the final MP4 using run_ffmpeg.
---

# Recipes

Always call `load_skill("ffmpeg-video-assembly")` first. Every slide output MUST be 1280x720, 16 fps, `yuv420p`, and 44.1kHz stereo AAC.
FFmpeg runs from the project root and every file argument is routed into the artifact directory, so a bare name like
`slide_03.mp4` means `run/slide_03.mp4` and `assets/bg_dark.png` means `run/assets/bg_dark.png` — write either form,
never `../` and never an absolute path. In a Matplotlib script there is no rewriting, so save to the `run/`-prefixed
path given in your prompt.

Start every slide with `get_slide_card(slide_num)`: it carries the narration, the on-image wording, the cue times and
the approved asset paths, and it tells you which of those files already exist so nothing is rendered twice. After each
recipe succeeds, write the board with `update_slide_card` — `audio_ready` with `audio_file`+`cues_json`, `rendered`
with `video_file`, `qa_review` with `qa_notes` — so the dashboard and a resumed run can see the slide move.

1. **Timing (Measure, Never Guess):**
   - Call `get_speech_timing("AUD.wav")` right after `text_to_speech`. It returns `speech_end`, `words_per_second`, and
     `fits_window`. If `fits_window` is true the audio is final — take `speech_end` from it, do not re-synthesize.
   - `TARGET_DUR = max(15.0, round(speech_end + 0.6, 2))`. A narration of 11-13s is normal: the remaining time is
     **silent hold**, and `apad` in the mux recipe fills it. Never stretch, trim, or silence-strip the WAV to hit 15.0s.
   - **Never `atempo`, `asetrate`, or silence removal on narration.** If `fits_window` is false, the script is too long:
     rewrite it with fewer words and synthesize once more.
   - For a slide with on-screen lines, call `get_speech_timing("AUD.wav", phrases_json='["line one", "line two"]')` and
     hand `chart_artist` the `cues` map so each line appears when it is spoken: `cue_frame = int(round(cue_sec * 16))`.
     Cues are accurate to about ±0.1s (`small` and `large-v3` word starts agree to a median of 0.08s), which is
     1-2 frames at 16fps — never chase finer precision than that.
   - The `words` array doubles as a transcript check: read it against the slide's narration from
     `get_slide_card(slide_num)`.
     If the spoken words differ from the script, the take is wrong — fix the script or the take, do not ship it,
     because on-image text and captions are required to quote what is actually said.

2. **Ken Burns Stilled Image to `TARGET_DUR` Clip (JPG or alpha PNG):**
   - Use this recipe for every non-chart visual (concepts, metaphors, scene/establishing shots); all motion in stills comes from Ken Burns since no video footage is generated.
   - Compute `FRAMES = int(round(TARGET_DUR * 16))`.
   - Escape single/double quotes inside `TITLE`. `TITLE` is the slide title only — the words the narrator is saying belong *inside* the artwork, so never duplicate them here.
   - Call `run_ffmpeg` with (the `color` plate sits behind the image, which is what makes an alpha PNG encodable and keeps cutouts on the deck background; opaque JPGs are unaffected):
     `["-f", "lavfi", "-i", "color=c=0x0B1020:s=2560x1440:r=1:d=1", "-i", "IN.png", "-filter_complex", "[1:v]scale=2560:1440:flags=lanczos:force_original_aspect_ratio=increase,crop=2560:1440,format=rgba[fg];[0:v][fg]overlay=0:0:format=auto,format=rgb24,zoompan=z='min(zoom+0.0008,1.12)':d=FRAMES:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=2560x1440:fps=16,scale=1280:720:flags=lanczos,drawbox=x=0:y=ih-84:w=iw:h=84:color=#0B1020@0.78:t=fill,drawtext=fontfile=run/fonts/caption.ttf:text='TITLE':fontcolor=#F2F5FA:fontsize=28:x=36:y=h-56", "-c:v", "libx264", "-pix_fmt", "yuv420p", "OUT.mp4"]`
   - **Render the zoom at double size and downscale — never `zoompan` straight to `1280x720`.** `zoompan` rounds its crop origin to whole *input* pixels, so on a 1600x900 plate the framing jumps by up to a full plate pixel per frame: a visible side-to-side vibration on every Ken Burns shot, and it gets worse the further the pan travels. Working at 2560x1440 and downsampling to 1280x720 with lanczos makes each rounding step half a display pixel. Measured as frame-to-frame centroid acceleration (noise floor 0.010 px): 0.67 px with the old 1600x900→720 render, **0.17 px** with this one. `scale=eval=frame` + `crop` does *not* fix it (0.67 px), and supersampling without the final lanczos downscale does not either.
   - **Give `drawtext` a `fontfile`: `run/fonts/caption.ttf`.** Without one it tries fontconfig, which is absent on Windows, and the whole FFmpeg process dies with an access violation (`0xC0000005`) instead of a clean error — the slide just never appears. `run_ffmpeg` copies the system font to that path and rewrites any `fontfile=` it is given, so never write a drive-letter path here: it needs an escaped colon, and one backslash too many through the JSON layer (`C\\\\:` where FFmpeg wanted `C\:`) fails the filter parser with *"No option name near '/Windows/Fonts/arial.ttf:text=...'"*. Keep `drawbox`/`drawtext` *after* the final downscale so text stays crisp instead of being resampled.
   - Never hand alpha to libx264 directly: the `overlay` + `format=rgb24` pair must flatten it first, and `zoompan` must come *after* it so it receives a single frame (otherwise `d=FRAMES` multiplies per frame and the clip explodes).

3. **Mux Visual + Audio to Exact `TARGET_DUR` Slide:**
   - **Freeze on Final Frame (use for all charts and Ken Burns clips):**
     `tpad=stop_mode=clone:stop_duration=TARGET_DUR` holds the final frame until `TARGET_DUR` so shorter visuals (such as a 15s chart when audio runs 17s) never cut off early.
     `["-i", "VIS.mp4", "-i", "AUD.wav", "-map", "0:v:0", "-map", "1:a:0", "-vf", "scale=1280:720:flags=lanczos:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=16,tpad=stop_mode=clone:stop_duration=TARGET_DUR", "-af", "apad=whole_dur=TARGET_DUR,aresample=44100", "-t", "TARGET_DUR", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", "SLIDE_MUXED.mp4"]`

4. **Concatenate All 20 Muxed Slides into Final Talk:**
   - Call `write_workspace_file("_mux_tmp/concat.txt", ...)` containing `file 'slide_01_muxed.mp4'` through `file 'slide_20_muxed.mp4'` (all saved inside `_mux_tmp/`).
   - Call `run_ffmpeg` with:
     `["-f", "concat", "-safe", "0", "-i", "_mux_tmp/concat.txt", "-c", "copy", "-movflags", "+faststart", "lightning_talk.mp4"]`
- **Do Not Probe Videos For Audio:** Raw slide visuals (`slide_XX.mp4`) are always silent. Never run `ffmpeg -i slide_XX.mp4 -map 0:a -f null -` to test for audio streams; ask `get_media_info("slide_XX.mp4")` for the stream layout, or take the duration from `get_audio_duration("slide_XX.wav")` and proceed straight to muxing. If you really want a WAV of a slide's audio for a listen check, add `-vn`: a WAV cannot carry a video stream, and without it FFmpeg fails with *"Default encoder for format wav (codec none)"* even though the source plays fine.

