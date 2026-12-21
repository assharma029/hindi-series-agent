#!/usr/bin/env python3
"""One-scene test of the Kaggle motion route (README 4c).
Usage: python scripts/test_kaggle.py [image.png]      (no image → one is generated with Cloudflare)
Result: kaggle_test.mp4 in the project folder. First run ≈ 10 min (model download on Kaggle's side)."""
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
import yaml  # noqa: E402

from agent import motion, motion_kaggle  # noqa: E402

if not motion_kaggle.available():
    sys.exit("Missing KAGGLE_USERNAME / KAGGLE_API_TOKEN / S3_* in .env — see README steps 4c and 10.")

cfg = yaml.safe_load(open("config.yaml", encoding="utf-8"))
scfg = cfg["series"]
if len(sys.argv) > 1:
    img = Path(sys.argv[1])
    if not img.exists():
        sys.exit(f"Image not found: {img}")
else:
    from agent.image_gen import generate
    style = yaml.safe_load(open("series.yaml", encoding="utf-8")).get("art_style", "2D cartoon animation still")
    img = Path("probe_scene.png")
    print("Generating a test scene image with Cloudflare …")
    generate(f"{style}. Medium shot: an American dad in a kurta waving at villagers in a Rajasthan village street, sunny", img, scfg)

work = Path("kaggle_test_work")
shutil.rmtree(work, ignore_errors=True)
work.mkdir()
jpg = work / "img00.jpg"
from agent.utils import run_ffmpeg  # noqa: E402

run_ffmpeg(["-y", "-i", str(img), "-q:v", "3", str(jpg)])
print(f"Sending {img} to Kaggle … watch it at https://www.kaggle.com/code (Your Work). This takes ~5–10 min.")
clips = motion_kaggle.animate_batch(
    [{"idx": 0, "image": jpg, "seconds": 5, "prompt": motion.MOTION_PROMPT.format("the family waves hello in the village street")}],
    work, scfg["motion"])
if 0 in clips:
    shutil.copy(clips[0], "kaggle_test.mp4")
    print(f"OK → {Path('kaggle_test.mp4').resolve()}")
else:
    print("No clip came back. Paste the error shown above; the full kernel log is in kaggle_test_work\\kaggle_out\\kaggle_log.txt")
    sys.exit(1)
