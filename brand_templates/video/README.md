# Short-video caption templates

Use `en.ass`, `it.ass` or `ta.ass` for an English, Italian or Tamil clip. The
templates are designed for a 1080 by 1920 vertical canvas, with room below and
to the right of the captions for platform controls.

1. Copy the language template into your edit folder and name it `captions.ass`.
2. Replace the sample dialogue and times with the approved transcript and
   timings for the real clip. Keep cues short and preview longer lines for wraps.
3. Install Noto Sans and Noto Sans Tamil, or set the style to a brand font with
   coverage for the chosen script. Use an FFmpeg build with the `ass` filter.
4. Save the real clip as `clip.mp4` in the same folder and render:

```sh
ffmpeg -i clip.mp4 -vf "scale=1080:1920:force_original_aspect_ratio=decrease,pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,ass=captions.ass" -c:v libx264 -pix_fmt yuv420p -c:a aac -movflags +faststart clip-captioned.mp4
```

Preview the whole clip at phone size, including caption breaks and placement.
The template sample timings span 12 seconds. Match them to the speech before
exporting. Use the resulting MP4 through the regular media review flow.

For an editor or upload flow that accepts sidecar subtitles, use the matching
`.srt` file instead. It carries the same sample cues, without the ASS styling.
