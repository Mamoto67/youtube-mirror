"""mirror.py - cek video YouTube baru, unduh, lalu upload ke Twitter/X dan Telegram.

Dijalankan oleh GitHub Actions (liatt .github/workflows/mirror.yml).
Semua "kunci rahasia" dibaca dari environment variable (GitHub Secrets).
"""
import json
import os
import pathlib
import subprocess
import xml.etree.ElementTree as ET

import requests

STATE = pathlib.Path("state.json")
VIDEO = pathlib.Path("video.mp4")
NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "yt": "http://www.youtube.com/xml/schemas/2015",
    "media": "http://search.yahoo.com/mrss/",
}


def load_seen():
    if STATE.exists():
        try:
            return set(json.loads(STATE.read_text()).get("seen", []))
        except Exception:
            pass
    return set()


def save_seen(seen):
    # simpan 50 video terakhir supaya filenya tetap kecil
    STATE.write_text(json.dumps({"seen": sorted(seen)[-50:]}))


def fetch_feed(channel_id):
    """Ambil daftar video terbaru dari RSS YouTube (tanpa API key)."""
    url = f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}"
    r = requests.get(url, timeout=60)
    r.raise_for_status()
    root = ET.fromstring(r.text)

    videos = []
    for entry in root.findall("atom:entry", NS):
        vid = entry.findtext("yt:videoId", default="", namespaces=NS)
        if not vid:
            continue
        link = entry.find("atom:link", NS)
        videos.append({
            "id": vid,
            "title": entry.findtext("atom:title", default="", namespaces=NS),
            "description": entry.findtext(
                "media:group/media:description", default="", namespaces=NS
            ),
            "url": link.get("href") if link is not None else f"https://youtu.be/{vid}",
        })
    return videos


def cookies_path():
    """Kalau Secret YT_COOKIES diisi (isi cookies.txt dalam base64), tulis ke file."""
    raw = (os.environ.get("YT_COOKIES") or "").strip()
    if not raw:
        return None
    p = pathlib.Path("cookies.txt")
    if not p.exists():
        try:
            import base64
            data = base64.b64decode(raw, validate=True)
        except Exception:
            data = raw.encode("utf-8")
        p.write_bytes(data)
    return p


def download(video_id):
    """Unduh video lewat yt-dlp. Coba beberapa 'client' kalau diblokir."""
    if VIDEO.exists():
        VIDEO.unlink()

    url = f"https://youtu.be/{video_id}"
    base = [
        "yt-dlp",
        "-f", "bv*[ext=mp4]+ba[ext=m4a]/b[ext=mp4]/b",
        "--merge-output-format", "mp4",
        "--no-playlist",
        "--js-runtimes", "node",
        "--remote-components", "ejs:github",
        "-o", str(VIDEO),
    ]
    ck = cookies_path()
    if ck:
        base += ["--cookies", str(ck)]
    attempts = [
        [],
        ["--extractor-args", "youtube:player_client=android"],
        ["--extractor-args", "youtube:player_client=ios"],
        ["--extractor-args", "youtube:player_client=tv"],
        ["--extractor-args", "youtube:player_client=mweb"],
        ["--extractor-args", "youtube:player_client=web_embedded"],
        ["--extractor-args", "youtube:player_client=web_safari"],
    ]

    last_error = None
    for extra in attempts:
        try:
            subprocess.run(base + extra + [url], check=True)
            if VIDEO.exists():
                return VIDEO
        except subprocess.CalledProcessError as e:
            last_error = e

    raise RuntimeError("Gagal mengunduh video dari YouTube") from last_error


def compress(video_path, limit_mb=45):
    """Kecilkan video agar muat batas Telegram (50 MB)."""
    src = pathlib.Path(video_path)
    out = src.with_name("video_small.mp4")
    dur = float(subprocess.check_output([
        "ffprobe", "-v", "error", "-sh
        optries", "format=duration",
        "-of", "csv=p=0", str(src)
    ]).decode().strip() or 0)
    if dur <= 0:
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


