"""The audit. Each check reads a Snapshot and yields findings with evidence.

A check reports only what it can show. Anything it cannot decide, it leaves out.
"""

import ast
import json
import posixpath
import re
import sys
import urllib.error
import urllib.request
import warnings
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Iterator, List
from urllib.parse import unquote

from .snapshot import Snapshot

SEVERITIES = ("high", "medium", "low")


@dataclass
class Finding:
    severity: str
    check: str
    title: str
    fix: str
    evidence: List[str] = field(default_factory=list)


Check = Callable[[Snapshot], Iterator[Finding]]
CHECKS: List[Check] = []


def check(function: Check) -> Check:
    CHECKS.append(function)
    return function


def audit(snapshot: Snapshot) -> List[Finding]:
    findings = [finding for run in CHECKS for finding in run(snapshot)]
    return sorted(findings, key=lambda finding: SEVERITIES.index(finding.severity))


# --- what kind of file is this ----------------------------------------------

GENERATED = re.compile(
    r"(?:^|/)(node_modules|__pycache__|\.?venv|site-packages|\.next|\.ipynb_checkpoints)/"
    r"|\.(?:pyc|pyo)$|(?:^|/)(?:\.DS_Store|Thumbs\.db)$"
)
SENSITIVE = re.compile(
    r"(?:^|/)(?:\.env(?:\.(?!example$|sample$|template$|dist$|defaults$)[^/]+)?"
    r"|id_(?:rsa|dsa|ecdsa|ed25519)|\.pgpass|\.netrc|credentials\.json"
    r"|[^/]+\.(?:sqlite3?|db|pem|p12|pfx|keystore))$",
    re.I,
)
# ".env.local.example" and friends are templates, whatever comes before the ending.
TEMPLATE = re.compile(r"\.(?:example|sample|template)$", re.I)
README = re.compile(r"readme(?:\.(?:md|markdown|rst|txt))?$", re.I)
LICENSE = re.compile(r"(?:licen[sc]e|copying|unlicense)(?:[.-][^/]*)?$", re.I)
TEST = re.compile(
    r"(?:^|/)(?:tests?|__tests__|spec|e2e)/|(?:^|/)test_[^/]+\.py$|_test\.(?:py|go)$|\.(?:test|spec)\.[cm]?[jt]sx?$"
)
CODE = re.compile(r"\.(?:py|[cm]?[jt]sx?|go|rs|java|kt|c|cc|cpp|cs|rb|php|swift)$")
LOCKFILE = re.compile(r"(?:^|/)(?:package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|uv\.lock)$")


def is_generated(path: str) -> bool:
    return bool(GENERATED.search(path))


def is_sensitive(path: str) -> bool:
    return bool(SENSITIVE.search(path)) and not TEMPLATE.search(path) and not is_generated(path)


def authored(snapshot: Snapshot) -> List[str]:
    return [path for path in snapshot.files if not is_generated(path)]


def readme_path(snapshot: Snapshot):
    return next((path for path in snapshot.files if "/" not in path and README.match(path)), None)


# --- leaks -------------------------------------------------------------------

SECRETS = {
    "AWS access key": r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b",
    "GitHub token": r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{60,})\b",
    "Slack token": r"\bxox[abprs]-[A-Za-z0-9-]{20,}",
    "Google API key": r"\bAIza[A-Za-z0-9_-]{35}(?![A-Za-z0-9_-])",
    "Stripe live key": r"\b[rs]k_live_[A-Za-z0-9]{20,}\b",
    "Anthropic key": r"\bsk-ant-[A-Za-z0-9_-]{30,}",
    "OpenAI key": r"\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}T3BlbkFJ[A-Za-z0-9_-]{20,}",
    "Discord bot token": r"\b[MNO][A-Za-z0-9_-]{23,27}\.[A-Za-z0-9_-]{6}\.[A-Za-z0-9_-]{27,40}(?![A-Za-z0-9_-])",
    "private key": r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----\s+[A-Za-z0-9+/=]{40,}",
}
SECRETS = {kind: re.compile(pattern) for kind, pattern in SECRETS.items()}
# A literal given to a name that says it is a secret. Known key formats are matched above.
ASSIGNED = re.compile(
    r"""(?i)\b[\w-]*(?:api_?key|secret|token|passw(?:or)?d)["']?\s*[:=]\s*["']([A-Za-z0-9_\-+/=.]{20,})["']"""
)
PLACEHOLDER = re.compile(r"(?i)your|example|placeholder|change|dummy|sample|test|xxx|<|\.\.\.|process\.env")


