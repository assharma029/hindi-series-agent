"""Weekly learning loop for the series: pull last month's numbers from YouTube (Data + Analytics
APIs) and Instagram insights for every published episode, score each against the channel median, and
turn that into plain-language lessons the story writer reads, plus bounded weights for the report.

    python -m agent.learning            # writes state/weights.json, state/learnings.md, state/performance.json, opens a report issue
    python -m agent.learning --dry-run  # prints the report only

Dimensions learned for a serial: which characters carry an episode, the setting, the posting slot and
the length bucket. Nothing is learned until MIN_VIDEOS episodes have numbers."""
from __future__ import annotations

import argparse
import json
import os
import re
import statistics
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

from .utils import ROOT, env, get_logger

log = get_logger("learning")

YT_DATA = "https://www.googleapis.com/youtube/v3"
YT_ANALYTICS = "https://youtubeanalytics.googleapis.com/v2/reports"
STATE_DIR = ROOT / "state"
WEIGHTS_FILE = STATE_DIR / "weights.json"
LEARNINGS_FILE = STATE_DIR / "learnings.md"
PERFORMANCE_FILE = STATE_DIR / "performance.json"
REPORT_FILE = STATE_DIR / "weekly_report.md"

DIMENSIONS = ("lead", "setting", "slot", "length")
STRENGTH, K = 0.5, 4.0
LOW, HIGH = 0.7, 1.4
MIN_VIDEOS = 6


# ------------------------------------------------------------------ reading what the daily runs use
def learning_on() -> bool:
    return env("LEARNING", "1").lower() in ("1", "true", "yes", "on")


def weights() -> dict:
    """{dimension: {value: weight}} or {} when the loop is off or has not run yet."""
    if not learning_on() or not WEIGHTS_FILE.exists():
        return {}
    try:
        data = json.loads(WEIGHTS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {d: {k: float(v) for k, v in (data.get(d) or {}).items()} for d in DIMENSIONS}


def lessons(tag: str | None = None) -> list[str]:
    if not learning_on() or not LEARNINGS_FILE.exists():
        return []
    lines = [l.strip() for l in LEARNINGS_FILE.read_text(encoding="utf-8").splitlines() if l.strip()]
    if tag:
        lines = [l.replace(f"[{tag}]", "").strip() for l in lines if l.startswith(f"[{tag}]")]
    return lines


# ------------------------------------------------------------------ data pull
def _get(url, token=None, params=None, timeout=60):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    r = requests.get(url, headers=headers, params=params or {}, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code} {r.text[:200]}")
    return r.json()


def yt_access_token() -> str:
    r = requests.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "client_id": env("YT_CLIENT_ID", required=True), "client_secret": env("YT_CLIENT_SECRET", required=True),
        "refresh_token": env("YT_REFRESH_TOKEN", required=True), "grant_type": "refresh_token"})
    if r.status_code != 200:
        raise RuntimeError(f"YouTube token refresh failed: {r.status_code} {r.text[:200]}")
    return r.json()["access_token"]


def _iso_duration(text):
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", text or "")
    if not m:
        return 0
    h, mi, s = (int(x or 0) for x in m.groups())
    return h * 3600 + mi * 60 + s


def youtube_basic(token, video_ids):
    out = {}
    ids = [v for v in video_ids if v]
    for i in range(0, len(ids), 50):
        data = _get(f"{YT_DATA}/videos", token, {"part": "statistics,contentDetails,snippet,status",
                                               "id": ",".join(ids[i:i + 50]), "maxResults": 50})
        for item in data.get("items", []):
            st = item.get("statistics", {})
            out[item["id"]] = {"views": int(st.get("viewCount", 0)), "likes": int(st.get("likeCount", 0)),
                               "comments": int(st.get("commentCount", 0)),
                               "duration": _iso_duration(item.get("contentDetails", {}).get("duration")),
                               "published_at": item.get("snippet", {}).get("publishedAt"),
                               "privacy": item.get("status", {}).get("privacyStatus"),
                               "title": item.get("snippet", {}).get("title")}
    return out


def youtube_analytics(token, video_ids, start, end):
    ids = [v for v in video_ids if v]
    out = {}
    try:
        for i in range(0, len(ids), 200):
            data = _get(YT_ANALYTICS, token, {
                "ids": "channel==MINE", "startDate": start.strftime("%Y-%m-%d"), "endDate": end.strftime("%Y-%m-%d"),
                "metrics": "views,averageViewPercentage,subscribersGained,likes,shares",
                "dimensions": "video", "filters": "video==" + ",".join(ids[i:i + 200]), "maxResults": 200})
            cols = [c["name"] for c in data.get("columnHeaders", [])]
            for row in data.get("rows", []):
                rec = dict(zip(cols, row))
                out[rec.pop("video")] = {"avg_view_pct": float(rec.get("averageViewPercentage", 0)),
                                         "subs_gained": int(rec.get("subscribersGained", 0)),
                                         "shares": int(rec.get("shares", 0))}
    except RuntimeError as exc:
        if "403" in str(exc) or "insufficient" in str(exc).lower():
            log.warning("YouTube Analytics is not enabled for this token (re-run scripts/get_youtube_token.py to add "
                        "the yt-analytics.readonly scope); using view counts only")
            return {}
        raise
    return out


