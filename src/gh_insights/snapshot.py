"""A repository on disk: what is tracked now, and what was ever committed."""

import os
import shutil
import stat
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set

MAX_READ = 1_000_000  # bytes; larger files are listed but not searched


class SnapshotError(Exception):
    pass


def git(*args: str, cwd: Optional[Path] = None, timeout: int = 300) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_LFS_SKIP_SMUDGE": "1"}
    try:
        done = subprocess.run(
            ["git", *args], cwd=cwd, env=env, timeout=timeout,
            stdin=subprocess.DEVNULL, capture_output=True,
        )
    except FileNotFoundError as error:
        raise SnapshotError("git is not installed") from error
    except subprocess.TimeoutExpired as error:
        raise SnapshotError(f"git {args[0]} took longer than {timeout}s") from error
    if done.returncode:
        message = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise SnapshotError(message[-1] if message else f"git {args[0]} failed")
    return done.stdout.decode("utf-8", "replace")


class Snapshot:
    def __init__(self, root: Path, name: str, meta: Optional[Dict[str, Any]] = None):
        self.root = root
        self.name = name
        self.meta = meta  # GitHub's description of the repository; None for a local folder
        self.files: List[str] = []
        for entry in git("ls-files", "-z", "-s", cwd=root).split("\0"):
            if entry:
                info, path = entry.split("\t", 1)
                # Regular files only. A symlink could point outside the repository.
                if info.startswith("100"):
                    self.files.append(path)
        self.file_set: Set[str] = set(self.files)
        self._text: Dict[str, Optional[str]] = {}

    def text(self, path: str) -> Optional[str]:
        """The file as text, or None if it is missing, binary or very large."""
        if path not in self._text:
            self._text[path] = self._read(path)
        return self._text[path]

    def _read(self, path: str) -> Optional[str]:
        target = self.root / path
        try:
            if target.is_symlink() or target.stat().st_size > MAX_READ:
                return None
            data = target.read_bytes()
        except OSError:
            return None
        if b"\0" in data[:8000]:
            return None
        return data.decode("utf-8-sig", "replace")

    def paths_ever_added(self) -> Set[str]:
        """Every path any commit on any branch has added."""
        # -m also lists files that first appear in a merge commit.
        log = git("log", "--all", "-m", "--no-renames", "--diff-filter=A",
                  "--name-only", "-z", "--format=", cwd=self.root)
        return {path.strip("\n") for path in log.split("\0") if path.strip("\n")}


def _force_remove(function, path, _error):
    """Git marks its objects read-only, which stops Windows from deleting them."""
    os.chmod(path, stat.S_IWRITE)
    function(path)


@contextmanager
def cloned(url: str, name: str, meta: Optional[Dict[str, Any]] = None) -> Iterator[Snapshot]:
    """Clone to a temporary folder: the whole history, but only current file contents."""
    folder = Path(tempfile.mkdtemp(prefix="gh-insights-"))
    try:
        git("-c", "core.symlinks=false", "-c", "core.longpaths=true", "clone", "--quiet",
            "--filter=blob:none", "--no-recurse-submodules", "--", url, str(folder / "repo"))
        yield Snapshot(folder / "repo", name, meta)
    finally:
        shutil.rmtree(folder, onerror=_force_remove)


def local(path: Path) -> Snapshot:
    try:
        root = Path(git("rev-parse", "--show-toplevel", cwd=path).strip())
    except SnapshotError as error:
        raise SnapshotError(f"{path} is not a git repository") from error
    return Snapshot(root, root.name)
