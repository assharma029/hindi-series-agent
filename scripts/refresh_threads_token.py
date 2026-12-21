#!/usr/bin/env python3
"""Extend the Threads long-lived token by 60 days. Run every ~50 days, or let the maintenance workflow do it.
Usage: python scripts/refresh_threads_token.py [--github-secret]"""
import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from dotenv import load_dotenv  # noqa: E402

load_dotenv()
from agent.uploader_threads import refresh_long_lived_token  # noqa: E402

new = refresh_long_lived_token(os.environ["THREADS_ACCESS_TOKEN"])
print("New THREADS_ACCESS_TOKEN (valid 60 days):\n", new)
if "--github-secret" in sys.argv:
    repo = os.environ.get("GITHUB_REPOSITORY")
    cmd = ["gh", "secret", "set", "THREADS_ACCESS_TOKEN", "--body", new] + (["--repo", repo] if repo else [])
    subprocess.run(cmd, check=True, env={**os.environ, "GH_TOKEN": os.environ.get("GH_PAT") or os.environ.get("GH_TOKEN", "")})
    print("GitHub secret THREADS_ACCESS_TOKEN updated.")