def youtube_retention(token, video_id, start, end):
    try:
        data = _get(YT_ANALYTICS, token, {
            "ids": "channel==MINE", "startDate": start.strftime("%Y-%m-%d"), "endDate": end.strftime("%Y-%m-%d"),
            "metrics": "audienceWatchRatio", "dimensions": "elapsedVideoTimeRatio", "filters": f"video=={video_id}"})
    except RuntimeError:
        return []
    return [(float(r[0]), float(r[1])) for r in data.get("rows", [])]


def half_audience_ratio(curve):
    if not curve:
        return None
    start = curve[0][1] or 1.0
    for ratio, watch in curve:
        if watch < 0.5 * start:
            return ratio
    return 1.0


def _ig_base():
    return env("IG_GRAPH_BASE", "https://graph.facebook.com").rstrip("/") + "/" + env("IG_API_VERSION", "v21.0")


def instagram_media(limit=150):
    if not (env("IG_ACCESS_TOKEN") and env("IG_USER_ID")):
        return {}
    out, url = {}, f"{_ig_base()}/{env('IG_USER_ID')}/media"
    params = {"fields": "id,permalink,timestamp", "limit": 50, "access_token": env("IG_ACCESS_TOKEN")}
    while url and len(out) < limit:
        data = _get(url, params=params)
        for m in data.get("data", []):
            out[m["id"]] = m
        url = data.get("paging", {}).get("next")
        params = {}
    return out


def instagram_insights(media_id):
    for metrics in ("views,reach,likes,saved,shares,comments", "plays,reach,likes,saved,shares,comments"):
        try:
            data = _get(f"{_ig_base()}/{media_id}/insights", params={"metric": metrics, "access_token": env("IG_ACCESS_TOKEN")})
        except RuntimeError:
            continue
        out = {}
        for item in data.get("data", []):
            values = item.get("values") or [{}]
            out[item.get("name")] = int(values[0].get("value", 0) or 0)
        if "views" in out and "plays" not in out:
            out["plays"] = out["views"]
        return out
    return {}


# ------------------------------------------------------------------ records from this channel's history
def length_bucket(seconds):
    if not seconds:
        return None
    return "under90s" if seconds < 90 else "90to150s" if seconds <= 150 else "over150s"


def _yt_id(url):
    m = re.search(r"(?:youtu\.be/|v=)([A-Za-z0-9_-]{6,})", url or "")
    return m.group(1) if m else None


def _ig_id(url):
    m = re.search(r"/reel/(\d+)", url or "")
    return m.group(1) if m else None


def history_entries(memory: dict, cfg: dict | None = None) -> list[dict]:
    """One record per published episode from state/series.json, with its dimensions. Newer episodes carry
    `lead` (the character with the most lines), `setting` and `slot` written by the agent; older ones
    get what can be derived."""
    out = []
    for e in memory.get("episodes", []):
        links = e.get("links") or {}
        vid = _yt_id(links.get("youtube"))
        if not vid:
            continue
        out.append({"date": e.get("date"), "topic": e.get("title"), "episode": e.get("n"), "video_id": vid,
                    "lead": e.get("lead") or "?", "setting": e.get("setting") or "?", "slot": e.get("slot") or "?",
                    "length": None, "words": e.get("words"), "ig_id": _ig_id(links.get("instagram"))})
    return out


