"""Shared helpers: logging, retries, env access, ffmpeg/ffprobe wrappers."""
from __future__ import annotations

import functools
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Iterable

import yaml

ROOT = Path(__file__).resolve().parent.parent


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S"))
        logger.addHandler(handler)
        logger.setLevel(os.getenv("LOG_LEVEL", "INFO").upper())
        logger.propagate = False
    return logger


log = get_logger("utils")


def env(key: str, default: str | None = None, required: bool = False) -> str | None:
    """Read an environment variable; raise a clear error if a required one is missing."""
    val = os.getenv(key, default)
    if required and not val:
        raise RuntimeError(f"Missing required setting: {key}. Add it to .env (local) or GitHub Secrets (cloud).")
    return val


def load_config(path: Path | None = None) -> dict:
    path = path or ROOT / "config.yaml"
    with open(path, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def retry(times: int = 3, delay: float = 2.0, backoff: float = 2.0, exceptions: tuple = (Exception,)):
    """Retry a function with exponential backoff. Re-raises the last error."""

    def deco(fn: Callable):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            wait = delay
            for attempt in range(1, times + 1):
                try:
                    return fn(*args, **kwargs)
                except exceptions as e:  # noqa: BLE001
                    if attempt == times:
                        raise
                    log.warning("%s failed (attempt %d/%d): %s — retrying in %.0fs", fn.__name__, attempt, times, e, wait)
                    time.sleep(wait)
                    wait *= backoff

        return wrapper

    return deco


def slugify(text: str, max_len: int = 60) -> str:
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text).strip("-").lower()
    return text[:max_len] or "video"


def run_ffmpeg(args: list[str], cwd: Path | None = None) -> None:
    """Run ffmpeg quietly; raise with stderr tail on failure."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args]
    log.debug("ffmpeg %s", " ".join(args))
    proc = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg failed: {proc.stderr[-1500:]}")


def probe_duration(path: Path) -> float:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    return float(json.loads(out)["format"]["duration"])


def probe_video_duration(path: Path) -> float:
    """Duration of the VIDEO stream only (the container duration hides a video track that ends early)."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=duration,nb_frames,avg_frame_rate",
         "-of", "json", str(path)], capture_output=True, text=True, check=True).stdout
    st = (json.loads(out).get("streams") or [{}])[0]
    try:
        return float(st["duration"])
    except (KeyError, ValueError):
        pass
    try:  # some muxers omit stream duration; derive from frame count
        n, r = int(st["nb_frames"]), st["avg_frame_rate"]
        num, den = (int(x) for x in r.split("/"))
        return n * den / num
    except Exception:  # noqa: BLE001
        return 0.0


def word_count(text: str) -> int:
    return len(re.findall(r"\b\w+(?:'\w+)?\b", text))


def dims_for_aspect(aspect: str) -> tuple[int, int]:
    return (1080, 1920) if aspect.strip() == "9:16" else (1920, 1080)


def chunked(items: Iterable[Any], n: int) -> list[list[Any]]:
    items = list(items)
    return [items[i:i + n] for i in range(0, len(items), n)]