def looks_random(value: str) -> bool:
    """Keys mix letters and digits and rarely repeat; words and identifiers do not."""
    return (
        not PLACEHOLDER.search(value)
        and len(re.findall(r"\d", value)) >= 3
        and len(re.findall(r"[A-Za-z]", value)) >= 3
        and len(set(value)) >= 12
    )


@check
def secrets(snapshot: Snapshot) -> Iterator[Finding]:
    found = []
    for path in authored(snapshot):
        if LOCKFILE.search(path):
            continue
        text = snapshot.text(path)
        if not text:
            continue
        matches = [(match.start(), kind) for kind, pattern in SECRETS.items() for match in pattern.finditer(text)]
        known_lines = {text.count("\n", 0, start) for start, _ in matches}
        for match in ASSIGNED.finditer(text):
            if looks_random(match.group(1)) and text.count("\n", 0, match.start()) not in known_lines:
                matches.append((match.start(), "possible hard-coded key"))
        # The value itself is never printed: reports get pasted into issues and CI logs.
        found += [f"{path}:{text.count(chr(10), 0, start) + 1}  {kind}" for start, kind in sorted(matches)]
    if found:
        yield Finding(
            "high", "secret", f"{plural(len(found), 'credential')} in the source",
            "Revoke each one where it was issued, then read it from the environment. "
            "Deleting the line is not enough: it stays in the history.", found,
        )


@check
def sensitive_files(snapshot: Snapshot) -> Iterator[Finding]:
    current = [path for path in snapshot.files if is_sensitive(path)]
    if current:
        yield Finding(
            "high", "sensitive-file", "Private or local data is committed",
            "Check what is inside, including older versions in the history. If it is private, change any "
            "password it held, run `git rm --cached <file>`, add it to .gitignore, and purge the history.", current,
        )
    past = sorted(path for path in snapshot.paths_ever_added()
                  if is_sensitive(path) and path not in snapshot.file_set)
    if past:
        yield Finding(
            "high", "sensitive-history", "Deleted private files are still in the history",
            "Anyone can check out the old commit. Change what the files held, then purge them with "
            "git-filter-repo and force-push.", past,
        )


# --- broken things -----------------------------------------------------------

@check
def syntax(snapshot: Snapshot) -> Iterator[Finding]:
    broken = []
    for path in authored(snapshot):
        text = snapshot.text(path) if path.endswith((".py", "package.json")) else None
        if text is None:
            continue
        try:
            if path.endswith(".py"):
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")
                    ast.parse(text)
            else:
                json.loads(text)
        except json.JSONDecodeError as error:
            broken.append(f"{path}:{error.lineno}  {error.msg}")
        except SyntaxError as error:
            broken.append(f"{path}:{error.lineno}  {error.msg}")
        except (ValueError, RecursionError):
            continue
    if broken:
        version = ".".join(map(str, sys.version_info[:2]))
        yield Finding("high", "syntax-error", f"{plural(len(broken), 'file')} cannot be parsed",
                      f"Fix the syntax. (Python files were checked with Python {version}.)", broken)


@check
def readme(snapshot: Snapshot) -> Iterator[Finding]:
    path = readme_path(snapshot)
    text = snapshot.text(path) if path else None
    if text is None:
        yield Finding("medium", "no-readme", "No README",
                      "Say what it does, who it is for, and the commands that run it.")
        return
    words = re.sub(r"[#*_`>|\-=]+", " ", text).split()
    if len(words) < 40:
        yield Finding("medium", "thin-readme", f"The README is {plural(len(words), 'word')} long",
                      "Say what it does, who it is for, and the commands that run it.")
    missing = sorted(set(missing_references(snapshot, text)))
    if missing:
        yield Finding("medium", "readme-mismatch", "The README points at files that do not exist",
                      "Following it fails. Correct the path or add the file.", missing)


