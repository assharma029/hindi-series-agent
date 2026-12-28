#!/usr/bin/env python3
"""One-time, run on your PC: get the 3 YouTube secrets.

Normal mode (opens a browser, finishes by itself):
    python scripts/get_youtube_token.py

Manual mode (for laptops where localhost is blocked by a firewall/proxy):
    python scripts/get_youtube_token.py --manual
  1. Open the printed link, sign in, click Advanced -> Go to Trend Agent, allow both boxes.
  2. Your browser will land on a "can't reach this page" screen. That's expected.
  3. Copy the ENTIRE address from the address bar (starts with http://localhost...) and paste it here.

Prerequisite: client_secret.json from Google Cloud Console in the project folder (README 4.5).
"""
import json
import os
import sys
from pathlib import Path

os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"  # the manual-mode redirect is http://localhost, which is fine locally

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube",
          "https://www.googleapis.com/auth/yt-analytics.readonly"]   # last one: weekly learning loop (agent/learning.py)

secret = Path("client_secret.json")
if not secret.exists():
    secret = Path(__file__).with_name("client_secret.json")
if not secret.exists():
    sys.exit("client_secret.json not found. Download it from Google Cloud Console > APIs & Services > Credentials "
             "and put it in the project folder.")

flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)

if "--manual" in sys.argv:
    flow.redirect_uri = "http://localhost:1/"   # nothing listens here on purpose; we read the URL by hand
    auth_url, _ = flow.authorization_url(access_type="offline", prompt="consent")
    print("\n1) Open this link in your browser and sign in with the YouTube channel's Google account:\n")
    print(auth_url)
    print("\n2) After clicking Allow you'll see 'can't reach this page'. Copy the full address from the address bar.")
    pasted = input("\n3) Paste that address here and press Enter:\n> ").strip()
    if "code=" not in pasted:
        sys.exit("That address has no 'code=' in it. Copy the whole thing from the browser's address bar and try again.")
    pasted = pasted.strip().replace("http://", "https://", 1)  # oauthlib insists on https in the pasted address
    flow.fetch_token(authorization_response=pasted)
    creds = flow.credentials
else:
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent", timeout_seconds=300)

client = json.loads(secret.read_text())["installed"]

print("\n=========== COPY THESE INTO .env OR GITHUB SECRETS ===========")
print(f"YT_CLIENT_ID={client['client_id']}")
print(f"YT_CLIENT_SECRET={client['client_secret']}")
print(f"YT_REFRESH_TOKEN={creds.refresh_token}")
print("================================================================")
if not creds.refresh_token:
    print("WARNING: no refresh token returned. Go to https://myaccount.google.com/permissions, remove 'Trend Agent',")
    print("         then run this script again.")
print("NOTE: if your OAuth consent screen is still in 'Testing' mode this token dies after 7 days.")
print("      Click 'Publish app' on the consent screen (README 4.5 step 6) so it lasts indefinitely.")
