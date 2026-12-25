import json
import math
import os
import re
import struct
import subprocess
import sys
import time
import wave
from datetime import datetime, timedelta, timezone
from pathlib import Path

import feedparser
import requests

RSS_URL = os.getenv("RSS_URL", "https://feeds.bbci.co.uk/news/world/rss.xml")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip()

IG_ACCESS_TOKEN = os.getenv("IG_ACCESS_TOKEN", "").strip()
IG_USER_ID = os.getenv("IG_USER_ID", "").strip()
REEL_PUBLIC_URL = os.getenv("REEL_PUBLIC_URL", "").strip()

IST = timezone(timedelta(hours=5, minutes=30))

BASE_DIR = Path(__file__).resolve().parent
POSTED_FILE = BASE_DIR / "posted.json"
OUT_POSTER = BASE_DIR / "latest_poster.jpg"
OUT_REEL = BASE_DIR / "latest_reel.mp4"
OUT_CAPTION = BASE_DIR / "latest_caption.txt"
CUSTOM_AUDIO = BASE_DIR / "news_sound.mp3"
TEMP_AUDIO = BASE_DIR / "temp_audio.wav"
TEMP_PHOTO = BASE_DIR / "temp_photo.jpg"
TEMP_HTML = BASE_DIR / "temp_render.html"


def load_posted() -> set[str]:
    if POSTED_FILE.exists():
        try:
            data = json.loads(POSTED_FILE.read_text(encoding="utf-8"))
            if isinstance(data, list):
                return set(str(x) for x in data)
        except Exception:
            pass
    return set()


def save_posted(posted: set[str]) -> None:
    POSTED_FILE.write_text(
        json.dumps(sorted(posted)[-100:], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def extract_image_url(entry) -> str:
    thumbs = entry.get("media_thumbnail") or []
    if thumbs and thumbs[0].get("url"):
        url = thumbs[0]["url"]
        return re.sub(r"/standard/\d+/", "/standard/1024/", url)

    media_content = entry.get("media_content") or []
    for item in media_content:
        if item.get("url"):
            return item["url"]

    enclosures = entry.get("enclosures") or []
    for enc in enclosures:
        href = enc.get("href") or enc.get("url")
        if href:
            return href

    return ""


def fetch_latest_news(posted: set[str]):
    feed = feedparser.parse(RSS_URL)
    for entry in feed.entries:
        item_id = entry.get("id") or entry.get("link") or entry.get("title", "")
        img_url = extract_image_url(entry)
        if item_id and item_id not in posted and img_url:
            return {
                "id": item_id,
                "title": entry.get("title", "").strip(),
                "summary": re.sub(r"<[^>]+>", "", entry.get("summary", "")).strip(),
                "link": entry.get("link", "").strip(),
                "image_url": img_url,
            }
    return None


def download_photo(url: str, dest: Path) -> bool:
    try:
        r = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0 KhabarNexraBot/1.0"},
            timeout=25,
        )
        r.raise_for_status()
        dest.write_bytes(r.content)
        return True
    except Exception as e:
        print(f"Photo download error: {e}")
        return False


def generate_news_json(news: dict) -> dict:
    if not GEMINI_API_KEY:
        raise RuntimeError("GEMINI_API_KEY missing in GitHub Secrets!")

    prompt = f"""You are the Hindi/Hinglish TV-news editor for Instagram page @khabarnexra ("KhabarNexra | हर खबर, सबसे पहले").
Given this breaking World News item:
Title: {news['title']}
Summary: {news['summary']}

Return ONLY valid JSON (no markdown, no backticks, no extra commentary) with these exact keys:
{{
  "badge": "BREAKING NEWS",
  "headline_top": "Short punchy Hindi hook in Devanagari (3-5 words, max 26 chars, e.g. अमेरिका में भारी तबाही!)",
  "headline_main": "Clear bold Hindi headline in Devanagari (6-10 words, max 50 chars)",
  "cards": [
    {{"icon": "⚠️", "title": "2 words Hindi", "sub": "2-3 words Hindi"}},
    {{"icon": "🌍", "title": "2 words Hindi", "sub": "2-3 words Hindi"}},
    {{"icon": "📊", "title": "2 words Hindi", "sub": "2-3 words Hindi"}},
    {{"icon": "🚨", "title": "2 words Hindi", "sub": "2-3 words Hindi"}}
  ],
  "caption": "Punchy Hinglish/Hindi Instagram caption: 1 hook line with 1-2 emojis, 3 short bullet points, 1 Follow @KhabarNexra CTA line, and 6 relevant hashtags. Do NOT use ** markdown asterisks."
}}"""

    endpoint = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent?key={GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.6},
    }

    last_err = None
    for attempt in range(1, 5):
        try:
            resp = requests.post(endpoint, json=payload, timeout=45)
            if resp.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"HTTP {resp.status_code}: {resp.text[:200]}")
            resp.raise_for_status()
            data = resp.json()
            raw_text = data["candidates"][0]["content"]["parts"][0]["text"].strip()
            raw_text = re.sub(r"^```json\s*|\s*```$", "", raw_text, flags=re.I).strip()
            parsed = json.loads(raw_text)
            parsed["caption"] = parsed.get("caption", "").replace("**", "").strip()
            return parsed
        except Exception as e:
            last_err = e
            print(f"Gemini attempt {attempt}/4 failed: {e}")
            if attempt < 4:
                time.sleep(15 * attempt)

    raise RuntimeError(f"Gemini failed after 4 retries: {last_err}")