def missing_references(snapshot: Snapshot, text: str) -> Iterator[str]:
    names = {posixpath.basename(path) for path in snapshot.files}
    folders = {parent for path in snapshot.files for parent in parents(path)}
    prose = re.sub(r"```.*?```|`[^`\n]*`", "", text, flags=re.S)
    for link in re.findall(r"\]\(\s*<?([^)\s>]+)", prose):
        # GitHub resolves "../../issues" against its own pages, so leave those alone.
        if re.match(r"[a-z][a-z0-9+.-]*:|#|/|\.\./", link, re.I):
            continue
        path = posixpath.normpath(unquote(re.split(r"[?#]", link)[0]))
        if path not in snapshot.file_set and path not in folders:
            yield path
    for script in re.findall(r"\bpython3? +(?!-)([\w./\\-]+\.py)\b", text):
        # The reader may have changed folder first, so look for the name anywhere.
        if posixpath.basename(script.replace("\\", "/")) not in names:
            yield script
    for folder in re.findall(r"\bpytest +([\w./-]+)/(?=\s|$)", text):
        if not any(known == folder or known.endswith("/" + folder) for known in folders | {"."}):
            yield folder + "/"


def parents(path: str) -> Iterator[str]:
    while "/" in path:
        path = path.rsplit("/", 1)[0]
        yield path


@check
def homepage(snapshot: Snapshot) -> Iterator[Finding]:
    url = (snapshot.meta or {}).get("homepage") or ""
    if not url.startswith(("https://", "http://")):
        return
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (gh-insights)"})
        urllib.request.urlopen(request, timeout=15).close()
    except urllib.error.HTTPError as error:
        if error.code in (404, 410):
            yield Finding("medium", "dead-homepage", f"The website link answers {error.code}",
                          "Redeploy it, or remove the link from the repository's About box.", [url])
    except (OSError, ValueError):
        return  # Could be this network rather than the site.


# --- housekeeping ------------------------------------------------------------

@check
def generated_files(snapshot: Snapshot) -> Iterator[Finding]:
    groups: Counter = Counter()
    for path in snapshot.files:
        match = GENERATED.search(path)
        if match:
            # Count from the outermost generated folder: "venv/", not each folder in it.
            groups[path[:match.end()] if match.group(1) else "*" + posixpath.splitext(path)[1]] += 1
    if groups:
        yield Finding(
            "medium", "generated-files", f"{plural(sum(groups.values()), 'generated file')} committed",
            "Run `git rm -r --cached <path>` and add it to .gitignore.",
            [f"{path}  {plural(count, 'file')}" for path, count in groups.most_common()],
        )


@check
def license_file(snapshot: Snapshot) -> Iterator[Finding]:
    path = next((p for p in snapshot.files if "/" not in p and LICENSE.match(p)), None)
    if path is None:
        yield Finding("medium", "no-license", "No licence",
                      "Without one nobody may legally reuse the code. choosealicense.com helps you pick.")
    elif not (snapshot.text(path) or "").strip():
        yield Finding("medium", "empty-license", "The licence file is empty",
                      "An empty file grants nothing. Paste in the licence you meant.", [path])


@check
def placeholders(snapshot: Snapshot) -> Iterator[Finding]:
    pattern = re.compile(r"your\.email@example\.com|github\.com/your-?user-?name|[\"']Your Name[\"']", re.I)
    found = []
    for path in authored(snapshot):
        if posixpath.basename(path) in {"setup.py", "setup.cfg", "pyproject.toml", "package.json", "Cargo.toml"}:
            for number, line in enumerate((snapshot.text(path) or "").splitlines(), 1):
                if pattern.search(line):
                    found.append(f"{path}:{number}  {line.strip()[:80]}")
    if found:
        yield Finding("medium", "placeholder", "Package details still hold template text",
                      "Fill them in; they are shown wherever the package is listed.", found)


@check
def tests_and_ci(snapshot: Snapshot) -> Iterator[Finding]:
    code = [path for path in authored(snapshot) if CODE.search(path)]
    if len(code) < 3:
        return
    if not any(TEST.search(path) for path in code):
        yield Finding("low", "no-tests", "No tests",
                      "Start with one that runs the main thing the project does.")
    elif not any(re.match(r"\.github/workflows/.+\.ya?ml$|\.gitlab-ci\.yml$|\.circleci/", path)
                 for path in snapshot.files):
        yield Finding("low", "no-ci", "There are tests, but nothing runs them",
                      "Add a GitHub Actions workflow that runs them on every push.")


@check
def about_box(snapshot: Snapshot) -> Iterator[Finding]:
    if snapshot.meta is None:
        return
    missing = [label for label, key in (("description", "description"), ("topics", "topics"))
               if not snapshot.meta.get(key)]
    if missing:
        yield Finding("low", "about-box", f"No {' or '.join(missing)} on GitHub",
                      "Set them in the About box; they are what search results show.")


def plural(count: int, noun: str) -> str:
    return f"{count:,} {noun}{'' if count == 1 else 's'}"
