"""Batch image-to-video on a free Kaggle GPU (30 GPU-hours/week), driven headlessly through the Kaggle API.

Flow per episode:
  1. upload the scene images to the public S3 bucket (Supabase) → URLs
  2. write kaggle/animate.py with the job embedded + kernel-metadata.json → `kaggle kernels push`
  3. poll `kaggle kernels status` until complete (or timeout)
  4. `kaggle kernels output` → clip_XX.mp4 + result.json → return {scene index: clip path}
  5. delete the temporary images

Needs: KAGGLE_USERNAME + KAGGLE_API_TOKEN (new-style token, "KGAT_…") or KAGGLE_KEY (legacy), the S3_* variables,
and `pip install kaggle`. Phone-verified Kaggle account (required for internet access inside the kernel).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from .utils import env, get_logger

log = get_logger("kaggle")

TEMPLATE = Path(__file__).resolve().parent.parent / "kaggle" / "animate.py"


def available() -> bool:
    return bool(env("KAGGLE_USERNAME") and (env("KAGGLE_API_TOKEN") or env("KAGGLE_KEY")) and env("S3_BUCKET"))


def _kaggle_cmd() -> list[str]:
    exe = shutil.which("kaggle")
    return [exe] if exe else [sys.executable, "-m", "kaggle.cli"]


def _auth_env() -> dict:
    """The kaggle client reads KAGGLE_USERNAME/KAGGLE_KEY (legacy) or KAGGLE_API_TOKEN / ~/.kaggle/access_token (new)."""
    e = dict(os.environ)
    tok = env("KAGGLE_API_TOKEN")
    if tok:
        e["KAGGLE_API_TOKEN"] = tok
        try:
            d = Path.home() / ".kaggle"
            d.mkdir(exist_ok=True)
            (d / "access_token").write_text(tok)
            os.chmod(d / "access_token", 0o600)
        except Exception:  # noqa: BLE001
            pass
    return e


def _run(args: list[str], timeout: int = 300) -> str:
    r = subprocess.run(_kaggle_cmd() + args, capture_output=True, text=True, timeout=timeout, env=_auth_env())
    out = (r.stdout or "") + (r.stderr or "")
    if r.returncode != 0:
        tail = out.strip()
        raise RuntimeError(f"kaggle {' '.join(args[:2])} failed: …{tail[-700:]}" if len(tail) > 700 else f"kaggle {' '.join(args[:2])} failed: {tail}")
    return out


def readable_log(odir: Path) -> str:
    """Kaggle's kernel log is a JSON list of {stream_name, time, data}; turn it into plain text."""
    log_file = next(odir.glob("*.log"), None)
    if not log_file:
        return "(no log file downloaded)"
    raw = log_file.read_text(errors="ignore")
    try:
        items = json.loads(raw)
        text = "".join(f"[{it.get('time', 0):6.0f}s {it.get('stream_name', '')[:3]}] {it.get('data', '')}" for it in items)
    except Exception:  # noqa: BLE001
        text = raw
    (odir / "kaggle_log.txt").write_text(text, encoding="utf-8")
    return text


def _error_excerpt(text: str, n: int = 40) -> str:
    """Last traceback (if any) plus our own progress lines."""
    lines = text.splitlines()
    keep = [l for l in lines if "SyntaxWarning" not in l and "NbConvert" not in l and "re.sub" not in l and l.strip()]
    tb = [i for i, l in enumerate(keep) if "Traceback" in l]
    if tb:
        return "\n".join(keep[tb[-1]:tb[-1] + n])
    return "\n".join(keep[-n:])


