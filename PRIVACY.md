# Yapply privacy contract

Yapply is local-first. Career documents and application records stay inside the user's chosen workspace unless the user explicitly moves or shares them.

## Data that stays local

- identity and contact details;
- master-profile facts and evidence;
- job descriptions, employers, titles, and URLs;
- generated résumé and cover-letter content;
- application notes and tracker entries;
- file paths and filenames.

## Network behavior

The Yapply CLI makes no network requests and no provider API calls. Yapply collects no telemetry.

## Who reads your files

Yapply has no server. The AI agent you run it in, such as Claude Code or Codex, reads and writes the workspace to do what you ask, under that provider's own privacy terms. When you ask for job leads, the agent searches the web with its own tools, and the skills tell it to leave your identity and contact details out of searches.

## Retention

Yapply keeps nothing off your computer. Workspace files stay until you delete them, and deleting the `.yapply` folder removes everything Yapply created.

## Contact

Ask privacy questions in [GitHub issues](https://github.com/Faiz-k490/Yapply/issues). Report privacy bugs privately, as described in [SECURITY.md](SECURITY.md).
