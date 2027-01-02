# Coding Standards

Judgement-call standards enforced during `/code-review`. Mechanical checks (linting, strict typing, tests, contract sync, Reference coverage, and URL manifest checks) are enforced by CI and repo scripts rather than repeated here.

## Documentation parity

- Any change to user-facing behavior, Settings Drawer controls, CLI commands, `config.toml` options, or domain concepts must update the corresponding pages in `website/content/docs/` (Guides, Learn, Reference) and `README.md` in the same change.
- Use canonical vocabulary from `GLOSSARY.md` across code, UI copy, and docs; do not introduce synonyms listed under `_Avoid_`.