def animate_batch(jobs: list[dict], workdir: Path, mcfg: dict) -> dict[int, Path]:
    """jobs: [{idx, image (Path), prompt, seconds}] → {idx: raw clip path}. Never raises; returns {} on failure."""
    kcfg = mcfg.get("kaggle", {}) or {}
    user = env("KAGGLE_USERNAME")
    slug = kcfg.get("kernel", "gmg-animate")
    ref = f"{user}/{slug}"
    timeout_min = int(kcfg.get("timeout_min", 30))
    t0 = time.time()
    uploaded: list[str] = []
    storage = None
    try:
        from .storage import PublicStorage
        storage = PublicStorage()
        scenes = []
        for j in jobs:
            url = storage.upload(Path(j["image"]), prefix="scenes")
            uploaded.append(url)
            scenes.append({"idx": int(j["idx"]), "url": url, "prompt": j["prompt"], "seconds": float(j["seconds"]),
                           "seed": 1000 + int(j["idx"])})
        job = {"scenes": scenes, "settings": {
            "model": kcfg.get("model", "https://huggingface.co/Lightricks/LTX-Video/blob/main/ltxv-2b-0.9.6-distilled-04-25.safetensors"),
            "width": int(kcfg.get("width", 448)), "height": int(kcfg.get("height", 768)),
            "fps": int(kcfg.get("fps", 24)), "steps": int(kcfg.get("steps", 8))}}

        # kernel folder
        kdir = workdir / "kaggle_kernel"
        kdir.mkdir(parents=True, exist_ok=True)
        src = TEMPLATE.read_text(encoding="utf-8")
        src = src.replace('JOB = {"__TEMPLATE__": True}  # <-- replaced at push time', f"JOB = {json.dumps(job, ensure_ascii=False)}")
        (kdir / "animate.py").write_text(src, encoding="utf-8")
        (kdir / "kernel-metadata.json").write_text(json.dumps({
            "id": ref, "title": slug, "code_file": "animate.py", "language": "python", "kernel_type": "script",
            "is_private": "true", "enable_gpu": "true", "enable_tpu": "false", "enable_internet": "true",
            "dataset_sources": [], "competition_sources": [], "kernel_sources": [], "model_sources": []}, indent=1))

        log.info("pushing %d scenes to Kaggle kernel %s", len(scenes), ref)
        out = _run(["kernels", "push", "-p", str(kdir)])
        log.info("kaggle: %s", out.strip().splitlines()[-1][:120] if out.strip() else "pushed")

        # poll
        status = "queued"
        deadline = t0 + timeout_min * 60
        time.sleep(45)
        while time.time() < deadline:
            try:
                st = _run(["kernels", "status", ref], timeout=120).lower()
            except Exception as e:  # noqa: BLE001
                log.warning("status check failed: %s", str(e)[:120])
                time.sleep(30)
                continue
            if "complete" in st:
                status = "complete"; break
            if "error" in st or "cancel" in st:
                status = "error"; break
            status = "running" if "running" in st else "queued"
            log.info("kaggle kernel %s … (%.0f min)", status, (time.time() - t0) / 60)
            time.sleep(30)
        if status != "complete":
            log.warning("Kaggle kernel ended with status %r after %.0f min", status, (time.time() - t0) / 60)
            # still try to fetch partial output below

        odir = workdir / "kaggle_out"
        odir.mkdir(exist_ok=True)
        _run(["kernels", "output", ref, "-p", str(odir)], timeout=600)
        res_file = odir / "result.json"
        text = readable_log(odir)
        if not res_file.exists():
            log.warning("no result.json from Kaggle. Kernel log (full copy: %s):\n%s", odir / "kaggle_log.txt", _error_excerpt(text))
            return {}
        res = json.loads(res_file.read_text())
        clips: dict[int, Path] = {}
        for idx, name in (res.get("clips") or {}).items():
            p = odir / name
            if p.exists() and p.stat().st_size > 10_000:
                dest = workdir / f"raw{int(idx):02d}.mp4"
                shutil.copy(p, dest)
                clips[int(idx)] = dest
        for idx, err in (res.get("errors") or {}).items():
            log.warning("Kaggle scene %s failed: %s", idx, err[:160])
        log.info("Kaggle: %d/%d clips in %.0f min (model %s, GPU time %ss)", len(clips), len(jobs), (time.time() - t0) / 60,
                 res.get("model", "?"), res.get("seconds", "?"))
        return clips
    except Exception as e:  # noqa: BLE001
        log.warning("Kaggle motion failed after %.0f min: %s", (time.time() - t0) / 60, str(e)[:900])
        return {}
    finally:
        if storage:
            for u in uploaded:
                storage.delete(u)
