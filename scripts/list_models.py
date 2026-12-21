#!/usr/bin/env python3
"""Ask Gemini and Groq which model names your keys can use right now.
Run from the project folder:  python scripts/list_models.py
Then copy one of the printed names into config.yaml (gemini_model / groq_model)."""
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).resolve().parent.parent / ".env")
load_dotenv()

g = os.getenv("GEMINI_API_KEY")
if g:
    r = requests.get("https://generativelanguage.googleapis.com/v1beta/models", params={"key": g, "pageSize": 100}, timeout=30)
    if r.ok:
        names = [m["name"].split("/", 1)[1] for m in r.json().get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
        print("\nGEMINI models your key can use (pick one with 'flash' in the name):")
        for n in names:
            print("   ", n)
    else:
        print("\nGEMINI error:", r.status_code, r.text[:300])
        print("  -> If 400/403: the key is wrong or not enabled. Make a new one at https://aistudio.google.com/apikey")
else:
    print("\nGEMINI_API_KEY not set in .env")

k = os.getenv("GROQ_API_KEY")
if k:
    r = requests.get("https://api.groq.com/openai/v1/models", headers={"Authorization": f"Bearer {k}"}, timeout=30)
    if r.ok:
        print("\nGROQ models your key can use (pick a 'llama' one with 70b or 8b):")
        for m in sorted(x["id"] for x in r.json().get("data", [])):
            print("   ", m)
    else:
        print("\nGROQ error:", r.status_code, r.text[:300])
        print("  -> If 401: the key is wrong. Make a new one at https://console.groq.com/keys")
else:
    print("\nGROQ_API_KEY not set in .env")
