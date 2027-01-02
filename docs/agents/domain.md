# Domain Docs

How contributors and coding agents should use Purrcy's domain documentation when exploring or modifying the codebase.

## Before exploring, read these

- **`GLOSSARY.md`** at the repo root: canonical definitions for Purrcy's domain concepts (**Host Node**, **Paired Device**, **Turn**, **Timeline**, **Approval Gate**, **Routine**, **Mini-App**, etc.).
- **`docs/adr/`**: Architecture Decision Records covering the area you are about to work in.

If any of these files don't exist, **proceed silently**. Don't flag their absence; don't suggest creating them upfront. The `/domain-modeling` skill creates them lazily when terms or decisions actually get resolved.

## File structure

Purrcy uses a single-context layout at the repository root:

```text
/
├── GLOSSARY.md
├── docs/adr/
│   ├── 0001-single-websocket-and-pydantic-shared-contracts.md
│   └── ...
├── backend/
├── web-client/
└── android/
```

## Use the glossary's vocabulary

When naming a domain concept (in an issue title, refactor proposal, doc page, or test name), use the term as defined in `GLOSSARY.md`. Do not drift to synonyms the glossary explicitly avoids.

If a concept you need is not in `GLOSSARY.md` yet, either reconsider whether an existing term fits or note it for `/domain-modeling` (or add it to `GLOSSARY.md` alongside the change).

## Flag ADR conflicts

If a proposed change contradicts an existing ADR, surface it explicitly rather than silently overriding:

> _Contradicts ADR-0001 (single WebSocket and Pydantic shared contracts), but worth reopening because…_
