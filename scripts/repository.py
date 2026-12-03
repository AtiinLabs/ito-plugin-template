"""Build Ito packages and prepare a complete, versioned Pages snapshot."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, TypedDict
from urllib.parse import urlsplit

ABI = "3"
SAMPLE_ID = "com.atiinlabs.first_plugin"
PLUGIN_ID = re.compile(r"[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)+")
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
DIGEST = re.compile(r"[a-f0-9]{64}")
BUILD_CONFIG = tuple(
    str(directory / name)
    for directory in (Path("."), Path("plugins"))
    for name in (".cargo", "rust-toolchain", "rust-toolchain.toml")
)
RUST_LINT_CONFIG = tuple(
    str(directory / name)
    for directory in (Path("."), Path("plugins"))
    for name in ("rustfmt.toml", ".rustfmt.toml", "clippy.toml", ".clippy.toml")
)


@dataclass(frozen=True)
class Plugin:
    version: str
    crate: Path


class Release(TypedDict):
    source: str
    package: str
    icon: str | None


type Inventory = dict[str, Plugin]
type ReleaseHistory = dict[str, dict[str, Release]]


def read_json(path: Path) -> Any:
    with path.open(encoding="utf-8") as stream:
        try:
            return json.load(stream)
        except json.JSONDecodeError as error:
            raise ValueError(f"{path}: {error}") from error


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(*args: str | Path, cwd: Path | None = None) -> None:
    subprocess.run(args, cwd=cwd, check=True)


def version_key(version: str) -> tuple[int, ...]:
    return tuple(map(int, version.split(".")))


def assets(plugin_id: str, version: str) -> tuple[str, str]:
    if not PLUGIN_ID.fullmatch(plugin_id) or not VERSION.fullmatch(version):
        raise ValueError("Use a lowercase, dot-separated plugin ID and a version like 1.0.0")
    stem = f"{plugin_id}-v{version}"
    return f"packages/{stem}.ito", f"icons/{stem}.png"


def inventory(publishing: bool) -> Inventory:
    entries: Inventory = {}
    for manifest in sorted(Path("plugins").glob("*/manifest.json")):
        if not manifest.with_name("Cargo.toml").is_file():
            raise ValueError(f"{manifest.parent}: missing Cargo.toml")
        metadata = read_json(manifest)
        plugin_id, version = metadata["id"], metadata["version"]
        assets(plugin_id, version)
        if plugin_id in entries:
            raise ValueError(f"Duplicate plugin ID: {plugin_id}")
        if publishing and (plugin_id == SAMPLE_ID or plugin_id.startswith("com.example.")):
            raise ValueError(f"{manifest}: set your own plugin ID or remove the sample")
        entries[plugin_id] = Plugin(version, manifest.parent)
    for crate in Path("plugins").glob("*/Cargo.toml"):
        if not crate.with_name("manifest.json").is_file():
            raise ValueError(f"{crate.parent}: missing manifest.json")
    if not entries:
        raise ValueError("No plugin crates found under plugins/")
    return entries


def select_checks(entries: Inventory, base: str | None) -> Inventory:
    if not base or not re.fullmatch(r"[0-9a-f]{40}", base) or base == "0" * 40:
        return entries
    if subprocess.run(
        ["git", "cat-file", "-e", f"{base}^{{commit}}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ).returncode:
        print("Comparison commit unavailable; checking every plugin.", file=sys.stderr)
        return entries
    diff = subprocess.check_output(["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD"])
    changed = [Path(os.fsdecode(path)) for path in diff.split(b"\0") if path]
    shared = (
        BUILD_CONFIG
        + RUST_LINT_CONFIG
        + (
            ".github",
            "scripts",
            "tests",
            ".gitignore",
        )
    )
    all_inputs = {Path(path) for path in shared}
    if any(path in all_inputs or any(parent in all_inputs for parent in path.parents) for path in changed):
        return entries
    crates = {path.parts[1] for path in changed if len(path.parts) > 1 and path.parts[0] == "plugins"}
    return {key: plugin for key, plugin in entries.items() if plugin.crate.name in crates}


def build_plugin(path: Path, destination: Path) -> None:
    with (path / "Cargo.toml").open("rb") as stream:
        name = tomllib.load(stream)["package"]["name"]
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError(f"{path}: invalid Cargo package name")
    output = path / f"{name}.ito"
    output.unlink(missing_ok=True)
    run("cargo", "fmt", "--check", cwd=path)
    run("cargo", "clippy", "--locked", "--all-targets", "--", "-D", "warnings", cwd=path)
    run("cargo", "test", "--locked", cwd=path)
    run("ito-pkg", "pack", "--expect-abi", ABI, cwd=path)
    run("ito-pkg", "verify", output, "--expect-abi", ABI)
    shutil.copyfile(output, destination)


def source_identity(path: Path) -> str:
    # Include the entire committed crate, shared Cargo config, and the packer pin.
    # Crates in this template are independent and keep their inputs under their own directory.
    trees = subprocess.check_output(
        ["git", "ls-tree", "-z", "HEAD", "--", path.as_posix(), *BUILD_CONFIG, "scripts/ito-pkg-rev"],
    )
    if not any(line.endswith(b"\t" + path.as_posix().encode()) for line in trees.split(b"\0")):
        raise ValueError(f"{path}: commit the plugin before publishing")
    return hashlib.sha256(trees + ABI.encode()).hexdigest()


def read_ledger(path: Path) -> ReleaseHistory:
    history = read_json(path)
    if not isinstance(history, dict) or history.get("schema") != 1:
        raise ValueError(f"{path}: unsupported publication history format")
    raw_releases = history.get("releases")
    if not isinstance(raw_releases, dict):
        raise ValueError(f"{path}: missing releases")
    releases: ReleaseHistory = {}
    for plugin_id, raw_versions in raw_releases.items():
        if not isinstance(raw_versions, dict) or not raw_versions:
            raise ValueError(f"{path}: missing versions for {plugin_id}")
        versions: dict[str, Release] = {}
        for version, entry in raw_versions.items():
            package, _ = assets(plugin_id, version)
            source, archive, icon = entry["source"], entry["package"], entry["icon"]
            if (
                not DIGEST.fullmatch(source)
                or not DIGEST.fullmatch(archive)
                or (icon is not None and not DIGEST.fullmatch(icon))
            ):
                raise ValueError(f"{path}: invalid checksum or source identity for {package}")
            versions[version] = {"source": source, "package": archive, "icon": icon}
        releases[plugin_id] = versions
    return releases


def read_history(root: Path) -> ReleaseHistory:
    if not root.exists():
        return {}
    releases = read_ledger(root / "history.json")
    for plugin_id, versions in releases.items():
        for version, entry in versions.items():
            package, icon = assets(plugin_id, version)
            for path, expected in ((package, entry["package"]), (icon, entry["icon"])):
                if expected is not None and digest(root / "site" / path) != expected:
                    raise ValueError(f"Saved asset checksum mismatch: {path}")
    return releases


def reusable(versions: dict[str, Release], plugin_id: str, version: str, identity: str) -> bool:
    if versions and version_key(version) < max(map(version_key, versions)):
        raise ValueError(f"{plugin_id} {version}: version cannot go backwards")
    existing = versions.get(version)
    if existing is not None and existing["source"] != identity:
        raise ValueError(f"{plugin_id} {version}: source changed; bump its manifest version")
    return existing is not None


def check_releases(entries: Inventory, ledger: Path) -> None:
    releases = read_ledger(ledger)
    for plugin_id, plugin in entries.items():
        if plugin_id in releases:
            reusable(releases[plugin_id], plugin_id, plugin.version, source_identity(plugin.crate))


def retain_assets(root: Path, site: Path, releases: ReleaseHistory) -> None:
    for plugin_id, versions in releases.items():
        for version, entry in versions.items():
            package, icon = assets(plugin_id, version)
            for name, expected in ((package, entry["package"]), (icon, entry["icon"])):
                if expected is None:
                    if (site / name).exists():
                        raise ValueError(f"Refusing to change saved asset: {name}")
                    continue
                target = site / name
                if target.exists():
                    if digest(target) != expected:
                        raise ValueError(f"Refusing to change saved asset: {name}")
                else:
                    shutil.copyfile(root / "site" / name, target)


def publish(entries: Inventory, snapshot: Path, history: Path, url: str) -> None:
    releases = read_history(history)
    site = snapshot / "site"
    plans = {}
    for plugin_id, plugin in entries.items():
        identity = source_identity(plugin.crate)
        reuse = reusable(releases.get(plugin_id, {}), plugin_id, plugin.version, identity)
        plans[plugin_id] = (plugin.version, plugin.crate, identity, reuse)

    with TemporaryDirectory() as staging:
        for plugin_id, (version, path, _, reuse) in plans.items():
            package, _ = assets(plugin_id, version)
            destination = Path(staging) / Path(package).name
            if reuse:
                shutil.copyfile(history / "site" / package, destination)
            else:
                build_plugin(path, destination)
        run("ito-pkg", "repo", "--input", staging, "--output", site, "--url", url, "--name", "Ito Plugins")

    index = read_json(site / "index.json")
    indexed = {entry["id"]: entry for entry in index["packages"]}
    if len(index["packages"]) != len(plans) or indexed.keys() != plans.keys():
        raise ValueError("Generated index does not match the set of plugin crates")
    retain_assets(history, site, releases)
    for plugin_id, (version, _, identity, reuse) in plans.items():
        package, icon = assets(plugin_id, version)
        entry = indexed[plugin_id]
        if reuse:
            saved = releases[plugin_id][version]
            package_hash, icon_hash = saved["package"], saved["icon"]
        else:
            package_hash = digest(site / package)
            icon_hash = digest(site / icon) if entry["icon_url"] is not None else None
        if (entry["version"], entry["download_url"], entry["sha256"], entry["icon_url"]) != (
            version,
            package,
            package_hash,
            icon if icon_hash is not None else None,
        ):
            raise ValueError(f"Generated index does not match assets for {plugin_id}")
        if not reuse:
            releases.setdefault(plugin_id, {})[version] = {
                "source": identity,
                "package": package_hash,
                "icon": icon_hash,
            }
    # The packer discovers input files in filesystem order. Keep retries byte-stable.
    index["packages"] = [indexed[key] for key in sorted(indexed)]
    (site / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (site / "index.min.json").write_text(
        json.dumps(index, ensure_ascii=False, separators=(",", ":")) + "\n",
        encoding="utf-8",
    )
    (snapshot / "history.json").write_text(
        json.dumps({"schema": 1, "releases": releases}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "check", "check-releases", "publish"))
    parser.add_argument("output", type=Path)
    parser.add_argument("--history", type=Path)
    parser.add_argument("--url")
    parser.add_argument("--base")
    parser.add_argument("--plan", type=Path)
    args = parser.parse_args()
    try:
        publishing = args.mode == "publish"
        if args.mode == "plan":
            selected = select_checks(inventory(False), args.base)
            args.output.write_text(json.dumps(list(selected)), encoding="utf-8")
            print(f"has_builds={str(bool(selected)).lower()}")
        elif args.mode == "check-releases":
            check_releases(inventory(False), args.output)
        elif publishing:
            entries = inventory(True)
            url = urlsplit(args.url or "")
            if (
                not args.history
                or url.scheme != "https"
                or not url.hostname
                or url.username
                or url.query
                or url.fragment
            ):
                parser.error("publish requires --history and a public HTTPS --url")
            args.output.mkdir(parents=True)
            publish(entries, args.output, args.history, args.url.rstrip("/"))
        else:
            entries = inventory(False)
            if args.plan:
                entries = {key: entries[key] for key in read_json(args.plan)}
            args.output.mkdir(parents=True)
            for plugin_id, plugin in entries.items():
                package, _ = assets(plugin_id, plugin.version)
                build_plugin(plugin.crate, args.output / Path(package).name)
    except (KeyError, OSError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Repository build failed: {error}")


if __name__ == "__main__":
    main()
