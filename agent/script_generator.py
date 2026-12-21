"""Step 2 — Script writing.

Provider chain (first one that works wins):
  gemini   -> Google AI Studio free tier (GEMINI_API_KEY)
  groq     -> Groq free tier, OpenAI-compatible (GROQ_API_KEY)
  ollama   -> local open-source model (only when running on your own PC)
  template -> no-LLM emergency fallback built from the trend headlines

Output is a dict:
{
  "title": str, "description": str, "tags": [..], "hashtags": [..],
  "segments": [ {"narration": str, "broll_query": str, "on_screen": str}, ... ]
}
"""
from __future__ import annotations

import json
import re
import time

import requests

from .utils import env, get_logger, word_count

log = get_logger("script")

PROMPT = """You are a scriptwriter for short documentary-style explainer videos (2-3 minutes).

TOPIC: {title}
CONTEXT (headlines/snippets gathered today):
{context}

Write an original, factual, engaging narration script in {language}. Rules:
- Total narration {wmin}-{wmax} words. Normal speaking pace. No filler, no clickbait lies.
- Start with a 1-2 sentence hook. End with a one-line takeaway or question for comments.
- Split into 7-10 segments. Each segment: 30-60 words of narration, a 2-4 word stock-footage
  search query ("broll_query": concrete, visual, e.g. "city traffic aerial", NOT abstract words),
  and a 2-5 word on-screen label.
- Do not invent statistics you are unsure of; say "reports suggest" rather than fake precision.
- Avoid anything defamatory, medical/financial advice, or graphic content.

Return ONLY valid JSON (no markdown fences) with this exact shape:
{{
  "title": "YouTube title, <= 70 chars, curiosity-driven but honest",
  "description": "2-3 sentence description",
  "tags": ["8-12 single or two-word tags"],
  "hashtags": ["5-8 hashtags without #"],
  "segments": [{{"narration": "...", "broll_query": "...", "on_screen": "..."}}]
}}"""


