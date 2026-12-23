"""Image-to-video motion for scenes, via free Hugging Face ZeroGPU Spaces (gradio_client).

Chain per scene:  HF Space (LTX / Wan image-to-video)  →  Ken Burns fallback (handled by the assembler).

Free HF account = 5 GPU minutes/day (≈10–15 clips), so config caps how many scenes per episode get real motion
(`motion.scenes_per_episode`); the rest use camera moves. HF PRO ($9/mo) = 40 min/day → every scene.

Space APIs differ, so the endpoint and argument names are discovered from `client.view_api()` at run time:
we look for an endpoint that takes an image and returns a video, then fill prompt / image / duration by label.
Run `python scripts/probe_space.py <space>` once to see what a Space exposes.
"""
from __future__ import annotations

import shutil
import time
from pathlib import Path

from .utils import env, get_logger, probe_duration, run_ffmpeg

log = get_logger("motion")

# Once a Space says the free GPU quota is used up, skip motion for the rest of this run (saves minutes of failing calls).
_quota_hit = False

MOTION_PROMPT = ("2D cartoon animation, static camera, one continuous shot with no cuts, the exact same framing and characters "
                 "throughout: characters gesture with their hands (each person has exactly two hands), nod and tilt their heads, "
                 "shift their weight, blink and change facial expression, mouths mostly closed, clothes and hair sway in a gentle "
                 "breeze, background details move softly, smooth fluid motion, everyone stays fully in frame facing the viewer. "
                 "Scene: {}")


def make_client(space: str, token: str | None):
    """gradio_client 1.x uses hf_token=, 2.x uses token=; support both."""
    from gradio_client import Client
    try:
        return Client(space, token=token, verbose=False)
    except TypeError:
        return Client(space, hf_token=token, verbose=False)


def _is_image_param(p: dict) -> bool:
    """True for a real image-upload input (dict(path:…) / filepath type) whose label/name says 'image'."""
    name = str(p.get("parameter_name", "")).lower()
    label = str(p.get("label", "")).lower()
    ptype = str(p.get("python_type", {})).lower()
    return ("image" in label or "image" in name) and ("path" in ptype or "file" in ptype or "dict" in ptype)


def _is_video_return(r: dict) -> bool:
    label = str(r.get("label", "")).lower()
    comp = str(r.get("component", "")).lower()
    ptype = str(r.get("python_type", {})).lower()
    return "video" in label or "video" in comp or "video" in ptype


def _pick_endpoint(info: dict) -> tuple[str, list[dict]] | None:
    """Return (api_name, parameters) of the best endpoint that takes an image and returns a video.

    Helper endpoints (dimension calculators, uploads, task switches) are skipped; an endpoint
    literally named image_to_video / img2vid / i2v wins over a generic one."""
    best, best_score = None, 0
    for name, ep in (info.get("named_endpoints") or {}).items():
        params = ep.get("parameters") or []
        rets = ep.get("returns") or []
        lname = name.lower()
        if any(k in lname for k in ("dims", "dimension", "upload", "update_task", "example", "lambda")):
            continue
        if not any(_is_image_param(p) for p in params):
            continue
        if not any(_is_video_return(r) for r in rets):
            continue
        score = 1
        if any(k in lname for k in ("image_to_video", "image-to-video", "img2vid", "i2v", "image2video")):
            score += 10
        elif "video" in lname and "image" in lname:
            score += 5
        if any("prompt" in str(p.get("parameter_name", "")).lower() for p in params):
            score += 1
        if score > best_score:
            best, best_score = (name, params), score
    return best


NEGATIVE = "text, watermark, blurry, deformed, distorted faces, extra limbs, photo-realistic, worst quality"


