#!/usr/bin/env python3
"""Test every key/secret the series agent uses and print OK / FAIL with a hint.
Run on your PC:  python scripts/check_keys.py
Run on GitHub:   Actions -> "Hindi animated series" -> Run workflow -> mode: check-keys
Compare the two outputs line by line: a key that is OK locally but FAIL on GitHub has a different value in GitHub Secrets
(look at the length and the first/last characters printed for each)."""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
import requests  # noqa: E402

RESULTS = []


def show(name: str) -> str:
    v = os.environ.get(name, "")
    if not v:
        return "MISSING"
    flags = []
    if v != v.strip():
        flags.append("has leading/trailing whitespace")
    if v.startswith(("'", '"')) or v.endswith(("'", '"')):
        flags.append("has quotes")
    if "=" in v[:20] and name.split("_")[0] in v[:20]:
        flags.append("looks like it includes the NAME= prefix")
    if "\n" in v or "\r" in v:
        flags.append("contains a line break")
    desc = f"len={len(v)} starts='{v[:4]}' ends='{v[-4:]}'"
    return desc + (f"  <-- {', '.join(flags)}" if flags else "")


def check(name: str, fn):
    try:
        msg = fn()
        RESULTS.append((name, "OK", msg or ""))
    except Exception as e:  # noqa: BLE001
        RESULTS.append((name, "FAIL", str(e)[:160]))


def gemini():
    key = os.environ["GEMINI_API_KEY"]
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models", params={"key": key, "pageSize": 1}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code}: {r.text[:120]}")
    return "models list ok"


def groq():
    r = requests.get("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {os.environ['GROQ_API_KEY']}"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code}: {r.text[:120]}")
    return "models list ok"


def cloudflare():
    acct, tok = os.environ["CF_ACCOUNT_ID"], os.environ["CF_API_TOKEN"]
    r = requests.get("https://api.cloudflare.com/client/v4/user/tokens/verify", headers={"Authorization": f"Bearer {tok}"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"token verify {r.status_code}: {r.text[:120]}")
    r = requests.post(f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/@cf/black-forest-labs/flux-1-schnell",
                      headers={"Authorization": f"Bearer {tok}"}, json={"prompt": "a red circle", "steps": 1}, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"image test {r.status_code}: {r.text[:120]}")
    return "token valid, image generated"


def huggingface():
    r = requests.get("https://huggingface.co/api/whoami-v2", headers={"Authorization": f"Bearer {os.environ['HF_TOKEN']}"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code}: {r.text[:120]}")
    return f"user {r.json().get('name')}"


def kaggle():
    from agent.motion_kaggle import _auth_env, _kaggle_cmd
    r = subprocess.run(_kaggle_cmd() + ["kernels", "list", "--mine", "--page-size", "1"], capture_output=True, text=True, env=_auth_env(), timeout=120)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[-400:])
    return "kernels list ok"


def s3():
    from agent.storage import PublicStorage
    st = PublicStorage()
    st.client.head_bucket(Bucket=st.bucket)
    return "bucket reachable"


def youtube():
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": os.environ["YT_CLIENT_ID"], "client_secret": os.environ["YT_CLIENT_SECRET"],
        "refresh_token": os.environ["YT_REFRESH_TOKEN"], "grant_type": "refresh_token"}, timeout=30)
    if r.status_code != 200:
        raise RuntimeError(f"{r.status_code}: {r.text[:120]}")
    return "refresh token ok"


def meta(name_token: str, name_id: str, base: str):
    def f():
        r = requests.get(f"{base}/{os.environ[name_id]}", params={"access_token": os.environ[name_token], "fields": "id"}, timeout=30)
        if r.status_code != 200:
            raise RuntimeError(f"{r.status_code}: {r.text[:120]}")
        return "token ok"
    return f


print("Values as seen by this run (never prints the full secret):")
for n in ["GEMINI_API_KEY", "GROQ_API_KEY", "CF_ACCOUNT_ID", "CF_API_TOKEN", "HF_TOKEN", "KAGGLE_USERNAME", "KAGGLE_API_TOKEN",
          "YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN", "IG_USER_ID", "IG_ACCESS_TOKEN", "THREADS_USER_ID",
          "THREADS_ACCESS_TOKEN", "FB_PAGE_ID", "FB_PAGE_ACCESS_TOKEN", "S3_ENDPOINT_URL", "S3_BUCKET", "S3_PUBLIC_BASE_URL"]:
    print(f"  {n:22s} {show(n)}")

print("\nLive tests:")
check("Gemini", gemini)
check("Groq", groq)
check("Cloudflare", cloudflare)
check("Hugging Face", huggingface)
check("Kaggle", kaggle)
check("Supabase S3", s3)
check("YouTube", youtube)
check("Instagram", meta("IG_ACCESS_TOKEN", "IG_USER_ID", os.environ.get("IG_GRAPH_BASE", "https://graph.instagram.com").rstrip("/") + "/v21.0"))
check("Threads", meta("THREADS_ACCESS_TOKEN", "THREADS_USER_ID", "https://graph.threads.net/v1.0"))
check("Facebook", meta("FB_PAGE_ACCESS_TOKEN", "FB_PAGE_ID", "https://graph.facebook.com/v21.0"))
for name, status, msg in RESULTS:
    print(f"  {status:4s} {name:14s} {msg}")
print()
sys.exit(1 if any(s == "FAIL" for _, s, _ in RESULTS) else 0)
