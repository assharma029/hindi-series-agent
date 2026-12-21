"""Step 4d — Publish a Reel to a Facebook Page via the Graph API (free).

Needs:
  FB_PAGE_ID            numeric id of your Facebook Page
  FB_PAGE_ACCESS_TOKEN  Page access token obtained from a long-lived user token (does not expire)

Flow (Reels API): start upload session → hand Facebook the public URL → finish & publish.
Limits: ~25 API posts / 24 h per Page; Reels 3 s – 90 s... (longer videos are accepted and posted as
regular videos when > 90 s on some Pages; the code falls back to /videos automatically).
"""
from __future__ import annotations

import time

import requests

from .utils import env, get_logger

log = get_logger("facebook")
V = "v21.0"
BASE = f"https://graph.facebook.com/{V}"
RUPLOAD = f"https://rupload.facebook.com/video-upload/{V}"


def build_description(script: dict, cfg: dict) -> str:
    tags = " ".join(f"#{h}" for h in script.get("hashtags", [])[:8])
    footer = cfg["publish"].get("facebook", {}).get("description_footer", "")
    desc = f"{script['title']}\n\n{script['description']}\n\n{tags}"
    if footer:
        desc += f"\n\n{footer}"
    return desc[:2000]


def _raise(r: requests.Response) -> None:
    if r.ok:
        return
    try:
        err = r.json().get("error", {})
        msg = f"{err.get('message')} (code {err.get('code')}, subcode {err.get('error_subcode')})"
    except Exception:  # noqa: BLE001
        msg = r.text[:300]
    raise RuntimeError(f"Facebook API error {r.status_code}: {msg}")


def _publish_reel(page: str, token: str, public_url: str, description: str) -> str:
    # 1) start
    r = requests.post(f"{BASE}/{page}/video_reels", data={"upload_phase": "start", "access_token": token}, timeout=60)
    _raise(r)
    video_id = r.json()["video_id"]
    # 2) hand over the hosted file
    u = requests.post(f"{RUPLOAD}/{video_id}", headers={"Authorization": f"OAuth {token}", "file_url": public_url}, timeout=120)
    _raise(u)
    # 3) wait until the upload phase is complete
    for _ in range(40):
        s = requests.get(f"{BASE}/{video_id}", params={"fields": "status", "access_token": token}, timeout=30)
        _raise(s)
        st = s.json().get("status", {})
        if st.get("uploading_phase", {}).get("status") == "complete":
            break
        if st.get("uploading_phase", {}).get("status") == "error":
            raise RuntimeError(f"Facebook upload error: {st}")
        time.sleep(10)
    # 4) finish + publish
    f = requests.post(f"{BASE}/{page}/video_reels", data={
        "upload_phase": "finish", "video_id": video_id, "video_state": "PUBLISHED",
        "description": description, "access_token": token,
    }, timeout=60)
    _raise(f)
    return video_id


def _publish_video(page: str, token: str, public_url: str, description: str, title: str) -> str:
    """Fallback for videos longer than Reels allow: a normal Page video post from a URL."""
    r = requests.post(f"{BASE}/{page}/videos", data={
        "file_url": public_url, "description": description, "title": title[:100], "access_token": token,
    }, timeout=120)
    _raise(r)
    return r.json()["id"]


def upload(video: dict, script: dict, cfg: dict, public_url: str) -> dict:
    token = env("FB_PAGE_ACCESS_TOKEN", required=True)
    page = env("FB_PAGE_ID", required=True)
    desc = build_description(script, cfg)
    as_reel = cfg["publish"].get("facebook", {}).get("as_reel", True) and video["height"] > video["width"]
    kind = "reel"
    try:
        if not as_reel:
            raise RuntimeError("not a reel")
        vid = _publish_reel(page, token, public_url, desc)
    except Exception as e:  # noqa: BLE001
        if as_reel:
            log.warning("Reel publish failed (%s) — posting as a regular Page video instead", str(e)[:120])
        vid = _publish_video(page, token, public_url, desc, script["title"])
        kind = "video"
    url = f"https://www.facebook.com/{vid}"
    log.info("Facebook %s published: %s", kind, url)
    return {"platform": "facebook", "id": vid, "url": url, "title": script["title"]}
