"""run_mirror.py - pembungkus: kecilkan video >45MB sebelum dikirim ke Telegram."""
import pathlib
import subprocess

import mirror


def compress(src, limit_mb=45):
    src = pathlib.Path(src)
    out = src.with_name("video_small.mp4")
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(src)],
        capture_output=True, text=True,
    )
    try:
        dur = float(proc.stdout.strip())
    except Exception:
        dur = 60.0
    kbps = max(120, int(limit_mb * 8 * 1024 / dur * 0.92) - 64)
    subprocess.run([
        "ffmpeg", "-y", "-i", str(src),
        "-vf", "scale=-2:480",
        "-c:v", "libx264", "-preset", "veryfast",
        "-b:v", f"{kbps}k", "-maxrate", f"{int(kbps * 1.3)}k",
        "-bufsize", f"{int(kbps * 2)}k",
        "-c:a", "aac", "-b:a", "64k",
        "-movflags", "+faststart",
        str(out),
    ], check=True)
    return out


_orig_telegram = mirror.post_telegram


def patched(title, description, url, video_path):
    p = pathlib.Path(video_path)
    if p.stat().st_size > 45 * 1024 * 1024:
        print("Video besar (>45MB), dikecilkan dulu...")
        p = compress(p)
    return _orig_telegram(title, description, url, p)


mirror.post_telegram = patched
mirror.main()
