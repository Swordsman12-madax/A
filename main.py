#!/usr/bin/env python3
"""
Daily AI Video Pipeline — GitHub Actions
Generates a video, then posts to Instagram, YouTube, TikTok, Facebook Page.
Each platform is isolated: one failure does not stop the others.
"""
import os, sys, time, json, base64, subprocess, traceback
from pathlib import Path
import requests

# ─────────────────────────────────────────────
# CONFIG — reads from GitHub Secrets (env vars)
# ─────────────────────────────────────────────
GRAPH_VERSION = os.getenv("GRAPH_VERSION", "v25.0")
IG_USER_ID    = os.getenv("IG_USER_ID")
IG_TOKEN      = os.getenv("IG_ACCESS_TOKEN")
FB_PAGE_ID    = os.getenv("FB_PAGE_ID")
FB_TOKEN      = os.getenv("FB_PAGE_ACCESS_TOKEN")
TT_CLIENT_KEY = os.getenv("TIKTOK_CLIENT_KEY")
TT_CLIENT_SECRET = os.getenv("TIKTOK_CLIENT_SECRET")
TT_REFRESH    = os.getenv("TIKTOK_REFRESH_TOKEN")
YT_TOKEN_B64  = os.getenv("YOUTUBE_TOKEN_B64")  # token.json base64-encoded
OUT_DIR       = Path("output")
OUT_DIR.mkdir(exist_ok=True)
VIDEO_PATH    = OUT_DIR / "daily.mp4"
CAPTION       = "Your daily AI-generated short. #shorts #reels #fyp"


# ─────────────────────────────────────────────
# STEP 0 — GENERATE VIDEO (replace this stub)
# ─────────────────────────────────────────────
def generate_video() -> Path:
    """
    Replace this function with your real generation logic.
    For now it creates a 3-second placeholder so you can test posting.
    TikTok requires min 3s duration.
    """
    subprocess.run([
        "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:d=3",
        "-vf", "drawtext=text='Daily AI':fontsize=72:fontcolor=white:x=(w-text_w)/2:y=(h-text_h)/2",
        "-c:v", "libx264", "-pix_fmt", "yuv420p", str(VIDEO_PATH)
    ], check=True, capture_output=True)
    return VIDEO_PATH


# ─────────────────────────────────────────────
# PLATFORM 1 — INSTAGRAM REELS
# Requires: IG professional account, long-lived token (60 days)
# 3-step container dance: create → poll → publish
# ─────────────────────────────────────────────
def post_instagram(video_path: Path) -> None:
    if not IG_TOKEN or not IG_USER_ID:
        raise RuntimeError("Missing IG_TOKEN or IG_USER_ID")

    # NOTE: video_url must be a PUBLIC HTTPS URL.
    # GitHub Actions cannot serve files. You need an upload step here:
    #   upload to S3 / Cloudflare R2 / any public host and get a URL.
    # For testing, replace with a publicly reachable sample URL.
    video_url = os.getenv("PUBLIC_VIDEO_URL")
    if not video_url:
        raise RuntimeError(
            "Instagram requires a public video_url. "
            "Set PUBLIC_VIDEO_URL env var or add an upload-to-S3 step."
        )

    base = f"https://graph.facebook.com/{GRAPH_VERSION}/{IG_USER_ID}"

    # Step 1 — create container
    r = requests.post(f"{base}/media", data={
        "media_type": "REELS",
        "video_url": video_url,
        "caption": CAPTION,
        "share_to_feed": "true",
        "access_token": IG_TOKEN,
    }, timeout=60)
    r.raise_for_status()
    container_id = r.json()["id"]

    # Step 2 — poll status (Meta: ~1/min, 5-min ceiling)
    for attempt in range(10):
        time.sleep(30)
        st = requests.get(
            f"https://graph.facebook.com/{GRAPH_VERSION}/{container_id}",
            params={"fields": "status_code", "access_token": IG_TOKEN},
            timeout=30,
        ).json().get("status_code")

        if st == "FINISHED":
            break
        if st in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"IG container {container_id} -> {st}")
    else:
        raise TimeoutError(f"IG container {container_id} never FINISHED")

    # Step 3 — publish
    pub = requests.post(f"{base}/media_publish", data={
        "creation_id": container_id,
        "access_token": IG_TOKEN,
    }, timeout=60)
    pub.raise_for_status()
    print(f"[IG] Published: {pub.json()['id']}")


