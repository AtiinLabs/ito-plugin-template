import json
import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import repository


class CheckSelectionTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(scratch.name)
        self.git("init", "-q")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "user.name", "Fixture")
        self.add_plugin("first")
        self.add_plugin("second")
        Path("scripts").mkdir()
        Path("scripts/ito-pkg-rev").write_text("example\n")
        self.base = self.snapshot()

    def add_plugin(self, name, plugin_id=None):
        path = Path("plugins") / name
        path.mkdir(parents=True)
        (path / "Cargo.toml").touch()
        (path / "manifest.json").write_text(json.dumps({"id": plugin_id or f"org.ito.{name}", "version": "1.0.0"}))

    def git(self, *args, input=None):
        return subprocess.check_output(["git", *args], input=input, text=True).strip()

    def snapshot(self):
        self.git("add", "-A")
        revision = self.git("commit-tree", self.git("write-tree"), "-m", "test fixture")
        self.git("update-ref", "HEAD", revision)
        return revision

    def selected(self, base=None):
        return set(repository.select_checks(repository.inventory(False), base or self.base))

    def test_only_changed_crate_is_selected(self):
        prior = repository.source_identity(Path("plugins/second"))
        Path("plugins/first/Cargo.lock").write_text("changed")
        self.snapshot()
        self.assertEqual(self.selected(), {"org.ito.first"})
        self.assertEqual(repository.source_identity(Path("plugins/second")), prior)

    def test_new_crate_is_selected_without_rebuilding_existing_crates(self):
        self.add_plugin("third")
        self.snapshot()
        self.assertEqual(self.selected(), {"org.ito.third"})

    def test_shared_config_change_selects_every_crate(self):
        prior = repository.source_identity(Path("plugins/first"))
        for folder in (Path("."), Path("plugins")):
            cargo = folder / ".cargo"
            cargo.mkdir()
            (cargo / "config.toml").write_text("[build]\n")
            self.snapshot()
            self.assertEqual(self.selected(), {"org.ito.first", "org.ito.second"})
            identity = repository.source_identity(Path("plugins/first"))
            self.assertNotEqual(identity, prior)
            prior = identity

    def test_shared_lint_config_checks_every_crate_without_changing_release_identity(self):
        prior = repository.source_identity(Path("plugins/first"))
        for path in (Path("rustfmt.toml"), Path("plugins/.clippy.toml")):
            path.touch()
            self.snapshot()
            self.assertEqual(self.selected(), {"org.ito.first", "org.ito.second"})
            self.assertEqual(repository.source_identity(Path("plugins/first")), prior)

    def test_release_preflight_checks_published_ids_but_does_not_require_assets(self):
        plugin = "org.ito.first"
        crate = Path("plugins/first")
        ledger = Path("history.json")
        ledger.write_text(
            json.dumps(
                {
                    "schema": 1,
                    "releases": {
                        plugin: {
                            "1.0.0": {"source": repository.source_identity(crate), "package": "a" * 64, "icon": None}
                        },
                    },
                }
            )
        )
        repository.check_releases(repository.inventory(False), ledger)
        (crate / "src.rs").write_text("changed")
        self.snapshot()
        with self.assertRaisesRegex(ValueError, "bump its manifest version"):
            repository.check_releases(repository.inventory(False), ledger)
        (crate / "manifest.json").write_text(json.dumps({"id": plugin, "version": "1.0.1"}))
        self.snapshot()
        repository.check_releases(repository.inventory(False), ledger)

    def test_docs_and_crate_removals_do_not_rebuild_other_plugins(self):
        Path("README.md").write_text("docs")
        self.git("rm", "-qr", "plugins/second")
        self.snapshot()
        self.assertEqual(self.selected(), set())

    def test_missing_base_checks_everything(self):
        self.assertEqual(self.selected("f" * 40), {"org.ito.first", "org.ito.second"})

    def test_duplicate_id_is_rejected_even_if_only_one_crate_changed(self):
        self.add_plugin("third", "org.ito.second")
        with self.assertRaisesRegex(ValueError, "Duplicate plugin ID"):
            self.selected()

    def test_starter_and_placeholder_ids_cannot_be_published(self):
        for plugin_id in (repository.SAMPLE_ID, "com.example.some_plugin"):
            with self.subTest(plugin_id=plugin_id):
                Path("plugins/first/manifest.json").write_text(json.dumps({"id": plugin_id, "version": "1.0.0"}))
                self.assertIn(plugin_id, repository.inventory(False))
                with self.assertRaisesRegex(ValueError, "set your own plugin ID"):
                    repository.inventory(True)


class PublicationHistoryTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        root = Path(scratch.name)
        self.history = root / "previous"
        self.site = root / "next"
        self.plugin_id = "org.ito.release"
        self.package, self.icon = repository.assets(self.plugin_id, "1.0.0")
        for site in (self.history / "site", self.site):
            for name in (self.package, self.icon):
                (site / name).parent.mkdir(parents=True, exist_ok=True)
        (self.history / "site" / self.package).write_bytes(b"released package")
        (self.history / "site" / self.icon).write_bytes(b"released icon")
        self.source = "1" * 64
        self.entry = {
            "source": self.source,
            "package": repository.digest(self.history / "site" / self.package),
            "icon": repository.digest(self.history / "site" / self.icon),
        }
        self.versions = {"1.0.0": self.entry}
        self.releases = {self.plugin_id: self.versions}
        (self.history / "history.json").write_text(json.dumps({"schema": 1, "releases": self.releases}))

    def test_retry_reuses_the_existing_release_but_new_version_does_not(self):
        self.assertTrue(repository.reusable(self.versions, self.plugin_id, "1.0.0", self.source))
        self.assertFalse(repository.reusable(self.versions, self.plugin_id, "1.0.1", "2" * 64))
        with self.assertRaisesRegex(ValueError, "bump"):
            repository.reusable(self.versions, self.plugin_id, "1.0.0", "2" * 64)
        with self.assertRaisesRegex(ValueError, "cannot go backwards"):
            repository.reusable(self.versions, self.plugin_id, "0.9.9", self.source)

    def test_old_assets_survive_even_when_not_in_new_feed(self):
        releases = repository.read_history(self.history)
        repository.retain_assets(self.history, self.site, releases)
        self.assertEqual((self.site / self.package).read_bytes(), b"released package")
        self.assertEqual((self.site / self.icon).read_bytes(), b"released icon")

    def test_existing_assets_cannot_be_overwritten(self):
        (self.site / self.icon).write_bytes(b"different icon")
        with self.assertRaisesRegex(ValueError, "Refusing to change saved asset"):
            repository.retain_assets(self.history, self.site, self.releases)
        self.assertEqual((self.history / "site" / self.icon).read_bytes(), b"released icon")

    def test_corrupted_saved_assets_fail_before_building(self):
        (self.history / "site" / self.package).write_bytes(b"not the released package")
        with self.assertRaisesRegex(ValueError, "Saved asset checksum mismatch"):
            repository.read_history(self.history)