def collect(entries, token, days=28):
    now = datetime.now(timezone.utc)
    start, end = now - timedelta(days=days + 1), now
    ids = [e["video_id"] for e in entries]
    basic = youtube_basic(token, ids) if ids else {}
    analytics = youtube_analytics(token, ids, start, end) if ids else {}
    ig_media = {}
    try:
        ig_media = instagram_media()
    except Exception as exc:  # noqa: BLE001
        log.warning("Instagram media list failed: %s", str(exc)[:120])
    records = []
    for e in entries:
        b = basic.get(e["video_id"])
        if not b or b.get("privacy") not in ("public", "unlisted"):
            continue
        try:
            when = datetime.fromisoformat((b.get("published_at") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        age = (now - when).total_seconds() / 86400
        if age < 2 or age > days + 7:
            continue
        rec = {**e, **b, "age_days": round(age, 1)}
        rec["length"] = rec.get("length") or length_bucket(b.get("duration"))
        rec.update(analytics.get(e["video_id"], {}))
        if analytics:
            curve = youtube_retention(token, e["video_id"], start, end)
            ratio = half_audience_ratio(curve)
            rec["half_audience_seconds"] = round(ratio * b["duration"]) if ratio is not None and b.get("duration") else None
        if e.get("ig_id") and e["ig_id"] in ig_media:
            try:
                rec["ig"] = {"id": e["ig_id"], **instagram_insights(e["ig_id"])}
            except Exception as exc:  # noqa: BLE001
                log.info("Instagram insights failed for %s: %s", e["ig_id"], str(exc)[:100])
        records.append(rec)
    log.info("analytics: %d published videos in the last %d days with numbers", len(records), days)
    return records


# ------------------------------------------------------------------ scoring
def _median(values):
    values = [v for v in values if v is not None]
    return statistics.median(values) if values else None


def _ratio(value, median):
    if value is None or not median:
        return None
    return max(0.33, min(2.5, value / median))


def score_videos(records):
    for r in records:
        age = max(1.0, min(14.0, r.get("age_days") or 1.0))
        views = max(1, r.get("views", 0))
        r["views_per_day"] = r.get("views", 0) / age
        r["likes_per_1k"] = 1000.0 * r.get("likes", 0) / views
        r["subs_per_1k"] = 1000.0 * r["subs_gained"] / views if r.get("subs_gained") is not None else None
        ig = r.get("ig") or {}
        plays = ig.get("plays")
        r["ig_plays_per_day"] = plays / age if plays else None
        r["ig_engage_per_1k"] = (1000.0 * (ig.get("saved", 0) + ig.get("shares", 0) + ig.get("comments", 0)) / plays
                                 if plays else None)
    metrics = {"views_per_day": 0.35, "avg_view_pct": 0.25, "subs_per_1k": 0.15, "likes_per_1k": 0.05,
               "ig_plays_per_day": 0.15, "ig_engage_per_1k": 0.05}
    medians = {m: _median([r.get(m) for r in records]) for m in metrics}
    for r in records:
        parts = [(w, _ratio(r.get(m), medians[m])) for m, w in metrics.items()]
        parts = [(w, x) for w, x in parts if x is not None]
        total = sum(w for w, _ in parts)
        r["index"] = round(sum(w * x for w, x in parts) / total, 3) if total else 1.0
    return medians


def group_weights(records):
    out = {}
    for dim in DIMENSIONS:
        groups = {}
        for r in records:
            if r.get(dim):
                groups.setdefault(str(r[dim]), []).append(r["index"])
        out[dim] = {}
        for key, idx in groups.items():
            n, mean = len(idx), sum(idx) / len(idx)
            w = 1.0 + STRENGTH * (mean - 1.0) * (n / (n + K))
            out[dim][key] = {"weight": round(max(LOW, min(HIGH, w)), 3), "n": n, "mean_index": round(mean, 2)}
    return out


def make_lessons(records, medians, weights):
    out = []
    half = _median([r.get("half_audience_seconds") for r in records])
    pct = _median([r.get("avg_view_pct") for r in records])
    if half is not None:
        if half < 30:
            out.append(f"[script] Half the audience is gone by about {half:.0f} seconds. Open the episode inside the "
                       "funniest or tensest moment (no scene-setting narration first), and put a laugh or a shock in "
                       "every scene.")
        elif half < 70:
            out.append(f"[script] Half the audience leaves by about {half:.0f} seconds. Make scene one the hook with a "
                       "clear comic problem; keep narration lines to one sentence.")
        else:
            out.append(f"[script] Retention is healthy: half the audience stays past {half:.0f} seconds.")
    if pct is not None and pct < 40:
        out.append(f"[script] Average view is only {pct:.0f}% of the episode: fewer, punchier lines; end scenes on a "
                   "question or a gag, not an explanation.")
    lengths = weights.get("length", {})
    if len(lengths) >= 2:
        best = max(lengths.items(), key=lambda kv: kv[1]["mean_index"])
        if best[1]["mean_index"] >= 1.15:
            out.append(f"[script] Episodes in the {best[0]} range perform best ({best[1]['mean_index']:.2f}× the median, "
                       f"n={best[1]['n']}); write to that length.")
    for dim, label, hint in (("lead", "Episodes led by", "give them the central role more often"),
                             ("setting", "Episodes set in", "return to that setting more often")):
        groups = {k: v for k, v in weights.get(dim, {}).items() if k != "?"}
        if len(groups) >= 2:
            ranked = sorted(groups.items(), key=lambda kv: -kv[1]["mean_index"])
            top, bottom = ranked[0], ranked[-1]
            if top[1]["mean_index"] - bottom[1]["mean_index"] >= 0.25:
                out.append(f"[script] {label} '{top[0]}' perform best ({top[1]['mean_index']:.2f}×, n={top[1]['n']}); "
                           f"'{bottom[0]}' weakest ({bottom[1]['mean_index']:.2f}×, n={bottom[1]['n']}). {hint.capitalize()}.")
    slots = {k: v for k, v in weights.get("slot", {}).items() if k != "?"}
    if len(slots) >= 2:
        ranked = sorted(slots.items(), key=lambda kv: -kv[1]["mean_index"])
        if ranked[0][1]["mean_index"] - ranked[-1][1]["mean_index"] >= 0.25:
            out.append(f"[selection] Posting slot '{ranked[0][0]}' outperforms '{ranked[-1][0]}' "
                       f"({ranked[0][1]['mean_index']:.2f}× vs {ranked[-1][1]['mean_index']:.2f}×).")
    return out


def report_text(records, medians, weights, lessons_list, days):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    lines = [f"## Weekly performance review — {now}", "", f"{len(records)} published videos from the last {days} days.", ""]
    if medians.get("views_per_day"):
        lines.append(f"Median: **{medians['views_per_day']:.1f} views/day**"
                     + (f", **{medians['avg_view_pct']:.0f}%** average view" if medians.get("avg_view_pct") else "")
                     + (f", **{medians['ig_plays_per_day']:.0f}** Instagram plays/day" if medians.get("ig_plays_per_day") else "") + ".")
    lines += ["", "| index | views | avg view | IG plays | lead / setting / slot | episode |", "|---|---|---|---|---|---|"]
    for r in sorted(records, key=lambda r: -r["index"]):
        pct = f"{r['avg_view_pct']:.0f}%" if r.get("avg_view_pct") is not None else "–"
        lines.append(f"| {r['index']:.2f} | {r.get('views', 0)} | {pct} | {(r.get('ig') or {}).get('plays', '')} | "
                     f"{r.get('lead')} / {r.get('setting')} / {r.get('slot')} | [Ep {r.get('episode')}: {(r.get('topic') or '')[:50]}](https://youtu.be/{r['video_id']}) |")
    lines += ["", "### Weights now in use", ""]
    for dim in DIMENSIONS:
        if weights.get(dim):
            lines.append(f"- **{dim}**: " + ", ".join(f"{k} → {v['weight']}" for k, v in
                                                       sorted(weights[dim].items(), key=lambda kv: -kv[1]["weight"])))
    lines += ["", "### Lessons the prompts will read", ""] + [f"- {l}" for l in lessons_list] + [
        "", "_Weights stay within 0.7–1.4 and move little while samples are small. Edit `state/weights.json` or "
        "`state/learnings.md` to override; set `LEARNING=off` to pause the loop._"]
    return "\n".join(lines)


def open_issue(title, body):
    tok, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not (tok and repo):
        return
    r = requests.post(f"https://api.github.com/repos/{repo}/issues", timeout=30,
                      headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"},
                      json={"title": title, "body": body})
    if r.status_code == 201:
        log.info("report issue: %s", r.json()["html_url"])
    else:
        log.warning("report issue not opened: %s %s", r.status_code, r.text[:120])


def main(argv=None):
    load_dotenv(ROOT / ".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--days", type=int, default=int(env("LEARN_DAYS", "28")))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    mem_file = STATE_DIR / "series.json"
    memory = json.loads(mem_file.read_text(encoding="utf-8")) if mem_file.exists() else {}
    entries = history_entries(memory)
    records = collect(entries, yt_access_token(), days=args.days)
    if len(records) < MIN_VIDEOS:
        log.info("only %d videos with numbers (need %d): nothing learned yet", len(records), MIN_VIDEOS)
        return 0
    medians = score_videos(records)
    w = group_weights(records)
    lessons_list = make_lessons(records, medians, w)
    report = report_text(records, medians, w, lessons_list, args.days)
    if args.dry_run:
        print(report)
        return 0
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    STATE_DIR.mkdir(exist_ok=True)
    WEIGHTS_FILE.write_text(json.dumps({"updated": stamp, "videos_used": len(records),
                                        **{d: {k: v["weight"] for k, v in w[d].items()} for d in DIMENSIONS}}, indent=1))
    LEARNINGS_FILE.write_text("\n".join(lessons_list) + "\n", encoding="utf-8")
    PERFORMANCE_FILE.write_text(json.dumps({"updated": stamp, "medians": medians, "videos": records}, indent=1, ensure_ascii=False))
    REPORT_FILE.write_text(report, encoding="utf-8")
    log.info("learned from %d videos: weights and lessons written", len(records))
    open_issue(f"Weekly performance review {stamp[:10]}", report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