def _build_args(params: list[dict], image: Path, prompt: str, seconds: float) -> dict:
    """Fill only the inputs we care about; everything else keeps the Space's default."""
    from gradio_client import handle_file
    kwargs: dict = {}
    for p in params:
        name = p.get("parameter_name") or ""
        lname = name.lower()
        label = str(p.get("label", "")).lower()
        ptype = str(p.get("python_type", {})).lower()
        if not name:
            continue
        if _is_image_param(p):
            kwargs[name] = handle_file(str(image))
        elif "negative" in label or "negative" in lname:
            kwargs[name] = NEGATIVE
        elif "prompt" in label or "prompt" in lname:
            kwargs[name] = prompt
        elif lname == "mode" or label == "task" or ("literal" in ptype and "image-to-video" in ptype):
            kwargs[name] = "image-to-video"
        elif "duration" in label or "duration" in lname or "seconds" in label:
            kwargs[name] = float(max(2, min(int(seconds), 6)))
        elif ("frames" in label or "frames" in lname) and "input video" not in label:
            kwargs[name] = 65  # ~2.7 s @ 24 fps; longer clips drift
        elif "height" in lname:
            kwargs[name] = 768
        elif "width" in lname:
            kwargs[name] = 448
        elif "randomize" in lname or "randomize" in label:
            kwargs[name] = True
        elif "improve" in lname or "multi-scale" in label:
            kwargs[name] = False  # the multi-scale pass makes the Space reserve ~150 s of quota per clip; skip it
        # seed / guidance / improve-texture / input video: leave at Space defaults
    return kwargs


def animate(image: Path, prompt: str, seconds: float, dest: Path, mcfg: dict) -> Path | None:
    """Try each configured Space; return a clip path or None. Never raises."""
    try:
        from gradio_client import Client
    except ImportError:
        log.warning("gradio_client not installed — pip install gradio_client")
        return None
    global _quota_hit
    if _quota_hit:
        return None
    token = env("HF_TOKEN")
    for space in mcfg.get("spaces", []):
        t0 = time.time()
        try:
            client = make_client(space, token)
            info = client.view_api(return_format="dict", print_info=False)
            picked = _pick_endpoint(info)
            if not picked:
                log.warning("%s: no image→video endpoint found", space)
                continue
            api_name, params = picked
            kwargs = _build_args(params, image, MOTION_PROMPT.format(prompt), seconds)
            result = client.predict(**kwargs, api_name=api_name)
            vid = result
            if isinstance(result, (list, tuple)):
                vid = result[0]
            if isinstance(vid, dict):
                vid = vid.get("video") or vid.get("path") or vid.get("name")
            if not vid or not Path(str(vid)).exists():
                raise RuntimeError(f"unexpected result {str(result)[:120]}")
            shutil.copy(str(vid), dest)
            log.info("%s animated the scene in %.0fs", space, time.time() - t0)
            return dest
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            log.warning("%s failed after %.0fs: %s", space, time.time() - t0, msg[:160])
            if "quota" in msg.lower() or "exceeded" in msg.lower():
                _quota_hit = True
                log.warning("free GPU quota used up for today — remaining scenes use camera moves")
                return None
    return None


def fit_to_duration_speed(clip: Path, seconds: float, width: int, height: int, fps: int, out: Path, speed: float = 1.0) -> Path:
    """Like fit_to_duration, but first plays the clip `speed`× faster (LTX renders gestures in slow motion)."""
    if speed and abs(speed - 1.0) > 0.05:
        fast = clip.with_name(clip.stem + "_fast.mp4")
        run_ffmpeg(["-i", str(clip), "-an", "-vf", f"setpts=PTS/{speed:.3f}", "-r", str(fps), "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", str(fast)])
        clip = fast
    return fit_to_duration(clip, seconds, width, height, fps, out)


def fit_to_duration(clip: Path, seconds: float, w: int, h: int, fps: int, dest: Path) -> Path:
    """Ping-pong (forward + reverse) and loop the short clip to fill the scene's audio length, cropped to 9:16."""
    d = probe_duration(clip)
    pp = dest.with_suffix(".pp.mp4")
    run_ffmpeg(["-i", str(clip), "-filter_complex", "[0:v]split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1:a=0,format=yuv420p[v]",
                "-map", "[v]", "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", str(pp)])
    loops = max(1, int(seconds // (2 * d)) + 1)
    run_ffmpeg(["-stream_loop", str(loops), "-i", str(pp), "-t", f"{seconds:.3f}",
                "-vf", f"scale={w}:{h}:force_original_aspect_ratio=increase,crop={w}:{h},fps={fps},format=yuv420p",
                "-an", "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", str(dest)])
    pp.unlink(missing_ok=True)
    return dest