# ─────────────────────────────────────────────
# PLATFORM 2 — YOUTUBE (Shorts)
# Requires: google-api-python-client, token.json stored as base64 secret
# ─────────────────────────────────────────────
def post_youtube(video_path: Path) -> None:
    if not YT_TOKEN_B64:
        raise RuntimeError("Missing YOUTUBE_TOKEN_B64")

    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaFileUpload
    from google.auth.transport.requests import Request

    token_path = OUT_DIR / "token.json"
    token_path.write_bytes(base64.b64decode(YT_TOKEN_B64))

    creds = Credentials.from_authorized_user_file(str(token_path))
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())

    yt = build("youtube", "v3", credentials=creds)

    body = {
        "snippet": {
            "title": "Daily AI Short",
            "description": CAPTION,
            "tags": ["shorts", "ai"],
            "categoryId": "22",
        },
        "status": {"privacyStatus": "public"},
    }
    media = MediaFileUpload(
        str(video_path), mimetype="video/mp4",
        chunksize=1024 * 1024 * 5, resumable=True,
    )
    req = yt.videos().insert(part="snippet,status", body=body, media_body=media)

    response = None
    while response is None:
        status, response = req.next_chunk()
    print(f"[YT] Uploaded: {response['id']}")


# ─────────────────────────────────────────────
# PLATFORM 3 — TIKTOK
# Requires: TikTok app with video.upload + video.publish scopes
# CRITICAL: access token expires every 24h — refresh on EVERY run
# ─────────────────────────────────────────────
def refresh_tiktok_token() -> str:
    if not TT_REFRESH:
        raise RuntimeError("Missing TIKTOK_REFRESH_TOKEN")
    r = requests.post(
        "https://open.tiktokapis.com/v2/oauth/token/",
        data={
            "client_key": TT_CLIENT_KEY,
            "client_secret": TT_CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": TT_REFRESH,
        },
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    r.raise_for_status()
    data = r.json()
    print("[TikTok] Token refreshed.")
    # IMPORTANT: TikTok rotates the refresh token. Save the new one
    # or the next run will fail. For GitHub Actions, you must persist
    # this (e.g., commit to a private repo or use a secrets API).
    new_refresh = data.get("refresh_token", TT_REFRESH)
    # TODO: persist new_refresh somewhere durable
    return data["access_token"]


def post_tiktok(video_path: Path) -> None:
    access = refresh_tiktok_token()

    # TikTok API expects a URL or chunked file upload.
    # Simplest path: get a public URL (same upload step as IG).
    video_url = os.getenv("PUBLIC_VIDEO_URL")
    if not video_url:
        raise RuntimeError("TikTok requires PUBLIC_VIDEO_URL (or chunked file upload).")

    payload = {
        "source_info": {"source": "PULL_FROM_URL", "video_url": video_url},
        "post_info": {
            "title": CAPTION[:2200],
            "privacy_level": "PUBLIC_TO_EVERYONE",
            "disable_comment": False,
        },
    }
    r = requests.post(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        json=payload,
        headers={"Authorization": f"Bearer {access}"},
        timeout=60,
    )
    r.raise_for_status()
    print(f"[TikTok] Response: {r.json()}")


# ─────────────────────────────────────────────
# PLATFORM 4 — FACEBOOK PAGE (video)
# CRITICAL: must use Page Access Token, NOT User Access Token
# Endpoint: POST /{page_id}/videos on graph-video.facebook.com
# ─────────────────────────────────────────────
def post_facebook(video_path: Path) -> None:
    if not FB_TOKEN or not FB_PAGE_ID:
        raise RuntimeError("Missing FB_PAGE_ACCESS_TOKEN or FB_PAGE_ID")

    with open(video_path, "rb") as f:
        r = requests.post(
            f"https://graph-video.facebook.com/{GRAPH_VERSION}/{FB_PAGE_ID}/videos",
            data={
                "access_token": FB_TOKEN,
                "description": CAPTION,
                "title": "Daily AI Short",
            },
            files={"source": ("daily.mp4", f, "video/mp4")},
            timeout=180,
        )
    r.raise_for_status()
    print(f"[FB] Uploaded: {r.json().get('id')}")


# ─────────────────────────────────────────────
# RUN ALL — isolated failures
# ─────────────────────────────────────────────
def main():
    video = generate_video()
    print(f"Video ready: {video} ({video.stat().st_size} bytes)")

    results = {}
    for name, fn in [
        ("instagram", post_instagram),
        ("youtube",   post_youtube),
        ("tiktok",    post_tiktok),
        ("facebook",  post_facebook),
    ]:
        try:
            fn(video)
            results[name] = "OK"
        except Exception as e:
            results[name] = f"FAIL: {e}"
            traceback.print_exc()

    print("\n=== RESULTS ===")
    for k, v in results.items():
        print(f"{k:12s} : {v}")

    if any("FAIL" in v for v in results.values()):
        sys.exit(1)  # mark the GitHub Action as failed


if __name__ == "__main__":
    main()
