"""Append a line to today's GitHub Issue (used for the one-tap 'Post on X' link). Needs GITHUB_TOKEN + GITHUB_REPOSITORY."""
from __future__ import annotations

import os

import requests

from .utils import get_logger

log = get_logger("ghissue")


def _gh(method: str, path: str, **kw) -> dict:
    tok, repo = os.environ["GITHUB_TOKEN"], os.environ["GITHUB_REPOSITORY"]
    r = requests.request(method, f"https://api.github.com/repos/{repo}{path}", timeout=30,
                         headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"}, **kw)
    r.raise_for_status()
    return r.json() if r.text else {}


def post_to_issue(day: str, body_line: str, label: str = "x-posts") -> str:
    owner = os.environ["GITHUB_REPOSITORY"].split("/")[0]
    body_line = f"@{owner} new post ready:\n\n" + body_line
    title = f"X posts — {day}"
    issues = _gh("GET", "/issues", params={"state": "open", "labels": label, "per_page": 50})
    issue = next((i for i in issues if i["title"] == title), None)
    if issue is None:
        for old in issues:
            _gh("PATCH", f"/issues/{old['number']}", json={"state": "closed"})
        intro = "Tap **Post on X** → X opens with the text filled in → press **Post**.\n\n---\n"
        issue = _gh("POST", "/issues", json={"title": title, "body": intro + body_line, "labels": [label], "assignees": [owner]})
        log.info("Created issue #%s", issue["number"])
    else:
        _gh("POST", f"/issues/{issue['number']}/comments", json={"body": body_line})
    return issue["html_url"]
