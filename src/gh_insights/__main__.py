"""Command line entry point."""

import argparse
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Dict, List, Optional

from . import __version__
from .checks import SEVERITIES, audit
from .github import OWNER, REPO, GitHub, GitHubError
from .report import FORMATS, Audit
from .snapshot import SnapshotError, cloned, local


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="gh-insights",
        description="Audit GitHub repositories for leaked files, broken code and missing basics.",
        epilog="examples:  gh-insights octocat   |   gh-insights octocat/Hello-World   |   gh-insights .",
    )
    p.add_argument("target", help="a user or organisation, owner/repo, or a local path such as .")
    p.add_argument("--format", choices=FORMATS, default="text")
    p.add_argument("-o", "--output", type=Path, help="write the report here instead of printing it")
    p.add_argument("--forks", action="store_true", help="include forks when auditing an account")
    p.add_argument("--fail-on", choices=SEVERITIES,
                   help="exit with 1 if anything this serious, or worse, is found")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def audit_remote(meta: Dict[str, Any]) -> Audit:
    name = meta["full_name"]
    if not meta.get("size"):
        return Audit(name, meta=meta, error="the repository is empty")
    try:
        with cloned(f"https://github.com/{name}.git", name, meta) as snapshot:
            return Audit(name, audit(snapshot), meta)
    except (SnapshotError, OSError) as error:
        return Audit(name, meta=meta, error=str(error))


def collect(target: str, forks: bool) -> List[Audit]:
    # A bare word is an account. A folder needs a path-like spelling: ".", "./name", "a/b/c".
    owner, slash, name = target.partition("/")
    path_like = target.startswith((".", "~", "/")) or "\\" in target or ":" in target
    if path_like or not OWNER.fullmatch(owner) or (slash and not REPO.fullmatch(name)):
        path = Path(target).expanduser()
        if not path.is_dir():
            raise SnapshotError(f"{target} is not a folder, a GitHub account or owner/repo")
        snapshot = local(path)
        return [Audit(snapshot.name, audit(snapshot))]

    github = GitHub()
    if slash:
        return [audit_remote(github.repo(owner, name))]
    repos = [repo for repo in github.repos(owner) if forks or not repo["fork"]]
    print(f"Checking {len(repos)} repositories…", file=sys.stderr)
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(audit_remote, repos))


def main(argv: Optional[List[str]] = None) -> int:
    args = parser().parse_args(argv)
    # Windows consoles and pipes may default to an encoding that lacks "…".
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        audits = collect(args.target, args.forks)
    except (GitHubError, SnapshotError) as error:
        print(f"gh-insights: {error}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130

    output = FORMATS[args.format](audits)
    if args.output:
        args.output.write_text(output, encoding="utf-8")
        print(f"Wrote {args.output}", file=sys.stderr)
    else:
        print(output)

    if args.fail_on:
        serious = SEVERITIES[: SEVERITIES.index(args.fail_on) + 1]
        if any(audit.count(severity) for audit in audits for severity in serious):
            return 1
        if any(audit.error for audit in audits):
            return 2  # An audit that did not run is not a pass.
    return 0


if __name__ == "__main__":
    sys.exit(main())