def build_html(content: dict, photo_path: Path) -> str:
    today_str = datetime.now(IST).strftime("%d %b %Y")
    cards_html = ""
    for c in content.get("cards", [])[:4]:
        icon = str(c.get("icon", "🔥"))
        title = str(c.get("title", "")).replace("<", "&lt;")
        sub = str(c.get("sub", "")).replace("<", "&lt;")
        cards_html += f"""
        <div class="card">
          <div class="card-icon">{icon}</div>
          <div class="card-title">{title}</div>
          <div class="card-sub">{sub}</div>
        </div>"""

    headline_top = str(content.get("headline_top", "")).replace("<", "&lt;")
    headline_main = str(content.get("headline_main", "")).replace("<", "&lt;")
    badge = str(content.get("badge", "BREAKING NEWS")).replace("<", "&lt;")
    photo_uri = photo_path.resolve().as_uri()

    return f"""<!DOCTYPE html>
<html lang="hi">
<head>
<meta charset="UTF-8">
<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+Devanagari:wght@600;700;800;900&family=Montserrat:wght@800;900&display=swap" rel="stylesheet">
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    width: 1080px;
    height: 1920px;
    overflow: hidden;
    font-family: 'Noto Sans Devanagari', 'Montserrat', sans-serif;
    background: #060913;
    color: #fff;
    position: relative;
  }}
  .bg-glow {{
    position: absolute;
    inset: 0;
    background:
      radial-gradient(circle at 20% 15%, rgba(220, 20, 20, 0.35), transparent 45%),
      radial-gradient(circle at 80% 80%, rgba(16, 78, 178, 0.38), transparent 50%),
      linear-gradient(180deg, #070b18 0%, #0d162c 55%, #070a14 100%);
  }}
  .safe-frame {{
    position: relative;
    z-index: 5;
    width: 1080px;
    height: 1920px;
    padding: 165px 88px 280px 64px;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
  }}
  .topbar {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 16px;
  }}
  .breaking-pill {{
    background: linear-gradient(135deg, #e60000 0%, #990000 100%);
    padding: 12px 26px;
    border-radius: 12px;
    font-family: 'Montserrat', sans-serif;
    font-size: 27px;
    font-weight: 900;
    letter-spacing: 1.5px;
    text-transform: uppercase;
    box-shadow: 0 10px 26px rgba(230, 0, 0, 0.55);
    border: 2px solid rgba(255,255,255,0.28);
    white-space: nowrap;
  }}
  .brand-box {{ text-align: right; }}
  .brand-name {{
    font-family: 'Montserrat', sans-serif;
    font-size: 36px;
    font-weight: 900;
    color: #ffffff;
    letter-spacing: -0.5px;
  }}
  .brand-name span {{ color: #ffd400; }}
  .brand-tag {{
    font-size: 19px;
    color: #cbd5e1;
    font-weight: 700;
    margin-top: 2px;
  }}
  .photo-wrap {{
    position: relative;
    height: 610px;
    border-radius: 26px;
    overflow: hidden;
    border: 4px solid rgba(255, 212, 0, 0.7);
    box-shadow: 0 22px 54px rgba(0,0,0,0.7);
  }}
  .photo-wrap img {{
    width: 100%;
    height: 100%;
    object-fit: cover;
    object-position: center;
  }}
  .photo-shade {{
    position: absolute;
    inset: 0;
    background: linear-gradient(180deg, rgba(0,0,0,0.05) 45%, rgba(5,8,18,0.88) 100%);
  }}
  .date-chip {{
    position: absolute;
    top: 20px;
    right: 20px;
    background: rgba(0,0,0,0.75);
    border: 1.5px solid rgba(255,255,255,0.35);
    padding: 8px 20px;
    border-radius: 999px;
    font-family: 'Montserrat', sans-serif;
    font-size: 21px;
    font-weight: 800;
    color: #ffd400;
  }}
  .world-chip {{
    position: absolute;
    bottom: 20px;
    left: 24px;
    background: #ffd400;
    color: #111827;
    padding: 7px 22px;
    border-radius: 8px;
    font-family: 'Montserrat', sans-serif;
    font-size: 22px;
    font-weight: 900;
    letter-spacing: 1.2px;
  }}
  .headline-section {{ text-align: center; }}
  .hl-top {{
    display: inline-block;
    background: #d90429;
    color: #ffffff;
    font-size: 46px;
    font-weight: 900;
    line-height: 1.2;
    padding: 12px 30px;
    border-radius: 14px;
    box-shadow: 0 10px 26px rgba(217, 4, 41, 0.5);
    margin-bottom: 16px;
  }}
  .hl-main {{
    background: #ffd400;
    color: #0b0f19;
    font-size: 40px;
    font-weight: 900;
    line-height: 1.28;
    padding: 16px 24px;
    border-radius: 16px;
    box-shadow: 0 10px 26px rgba(0, 0, 0, 0.45);
  }}
  .cards-grid {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 14px;
  }}
  .card {{
    background: linear-gradient(180deg, rgba(22, 48, 99, 0.94), rgba(10, 22, 50, 0.96));
    border: 2.5px solid #ffd400;
    border-radius: 18px;
    padding: 18px 10px;
    text-align: center;
    box-shadow: 0 10px 22px rgba(0,0,0,0.45);
  }}
  .card-icon {{ font-size: 38px; margin-bottom: 8px; }}
  .card-title {{
    font-size: 23px;
    font-weight: 900;
    color: #ffd400;
    line-height: 1.2;
    margin-bottom: 5px;
  }}
  .card-sub {{
    font-size: 18px;
    font-weight: 700;
    color: #f1f5f9;
    line-height: 1.22;
  }}
  .cta-bar {{
    background: linear-gradient(90deg, #b80000 0%, #e60000 50%, #b80000 100%);
    border: 3px solid #ffd400;
    border-radius: 16px;
    padding: 18px 24px;
    text-align: center;
    font-size: 31px;
    font-weight: 900;
    letter-spacing: 0.3px;
    box-shadow: 0 14px 32px rgba(230, 0, 0, 0.55);
  }}
  .cta-bar span {{ color: #ffd400; }}
</style>
</head>
<body>
  <div class="bg-glow"></div>
  <div class="safe-frame">
    <div class="topbar">
      <div class="breaking-pill">● {badge}</div>
      <div class="brand-box">
        <div class="brand-name">Khabar<span>Nexra</span></div>
        <div class="brand-tag">हर खबर, सबसे पहले</div>
      </div>
    </div>
    <div class="photo-wrap">
      <img src="{photo_uri}" alt="news">
      <div class="photo-shade"></div>
      <div class="date-chip">{today_str}</div>
      <div class="world-chip">WORLD NEWS</div>
    </div>
    <div class="headline-section">
      <div class="hl-top">{headline_top}</div>
      <div class="hl-main">{headline_main}</div>
    </div>
    <div class="cards-grid">
      {cards_html}
    </div>
    <div class="cta-bar">
      📢 पूरी खबर जानने के लिए Follow करें <span>@KhabarNexra</span>
    </div>
  </div>
</body>
</html>"""


