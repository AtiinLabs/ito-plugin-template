"""Build Ito packages and prepare a complete, versioned Pages snapshot."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import tomllib
from urllib.parse import urlsplit

ABI = "3"
SAMPLE_ID = "com.atiinlabs.first_plugin"
PLUGIN_ID = re.compile(r"[a-z0-9][a-z0-9_-]*(?:\.[a-z0-9][a-z0-9_-]*)+")
VERSION = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}")
DIGEST = re.compile(r"[a-f0-9]{64}")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(*args, cwd=None):
    subprocess.run(args, cwd=cwd, check=True)


def version_key(version):
    return tuple(map(int, version.split(".")))


def assets(plugin_id, version):
    if not PLUGIN_ID.fullmatch(plugin_id) or not VERSION.fullmatch(version):
        raise ValueError("Use a lowercase, dot-separated plugin ID and a version like 1.0.0")
    stem = f"{plugin_id}-v{version}"
    return f"packages/{stem}.ito", f"icons/{stem}.png"


def inventory(publishing):
    entries = {}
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
        entries[plugin_id] = (version, manifest.parent)
    for crate in Path("plugins").glob("*/Cargo.toml"):
        if not crate.with_name("manifest.json").is_file():
            raise ValueError(f"{crate.parent}: missing manifest.json")
    if not entries:
        raise ValueError("No plugin crates found under plugins/")
    return entries


def select_checks(entries, base):
    if not base or not re.fullmatch(r"[0-9a-f]{40}", base) or base == "0" * 40:
        return entries
    if subprocess.run(["git", "cat-file", "-e", f"{base}^{{commit}}"],
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode:
        print("Comparison commit unavailable; checking every plugin.", file=sys.stderr)
        return entries
    diff = subprocess.check_output(["git", "diff", "--name-only", "--no-renames", "-z", base, "HEAD"])
    changed = diff.split(b"\0")
    if any(path.startswith((b".cargo/", b".github/", b"scripts/", b"tests/")) or
           path in (b"rust-toolchain", b"rust-toolchain.toml", b".cargo")
           for path in changed):
        return entries
    crates = {path.split(b"/", 2)[1] for path in changed if path.startswith(b"plugins/")}
    return {key: entry for key, entry in entries.items() if entry[1].name.encode() in crates}


def build_plugin(path, destination):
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


def source_identity(path):
    # Include the entire committed crate, shared Cargo config, and the packer pin.
    # Crates in this template are independent and keep their inputs under their own directory.
    trees = subprocess.check_output(
        ["git", "ls-tree", "-z", "HEAD", "--", str(path), ".cargo", "rust-toolchain", "rust-toolchain.toml"],
    )
    if not any(line.endswith(b"\t" + path.as_posix().encode()) for line in trees.split(b"\0")):
        raise ValueError(f"{path}: commit the plugin before publishing")
    pin = Path("scripts/ito-pkg-rev").read_bytes().strip()
    return hashlib.sha256(trees + pin + ABI.encode()).hexdigest()


def read_history(root):
    if not root.exists():
        return {}
    history = read_json(root / "history.json")
    if history["schema"] != 1:
        raise ValueError("Unsupported publication history format")
    releases = history["releases"]
    for plugin_id, versions in releases.items():
        for version, entry in versions.items():
            package, icon = assets(plugin_id, version)
            if not DIGEST.fullmatch(entry["source"]):
                raise ValueError(f"Invalid source identity for {package}")
            for path, expected in ((package, entry["package"]), (icon, entry["icon"])):
                if expected is not None and digest(root / "site" / path) != expected:
                    raise ValueError(f"Saved asset checksum mismatch: {path}")
            if not DIGEST.fullmatch(entry["package"]):
                raise ValueError(f"Missing package checksum: {package}")
    return releases


def reusable(versions, plugin_id, version, identity):
    if versions and version_key(version) < max(map(version_key, versions)):
        raise ValueError(f"{plugin_id} {version}: version cannot go backwards")
    existing = versions.get(version)
    if existing is not None and existing["source"] != identity:
        raise ValueError(f"{plugin_id} {version}: source changed; bump its manifest version")
    return existing is not None


def retain_assets(root, site, releases):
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


def publish(entries, snapshot, history, url):
    releases = read_history(history)
    site = snapshot / "site"
    plans = {}
    for plugin_id, (version, path) in entries.items():
        identity = source_identity(path)
        reuse = reusable(releases.get(plugin_id, {}), plugin_id, version, identity)
        plans[plugin_id] = (version, path, identity, reuse)

    with TemporaryDirectory() as staging:
        for plugin_id, (version, path, _, reuse) in plans.items():
            package, _ = assets(plugin_id, version)
            destination = Path(staging) / Path(package).name
            if reuse:
                shutil.copyfile(history / "site" / package, destination)
            else:
                build_plugin(path, destination)
        run("ito-pkg", "repo", "--input", staging, "--output", site,
            "--url", url, "--name", "Ito Plugins")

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
            version, package, package_hash, icon if icon_hash is not None else None
        ):
            raise ValueError(f"Generated index does not match assets for {plugin_id}")
        if not reuse:
            releases.setdefault(plugin_id, {})[version] = {
                "source": identity, "package": package_hash, "icon": icon_hash,
            }
    # The packer discovers input files in filesystem order. Keep retries byte-stable.
    index["packages"] = [indexed[key] for key in sorted(indexed)]
    (site / "index.json").write_text(json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (site / "index.min.json").write_text(
        json.dumps(index, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8",
    )
    (snapshot / "history.json").write_text(
        json.dumps({"schema": 1, "releases": releases}, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("plan", "check", "publish"))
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
            args.output.write_text(
                json.dumps({key: [version, path.as_posix()] for key, (version, path) in selected.items()}),
                encoding="utf-8",
            )
            print(f"has_builds={str(bool(selected)).lower()}")
        elif publishing:
            entries = inventory(True)
            url = urlsplit(args.url or "")
            if not args.history or url.scheme != "https" or not url.hostname or url.username or url.query or url.fragment:
                parser.error("publish requires --history and a public HTTPS --url")
            args.output.mkdir(parents=True)
            publish(entries, args.output, args.history, args.url.rstrip("/"))
        else:
            entries = (
                {key: (version, Path(path)) for key, (version, path) in read_json(args.plan).items()}
                if args.plan else inventory(False)
            )
            args.output.mkdir(parents=True)
            for plugin_id, (version, path) in entries.items():
                package, _ = assets(plugin_id, version)
                build_plugin(path, args.output / Path(package).name)
    except (KeyError, OSError, TypeError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Repository build failed: {error}")


if __name__ == "__main__":
    main()
