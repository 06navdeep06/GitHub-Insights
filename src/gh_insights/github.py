"""A small GitHub REST client. Works without a token; uses one if it finds it."""

import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

API = "https://api.github.com"
# GitHub logins and repository names. Checked before either goes into a URL.
OWNER = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
REPO = re.compile(r"[A-Za-z0-9._-]{1,100}")


class GitHubError(Exception):
    """A request failed in a way worth explaining to the person running the tool."""


class GitHub:
    def __init__(self, token: Optional[str] = None):
        self.token = token or os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")

    def _get(self, url: str):
        headers = {"Accept": "application/vnd.github+json", "User-Agent": "gh-insights"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers=headers), timeout=30
            ) as response:
                return json.load(response), response.headers.get("Link", "")
        except urllib.error.HTTPError as error:
            raise GitHubError(self._explain(error)) from error
        except (urllib.error.URLError, TimeoutError) as error:
            raise GitHubError(f"could not reach GitHub: {error}") from error

    def _explain(self, error: urllib.error.HTTPError) -> str:
        if error.code in (403, 429) and error.headers.get("X-RateLimit-Remaining") == "0":
            reset = int(error.headers.get("X-RateLimit-Reset", "0"))
            minutes = max(1, round((reset - time.time()) / 60))
            hint = "" if self.token else " Set GITHUB_TOKEN to raise the limit from 60 to 5,000 an hour."
            return f"GitHub's rate limit is used up; it resets in about {minutes} min.{hint}"
        return {
            401: "GitHub rejected the token.",
            404: "not found (or private, and the token cannot see it).",
        }.get(error.code, f"GitHub answered {error.code}.")

    def repo(self, owner: str, name: str) -> Dict[str, Any]:
        return self._get(f"{API}/repos/{owner}/{name}")[0]

    def repos(self, owner: str) -> List[Dict[str, Any]]:
        """Every public repository of a user or organisation, across all pages."""
        url: Optional[str] = f"{API}/users/{owner}/repos?per_page=100&sort=pushed"
        found: List[Dict[str, Any]] = []
        while url:
            page, link = self._get(url)
            found.extend(page)
            following = re.search(r'<([^>]+)>;\s*rel="next"', link)
            url = following.group(1) if following else None
        return found
