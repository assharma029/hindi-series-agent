#!/usr/bin/env python3
"""Turn a USER token (from Graph API Explorer, with pages_show_list + business_management) into a
never-expiring PAGE token.  Usage: python scripts/get_facebook_page.py <USER_TOKEN>
Needs IG_APP_ID and IG_APP_SECRET in .env."""
import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv()
V = "https://graph.facebook.com/v21.0"
tok = sys.argv[1] if len(sys.argv) > 1 else sys.exit("Usage: python scripts/get_facebook_page.py <USER_TOKEN>")

r = requests.get(f"{V}/oauth/access_token", params={"grant_type": "fb_exchange_token", "client_id": os.environ["IG_APP_ID"],
                                                    "client_secret": os.environ["IG_APP_SECRET"], "fb_exchange_token": tok}, timeout=30)
r.raise_for_status()
long_user = r.json()["access_token"]

pages = []
p = requests.get(f"{V}/me/accounts", params={"fields": "id,name,access_token", "access_token": long_user}, timeout=30)
pages += p.json().get("data", []) if p.ok else []
if not pages:  # Pages owned by a business portfolio (needs business_management on the token)
    b = requests.get(f"{V}/me/businesses", params={"fields": "id,name", "access_token": long_user}, timeout=30)
    for biz in (b.json().get("data", []) if b.ok else []):
        q = requests.get(f"{V}/{biz['id']}/owned_pages", params={"fields": "id,name,access_token", "access_token": long_user}, timeout=30)
        pages += q.json().get("data", []) if q.ok else []
if not pages:
    sys.exit("No Pages found. In the Explorer, add the permissions pages_show_list + business_management, "
             "generate again, and opt in to all Pages in the pop-up (Edit settings).")
for pg in pages:
    print(f"\nPage: {pg['name']}")
    print("=========== COPY THESE INTO .env OR GITHUB SECRETS (token does not expire) ===========")
    print("FB_PAGE_ID=", pg["id"])
    print("FB_PAGE_ACCESS_TOKEN=", pg["access_token"])
