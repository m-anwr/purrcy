## Agent skills

### Issue tracker

Issues and specs are tracked in GitHub Issues (`m-anwr/purrcy`) via the `gh issue` CLI. See `docs/agents/issue-tracker.md`.

### Triage labels

Uses the five default canonical triage labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` and `docs/adr/` at the repo root). See `docs/agents/domain.md`.

### User docs

Changes to CLI, `config.toml`, Settings Drawer, or user-visible behavior require updating `website/content/docs/` and `README.md`, then running `pnpm --dir website generate && pnpm --dir website verify` (use `verify:update-manifest` when adding new headings/pages).

### Shared contracts

After editing `backend/src/purrcy/contracts.py` or REST/WebSocket schemas, run `scripts/check-contracts.sh` (or export contracts and run `pnpm --dir web-client run codegen`).
