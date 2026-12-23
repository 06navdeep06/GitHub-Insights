import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from gh_insights import github, report  # noqa: E402
from gh_insights.__main__ import collect, main  # noqa: E402
from gh_insights.checks import audit  # noqa: E402
from gh_insights.snapshot import Snapshot, SnapshotError, cloned, local  # noqa: E402

# Assembled here so that this file does not itself look like a leak.
TOKEN = "ghp_" + "a1B2c3D4e5F6" * 3
RANDOM = "Zk3v9QpL7" + "xW2mT8bRs5Yd"


class RepoCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True) \
            if sys.version_info >= (3, 10) else tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q")

    def git(self, *args):
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
             "-c", "core.autocrlf=false", *args],
            cwd=self.root, check=True, capture_output=True)

    def commit(self, files=None, remove=()):
        for path, content in (files or {}).items():
            target = self.root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content if isinstance(content, bytes) else content.encode())
        for path in remove:
            (self.root / path).unlink()
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "-m", "x")

    def found(self, meta=None):
        return {f.check: f for f in audit(Snapshot(self.root, "x", meta))}


class Leaks(RepoCase):
    def test_token_is_located_but_never_printed(self):
        self.commit({"a.py": f"x = 1\nKEY = '{TOKEN}'\n"})
        self.assertEqual(self.found()["secret"].evidence, ["a.py:2  GitHub token"])
        for render in report.FORMATS.values():
            self.assertNotIn(TOKEN, render([report.Audit("x", list(self.found().values()))]))

    def test_random_value_given_to_a_key_name(self):
        self.commit({"a.py": f'st.session_state.api_key = "{RANDOM}"\n'})
        self.assertEqual(self.found()["secret"].evidence, ["a.py:1  possible hard-coded key"])

    def test_placeholders_and_identifiers_are_not_secrets(self):
        self.commit({"a.py": 'api_key = "your_api_key_goes_here_123"\ntoken = "refreshTokenStorageKeyName"\n'
                             'password = "correct-horse-battery-staple"\n'})
        self.assertNotIn("secret", self.found())

    def test_database_deleted_later_is_still_reported(self):
        self.commit({"users.db": b"\0data", "a.txt": "a"})
        self.assertEqual(self.found()["sensitive-file"].evidence, ["users.db"])
        self.commit(remove=["users.db"])
        found = self.found()
        self.assertNotIn("sensitive-file", found)
        self.assertEqual(found["sensitive-history"].evidence, ["users.db"])

    def test_file_deleted_on_another_branch(self):
        self.commit({"a.txt": "a"})
        self.git("switch", "-qc", "side")
        self.commit({".env": "A=1"})
        self.git("switch", "-q", "-")
        self.assertEqual(self.found()["sensitive-history"].evidence, [".env"])

    def test_env_templates_are_fine(self):
        self.commit({".env.example": "A=", ".env.local.example": "A=", ".env.sample": "A="})
        self.assertNotIn("sensitive-file", self.found())


class Broken(RepoCase):
    def test_syntax_errors(self):
        self.commit({"ok.py": "\ufeffprint(1)\n", "bad.py": '""Doc."""\n', "package.json": "{,}"})
        self.assertEqual([e.split("  ")[0] for e in self.found()["syntax-error"].evidence],
                         ["bad.py:1", "package.json:1"])

    def test_vendored_code_is_not_judged(self):
        self.commit({"venv/lib/bad.py": "(", "venv/lib/more.py": "", "app/__pycache__/a.pyc": b"\0"})
        found = self.found()
        self.assertNotIn("syntax-error", found)
        self.assertEqual(found["generated-files"].evidence, ["venv/  2 files", "app/__pycache__/  1 file"])

    def test_readme_pointing_at_missing_files(self):
        self.commit({
            "docs/guide.md": "x", "tool/run.py": "", "app.py": "",
            "README.md": "[a](docs/guide.md#top) [b](docs/) [c](gone.md) [d](https://x.y/z) [e](../../issues)\n"
                         "```\ncd tool\npython run.py\npython lost.py\npython -m pytest tests/\n[f](code.md)\n```\n",
        })
        self.assertEqual(self.found()["readme-mismatch"].evidence, ["gone.md", "lost.py", "tests/"])

    def test_homepage_404_is_reported_but_a_network_failure_is_not(self):
        self.commit({"a.txt": "a"})
        meta = {"homepage": "https://example.com/x", "description": "d", "topics": ["t"]}
        gone = urllib.error.HTTPError(meta["homepage"], 404, "", Message(), None)
        for error, expected in ((gone, True), (urllib.error.URLError("offline"), False)):
            with mock.patch("urllib.request.urlopen", side_effect=error):
                self.assertEqual("dead-homepage" in self.found(meta), expected)


