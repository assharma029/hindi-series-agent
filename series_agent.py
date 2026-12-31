#!/usr/bin/env python3
"""Animated Hindi web-series agent — writes, renders and publishes the next episode.

    python series_agent.py --prepare 3      # write + render the next 3 episodes and queue them (early morning, GPU is free)
    python series_agent.py --publish-queued # post the oldest queued episode (posting-time runs; renders now if queue empty)
    python series_agent.py                 # render + post the next episode right now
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


def _write_next(bible: dict, cfg: dict, mem: dict) -> tuple[int, dict]:
    n = len(mem["episodes"]) + 1
    if not mem.get("arc") or n - mem.get("arc_from", 0) > len(mem["arc"]):
        try:
            mem["arc"], mem["arc_from"] = story_engine.plan_arc(bible, mem, cfg), n - 1
        except Exception as e:  # noqa: BLE001
            log.warning("Arc planning skipped: %s", str(e)[:120])
    return n, story_engine.write_episode(bible, mem, cfg)


def _render(n: int, ep: dict, bible: dict, scfg: dict) -> tuple[dict, Path]:
    slug = slugify(ep["title_en"])
    workdir = ROOT / "work" / f"ep{n:03d}-{slug}"
    out_path = ROOT / "output" / "series" / f"ep{n:03d}-{slug}.mp4"
    video = series_assembler.assemble_episode(ep, bible, scfg, workdir, out_path)
    out_path.with_suffix(".json").write_text(json.dumps(ep, indent=2, ensure_ascii=False), encoding="utf-8")
    return video, workdir


def _publish(video: dict, ep: dict, bible: dict, cfg: dict, platforms: set[str], public_url: str | None = None) -> list[dict]:
    """Post to every enabled platform. public_url: an already-hosted copy of the video (queued episode); else we host it briefly."""
    meta = metadata(ep, bible)
    results: list[dict] = []
    if "youtube" in platforms and cfg["publish"]["youtube"]["enabled"]:
        try:
            cfg_yt = json.loads(json.dumps(cfg)); cfg_yt["publish"]["youtube"]["category_id"] = bible["publish"].get("youtube_category_id", "1")
            results.append(uploader_yt.upload(video, meta, cfg_yt))
        except Exception as e:  # noqa: BLE001
            log.error("YouTube failed: %s", str(e)[:300])
    url_platforms = [p for p in ("instagram", "threads", "facebook") if p in platforms and cfg["publish"].get(p, {}).get("enabled")]
    if url_platforms:
        storage = temp_url = None
        if not public_url:
            try:
                storage = PublicStorage(); temp_url = public_url = storage.upload(Path(video["path"]))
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
                if storage and temp_url:
                    storage.delete(temp_url)
    if "x" in platforms and os.environ.get("GITHUB_TOKEN"):
        x_draft(ep, bible, results)
    return results


SETTINGS = ["school", "haveli", "kitchen", "field", "market", "temple", "panchayat", "well", "street", "courtyard",
            "rooftop", "bus", "fair", "river", "home"]


def _episode_facts(ep: dict) -> dict:
    """What the weekly learning loop groups episodes by: the character with the most lines and the main setting."""
    counts: dict[str, int] = {}
    places: dict[str, int] = {}
    for sc in ep.get("scenes", []):
        for l in sc.get("lines", []):
            sp = str(l.get("speaker", "")).lower()
            if sp and sp != "narrator":
                counts[sp] = counts.get(sp, 0) + 1
        text = (sc.get("image_prompt", "") + " " + sc.get("caption_en", "")).lower()
        for place in SETTINGS:
            if place in text:
                places[place] = places.get(place, 0) + 1
    return {"lead": max(counts, key=counts.get) if counts else "?",
            "setting": max(places, key=places.get) if places else "?"}


def _remember(mem: dict, n: int, ep: dict, status: str, results: list[dict], queue: dict | None = None) -> None:
    mem["episodes"].append({"n": n, "title": ep["title_en"], "summary": ep["summary_en"], "hook": ep["hook_en"],
                           "date": datetime.now(IST).strftime("%Y-%m-%d"), "words": ep["_words"], "status": status,
                           **_episode_facts(ep), "slot": datetime.now(IST).strftime("%Hh") if status == "published" else "",
                           "queue": queue or {}, "links": {r["platform"]: r["url"] for r in results}})
    save_memory(mem)


def _download(url: str, dest: Path) -> Path:
    import requests
    dest.parent.mkdir(parents=True, exist_ok=True)
    with requests.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)
    return dest


def prepare(count: int, bible: dict, cfg: dict, scfg: dict, keep_work: bool) -> int:
    """Write + render the next `count` episodes and park them in the public bucket for the posting-time runs.
    Run this when Kaggle's GPU queue is short (early morning UTC); posting then takes 5 minutes whatever the hour."""
    storage = PublicStorage()
    for _ in range(count):
        mem = load_memory()
        t0 = time.time()
        n, ep = _write_next(bible, cfg, mem)
        video, workdir = _render(n, ep, bible, scfg)
        out = Path(video["path"])
        q = {"video": storage.upload(out, prefix="queue"),
             "json": storage.upload(out.with_suffix(".json"), prefix="queue"),
             "thumb": storage.upload(Path(video["thumbnail"]), prefix="queue") if Path(video["thumbnail"]).exists() else ""}
        _remember(mem, n, ep, "queued", [], q)
        if not keep_work:
            shutil.rmtree(workdir, ignore_errors=True)
        log.info("Episode %d prepared in %.0fs and queued → %s", n, time.time() - t0, out.name)
    return 0


