#!/usr/bin/env python3
"""Print your Threads user id for a Threads access token.  Usage: python scripts/get_threads_id.py <THREADS_TOKEN>"""
import sys

import requests

tok = sys.argv[1] if len(sys.argv) > 1 else sys.exit("Usage: python scripts/get_threads_id.py <THREADS_TOKEN>")
r = requests.get("https://graph.threads.net/v1.0/me", params={"fields": "id,username", "access_token": tok}, timeout=30)
print(r.json())
if r.ok:
    print("\n=========== COPY THESE INTO .env OR GITHUB SECRETS ===========")
    print("THREADS_USER_ID=", r.json()["id"])
    print("THREADS_ACCESS_TOKEN=", tok)
