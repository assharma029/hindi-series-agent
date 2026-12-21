"""Free illustrated scene images for the series.

Providers, in order (config series: image_provider_order):
  cloudflare    — Cloudflare Workers AI, FLUX.1 schnell. 10,000 free neurons/day (~170 images), no card.
                  Needs CF_ACCOUNT_ID + CF_API_TOKEN.  (recommended)
  pollinations  — image.pollinations.ai; now needs POLLINATIONS_API_KEY (small one-time free credit)
  gemini        — Gemini image model; Google's free tier currently has no image quota, kept as optional
  card          — FFmpeg-generated colour card (never fails)
Square or non-9:16 images are composited onto a blurred 1080x1920 background.
"""
from __future__ import annotations

import base64
import random
import time
from pathlib import Path
from urllib.parse import quote

import requests

from .utils import env, get_logger, run_ffmpeg

log = get_logger("images")
UA = {"User-Agent": "Mozilla/5.0 (series-agent)"}


def _cloudflare(prompt: str, dest: Path, seed: int, steps: int = 4) -> Path:
    acct = env("CF_ACCOUNT_ID", required=True)
    tok = env("CF_API_TOKEN", required=True)
    url = f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/@cf/black-forest-labs/flux-1-schnell"
    r = requests.post(url, headers={"Authorization": f"Bearer {tok}"},
                      json={"prompt": prompt[:2000], "steps": steps}, timeout=120)   # endpoint accepts only prompt+steps
    if r.status_code != 200:
        raise RuntimeError(f"cloudflare {r.status_code}: {r.text[:160]}")
    data = r.json()
    img_b64 = (data.get("result") or {}).get("image")
    if not img_b64:
        raise RuntimeError(f"cloudflare: no image in response: {str(data)[:160]}")
    raw = dest.with_suffix(".cf.png")
    raw.write_bytes(base64.b64decode(img_b64))
    return raw


def _pollinations(prompt: str, dest: Path, w: int, h: int, seed: int) -> Path:
    url = f"https://image.pollinations.ai/prompt/{quote(prompt[:900])}?width={w}&height={h}&seed={seed}&nologo=true&enhance=false"
    hdr = dict(UA)
    if env("POLLINATIONS_API_KEY"):
        hdr["Authorization"] = f"Bearer {env('POLLINATIONS_API_KEY')}"
    for attempt in range(3):
        r = requests.get(url, headers=hdr, timeout=180)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image") and len(r.content) > 20_000:
            dest.write_bytes(r.content)
            return dest
        log.warning("pollinations %s (attempt %d)", r.status_code, attempt + 1)
        time.sleep(8 * (attempt + 1))
    raise RuntimeError("pollinations gave no image")


def _gemini_image(prompt: str, dest: Path, model: str) -> Path:
    key = env("GEMINI_API_KEY", required=True)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    body = {"contents": [{"parts": [{"text": prompt + "\nVertical 9:16 portrait image."}]}],
            "generationConfig": {"responseModalities": ["IMAGE"]}}
    r = requests.post(url, json=body, timeout=180)
    r.raise_for_status()
    for part in r.json()["candidates"][0]["content"]["parts"]:
        data = part.get("inlineData") or part.get("inline_data")
        if data:
            dest.write_bytes(base64.b64decode(data["data"]))
            return dest
    raise RuntimeError("gemini returned no image part")


def _fit_portrait(src: Path, dest: Path, w: int, h: int) -> Path:
    """Place any image on a 9:16 canvas: blurred zoomed copy behind, sharp copy fitted in front."""
    run_ffmpeg(["-i", str(src), "-filter_complex",
                f"[0:v]scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},boxblur=30:3,eq=brightness=-0.08[bg];"
                f"[0:v]scale={w}:{h}:force_original_aspect_ratio=decrease[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2,format=yuv420p",
                "-frames:v", "1", "-q:v", "2", str(dest)])
    return dest


def _card(dest: Path, w: int, h: int, seed: int) -> Path:
    run_ffmpeg(["-f", "lavfi", "-i", f"gradients=s={w}x{h}:d=1:seed={seed}:nb_colors=3", "-frames:v", "1", str(dest)])
    return dest


def generate(prompt: str, dest: Path, scfg: dict, w: int = 1080, h: int = 1920, seed: int | None = None) -> tuple[Path, str]:
    """Returns (path, provider). Never raises — falls back to a colour card."""
    seed = seed if seed is not None else random.randint(1, 10**6)
    for prov in scfg.get("image_provider_order", ["cloudflare", "pollinations", "gemini", "card"]):
        try:
            if prov == "cloudflare":
                raw = _cloudflare(prompt, dest, seed, scfg.get("cloudflare_steps", 4))
                return _fit_portrait(raw, dest, w, h), prov
            if prov == "pollinations":
                return _pollinations(prompt, dest, w, h, seed), prov
            if prov == "gemini":
                raw = _gemini_image(prompt, dest.with_suffix(".g.png"), scfg.get("gemini_image_model", "gemini-2.5-flash-image"))
                return _fit_portrait(raw, dest, w, h), prov
            if prov == "card":
                return _card(dest, w, h, seed), prov
        except Exception as e:  # noqa: BLE001
            log.warning("image provider %s failed: %s", prov, str(e)[:140])
    return _card(dest, w, h, seed), "card"
