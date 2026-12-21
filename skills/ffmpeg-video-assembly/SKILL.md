---
name: ffmpeg-video-assembly
description: Render Ken Burns clips, mux variable-length Ignite slides (>=15s matched to audio duration) with freeze-frame or ping-pong B-roll, and concatenate the final MP4 using run_ffmpeg.
---

# Recipes

Always call `load_skill("ffmpeg-video-assembly")` first. Every slide output MUST be 1280x720, 16 fps, `yuv420p`, and 44.1kHz stereo AAC.

1. **Audio-Matched Slide Duration (Never Clip Speech):**
   - Call `get_audio_duration("AUD.wav")` to get `dur` in seconds.
   - Compute `TARGET_DUR = max(15.0, round(dur + 0.6, 2))` (at least 15.0s, or 0.6s longer than the narration so no word is ever cut off).

2. **Ken Burns Static Image to `TARGET_DUR` Clip:**
   - Compute `FRAMES = int(round(TARGET_DUR * 16))`.
   - Escape colons (`\:`) and strip single/double quotes inside `TITLE`.
   - Call `run_ffmpeg` with:
     `["-i", "IN.jpg", "-vf", "scale=1600:900:force_original_aspect_ratio=increase,crop=1600:900,zoompan=z='min(zoom+0.0008,1.12)':d=FRAMES:x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':s=1280x720:fps=16,drawbox=x=0:y=ih-84:w=iw:h=84:color=#0B1020@0.78:t=fill,drawtext=text='TITLE':fontcolor=#F2F5FA:fontsize=28:x=36:y=h-56", "-c:v", "libx264", "-pix_fmt", "yuv420p", "OUT.mp4"]`

3. **Mux Visual + Audio to Exact `TARGET_DUR` Slide:**
   - **Standard / Freeze on Final Frame (use for all charts, Ken Burns clips, and directional B-roll):**
     `tpad=stop_mode=clone:stop_duration=TARGET_DUR` holds the final video frame until `TARGET_DUR` so shorter clips (such as 5s Wan2.1 B-roll or 15s charts when audio is 17s) never cut off early.
     `["-i", "VIS.mp4", "-i", "AUD.wav", "-map", "0:v:0", "-map", "1:a:0", "-vf", "scale=1280:720:flags=lanczos:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=16,tpad=stop_mode=clone:stop_duration=TARGET_DUR", "-af", "apad=whole_dur=TARGET_DUR,aresample=44100", "-t", "TARGET_DUR", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", "SLIDE_MUXED.mp4"]`
   - **Ping-Pong Loop (optional for ambient/atmospheric ~5s B-roll):**
     `["-i", "BROLL.mp4", "-i", "AUD.wav", "-filter_complex", "[0:v]scale=1280:720:flags=lanczos:force_original_aspect_ratio=decrease,pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=16,split=4[f1][r1_in][f2][r2_in];[r1_in]reverse,trim=start_frame=1[rev1];[f2]trim=start_frame=1[f2_t];[r2_in]reverse,trim=start_frame=1[rev2];[f1][rev1][f2_t][rev2]concat=n=4:v=1:a=0[v]", "-map", "[v]", "-map", "1:a:0", "-af", "apad=whole_dur=TARGET_DUR,aresample=44100", "-t", "TARGET_DUR", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2", "SLIDE_MUXED.mp4"]`

4. **Concatenate All 20 Muxed Slides into Final Talk:**
   - Call `write_workspace_file("_mux_tmp/concat.txt", ...)` containing `file 'slide_01_muxed.mp4'` through `file 'slide_20_muxed.mp4'` (all saved inside `_mux_tmp/`).
   - Call `run_ffmpeg` with:
     `["-f", "concat", "-safe", "0", "-i", "_mux_tmp/concat.txt", "-c", "copy", "-movflags", "+faststart", "lightning_talk.mp4"]`
- **Do Not Probe Videos for Audio:** Raw slide visuals (`slide_XX.mp4`) are always silent. Never run `ffmpeg -i slide_XX.mp4 -map 0:a -f null -` to test for audio streams; only check `.wav` duration via `get_audio_duration("slide_XX.wav")` and proceed straight to muxing.

