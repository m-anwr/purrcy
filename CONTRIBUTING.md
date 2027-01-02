# Contributing to Purrcy

Thank you for your interest in contributing to Purrcy! Whether you are fixing a bug, improving documentation, or proposing a new capability, this guide explains how the project is organized and how to submit changes smoothly.

## Before You Start

1. **Read [`GLOSSARY.md`](./GLOSSARY.md)**: Purrcy uses a shared domain vocabulary (**Host Node**, **Paired Device**, **Timeline**, **Turn**, **Approval Gate**, **Autonomy Level**, **Routine**, **Reminder**, **Mini-App**, **Skill**, **MCP Server**, etc.). Use these canonical terms in code, tests, docs, issues, and PRs, and avoid the synonyms listed under `_Avoid_`.
2. **Check [`docs/adr/`](./docs/adr/)**: Architecture Decision Records explain why key parts of Purrcy work the way they do. If your proposal intentionally contradicts an existing ADR, call it out explicitly in your issue or PR rather than silently overriding it.
3. **Open an issue first for large changes**: Small bug fixes, tests, and documentation improvements can go straight to a pull request. For new features, architectural changes, or anything touching security boundaries (such as **Approval Gates**, **Quarantined Reader**, or **Pairing**), open a Feature Request issue first to align on scope before writing code.
4. **Follow the [Code of Conduct](./CODE_OF_CONDUCT.md)**: All community spaces follow the Contributor Covenant v2.1.

## Development Setup

Purrcy is a monorepo with four main components:

- `backend/` — The Python **Host Node** (`uv`, Python 3.12+; primary CI target is Linux, best-effort on Apple Silicon macOS and WSL2)
- `web-client/` — The Nuxt 4 Web/PWA **Paired Device** (`pnpm`, Node.js 22+)
- `android/` — The Android **Paired Device** preview (Kotlin / Gradle)
- `website/` — The Nuxt 4 landing and documentation site (`purrcy.ai`, `pnpm`, Node.js 22+)

### Host Node (`backend/`)

```bash
uv sync --directory backend --frozen --all-groups
uv run --directory backend ruff check
uv run --directory backend ruff format --check
uv run --directory backend pyright
uv run --directory backend pytest -m "not slow and not live and not browser"
```

### Web/PWA Paired Device (`web-client/`)

```bash
pnpm --dir web-client install --frozen-lockfile
pnpm --dir web-client typecheck
pnpm --dir web-client lint
pnpm --dir web-client test
pnpm --dir web-client generate
```

To run the full-stack Playwright Chromium E2E suite locally:

```bash
pnpm --dir web-client exec playwright install --with-deps chromium
pnpm --dir web-client test:e2e
```

### Shared Contracts & Mascot Integrity

Whenever you change **Host Node** HTTP/WebSocket schemas, generated TypeScript types, or mascot assets, run:

```bash
./scripts/check-contracts.sh
```

### Android Paired Device (`android/`)

Run JVM unit tests and a debug build from `android/` (requires JDK 17+ and Android SDK):

```bash
./gradlew testDebugUnitTest assembleDebug
```

### Landing & Documentation Site (`website/`)

```bash
pnpm --dir website install --frozen-lockfile
pnpm --dir website test
pnpm --dir website typecheck
pnpm --dir website generate
pnpm --dir website verify
```

## AI-Assisted Pull Requests

AI-assisted contributions are welcome under a **"transparent + human-owned"** rule:

- **Mandatory disclosure**: Disclose whether AI coding tools were used in the pull request template.
- **Human ownership and local testing**: A human contributor must read, understand, and locally test every line they submit. Do not open unreviewed drive-by generations.
- **Domain and architecture alignment**: AI-assisted PRs must follow `GLOSSARY.md` canonical terminology, respect existing `docs/adr/` decisions, and pass all CI checks.
- **Right to close**: Maintainers reserve the right to close unreviewed, unfocused, or low-effort AI-generated PRs without line-by-line review.

## Non-Goals / Out of Scope for v1

To keep Purrcy focused and maintainable, please do not open PRs for the following v1 non-goals without prior maintainer agreement:

- **Hosted cloud SaaS or multi-tenant Host Node**: Purrcy is a single-user, self-hosted personal AI companion.
- **Native Windows (non-WSL) and Intel (`x86_64`) macOS Host Node support**: Linux is the primary CI-tested platform for v1; Apple Silicon (`arm64`) macOS and Windows via WSL2 are supported best-effort, while native Windows and Intel macOS are out of scope.
- **Docker or container packaging for the Host Node**: v1 focuses on native installation (`uv` / `pipx` + `systemd --user` / `launchd`) so local tools, keyring, and desktop workflows work directly.
- **Google Play Store or F-Droid distribution**: The Android **Paired Device** ships as a sideloaded signed release APK (or build-from-source) for v1.

## Governance & Licensing

- **Governance**: Purrcy uses lightweight solo-maintainer (BDFL) governance maintained by [Mohamed Anwer](https://anwr.dev). Final architectural and merge decisions rest with the maintainer.
- **No CLA / No DCO**: You do not need to sign a Contributor License Agreement or add `Signed-off-by` trailers. By submitting a pull request, you agree that your contribution is licensed under the repository's [Apache License, Version 2.0](./LICENSE) (per Apache-2.0 §5 and GitHub's Terms of Service).
- **Brand & mascot**: While all source code is licensed under `Apache-2.0`, the "Purrcy" name and feline mascot artwork remain all-rights-reserved (see [`NOTICE`](./NOTICE)).

## Reporting Security Vulnerabilities

Please **do not** report security vulnerabilities through public GitHub issues. Use [GitHub Security Advisories](https://github.com/m-anwr/purrcy/security/advisories/new) to report issues privately (see `SECURITY.md` for details and the Purrcy threat model).
