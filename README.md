# Ito Plugin Starter

Build and publish manga, anime, or novel source plugins for [Ito](https://atiinlabs.github.io/Ito/). The included manga sample has one chapter and a bundled page. It works without an account or source server.

## 1. Create your repository

Click **Use this template → Create a new repository**. Choose **Public** to host a public plugin feed on GitHub Pages. Clone your new repository and open a terminal at its root.

Install [Rust with rustup](https://rustup.rs/). This repo pins the compiler and Wasm target. To try the sample, use [Ito 1.7.0 or later](https://atiinlabs.github.io/Ito/install/) on a device or [run Ito in Simulator](https://atiinlabs.github.io/ito-rs/test-and-debug.html#simulator).

```sh
rustup target add wasm32-unknown-unknown
cargo install --locked --git https://github.com/AtiinLabs/ito-pkg \
  --rev a2e6af9f3dc93dfc13b31e729b84e933312e6d99
```

## 2. Build the sample

From the repository root:

```sh
(
  cd plugins/first-plugin &&
  cargo fmt --check &&
  cargo clippy --locked --all-targets -- -D warnings &&
  cargo test --locked &&
  ito-pkg pack --expect-abi 3 &&
  ito-pkg verify first-plugin.ito --expect-abi 3
)
```

The archive is `plugins/first-plugin/first-plugin.ito`. On a device, you can open it with Ito from Files. For Simulator or repository update testing, use the local feed below.

## 3. Serve and install locally

```sh
archive=plugins/first-plugin/first-plugin.ito
preview_url=http://localhost:8080
preview=$(mktemp -d)

mkdir -p "$preview/input" &&
  cp "$archive" "$preview/input/" &&
  ito-pkg repo --input "$preview/input" --output "$preview/public" \
    --url "$preview_url" &&
  ito-pkg serve --path "$preview/public" --port 8080
```

In Simulator, open **Browse → Repositories → Add Repository** in Ito and enter `http://localhost:8080`. Install the sample, then open **First Plugin → Night Signal → A light on the ridge**.

For a physical device on the same network, replace `localhost` with your computer’s LAN address both in `preview_url` and in Ito. `ito-pkg serve` listens on your network interfaces; run it only on a trusted network. Stop it with **Ctrl+C**.

To preview your own plugin, change `archive`. To test a repository update, keep the same manifest ID, bump the version, rebuild, and restart the preview with the same URL. Refresh the repository in Ito and choose **Update**.

## 4. Create your own plugin

From the repository root, scaffold an independent crate under `plugins/`. Use `--type manga`, `--type anime`, or `--type novel`.

```sh
(cd plugins && ito-pkg new my-source --type manga && cd my-source && cargo fmt)
```

- **`plugins/my-source/src/lib.rs`**: implement the provider. The generated scaffold builds, but returns no titles. Start from one of the [working examples](https://atiinlabs.github.io/ito-rs/).
- **`plugins/my-source/manifest.json`**: set your display name, author, URLs, and a unique lowercase, dot-separated ID such as `io.github.alex.my_source`. Use three version numbers, such as `1.0.0`. Choose the ID before publishing; changing it later creates a different plugin.
- **`Cargo.toml` and `Cargo.lock`**: commit both so the SDK and its dependencies stay pinned. Put an optional `icon.png` beside the manifest. Don’t commit generated `.ito` archives or `target/` directories.

Build with the commands in step 2, replacing `first-plugin` with `my-source`. Remove the sample before first publication. If you adapt it instead, set your own manifest ID and update the `PLUGIN_ID` constant in `src/lib.rs`, which the bundled image uses.

Keep each plugin’s build inputs inside its crate. **Check plugins** runs rustfmt, Clippy, tests, and package verification for changed crates only. Shared Cargo, Rust toolchain, lint, or CI configuration changes check every crate. For a published plugin, CI also rejects changes to its release inputs without a version bump. To check and download every package on demand, run **Actions → Check plugins → Run workflow**.

## 5. Publish to GitHub Pages

1. Push your plugin to the default branch and wait for **Actions → Check plugins**. You can download the verified archives for changed plugins even if Pages is disabled.
2. Open **Settings → Pages → Build and deployment** and set **Source** to **GitHub Actions**, not **Deploy from a branch**. See [GitHub’s setup guide](https://docs.github.com/en/pages/getting-started-with-github-pages/configuring-a-publishing-source-for-your-github-pages-site#publishing-with-a-custom-github-actions-workflow). You don’t need to create a token or manually push a publishing branch.
3. Open **Actions → Publish repository → Run workflow**. Select the default branch, then run it.
4. Copy the repository URL from the successful run. For `alex/ito-plugins`, for example, open `https://alex.github.io/ito-plugins/index.json` to see the feed. Add **`https://alex.github.io/ito-plugins/`** in Ito under **Browse → Repositories → Add Repository**.

### Publish and test an update

Keep the manifest **`id`**, increase **`version`** (for example, `1.0.0` → `1.0.1`), and make a change you can see in Ito. Push, wait for the checks, and run **Publish repository** again. Leave the old version installed, refresh the repository, and choose **Update**. Reinstalling only tests a fresh install.

Previously published package URLs remain available so cached feeds can still download them. Leave unchanged plugins at their current versions; publishing reuses their archives without rebuilding them. If you change a crate or its shared build inputs, bump its manifest version. If saving succeeded but Pages deployment failed, start a new publish run from the same default-branch commit.

### Protect and recover publication history

Publishing creates a `published` branch with the feed and package history, and an `ito-publication-initialized` tag that marks the first saved snapshot. Leave both refs in place. If you use GitHub rulesets, block deletion and force pushes for `published` while allowing normal workflow pushes, and block updates and deletion for the tag after it has been created. Neither ref is the publishing source in Pages settings.

If `published` is accidentally deleted, find the newest **Publication state saved at** commit in the Publish workflow logs. Recover that exact commit from GitHub or a backup and push it as `refs/heads/published` without forcing. If the tag was deleted, restore `refs/tags/ito-publication-initialized` to the first commit on the intact `published` branch. Do not replace a missing branch with an empty snapshot or point the tag to the latest publish. If both refs are lost, recover both before publishing again; the workflow cannot distinguish that from a new repository.

See the [Ito Plugin Docs](https://atiinlabs.github.io/ito-rs/) for [testing and debugging](https://atiinlabs.github.io/ito-rs/test-and-debug.html), [source-home layouts](https://atiinlabs.github.io/ito-rs/source-home.html), and [advanced SDK usage](https://atiinlabs.github.io/ito-rs/advanced.html).
