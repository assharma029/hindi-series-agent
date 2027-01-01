"""Episode writer with continuity: story bible (series.yaml) + running memory (state/series.json).

Output for one episode:
{
  "title_en": "...", "title_hi": "...",
  "scenes": [
     {"image_prompt": "...English, who is in the scene + what they do + where, everyone facing the viewer...", "caption_en": "<= 14 words",
      "lines": [{"speaker": "narrator|michael|emma|...", "text": "Hindi (Devanagari)"}]}
  ],
  "summary_en": "2-3 sentence summary of what happened (for memory)",
  "hook_en": "one line: the open thread the next episode must pick up",
  "hashtags": [...]
}
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone, timedelta

from .script_generator import _gemini, _groq
from .utils import get_logger


def word_count(text: str) -> int:
    return len(str(text).split())  # whitespace words; works for Devanagari (re \\w splits on matras)

log = get_logger("story")
IST = timezone(timedelta(hours=5, minutes=30))

PROMPT = """You are the head writer of an animated Hindi web-series for YouTube Shorts / Reels.

SERIES BIBLE
Title: {title}
Premise: {premise}
Setting: {setting}
Characters (speaker key → who they are):
{characters}

MEMORY
Episodes so far: {n_prev}
Current arc plan: {arc}
Recent episode summaries (oldest → newest):
{summaries}
Open thread to pick up now: {hook}
Today's date: {today} (use it for seasons/festivals when natural)

TASK: write EPISODE {n} — a complete 2.5–3 minute mini-episode, {scenes} scenes.
Rules:
- All narration and dialogue in natural, simple spoken HINDI in Devanagari script (no Roman Hindi, no English sentences;
  a few common English words like "phone", "school" are fine). Michael's Hindi should be slightly broken/funny.
- WRITE FOR THE EAR, like a lively Hindi audio drama: short punchy lines (max 15 words), lots of dialogue, reactions and
  interjections ("अरे!", "हे भगवान!", "वाह!", "हाँ हाँ…"), rhetorical questions, a joke or surprise every scene.
  The narrator is a warm, slightly cheeky storyteller who talks TO the viewer ("अब देखिए…", "और फिर…").
- Scene 1 must open with a HOOK in the first line (a question, a shock or a funny image) — no slow setup.
- Total spoken words across all scenes: {wmin}–{wmax}. Each scene 2–6 lines. Mix narrator lines with character dialogue.
- Every line has "emotion": one of neutral, excited, happy, sad, worried, angry, surprised, whisper, shout, laugh.
  Vary them — at least 4 different emotions per episode.
- Every scene has "shot": "wide" or "medium" (no close-ups — characters must be shown with their bodies, facing the viewer). Use wide for arrivals/places/groups, medium for conversations.
- Continue the story: honour the memory and the open thread; do not repeat past plots; advance relationships a little.
- Every scene has "image_prompt": an ENGLISH description of ONE still picture for that scene: who is in frame (use the
  exact character names), what they are doing, where, time of day, mood. Concrete and visual. No text in image.
- Every scene has "caption_en": a short English subtitle (<= 14 words) summarising what is said in that scene.
- End with a small cliffhanger or warm beat and give "hook_en" for the next episode.
- Family-friendly, respectful of village life and of foreigners; humour from misunderstandings, never ridicule.
- "title_en" <= 50 chars, "title_hi" the same in Hindi. 6–10 hashtags without #.