# --------------------------------------------------------------------------- providers
def _gemini(prompt: str, model: str) -> str:
    key = env("GEMINI_API_KEY", required=True)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
    body = {"contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.8, "responseMimeType": "application/json"}}
    r = requests.post(url, json=body, timeout=150)
    if r.status_code in (429, 503):
        try:
            msg = r.json()["error"]["message"][:140]
        except Exception:  # noqa: BLE001
            msg = r.text[:140]
        raise RuntimeError(f"Gemini {r.status_code}: {msg}")
    r.raise_for_status()
    return r.json()["candidates"][0]["content"]["parts"][0]["text"]


def _groq(prompt: str, model: str) -> str:
    key = env("GROQ_API_KEY", required=True)
    body = {"model": model, "messages": [{"role": "system", "content": "Reply with a single JSON object and nothing else."},
                                         {"role": "user", "content": prompt}],
            "temperature": 0.8, "max_completion_tokens": 8000}
    if "gpt-oss" in model:
        body["reasoning_effort"] = "low"          # reasoning models: keep thinking short so the answer fits
    r = requests.post("https://api.groq.com/openai/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                      json=body, timeout=120)
    if r.status_code == 429:
        raise RuntimeError("Groq free-tier rate limit hit (429)")
    if r.status_code >= 400:
        raise RuntimeError(f"Groq {r.status_code}: {r.text[:160]}")
    return r.json()["choices"][0]["message"]["content"]


def _ollama(prompt: str, model: str) -> str:
    host = env("OLLAMA_HOST", "http://localhost:11434")
    r = requests.post(f"{host}/api/generate", json={"model": model, "prompt": prompt, "stream": False,
                                                    "format": "json"}, timeout=600)
    r.raise_for_status()
    return r.json()["response"]


def _template(topic: dict, cfg: dict) -> dict:
    """Emergency fallback when every LLM is unavailable. Quality is basic — it exists so
    the pipeline degrades gracefully instead of crashing. Consider skipping publish in this case."""
    log.warning("Using TEMPLATE script fallback — quality will be basic.")
    title = topic["title"]
    ctx = [c for c in topic.get("context", []) if c.strip()][:6]
    segs = [{"narration": f"{title} is trending right now, and a lot of people are asking the same question: "
                          f"what is actually going on? Let's break down what we know so far, in plain language.",
             "broll_query": "news headlines screen", "on_screen": "What's happening?"}]
    for i, c in enumerate(ctx):
        segs.append({"narration": f"Here is one of the key developments being reported today. {c.strip()}",
                     "broll_query": "people reading phone news", "on_screen": f"Detail {i + 1}"})
    segs.append({"narration": f"So why does {title} matter? Trends like this usually tell us something bigger about "
                              f"where attention is heading. The story is still developing, so treat early reports with "
                              f"caution. What do you think — is this a big deal or just noise? Let us know in the comments.",
                 "broll_query": "person thinking window", "on_screen": "What do you think?"})
    return {"title": f"Why Everyone Is Talking About {title}"[:70], "description": f"A quick breakdown of why {title} is trending today.",
            "tags": [w for w in re.findall(r"[A-Za-z]{4,}", title)][:8] + ["trending", "explained", "news"],
            "hashtags": ["trending", "explained", "shorts", "news"], "segments": segs}


# --------------------------------------------------------------------------- orchestration
def _parse(raw: str) -> dict:
    raw = raw.strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    start, end = raw.find("{"), raw.rfind("}")
    data = json.loads(raw[start:end + 1])
    if not isinstance(data.get("segments"), list) or len(data["segments"]) < 4:
        raise ValueError(f"too few segments ({len(data.get('segments') or [])}); need 7-10")
    for s in data["segments"]:
        s["narration"] = str(s.get("narration", "")).strip()
        s["broll_query"] = str(s.get("broll_query", "")).strip() or "abstract background"
        s["on_screen"] = str(s.get("on_screen", "")).strip()
    data["tags"] = [str(t).strip()[:30] for t in data.get("tags", [])][:15]
    data["hashtags"] = [re.sub(r"[^A-Za-z0-9]", "", str(h)) for h in data.get("hashtags", [])][:8]
    data["title"] = str(data.get("title", "Untitled"))[:95]
    data["description"] = str(data.get("description", ""))[:1000]
    return data


def generate_script(topic: dict, cfg: dict) -> dict:
    scfg = cfg["script"]
    prompt = PROMPT.format(
        title=topic["title"],
        context="\n".join(f"- {c}" for c in topic.get("context", [])[:10]) or "- (no extra context)",
        language=cfg.get("language_name", "English"),
        wmin=scfg["target_words_min"], wmax=scfg["target_words_max"],
    )
    providers = {
        "gemini": lambda p: _gemini(p, scfg["gemini_model"]),
        "groq": lambda p: _groq(p, scfg["groq_model"]),
        "ollama": lambda p: _ollama(p, scfg["ollama_model"]),
    }
    for name in scfg["provider_order"]:
        if name == "template":
            data = _template(topic, cfg)
            data["_provider"] = "template"
            return data
        attempts = scfg.get("attempts_per_provider", 3)
        p = prompt
        last_err = None
        for attempt in range(1, attempts + 1):
            try:
                raw = providers[name](p)
                data = _parse(raw)
                wc = sum(word_count(s["narration"]) for s in data["segments"])
                lo, hi = scfg["target_words_min"], scfg["target_words_max"]
                if lo * 0.8 <= wc <= hi * 1.2 or attempt == attempts:
                    data["_provider"], data["_words"] = name, wc
                    log.info("Script by %s (attempt %d): %d words, %d segments, title=%r", name, attempt, wc, len(data["segments"]), data["title"])
                    return data
                log.warning("%s produced %d words (want %d-%d) — retrying", name, wc, lo, hi)
                p = prompt + f"\n\nIMPORTANT: previous draft was {wc} words. Hit the {lo}-{hi} word target exactly."
            except Exception as e:  # noqa: BLE001
                last_err = e
                log.warning("Provider %s attempt %d/%d failed: %s", name, attempt, attempts, str(e)[:160])
                if "rate limit" in str(e).lower() or "429" in str(e):
                    break  # don't hammer a rate-limited provider; move on
                p = prompt + ("\n\nIMPORTANT: Return ONLY the JSON object. It MUST contain a \"segments\" array with "
                              "7 to 10 items, each with narration, broll_query and on_screen.")
                time.sleep(3)
        log.warning("Provider %s unavailable: %s", name, str(last_err)[:200])
    raise RuntimeError("No script provider succeeded and 'template' is not in provider_order.")
