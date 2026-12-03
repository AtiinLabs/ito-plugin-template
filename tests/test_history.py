import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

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
            gh.write_text(
                "#!/bin/sh\n"
                'case "${2:-}" in\n'
                '  repos/repo) printf "main\\n" ;;\n'
                '  -H) git --git-dir="$FIXTURE_REMOTE" show "${4##*ref=}:history.json" ;;\n'
                "  *) exit 1 ;;\n"
                "esac\n"
            )
            gh.chmod(0o755)
            output = root / "output"
            env = os.environ | {
                "PATH": f"{root}{os.pathsep}{os.environ['PATH']}",
                "GITHUB_OUTPUT": str(output),
                "GITHUB_REF": "refs/heads/main",
                "GITHUB_REPOSITORY": "repo",
                "GITHUB_SERVER_URL": root.as_uri(),
                "GITHUB_SHA": sha,
                "FIXTURE_REMOTE": str(root / "repo.git"),
            }

            def invoke_history(*args, **extra):
                output.write_text("")
                return subprocess.run(
                    ["bash", str(SCRIPT), *args],
                    cwd=source,
                    env=env | extra,
                    capture_output=True,
                    text=True,
                )

            def history(*args, **extra):
                result = invoke_history(*args, **extra)
                self.assertEqual(result.returncode, 0, result.stderr)
                return output.read_text().strip()

            self.assertEqual(history("load", root / "initial-history"), "base=")
            self.assertEqual(json.loads(invoke_history("ledger").stdout), {"schema": 1, "releases": {}})
            ledger = '{"schema":1,"releases":{}}\n'
            marker = "refs/tags/ito-publication-initialized"
            branch = "refs/heads/published"

            def make_snapshot(name, index='{"packages": []}\n'):
                snapshot = root / name
                site = snapshot / "site"
                site.mkdir(parents=True)
                (snapshot / "history.json").write_text(ledger)
                for name in ("index.json", "index.min.json"):
                    (site / name).write_text(index)
                return snapshot

            # If the server rejects either ref, Git must leave both absent.
            update_hook = Path(env["FIXTURE_REMOTE"]) / "hooks/update"
            update_hook.write_text(f'#!/bin/sh\n[ "$1" != "{marker}" ]\n')
            update_hook.chmod(0o755)
            rejected = invoke_history(
                "save",
                make_snapshot("rejected"),
                root / "rejected-site",
                HISTORY_BASE="",
            )
            self.assertNotEqual(rejected.returncode, 0)
            self.assertEqual(output.read_text(), "")
            self.assertEqual(git("--git-dir", env["FIXTURE_REMOTE"], "for-each-ref", branch, marker), "")
            update_hook.unlink()

            first = make_snapshot("first")
            _, published = history("save", first, root / "pages-first", HISTORY_BASE="").split("=")
            retry = make_snapshot("retry")
            _, retried = history("save", retry, root / "pages-retry", HISTORY_BASE=published).split("=")
            self.assertEqual(retried, published, "retry should reuse the durable commit")
            for directory in ("pages-first", "pages-retry"):
                pages = root / directory
                self.assertFalse((pages / "history.json").exists())
                self.assertEqual((pages / "site/index.json").read_bytes(), (first / "site/index.json").read_bytes())
            history("guard", HISTORY_REVISION=published)
            self.assertEqual(git("--git-dir", env["FIXTURE_REMOTE"], "rev-parse", marker), published)
            read_only = invoke_history("ledger")
            self.assertEqual(read_only.returncode, 0, read_only.stderr)
            self.assertEqual(read_only.stdout, ledger)
            _, latest = history(
                "save",
                make_snapshot("update", '{"packages":[{"version":"1.0.1"}]}\n'),
                root / "updated-pages",
                HISTORY_BASE=published,
            ).split("=")
            self.assertEqual(git("--git-dir", env["FIXTURE_REMOTE"], "rev-parse", f"{latest}^"), published)
            self.assertEqual(git("--git-dir", env["FIXTURE_REMOTE"], "rev-parse", marker), published)
            stale = invoke_history("guard", HISTORY_REVISION=published)
            self.assertNotEqual(stale.returncode, 0)
            self.assertIn("not the latest", stale.stderr)
            for missing in (branch, marker):
                with self.subTest(ref=missing):
                    git("--git-dir", env["FIXTURE_REMOTE"], "update-ref", "-d", missing)
                    for action in (
                        ("load", root / "should-not-exist"),
                        ("ledger",),
                        ("guard",),
                        ("save", make_snapshot(f"missing-{missing.split('/')[-1]}"), root / "should-not-publish"),
                    ):
                        failure = invoke_history(*action, HISTORY_REVISION=latest, HISTORY_BASE=latest)
                        self.assertNotEqual(failure.returncode, 0, action)
                        self.assertIn("Publication history is incomplete", failure.stderr)
                        self.assertEqual(failure.stdout, "")
                    recovered = latest if missing == branch else published
                    git("--git-dir", env["FIXTURE_REMOTE"], "update-ref", missing, recovered)
            history("guard", HISTORY_REVISION=latest)