def render_poster(html_content: str, out_jpg: Path) -> None:
    from playwright.sync_api import sync_playwright

    TEMP_HTML.write_text(html_content, encoding="utf-8")
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1080, "height": 1920})
        page.goto(TEMP_HTML.resolve().as_uri(), wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(1200)
        page.screenshot(path=str(out_jpg), type="jpeg", quality=92)
        browser.close()


def ensure_breaking_audio() -> Path:
    if CUSTOM_AUDIO.exists():
        return CUSTOM_AUDIO

    sr, dur = 44100, 5.0
    frames = bytearray()
    for i in range(int(sr * dur)):
        t = i / sr
        boom = 0.35 * math.sin(2 * math.pi * (95 - 35 * min(t, 0.8)) * t) * math.exp(-3.5 * t)
        bass = 0.22 * math.sin(2 * math.pi * 110 * t) * (0.55 + 0.45 * math.sin(2 * math.pi * 4 * t))
        tick = 0.14 * math.sin(2 * math.pi * 880 * t) * math.exp(-22 * (t % 0.5))
        sting = 0.16 * math.sin(2 * math.pi * 659.25 * t) * math.exp(-6 * (t % 1.0))
        fade_in = min(t / 0.04, 1.0)
        fade_out = min((dur - t) / 0.55, 1.0)
        val = (boom + bass + tick + sting) * fade_in * fade_out
        sample = max(-32767, min(32767, int(val * 32767)))
        frames.extend(struct.pack("<h", sample))

    with wave.open(str(TEMP_AUDIO), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(frames)
    return TEMP_AUDIO


def build_reel_video(poster_jpg: Path, audio_path: Path, out_mp4: Path) -> None:
    cmd = [
        "ffmpeg",
        "-y",
        "-loop",
        "1",
        "-i",
        str(poster_jpg),
        "-i",
        str(audio_path),
        "-vf",
        "scale=1080:1920,fps=30,format=yuv420p",
        "-c:v",
        "libx264",
        "-preset",
        "medium",
        "-crf",
        "23",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-shortest",
        "-t",
        "5",
        "-movflags",
        "+faststart",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def publish_reel_to_instagram(video_url: str, caption: str) -> None:
    if not (IG_ACCESS_TOKEN and IG_USER_ID and video_url):
        print("Skipping IG publish (IG_ACCESS_TOKEN / IG_USER_ID / REEL_PUBLIC_URL not set yet).")
        return

    print(f"Waiting 25s for public video URL to refresh: {video_url}")
    time.sleep(25)

    create_url = f"https://graph.facebook.com/v21.0/{IG_USER_ID}/media"
    create_resp = requests.post(
        create_url,
        data={
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "access_token": IG_ACCESS_TOKEN,
        },
        timeout=45,
    )
    print("Create Reel response:", create_resp.text)
    create_resp.raise_for_status()
    creation_id = create_resp.json()["id"]

    status_url = f"https://graph.facebook.com/v21.0/{creation_id}"
    for attempt in range(18):
        time.sleep(10)
        st = requests.get(
            status_url,
            params={"fields": "status_code,status", "access_token": IG_ACCESS_TOKEN},
            timeout=30,
        ).json()
        print(f"Status check {attempt + 1}:", st)
        if st.get("status_code") == "FINISHED":
            break
        if st.get("status_code") == "ERROR":
            raise RuntimeError(f"Instagram processing failed: {st}")

    pub_url = f"https://graph.facebook.com/v21.0/{IG_USER_ID}/media_publish"
    pub_resp = requests.post(
        pub_url,
        data={"creation_id": creation_id, "access_token": IG_ACCESS_TOKEN},
        timeout=45,
    )
    print("Publish Reel response:", pub_resp.text)
    pub_resp.raise_for_status()
    print("✅ Reel published successfully to @khabarnexra!")


def main():
    posted = load_posted()
    news = fetch_latest_news(posted)
    if not news:
        print("No new RSS news item with image found.")
        return

    print("Picked news:", news["title"])
    if not download_photo(news["image_url"], TEMP_PHOTO):
        sys.exit(1)

    content = generate_news_json(news)
    html = build_html(content, TEMP_PHOTO)
    render_poster(html, OUT_POSTER)
    audio_path = ensure_breaking_audio()
    build_reel_video(OUT_POSTER, audio_path, OUT_REEL)
    OUT_CAPTION.write_text(content["caption"], encoding="utf-8")

    posted.add(news["id"])
    save_posted(posted)
    print("✅ Built latest_poster.jpg, latest_reel.mp4 (5s stable with audio), and latest_caption.txt!")

    if "--publish" in sys.argv:
        publish_reel_to_instagram(REEL_PUBLIC_URL, content["caption"])


if __name__ == "__main__":
    main()
