# Kaggle GPU kernel: animate the episode's scene images with LTX-Video (image → video).
# This file is a TEMPLATE. agent/motion_kaggle.py replaces the JOB line below with the real job and pushes
# the result to Kaggle as a private script kernel ("<KAGGLE_USERNAME>/gmg-animate"). Output clips are written
# to /kaggle/working/clip_XX.mp4 plus result.json, which the GitHub run downloads with `kaggle kernels output`.
#
# Runs on a free Kaggle T4 (30 GPU-hours/week). One episode of 8 scenes ≈ 10–15 min including model download.
import json
import os
import subprocess
import sys
import time

JOB = {"__TEMPLATE__": True}  # <-- replaced at push time

OUT = "/kaggle/working"
t0 = time.time()


def log(msg):
    print(f"[{time.time() - t0:6.0f}s] {msg}", flush=True)


def pip(*pkgs):
    subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-U", *pkgs], check=False)


log("installing libraries")
pip("diffusers>=0.33", "transformers>=4.45", "accelerate", "sentencepiece", "imageio[ffmpeg]", "requests", "pillow")

import numpy as np  # noqa: E402
import requests  # noqa: E402
import torch  # noqa: E402
from PIL import Image  # noqa: E402
from diffusers.utils import export_to_video  # noqa: E402

cfg = JOB.get("settings", {})
BASE = "Lightricks/LTX-Video"  # diffusers-format 2B pipeline (text encoder, tokenizer, scheduler, default VAE/transformer)
DISTILLED_FILE = cfg.get("model", "https://huggingface.co/Lightricks/LTX-Video/blob/main/ltxv-2b-0.9.6-distilled-04-25.safetensors")
W, H, FPS, STEPS = int(cfg.get("width", 448)), int(cfg.get("height", 768)), int(cfg.get("fps", 24)), int(cfg.get("steps", 8))
NEG = cfg.get("negative", "text, watermark, blurry, deformed, distorted faces, extra limbs, photo-realistic, worst quality, static")
dtype = torch.float16  # T4 has no native bfloat16

log(f"GPU: {torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'NONE'}")
results = {"clips": {}, "errors": {}, "model": ""}


def load_pipeline():
    """2B distilled 0.9.6 (8 steps, ~1 min/clip on a T4) loaded from its single file into the base 2B pipeline;
    fall back to the base 2B model (40 steps, slower) if that fails. The 13B models do not fit a T4."""
    from diffusers import LTXImageToVideoPipeline
    try:
        from diffusers import AutoencoderKLLTXVideo, LTXVideoTransformer3DModel
        transformer = LTXVideoTransformer3DModel.from_single_file(DISTILLED_FILE, torch_dtype=dtype)
        vae = AutoencoderKLLTXVideo.from_single_file(DISTILLED_FILE, torch_dtype=dtype)
        pipe = LTXImageToVideoPipeline.from_pretrained(BASE, transformer=transformer, vae=vae, torch_dtype=dtype)
        steps, cfg_scale, model_name = STEPS, 1.0, "ltxv-2b-0.9.6-distilled"
    except Exception as e:  # noqa: BLE001
        log(f"distilled 2B unavailable ({str(e)[:160]}); falling back to {BASE}")
        pipe = LTXImageToVideoPipeline.from_pretrained(BASE, torch_dtype=dtype)
        steps, cfg_scale, model_name = 40, 3.0, BASE
    pipe.enable_model_cpu_offload()  # the T5 text encoder is big; keep only the active part on the 15 GB T4
    pipe.vae.enable_tiling()
    results["model"] = model_name
    log(f"pipeline: {model_name}, {steps} steps")

    def run(image, prompt, frames, seed):
        kw = dict(image=image, prompt=prompt, negative_prompt=NEG, width=W, height=H, num_frames=frames,
                  num_inference_steps=steps, guidance_scale=cfg_scale,
                  generator=torch.Generator("cuda").manual_seed(seed), output_type="np")
        try:
            return pipe(**kw, decode_timestep=0.05, decode_noise_scale=0.025).frames[0]
        except TypeError:  # older diffusers without the timestep-conditioned decode args
            return pipe(**kw).frames[0]
    return run


log("loading model (first time downloads ~12 GB)")
run = load_pipeline()
log("model ready")

def drift(arr):
    """Detect the model 'cutting' to a different composition: biggest jump between consecutive frames and
    how far the last frame has wandered from the first (0-255 gray means). Real motion: jumps < 12, wander < 35."""
    g = arr.mean(axis=3) * (255.0 if arr.max() <= 1.0 else 1.0)
    small = g[:, ::8, ::8]
    jumps = np.abs(np.diff(small, axis=0)).mean(axis=(1, 2))
    wander = float(np.abs(small[-1] - small[0]).mean())
    return float(jumps.max()), wander


MAX_JUMP, MAX_WANDER = float(cfg.get("max_jump", 12)), float(cfg.get("max_wander", 35))

for scene in JOB.get("scenes", []):
    idx = int(scene["idx"])
    ts = time.time()
    try:
        img = Image.open(requests.get(scene["url"], timeout=60, stream=True).raw).convert("RGB")
        tw, th = W, H
        ar_src, ar_dst = img.width / img.height, tw / th
        if ar_src > ar_dst:
            nw = int(img.height * ar_dst); img = img.crop(((img.width - nw) // 2, 0, (img.width + nw) // 2, img.height))
        elif ar_src < ar_dst:
            nh = int(img.width / ar_dst); img = img.crop((0, (img.height - nh) // 2, img.width, (img.height + nh) // 2))
        img = img.resize((tw, th), Image.LANCZOS)
        seconds = float(scene.get("seconds", 3))
        frames = int(round(seconds * FPS / 8)) * 8 + 1  # LTX wants 8k+1 frames
        frames = max(41, min(frames, 121))
        best, best_score = None, None
        for attempt in range(2):  # short clips drift less; if it still cuts away, one more try with another seed
            video = run(img, scene["prompt"], frames, int(scene.get("seed", 42)) + attempt * 977)
            arr = np.asarray(video)
            if not np.isfinite(arr).all() or float(arr.std()) < 1e-3:
                raise RuntimeError("model produced an empty/NaN clip")
            jump, wander = drift(arr)
            log(f"scene {idx} try {attempt + 1}: max jump {jump:.1f}, wander {wander:.1f}")
            score = jump + wander
            if best is None or score < best_score:
                best, best_score = arr, score
            if jump <= MAX_JUMP and wander <= MAX_WANDER:
                break
        else:
            if best_score > (MAX_JUMP + MAX_WANDER) * 1.6:
                raise RuntimeError(f"clip drifts from the scene image (score {best_score:.0f}) — using camera move instead")
        arr = best
        out = f"{OUT}/clip_{idx:02d}.mp4"
        export_to_video([np.clip(f, 0, 1).astype(np.float32) for f in arr], out, fps=FPS)
        results["clips"][str(idx)] = os.path.basename(out)
        log(f"scene {idx}: {frames} frames in {time.time() - ts:.0f}s")
    except Exception as e:  # noqa: BLE001
        results["errors"][str(idx)] = str(e)[:200]
        log(f"scene {idx} FAILED: {str(e)[:200]}")
    finally:
        torch.cuda.empty_cache()

results["seconds"] = round(time.time() - t0)
with open(f"{OUT}/result.json", "w") as f:
    json.dump(results, f, indent=1)
log(f"done: {len(results['clips'])} clips, {len(results['errors'])} errors")
