#!/usr/bin/env python3
"""Show what a Hugging Face Space exposes and whether agent/motion.py can drive it.
Usage: python scripts/probe_space.py Lightricks/ltx-video-distilled"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
from agent.motion import _build_args, _pick_endpoint, make_client  # noqa: E402

space = sys.argv[1] if len(sys.argv) > 1 else sys.exit("Usage: python scripts/probe_space.py <owner/space> [--test auto | --test image.png]")
c = make_client(space, os.getenv("HF_TOKEN"))
info = c.view_api(return_format="dict", print_info=False)
for name, ep in (info.get("named_endpoints") or {}).items():
    print(f"\n{name}")
    for p in ep.get("parameters", []):
        print(f"   in : {p.get('parameter_name')}  ({p.get('label')})  {str(p.get('python_type', {}).get('type', ''))[:30]}")
    for r in ep.get("returns", []):
        print(f"   out: {r.get('label')}  {str(r.get('python_type', {}).get('type', ''))[:30]}")
picked = _pick_endpoint(info)
if not picked:
    sys.exit("\nNOT USABLE by agent/motion.py (no image->video endpoint found)")
api_name, params = picked
print(f"\nUSABLE: {api_name}")
import tempfile  # noqa: E402

# handle_file() insists the file really exists, so the dry-run uses a tiny temporary PNG
_tmp = Path(tempfile.gettempdir()) / "probe_dummy.png"
_tmp.write_bytes(bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360000002000154a24f5d0000000049454e44ae426082"))
kwargs = _build_args(params, _tmp, "2D cartoon, character waves", 4)
print("Would send:")
for k, v in kwargs.items():
    print(f"   {k} = {str(v)[:70]}")

# Optional live test:  python scripts/probe_space.py <space> --test path/to/image.png
if "--test" in sys.argv:
    import shutil
    arg = sys.argv[sys.argv.index("--test") + 1] if len(sys.argv) > sys.argv.index("--test") + 1 else "auto"
    if arg == "auto":
        # No image at hand → make one with the project's own image generator (Cloudflare FLUX via .env)
        import yaml
        from agent.image_gen import generate
        scfg = yaml.safe_load(open("config.yaml", encoding="utf-8")).get("series", {})
        style = yaml.safe_load(open("series.yaml", encoding="utf-8")).get("art_style", "2D cartoon animation still")
        img = Path("probe_scene.png")
        print("\nGenerating a test scene image …")
        _, prov = generate(f"{style}. Medium shot: an American dad in a kurta waving at villagers in a Rajasthan village street, "
                           "sunny afternoon, friendly smiles", img, scfg)
        print(f"image from: {prov} → {img.resolve()}")
    else:
        img = Path(arg)
        if not img.exists():
            sys.exit(f"\nImage not found: {img}   (use --test auto to generate one)")
    print(f"\nLive test with {img} … (uses ~20-60 s of your free GPU quota)")
    kwargs = _build_args(params, img, "2D cartoon animation, gentle natural movement, character blinks and smiles", 4)
    result = c.predict(**kwargs, api_name=api_name)
    vid = result[0] if isinstance(result, (list, tuple)) else result
    if isinstance(vid, dict):
        vid = vid.get("video") or vid.get("path")
    out = Path("probe_test.mp4")
    shutil.copy(str(vid), out)
    print(f"OK → {out.resolve()}")