Return ONLY valid JSON:
{{"title_en":"","title_hi":"","scenes":[{{"shot":"medium","image_prompt":"","caption_en":"","lines":[{{"speaker":"narrator","emotion":"neutral","text":""}}]}}],
 "summary_en":"","hook_en":"","hashtags":[]}}"""

ARC_PROMPT = """You plan an animated Hindi web-series. Bible premise: {premise}
Episodes written so far: {n}. Recent summaries:
{summaries}
Write a plan for the NEXT 12 episodes as 12 one-line beats (English), each a self-contained mini-story that advances a
gentle season-long arc (the family slowly becoming part of the village). Return ONLY JSON: {{"arc": ["beat 1", ...]}}"""


def _call(prompt: str, cfg: dict) -> str:
    scfg = cfg["script"]
    last = None
    chain = []
    for name in scfg["provider_order"]:
        if name == "gemini":
            chain += [("gemini", scfg["gemini_model"]), ("gemini", scfg.get("gemini_fallback_model", "gemini-2.5-flash-lite"))]
        elif name == "groq":
            chain += [("groq", scfg["groq_model"])]
    for name, model in chain:
        for attempt in range(2):
            try:
                return _gemini(prompt, model) if name == "gemini" else _groq(prompt, model)
            except Exception as e:  # noqa: BLE001
                last = e
                log.warning("%s/%s attempt %d failed: %s", name, model, attempt + 1, str(e)[:160])
                msg = str(e).lower()
                if "quota" in msg or "exhausted" in msg:
                    break  # daily quota gone — no point retrying this model
                # 503 "high demand" spikes usually clear within a minute; the main model writes far better
                # episodes than the fallbacks, so wait for it rather than dropping to lite/groq at once.
                time.sleep(20 if "429" in msg else (25 if ("503" in msg or "demand" in msg or "overloaded" in msg) else 3))
    raise RuntimeError(f"No LLM available: {last}")


def _repair_json(text: str) -> str:
    """Fix the mistakes small models make: curly quotes, trailing commas, single-quoted keys,
    and unescaped double quotes inside dialogue strings."""
    text = text.replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
    text = re.sub(r",\s*([}\]])", r"\1", text)                      # trailing commas
    text = re.sub(r"([{,]\s*)'([A-Za-z_][A-Za-z0-9_]*)'\s*:", r'\1"\2":', text)   # 'key': -> "key":
    text = re.sub(r"(:\s*)'([^'\"\n]*)'(\s*[,}\]])", r'\1"\2"\3', text)          # : 'value' -> : "value"
    out, in_str, i = [], False, 0
    while i < len(text):
        c = text[i]
        if in_str:
            if c == "\\" and i + 1 < len(text):
                out.append(c + text[i + 1]); i += 2; continue
            if c == '"':
                rest = text[i + 1:i + 40].lstrip()
                if rest[:1] in (",", "}", "]", ":", ""):       # a real closing quote
                    in_str = False
                else:                                        # a quote inside dialogue -> escape it
                    out.append('\\"'); i += 1; continue
            elif c == "\n":
                out.append("\\n"); i += 1; continue
        elif c == '"':
            in_str = True
        out.append(c); i += 1
    return "".join(out)


def _json(raw: str) -> dict:
    raw = re.sub(r"^```(?:json)?|```$", "", raw.strip(), flags=re.M).strip()
    body = raw[raw.find("{"): raw.rfind("}") + 1]
    try:
        return json.loads(body)
    except json.JSONDecodeError as e:
        try:
            data = json.loads(_repair_json(body))
            log.warning("JSON repaired (%s)", str(e)[:80])
            return data
        except json.JSONDecodeError:
            raise e


def plan_arc(bible: dict, memory: dict, cfg: dict) -> list[str]:
    summaries = "\n".join(f"- Ep {s['n']}: {s['summary']}" for s in memory["episodes"][-12:]) or "- (none yet)"
    arc = _json(_call(ARC_PROMPT.format(premise=bible["premise"], n=len(memory["episodes"]), summaries=summaries), cfg)).get("arc", [])
    log.info("New arc planned: %d beats", len(arc))
    return [str(a) for a in arc][:12]


def write_episode(bible: dict, memory: dict, cfg: dict) -> dict:
    n = len(memory["episodes"]) + 1
    chars = "\n".join(f"- {k}: {v.get('name', k)} — {v.get('role', 'narrator')}" for k, v in bible["characters"].items() if k != "narrator")
    chars = "- narrator: the storyteller (Hindi, warm)\n" + chars
    summaries = "\n".join(f"- Ep {s['n']}: {s['summary']}" for s in memory["episodes"][-8:]) or "- (this is the first episode)"
    arc = memory.get("arc") or []
    arc_txt = "\n".join(f"  {i + 1}. {b}" for i, b in enumerate(arc)) if arc else "(none — start the story: arrival in the village)"
    hook = memory["episodes"][-1]["hook"] if memory["episodes"] else "The family's taxi arrives at the village for the first time."
    prompt = PROMPT.format(
        title=bible["title"], premise=bible["premise"].strip(), setting=bible["setting"].strip(), characters=chars,
        n_prev=n - 1, arc=arc_txt, summaries=summaries, hook=hook, today=datetime.now(IST).strftime("%d %B %Y"),
        n=n, scenes=bible.get("scenes_per_episode", 8), wmin=bible["target_words_min"], wmax=bible["target_words_max"],
    )
    try:
        from .learning import lessons
        learned = lessons("script")
    except Exception:  # noqa: BLE001
        learned = []
    if learned:
        prompt += ("\n\nLESSONS FROM THIS SERIES' OWN PAST EPISODES (measured on real viewers; follow them):\n- "
                   + "\n- ".join(learned))
    valid_speakers = set(bible["characters"].keys())
    drafts = 4
    for attempt in range(drafts):
        try:
            ep = _json(_call(prompt, cfg))
            scenes = ep.get("scenes") or []
            assert len(scenes) >= 5, "too few scenes"
            for sc in scenes:
                sc["lines"] = [l for l in sc.get("lines", []) if str(l.get("text", "")).strip()]
                sc["shot"] = str(sc.get("shot", "medium")).lower().strip()
                if sc["shot"] == "closeup":
                    sc["shot"] = "medium"
                if sc["shot"] not in ("wide", "medium"):
                    sc["shot"] = "medium"
                for l in sc["lines"]:
                    l["emotion"] = str(l.get("emotion", "neutral")).lower().strip()
                    l["speaker"] = str(l.get("speaker", "narrator")).lower().strip()
                    if l["speaker"] not in valid_speakers or not bible["characters"][l["speaker"]].get("voice"):
                        l["speaker"] = "narrator"
                assert sc["lines"], "empty scene"
                sc["image_prompt"] = str(sc.get("image_prompt", "")).strip() or "village scene"
                sc["caption_en"] = str(sc.get("caption_en", "")).strip()[:120]
            words = sum(word_count(l["text"]) for sc in scenes for l in sc["lines"])
            wmax, wmin = bible["target_words_max"], bible["target_words_min"]
            if words > wmax * 1.15 and attempt < drafts - 1:
                raise ValueError(f"too long: {words} words (max {wmax})")
            if words < wmin * 0.7 and attempt < drafts - 1:  # a 170-word episode makes a 90 s video — ask for a fuller one
                raise ValueError(f"too short: {words} words (min {wmin})")
            if words > wmax * 1.15:  # last attempt: trim lines from the end of each scene, round-robin
                while words > wmax and any(len(sc["lines"]) > 1 for sc in scenes):
                    for sc in reversed(scenes):
                        if len(sc["lines"]) > 1 and words > wmax:
                            words -= word_count(sc["lines"].pop()["text"])
                log.warning("Trimmed episode to %d words", words)
            ep["_words"], ep["n"] = words, n
            ep["title_en"] = str(ep.get("title_en", f"Episode {n}"))[:60]
            ep["title_hi"] = str(ep.get("title_hi", ""))[:60]
            ep["summary_en"] = str(ep.get("summary_en", ""))[:500]
            ep["hook_en"] = str(ep.get("hook_en", ""))[:200]
            ep["hashtags"] = [re.sub(r"[^A-Za-z0-9]", "", str(h)) for h in ep.get("hashtags", [])][:10]
            log.info("Episode %d written: %r, %d scenes, %d words", n, ep["title_en"], len(scenes), words)
            return ep
        except Exception as e:  # noqa: BLE001
            log.warning("Episode draft %d rejected: %s", attempt + 1, str(e)[:160])
            prompt += (f"\n\nIMPORTANT: return the complete JSON exactly in the shape requested. The previous draft was rejected "
                       f"({str(e)[:80]}). Keep TOTAL spoken words between {bible['target_words_min']} and {bible['target_words_max']} — "
                       f"count them. " + ("Add more dialogue and detail to every scene." if "too short" in str(e)
                                           else "Only straight double quotes for JSON; inside spoken text use NO double quotes "
                                                "(use single quotes). No trailing commas." if isinstance(e, (json.JSONDecodeError, ValueError)) and "short" not in str(e) and "long" not in str(e)
                                           else "Shorter lines, fewer lines per scene."))
    raise RuntimeError("Could not get a valid episode from the writer.")