def post_twitter(title, description, url, video_path):
    keys = [
        "TWITTER_CONSUMER_KEY",
        "TWITTER_CONSUMER_SECRET",
        "TWITTER_ACCESS_TOKEN",
        "TWITTER_ACCESS_SECRET",
    ]
    if not all(os.environ.get(k) for k in keys):
        return False

    import tweepy

    auth = tweepy.OAuth1UserHandler(*[os.environ[k] for k in keys])
    api = tweepy.API(auth)
    media = api.media_upload(filename=str(video_path))

    client = tweepy.Client(
        consumer_key=os.environ["TWITTER_CONSUMER_KEY"],
        consumer_secret=os.environ["TWITTER_CONSUMER_SECRET"],
        access_token=os.environ["TWITTER_ACCESS_TOKEN"],
        access_token_secret=os.environ["TWITTER_ACCESS_SECRET"],
    )
    client.create_tweet(text=f"{title}\n{url}"[:280], media_ids=[media.media_id])
    return True


def post_telegram(title, description, url, video_path):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        return False

    caption = f"{title}\n\n{description}\n\n{url}"[:1024]
    with open(video_path, "rb") as f:
        r = requests.post(
            f"https://api.telegram.org/bot{token}/sendVideo",
            data={"chat_id": chat_id, "caption": caption, "supports_streaming": "true"},
            files={"video": f},
            timeout=900,
        )
    r.raise_for_status()
    return True


def get_channel_id():
    """Ambil Channel ID dari Secret CHANNEL_ID, atau dari file channel_id.txt."""
    cid = (os.environ.get("CHANNEL_ID") or "").strip()
    if not cid:
        p = pathlib.Path("channel_id.txt")
        if p.exists():
            cid = p.read_text(encoding="utf-8").strip()
    if not cid:
        raise SystemExit(
            "CHANNEL_ID belum diisi. Isi file channel_id.txt di repo, "
            "atau tambahkan Secret bernama CHANNEL_ID."
        )
    return cid


def main():
    channel_id = get_channel_id()
    first_run = not STATE.exists()
    seen = load_seen()
    videos = fetch_feed(channel_id)

    if first_run:
        # Pertama kali jalan: jangan unggah video lama, cukup tandai sebagai sudah dilighat.
        save_seen({v["id"] for v in videos})
        print(f"Inisialisasi selesai: {len(videos)} video lama ditandai. Video baru akan didunggah mulai sekarang.")
        return

    test_latest = (os.environ.get("TEST_LATEST") or "").lower() in ("1", "true", "yes")
    if test_latest and videos:
        # Mode uji coba: paksa proses video terbaru walau sudah ditandai.
        fresh = videos[:1]
    else:
        fresh = [v for v in videos if v["id"] not in seen]
    if not fresh:
        print("Tidak ada video baru.")
        return

    # proses dari yang paling lama dulu, supaya urutan di platform benar
    for v in reversed(fresh):
        print(f"Video baru: {v['title']} ({v['id']})")
        vid_path = download(v["id"])
        send_path = vid_path
        if vid_path.stat().st_size > 45 * 1024 * 1024:
            print("Video besar (>45MB), dikecilkan dulu...")
            send_path = compress(vid_path)
            vid_path.unlink(missing_ok=True)

        done = []
        if post_twitter(v["title"], v["description"], v["url"], send_path):
            done.append("Twitter/X")
        if post_telegram(v["title"], v["description"], v["url"], send_path):
            done.append("Telegram")

        send_path.unlink(missing_ok=True)

        if not done:
            print(
                "PERINGATAN: belum ada platform aktif. Isi Secrets dulu "
                "(mis. TWITTER_* atau TELEGRAM_*), video ini akan dicoba lagi nanti."
            )
            return

        print("Terupload ke:", ", ".join(done))
        seen.add(v["id"])
        save_seen(seen)


if __name__ == "__main__":
    main()
