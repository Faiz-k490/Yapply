# Contributing to Yapply

Thanks for helping. Yapply has a Python standard-library core CLI, six Markdown skills, two plugin manifests, and one sequential Codex executor. See [the active protocol and test gates](docs/current-chat-pilot.md). Older execution experiments remain preserved in source but are excluded from the release allowlist.

## Set up

```bash
git clone https://github.com/Faiz-k490/Yapply.git
cd Yapply
python3 -m pip install -r requirements.txt
python3 -m unittest discover -s tests -v
```

Try your changes in Claude Code without installing from GitHub:

```bash
python3 scripts/build_plugin.py --force
claude --plugin-dir dist/yapply
```

## Ground rules

- **No real personal data.** Tests, fixtures, screenshots, and issues use fictional people only. Use `example.test` addresses.
- **Provenance is not optional.** Don't loosen the validator to make a résumé pass. Fix the facts or the draft instead.
- **Telemetry stays allow-listed.** A new event or property needs a matching update to [docs/telemetry-contract.md](docs/telemetry-contract.md) and [PRIVACY.md](PRIVACY.md) in the same pull request.
- **No new runtime dependencies** without an issue discussing why the standard library can't do it.
- **Keep the numbers true.** `tests/test_yapply.py` checks the "By the numbers" table in the README. If you add a skill, stage, or telemetry event, update the table too.

## Pull requests

1. Open an issue first for anything larger than a bug fix.
2. Keep each pull request to one change, with tests.
3. Make sure `python3 -m unittest discover -s tests` and `claude plugin validate . --strict` both pass.
4. If you change the look of the README images or the directory logos, edit `.github/assets/src/card.html` and run `scripts/render_brand_assets.sh`. The composer icon in the assets folder is drawn by hand from the same mark.

## Releasing

Once listed, Claude's plugin directory picks up new commits on `main` by itself. The OpenAI Plugins Directory needs a fresh upload for each release:

```bash
python3 scripts/build_plugin.py --force --zip dist/yapply-openai.zip
```

Upload `dist/yapply-openai.zip` at [platform.openai.com/plugins](https://platform.openai.com/plugins).