class Housekeeping(RepoCase):
    def test_empty_licence_and_template_text(self):
        self.commit({"LICENSE": "\n", "setup.py": 'setup(\n    author="Your Name",\n)\n'})
        found = self.found()
        self.assertEqual(found["empty-license"].evidence, ["LICENSE"])
        self.assertEqual(found["placeholder"].evidence, ['setup.py:2  author="Your Name",'])

    def test_a_tidy_repository_has_nothing_to_report(self):
        self.commit({
            "README.md": "word " * 50, "LICENSE": "MIT", "a.py": "", "b.py": "", "tests/test_a.py": "",
            ".github/workflows/ci.yml": "on: push",
        })
        self.assertEqual(self.found({"homepage": "", "description": "d", "topics": ["t"]}), {})


class Cloning(RepoCase):
    def test_clone_has_history_and_is_removed(self):
        self.commit({"old.db": b"\0", "a.txt": "a"})
        self.commit(remove=["old.db"])
        with cloned(self.root.as_uri(), "x") as snapshot:
            folder = snapshot.root
            self.assertEqual(snapshot.text("a.txt"), "a")
            self.assertIn("old.db", snapshot.paths_ever_added())
        self.assertFalse(folder.parent.exists())

    def test_a_failed_clone_is_an_error_not_a_pass(self):
        with self.assertRaises(SnapshotError):
            with cloned((self.root / "nowhere").as_uri(), "x"):
                pass


class CommandLine(RepoCase):
    def run_main(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            code = main(list(args))
        return code, out.getvalue()

    def test_fail_on_sets_the_exit_code(self):
        self.commit({"a.py": "("})
        self.assertEqual(self.run_main(str(self.root))[0], 0)
        self.assertEqual(self.run_main(str(self.root), "--fail-on", "high")[0], 1)

    def test_fail_on_ignores_lesser_findings(self):
        self.commit({"a.txt": "a"})  # no README or licence: medium
        self.assertEqual(self.run_main(str(self.root), "--fail-on", "high")[0], 0)

    def test_json_output(self):
        self.commit({"a.py": "("})
        data = json.loads(self.run_main(str(self.root), "--format", "json")[1])
        self.assertEqual(data[0]["findings"][0]["check"], "syntax-error")

    def test_folder_that_is_not_a_repository(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.run_main(folder)[0], 2)

    def test_a_repo_that_cannot_be_checked_fails_the_gate(self):
        meta = {"full_name": "a/b", "size": 0, "stargazers_count": 0}
        with mock.patch.object(github.GitHub, "repo", return_value=meta):
            self.assertEqual(self.run_main("a/b", "--fail-on", "high")[0], 2)

    def test_forks_are_left_out_unless_asked_for(self):
        repos = [{"full_name": f"a/{n}", "fork": n == "fork", "size": 0, "stargazers_count": 0}
                 for n in ("own", "fork")]
        with mock.patch.object(github.GitHub, "repos", return_value=repos), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual([a.name for a in collect("a", False)], ["a/own"])
            self.assertEqual(len(collect("a", True)), 2)


class Api(unittest.TestCase):
    def test_all_pages_are_read(self):
        pages = {
            1: ([{"name": "one"}], '<https://api.github.com/x?page=2>; rel="next"'),
            2: ([{"name": "two"}], '<https://api.github.com/x?page=1>; rel="prev"'),
        }
        with mock.patch.object(github.GitHub, "_get", side_effect=[pages[1], pages[2]]):
            self.assertEqual([r["name"] for r in github.GitHub().repos("x")], ["one", "two"])

    def test_rate_limit_is_explained(self):
        headers = Message()
        headers["X-RateLimit-Remaining"] = "0"
        headers["X-RateLimit-Reset"] = "0"
        error = urllib.error.HTTPError("u", 403, "", headers, None)
        with mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch("urllib.request.urlopen", side_effect=error):
            with self.assertRaisesRegex(github.GitHubError, "GITHUB_TOKEN"):
                github.GitHub().repos("x")


class Markdown(unittest.TestCase):
    def test_worst_repository_comes_first(self):
        bad = report.Finding("high", "c", "t", "f", [str(n) for n in range(9)])
        text = report.markdown([report.Audit("fine"), report.Audit("bad", [bad])])
        self.assertLess(text.index("| bad |"), text.index("| fine |"))
        self.assertIn("… and 3 more", text)


if __name__ == "__main__":
    unittest.main()
