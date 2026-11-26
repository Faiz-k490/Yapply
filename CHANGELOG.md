# Changelog

## 0.3.0

- **Back to the core.** Yapply finds roles, tailors grounded résumés, and tracks applications. The experimental automated form-filling layer is removed; it is preserved on the `archive/execution-layer` branch.
- **Telemetry removed.** The CLI no longer has any network code. The `telemetry` command, the event queue, and `docs/telemetry-contract.md` are gone. Existing `config.json` files are ignored safely.
- **Sturdier validation.** A profile whose `facts` is not an array is reported as a validation error instead of crashing.
- **Safer builds.** `build_plugin.py --force` replaces a symlinked output path instead of deleting the directory it points to.

- **Install in Codex from GitHub.** A repository marketplace in `.agents/plugins/` makes `codex plugin marketplace add Faiz-k490/Yapply` work.
- **Ready for the plugin directories.** The Codex manifest now has listing copy, a privacy policy link, and logos drawn from the menu-bar mark. `scripts/build_plugin.py --zip` writes the OpenAI Plugins Directory upload.
- **Codex checks in CI.** CI runs OpenAI's plugin validator next to `claude plugin validate`.

## 0.2.0

- **Try it with no personal data.** New `try-yapply` skill and `yapply demo` command build a fictional profile, validate it, and render a sample résumé PDF.
- **PDF résumés.** New `render-application` command renders validated résumés with ReportLab. The layout aligns every section to one text column.
- **Friendlier first run.** When ReportLab is missing, `demo` stops before creating any files and prints the exact install command for the Python that runs Yapply. The skills ask before installing anything.
- **Install from GitHub.** Added a Claude Code marketplace, so `/plugin marketplace add Faiz-k490/Yapply` works.
- **Open source.** Released under the MIT license, with contributing, security, and CI setup.
- **Checked README.** Tests verify the manifests agree on a version and that every figure in the README's metrics table matches the code.
- **Clean bundles.** `scripts/build_plugin.py` builds a plugin folder without tests, Git history, or private workspaces.

## 0.1.0

- First release: onboarding, job discovery, application preparation, and tracking skills, plus the provenance validator and opt-in telemetry.
