"""Step 4a — Upload to YouTube via Data API v3 (OAuth2 refresh token, no browser needed at run time).

Quota reality: every upload costs 1,600 units of the 10,000/day default quota,
so the hard ceiling is 6 uploads/day per Google Cloud project. We never need more than 3.
"""
from __future__ import annotations

from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from .utils import env, get_logger

log = get_logger("youtube")
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube"]


class QuotaExceeded(RuntimeError):
    """Raised when YouTube says we're out of quota for today — orchestrator stops uploading."""


def _client():
    creds = Credentials(
        token=None,
        refresh_token=env("YT_REFRESH_TOKEN", required=True),
        client_id=env("YT_CLIENT_ID", required=True),
        client_secret=env("YT_CLIENT_SECRET", required=True),
        token_uri="https://oauth2.googleapis.com/token",
        scopes=SCOPES,
    )
    creds.refresh(Request())
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def build_metadata(script: dict, video: dict, cfg: dict) -> dict:
    pcfg = cfg["publish"]["youtube"]
    is_short = video["height"] > video["width"] and video["duration"] <= 180
    title = script["title"]
    if is_short and "#shorts" not in title.lower():
        title = (title[:62] + " #Shorts").strip()
    hashtags = " ".join(f"#{h}" for h in script.get("hashtags", []))
    description = (
        f"{script['description']}\n\n{hashtags}\n\n"
        f"{pcfg.get('description_footer', 'Stock footage courtesy of Pexels/Pixabay. Narration is AI-generated.')}"
    )
    return {
        "snippet": {"title": title[:100], "description": description[:4900], "tags": script.get("tags", [])[:15],
                    "categoryId": str(pcfg.get("category_id", "28")), "defaultLanguage": cfg.get("language", "en")},
        "status": {"privacyStatus": pcfg.get("privacy", "public"), "selfDeclaredMadeForKids": bool(pcfg.get("made_for_kids", False)),
                   # Honest disclosure that voice/visual content is synthetic (YouTube requires this for realistic AI content)
                   "containsSyntheticMedia": True},
    }


def upload(video: dict, script: dict, cfg: dict) -> dict:
    yt = _client()
    body = build_metadata(script, video, cfg)
    media = MediaFileUpload(str(video["path"]), mimetype="video/mp4", chunksize=8 * 1024 * 1024, resumable=True)
    try:
        request = yt.videos().insert(part="snippet,status", body=body, media_body=media)
        response = None
        while response is None:
            status, response = request.next_chunk()
            if status:
                log.info("YouTube upload %d%%", int(status.progress() * 100))
    except HttpError as e:
        if e.resp.status == 403 and b"quota" in e.content.lower():
            raise QuotaExceeded("YouTube daily quota exhausted") from e
        raise
    vid = response["id"]
    url = f"https://youtu.be/{vid}"
    log.info("YouTube published: %s  (%s)", url, body["status"]["privacyStatus"])

    # Thumbnails require a phone-verified channel; failure here is non-fatal.
    thumb = Path(video.get("thumbnail", ""))
    if thumb.exists() and cfg["publish"]["youtube"].get("set_thumbnail", True):
        try:
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(str(thumb), mimetype="image/jpeg")).execute()
        except HttpError as e:
            log.warning("Thumbnail skipped: %s", str(e)[:120])
    return {"platform": "youtube", "id": vid, "url": url, "title": body["snippet"]["title"]}
