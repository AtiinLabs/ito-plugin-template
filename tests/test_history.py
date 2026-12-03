import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/history.sh"


class HistoryRefTests(unittest.TestCase):
    def test_initial_snapshot_and_retry_use_the_same_saved_tree(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source"
            source.mkdir()

            def git(*args):
                return subprocess.check_output(["git", *args], cwd=source, text=True).strip()

            git("init", "--initial-branch=main")
            git("config", "user.name", "Test")
            git("config", "user.email", "fixture@example.invalid")
            git("init", "--bare", str(root / "repo.git"))
            git("remote", "add", "origin", str(root / "repo.git"))
            sha = git("commit-tree", git("write-tree"), "-m", "Fixture source")
            git("update-ref", "HEAD", sha)
            git("push", "origin", "main")

            # Keep Git and the branch transitions real. Only the repository metadata
            # request is supplied locally, so the test needs no GitHub credentials.
            gh = root / "gh"
            gh.write_text('#!/bin/sh\n[ "$1" = api ] && printf "main\\n"\n')
            gh.chmod(0o755)
            output = root / "output"
            env = os.environ | {
                "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                "GITHUB_OUTPUT": str(output),
                "GITHUB_REF": "refs/heads/main",
                "GITHUB_REPOSITORY": "repo",
                "GITHUB_SERVER_URL": root.as_uri(),
                "GITHUB_SHA": sha,
            }

            def history(*args, **extra):
                output.write_text("")
                result = subprocess.run(
                    ["bash", str(SCRIPT), *args], cwd=source, env=env | extra,
                    capture_output=True, text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                return output.read_text().strip()

            self.assertEqual(history("load", root / "initial-history"), "base=")
            for attempt in (1, 2):
                snapshot = root / f"snapshot-{attempt}"
                site = snapshot / "site"
                site.mkdir(parents=True)
                (snapshot / "history.json").write_text("{}\n")
                for name in ("index.json", "index.min.json"):
                    (site / name).write_text('{"packages": []}\n')
                pages = root / f"pages-{attempt}"
                base = "" if attempt == 1 else published
                _, revision = history("save", snapshot, pages, HISTORY_BASE=base).split("=")
                if attempt == 1:
                    published = revision
                self.assertEqual(revision, published, "retry should reuse the durable commit")
                self.assertFalse((pages / "history.json").exists())
                self.assertEqual((pages / "site/index.json").read_bytes(), (site / "index.json").read_bytes())
            history("guard", HISTORY_REVISION=published)
