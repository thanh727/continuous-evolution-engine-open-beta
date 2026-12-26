# Continuous Evolution Engine

CEE 0.3.3 Open Beta is a local operational learning engine for Codex. It
preserves scoped, independently verified lessons and provides two Builders
for creating skills and plugins. The local registry separates evidence,
candidate lessons and adopted guidance. Codex retains control of permission,
hook trust and native tool execution.

## Requirements

Python 3.11 or later, SQLite 3.35 or later, and native Codex with local plugin
support. macOS is the Phase 1 target. Windows native and Linux acceptance are
pending. A separately installed CRO 0.2.2 through 0.2.5 is supported for
approved Builder orchestration. The standalone registry and local Builder
operations can run independently.

## Install and verify

1. Download the Open Beta ZIP and checksum from GitHub Releases. Verify the
   checksum and extract the ZIP into a permanent, owner-controlled location.
2. From the extracted directory, run `codex plugin marketplace add .` and
   `codex plugin add cee@cee-local`.
3. In a fresh Codex session, verify `$cee:cee-last`, `$cee:cee-build-skill`
   and `$cee:cee-build-plugin`. Use an empty private state directory and
   `python3 -B -m cee --state /path/to/private-state --help` for the local CLI.

The marketplace registration installs skills. Scheduled observation and
learning require an existing authorized registry enrollment and native hook
review. See [foreground learning](docs/CEE-022.md) and [Builders](docs/CEE-BUILDER.md).
An enrolled state contains operational evidence and stays outside the
distribution and Git history.

## Update, rollback and uninstall

Keep the old release directory and registry snapshot. Close sessions using
the plugin, remove `cee@cee-local` and its local marketplace through Codex,
then add the new release directory and reinstall. To roll back the skills,
repeat the commands using the previous release. For an existing managed
macOS collector, use the exact manifest and native upgrade/preflight path
rather than replacing registry or hook files. Remove the plugin with
`codex plugin remove cee@cee-local`. That operation preserves local learning state.

## Verify and contribute

Run `python3 -B -m unittest discover -s tests` and
`python3 -B -m examples.offline_acceptance`. When reporting an issue, use
synthetic fixtures and include the CEE, CRO, Codex and Python versions.
See [Security](SECURITY.md). First-party code uses the [MIT License](LICENSE).
This package does not bundle Codex, CRO, Python or model assets.
