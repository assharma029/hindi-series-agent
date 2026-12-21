#!/usr/bin/env python3
"""Animated Hindi web-series agent — writes, renders and publishes the next episode.

    python series_agent.py                 # next episode → YouTube, Instagram, Threads, Facebook (+ X draft link)
    python series_agent.py --no-upload     # render only (output/series/)
    python series_agent.py --dry-run       # write the episode JSON only (prints it), no audio/video
    python series_agent.py --platforms youtube,facebook

Memory lives in state/series.json (episode summaries, open hook, arc plan). It is committed back by the
workflow, so the story continues correctly across cloud runs.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote

import yaml
from dotenv import load_dotenv

from agent import series_assembler, story_engine, uploader_fb, uploader_ig, uploader_threads, uploader_yt
from agent.storage import PublicStorage
from agent.utils import ROOT, get_logger, load_config, slugify

log = get_logger("series")
STATE = ROOT / "state" / "series.json"
IST = timezone(timedelta(hours=5, minutes=30))


def load_memory() -> dict:
    if STATE.exists():
        try:
            return json.loads(STATE.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            pass
    return {"episodes": [], "arc": [], "arc_from": 0}


def save_memory(m: dict) -> None:
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(m, indent=2, ensure_ascii=False), encoding="utf-8")


def metadata(ep: dict, bible: dict) -> dict:
    """Shape the episode into what the uploaders expect (same keys as the trend agent's script dict)."""
    tags = list(dict.fromkeys(bible["publish"]["hashtags"] + ep.get("hashtags", [])))[:12]
    title = f"{bible['title']} Ep {ep['n']}: {ep['title_en']}"
    hi = f" | {ep['title_hi']}" if ep.get("title_hi") else ""
    desc = (f"Episode {ep['n']} — {ep['title_en']}{hi}\n\n{ep['summary_en']}\n\n"
            f"{bible['publish'].get('series_playlist_note', '')}\n{bible['publish'].get('description_footer', '')}")
    return {"title": title[:95], "description": desc, "tags": tags[:15], "hashtags": tags[:8], "segments": []}


def x_draft(ep: dict, bible: dict, links: list[dict]) -> None:
    """Add a one-tap X post for the episode to today's GitHub issue (reuses x_agent's issue helper)."""
    try:
        from agent.gh_issue import post_to_issue
        yt = next((r["url"] for r in links if r["platform"] == "youtube"), "")
        tags = " ".join(f"#{t}" for t in bible["publish"]["hashtags"][:3])
        text = f"{bible['title']} — Episode {ep['n']}: {ep['title_en']}\n{ep['summary_en'][:120]}…\n{tags}"
        if yt:
            text += f"\n{yt}"
        intent = "https://x.com/intent/post?text=" + quote(text[:270], safe="")
        line = (f"### 🎬 Series episode {ep['n']} · {datetime.now(IST).strftime('%H:%M')} IST\n\n> {text}\n\n**[▶ Post on X]({intent})**\n")
        post_to_issue(datetime.now(IST).strftime("%Y-%m-%d"), line)
    except Exception as e:  # noqa: BLE001
        log.warning("X draft skipped: %s", str(e)[:120])


def main() -> int:
    load_dotenv(ROOT / ".env")
    cfg = load_config()
    scfg = cfg.get("series", {})
    bible = yaml.safe_load((ROOT / scfg.get("bible", "series.yaml")).read_text(encoding="utf-8"))
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--platforms", default="youtube,instagram,threads,facebook,x")
    ap.add_argument("--keep-work", action="store_true")
    args = ap.parse_args()
    platforms = {p.strip() for p in args.platforms.split(",") if p.strip()}

    mem = load_memory()
    n = len(mem["episodes"]) + 1
    if not mem.get("arc") or n - mem.get("arc_from", 0) > len(mem["arc"]):
        try:
            mem["arc"], mem["arc_from"] = story_engine.plan_arc(bible, mem, cfg), n - 1
        except Exception as e:  # noqa: BLE001
            log.warning("Arc planning skipped: %s", str(e)[:120])

    t0 = time.time()
    ep = story_engine.write_episode(bible, mem, cfg)
    if args.dry_run:
        print(json.dumps(ep, indent=2, ensure_ascii=False))
        return 0

    slug = slugify(ep["title_en"])
    workdir = ROOT / "work" / f"ep{n:03d}-{slug}"
    out_path = ROOT / "output" / "series" / f"ep{n:03d}-{slug}.mp4"
    video = series_assembler.assemble_episode(ep, bible, scfg, workdir, out_path)
    meta = metadata(ep, bible)
    (out_path.with_suffix(".json")).write_text(json.dumps(ep, indent=2, ensure_ascii=False), encoding="utf-8")

    results: list[dict] = []
    if not args.no_upload:
        if "youtube" in platforms and cfg["publish"]["youtube"]["enabled"]:
            try:
                cfg_yt = json.loads(json.dumps(cfg)); cfg_yt["publish"]["youtube"]["category_id"] = bible["publish"].get("youtube_category_id", "1")
                results.append(uploader_yt.upload(video, meta, cfg_yt))
            except Exception as e:  # noqa: BLE001
                log.error("YouTube failed: %s", str(e)[:300])
        url_platforms = [p for p in ("instagram", "threads", "facebook") if p in platforms and cfg["publish"].get(p, {}).get("enabled")]
        if url_platforms:
            storage = public_url = None
            try:
                storage = PublicStorage(); public_url = storage.upload(out_path)
                log.info("Temporary public URL ready (for %s)", ", ".join(url_platforms))
            except Exception as e:  # noqa: BLE001
                log.error("Public hosting failed: %s", str(e)[:200])
            if public_url:
                ups = {"instagram": uploader_ig.upload, "threads": uploader_threads.upload, "facebook": uploader_fb.upload}
                try:
                    for p in url_platforms:
                        try:
                            results.append(ups[p](video, meta, cfg, public_url))
                        except Exception as e:  # noqa: BLE001
                            log.error("%s failed: %s", p.capitalize(), str(e)[:300])
                finally:
                    storage.delete(public_url)
        if "x" in platforms and os.environ.get("GITHUB_TOKEN"):
            x_draft(ep, bible, results)

    # ---- memory: only remember the episode if it was rendered (so numbering never skips) --------------
    mem["episodes"].append({"n": n, "title": ep["title_en"], "summary": ep["summary_en"], "hook": ep["hook_en"],
                           "date": datetime.now(IST).strftime("%Y-%m-%d"), "words": ep["_words"],
                           "links": {r["platform"]: r["url"] for r in results}})
    save_memory(mem)
    if not args.keep_work:
        shutil.rmtree(workdir, ignore_errors=True)
    log.info("Episode %d done in %.0fs → %s | %s", n, time.time() - t0, out_path.name,
             ", ".join(r["url"] for r in results) or "not published")
    return 0


if __name__ == "__main__":
    sys.exit(main())
