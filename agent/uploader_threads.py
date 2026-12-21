"""Step 4c — Publish a video post to Threads via the official Threads API (free).

Needs (from the same Meta app, "Threads API" use case):
  THREADS_USER_ID       numeric id of your Threads profile
  THREADS_ACCESS_TOKEN  long-lived token (60 days) — refresh with scripts/refresh_threads_token.py

Limits: 250 posts / 24 h, 500-character text, video ≤ 5 min, must be fetched from a public URL.
"""
from __future__ import annotations

import time

import requests

from .utils import env, get_logger

log = get_logger("threads")
BASE = "https://graph.threads.net/v1.0"


def build_text(script: dict, cfg: dict) -> str:
    tags = " ".join(f"#{h}" for h in script.get("hashtags", [])[:5])
    footer = cfg["publish"].get("threads", {}).get("text_footer", "")
    text = f"{script['title']}\n\n{script['description']}"
    if footer:
        text += f"\n\n{footer}"
    text = text[: 500 - len(tags) - 2].rstrip() + ("\n\n" + tags if tags else "")
    return text[:500]


def _raise(r: requests.Response) -> None:
    if r.ok:
        return
    try:
        err = r.json().get("error", {})
        msg = f"{err.get('message')} (code {err.get('code')}, subcode {err.get('error_subcode')})"
    except Exception:  # noqa: BLE001
        msg = r.text[:300]
    if r.status_code in (400, 401) and "token" in msg.lower():
        msg += " — THREADS_ACCESS_TOKEN probably expired (60 days). Run scripts/refresh_threads_token.py."
    raise RuntimeError(f"Threads API error {r.status_code}: {msg}")


def upload(video: dict, script: dict, cfg: dict, public_url: str) -> dict:
    token = env("THREADS_ACCESS_TOKEN", required=True)
    user = env("THREADS_USER_ID", required=True)

    # 1) container
    r = requests.post(f"{BASE}/{user}/threads", data={
        "media_type": "VIDEO", "video_url": public_url, "text": build_text(script, cfg), "access_token": token,
    }, timeout=60)
    _raise(r)
    container = r.json()["id"]

    # 2) wait for processing
    for _ in range(40):
        s = requests.get(f"{BASE}/{container}", params={"fields": "status,error_message", "access_token": token}, timeout=30)
        _raise(s)
        status = s.json().get("status")
        if status == "FINISHED":
            break
        if status == "ERROR":
            raise RuntimeError(f"Threads rejected the video: {s.json().get('error_message')}")
        time.sleep(15)
    else:
        raise RuntimeError("Threads processing timed out")

    # 3) publish
    p = requests.post(f"{BASE}/{user}/threads_publish", data={"creation_id": container, "access_token": token}, timeout=60)
    _raise(p)
    media_id = p.json()["id"]

    # 4) permalink (best effort)
    url = f"https://www.threads.net/post/{media_id}"
    try:
        g = requests.get(f"{BASE}/{media_id}", params={"fields": "permalink", "access_token": token}, timeout=30)
        if g.ok and g.json().get("permalink"):
            url = g.json()["permalink"]
    except Exception:  # noqa: BLE001
        pass
    log.info("Threads published: %s", url)
    return {"platform": "threads", "id": media_id, "url": url, "title": script["title"]}


def refresh_long_lived_token(token: str) -> str:
    """Extend a Threads long-lived token by 60 days (must be ≥ 24 h old and not yet expired)."""
    r = requests.get(f"{BASE}/refresh_access_token", params={"grant_type": "th_refresh_token", "access_token": token}, timeout=30)
    _raise(r)
    return r.json()["access_token"]
