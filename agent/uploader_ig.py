"""Step 4b — Publish a Reel via the official Instagram API (no browser automation, no ToS risk).

Instagram's API cannot accept a file upload; it fetches the video from a PUBLIC URL.
So we first push the .mp4 to a free S3-compatible bucket (Backblaze B2 10 GB free, or
Cloudflare R2 10 GB free, or Supabase Storage), publish, then delete the object.

Supports both API flavours via IG_GRAPH_BASE:
  https://graph.instagram.com   (Instagram API with Instagram Login — recommended, no Facebook Page needed)
  https://graph.facebook.com    (Instagram Graph API via a linked Facebook Page)
Limits: 25 API-published posts per 24h, 100 calls/hour per user — far above our 3/day.
"""
from __future__ import annotations

import time

import requests

from .storage import PublicStorage
from .utils import env, get_logger

log = get_logger("instagram")
API_VERSION = "v21.0"


def _base() -> str:
    return env("IG_GRAPH_BASE", "https://graph.instagram.com").rstrip("/") + f"/{API_VERSION}"


def build_caption(script: dict, cfg: dict) -> str:
    tags = " ".join(f"#{h}" for h in script.get("hashtags", [])[:8])
    cap = f"{script['title']}\n\n{script['description']}\n\n{tags}"
    footer = cfg["publish"]["instagram"].get("caption_footer", "")
    return (cap + ("\n\n" + footer if footer else ""))[:2200]


def upload(video: dict, script: dict, cfg: dict, public_url: str | None = None) -> dict:
    token = env("IG_ACCESS_TOKEN", required=True)
    ig_user = env("IG_USER_ID", required=True)
    icfg = cfg["publish"]["instagram"]

    if video["height"] <= video["width"]:
        log.warning("Instagram Reels want 9:16. Uploading a 16:9 video — IG will letterbox it.")

    storage = None
    if public_url is None:  # standalone use; the orchestrator normally passes a shared URL
        storage = PublicStorage()
        public_url = storage.upload(video["path"])
        log.info("Temporary public URL ready")

    try:
        # 1) create media container
        r = requests.post(f"{_base()}/{ig_user}/media", data={
            "media_type": "REELS", "video_url": public_url, "caption": build_caption(script, cfg),
            "share_to_feed": "true" if icfg.get("share_to_feed", True) else "false", "access_token": token,
        }, timeout=60)
        _raise_for_ig(r)
        container = r.json()["id"]

        # 2) wait for Instagram to download + process the video
        for _ in range(40):  # up to ~10 minutes
            s = requests.get(f"{_base()}/{container}", params={"fields": "status_code,status", "access_token": token}, timeout=30)
            _raise_for_ig(s)
            code = s.json().get("status_code")
            if code == "FINISHED":
                break
            if code == "ERROR":
                raise RuntimeError(f"Instagram rejected the video: {s.json().get('status')}")
            time.sleep(15)
        else:
            raise RuntimeError("Instagram processing timed out")

        # 3) publish
        p = requests.post(f"{_base()}/{ig_user}/media_publish", data={"creation_id": container, "access_token": token}, timeout=60)
        _raise_for_ig(p)
        media_id = p.json()["id"]
        log.info("Instagram Reel published, media id %s", media_id)
        return {"platform": "instagram", "id": media_id, "url": f"https://www.instagram.com/reel/{media_id}", "title": script["title"]}
    finally:
        if storage is not None and cfg["publish"].get("public_storage", {}).get("delete_after_publish", True):
            storage.delete(public_url)


def _raise_for_ig(r: requests.Response) -> None:
    if r.ok:
        return
    try:
        err = r.json().get("error", {})
        msg = f"{err.get('message')} (code {err.get('code')}, subcode {err.get('error_subcode')})"
    except Exception:  # noqa: BLE001
        msg = r.text[:300]
    if r.status_code in (400, 401) and "token" in msg.lower():
        msg += " — your IG_ACCESS_TOKEN has probably expired (60-day limit). Run scripts/refresh_ig_token.py."
    raise RuntimeError(f"Instagram API error {r.status_code}: {msg}")


def refresh_long_lived_token(token: str) -> str:
    """Extend a long-lived token by another 60 days (token must be >24h old, <60 days old)."""
    if "graph.instagram.com" in _base():
        r = requests.get(f"https://graph.instagram.com/refresh_access_token",
                         params={"grant_type": "ig_refresh_token", "access_token": token}, timeout=30)
    else:
        r = requests.get(f"https://graph.facebook.com/{API_VERSION}/oauth/access_token", params={
            "grant_type": "fb_exchange_token", "client_id": env("IG_APP_ID", required=True),
            "client_secret": env("IG_APP_SECRET", required=True), "fb_exchange_token": token}, timeout=30)
    _raise_for_ig(r)
    return r.json()["access_token"]