def publish_queued(bible: dict, cfg: dict, scfg: dict, platforms: set[str], keep_work: bool) -> int:
    """Post the oldest queued episode. If nothing is queued, make one now (slower, but the slot is never missed)."""
    mem = load_memory()
    dl = ROOT / "output" / "series"
    while True:
        queued = [e for e in mem["episodes"] if e.get("status") == "queued" and e.get("queue", {}).get("video")]
        if not queued:
            log.warning("Nothing queued — rendering now instead (run `--prepare` earlier in the day to avoid this)")
            return publish_now(bible, cfg, scfg, platforms, keep_work)
        e = min(queued, key=lambda x: x["n"])
        n, q = e["n"], e["queue"]
        try:
            ep = json.loads(_download(q["json"], dl / f"ep{n:03d}.json").read_text(encoding="utf-8"))
            slug = slugify(ep["title_en"])
            out = _download(q["video"], dl / f"ep{n:03d}-{slug}.mp4")
            thumb = _download(q["thumb"], out.with_suffix(".jpg")) if q.get("thumb") else out.with_suffix(".jpg")
            break
        except Exception as exc:  # noqa: BLE001
            # the files are gone from the bucket (cleaned up by hand, or a crash after deletion): don't die on it
            log.warning("queued episode %d is missing from the bucket (%s) — skipping it", n, str(exc)[:120])
            e.update({"status": "lost", "queue": {}})
            save_memory(mem)
    t0 = time.time()
    from agent.utils import probe_duration
    video = {"path": out, "thumbnail": thumb, "duration": probe_duration(out), "width": 1080, "height": 1920}
    log.info("Publishing queued episode %d: %s", n, ep["title_en"])
    results = _publish(video, ep, bible, cfg, platforms, public_url=q["video"])
    e.update({"status": "published", "queue": {}, "links": {r["platform"]: r["url"] for r in results},
              "date": datetime.now(IST).strftime("%Y-%m-%d"), "slot": datetime.now(IST).strftime("%Hh")})
    save_memory(mem)
    storage = PublicStorage()
    for key in ("video", "json", "thumb"):
        if q.get(key):
            try:
                storage.delete(q[key])
            except Exception as exc:  # noqa: BLE001
                log.warning("could not delete %s: %s", q[key], str(exc)[:80])
    log.info("Episode %d published in %.0fs | %s", n, time.time() - t0, ", ".join(r["url"] for r in results) or "nothing published")
    return 0


def publish_now(bible: dict, cfg: dict, scfg: dict, platforms: set[str], keep_work: bool, no_upload: bool = False) -> int:
    mem = load_memory()
    t0 = time.time()
    n, ep = _write_next(bible, cfg, mem)
    video, workdir = _render(n, ep, bible, scfg)
    results = [] if no_upload else _publish(video, ep, bible, cfg, platforms)
    _remember(mem, n, ep, "rendered" if no_upload else "published", results)
    if not keep_work:
        shutil.rmtree(workdir, ignore_errors=True)
    log.info("Episode %d done in %.0fs → %s | %s", n, time.time() - t0, Path(video["path"]).name,
             ", ".join(r["url"] for r in results) or "not published")
    return 0


def main() -> int:
    load_dotenv(ROOT / ".env")
    cfg = load_config()
    scfg = cfg.get("series", {})
    bible = yaml.safe_load((ROOT / scfg.get("bible", "series.yaml")).read_text(encoding="utf-8"))
    ap = argparse.ArgumentParser()
    ap.add_argument("--prepare", type=int, nargs="?", const=1, metavar="N", help="write+render N episodes and queue them (no posting)")
    ap.add_argument("--publish-queued", action="store_true", help="post the oldest queued episode (renders now if the queue is empty)")
    ap.add_argument("--no-upload", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--platforms", default="youtube,instagram,threads,facebook,x")
    ap.add_argument("--keep-work", action="store_true")
    args = ap.parse_args()
    platforms = {p.strip() for p in args.platforms.split(",") if p.strip()}

    if args.dry_run:
        n, ep = _write_next(bible, cfg, load_memory())
        print(json.dumps(ep, indent=2, ensure_ascii=False))
        return 0
    if args.prepare:
        return prepare(args.prepare, bible, cfg, scfg, args.keep_work)
    if args.publish_queued:
        return publish_queued(bible, cfg, scfg, platforms, args.keep_work)
    return publish_now(bible, cfg, scfg, platforms, args.keep_work, no_upload=args.no_upload)


if __name__ == "__main__":
    sys.exit(main())
