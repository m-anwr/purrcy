# Issue tracker: GitHub Issues

Issues, feature specs, and implementation tickets for this repository live in **GitHub Issues** on [`m-anwr/purrcy`](https://github.com/m-anwr/purrcy/issues), accessed via the `gh issue` CLI.

## Conventions

- **Repository**: `m-anwr/purrcy` (pass `--repo m-anwr/purrcy` when invoking `gh` outside the repo directory).
- **Specs & tracking issues**: Feature specs and multi-ticket plans are opened as GitHub Issues (one issue per spec or implementation ticket, never a single unlinked mega-list).
- **Triage labels**: Triage state is tracked with the five canonical labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md` for role definitions.
- **Security vulnerabilities**: Never open a public GitHub Issue for security vulnerabilities—report them privately via GitHub Security Advisories as documented in `SECURITY.md`.
- **Comments & history**: Discussion, progress notes, and review feedback are posted as comments on the relevant GitHub Issue (`gh issue comment <number> --body ...`).

## When a skill says "publish to the issue tracker"

Create a new GitHub Issue using `gh issue create`:

```bash
gh issue create --repo m-anwr/purrcy \
  --title "<title>" \
  --label "<triage-label>" \
  --body "<body>"
```

Apply the appropriate canonical triage label from `docs/agents/triage-labels.md` (for example, `needs-triage` for new intake or `ready-for-agent` for a fully specified AFK task).

## When a skill says "fetch the relevant ticket"

Read the issue and its comments with `gh issue view`:

```bash
gh issue view <number> --repo m-anwr/purrcy --comments
```

To find issues by triage label:

```bash
gh issue list --repo m-anwr/purrcy --label ready-for-agent --state open
```

## Wayfinding operations

Used when coordinating multi-ticket work in GitHub Issues. The **map** is a tracking issue with one **child issue** per ticket.

- **Map**: A parent GitHub Issue holding the effort overview, decisions so far, open questions, and a checklist linking child issues (`- [ ] #<number>`).
- **Child ticket**: An individual GitHub Issue referencing its parent map issue (`Parent: #<map-number>`), with the question or acceptance criteria in the body and an appropriate label.
- **Blocking**: Record dependencies in the issue body as `Blocked by: #<number>, #<number>`. A ticket is unblocked when every referenced issue is `CLOSED`.
- **Frontier**: List open child issues (`gh issue list --repo m-anwr/purrcy --state open`) that are unblocked and unassigned.
- **Claim**: Assign the issue (`gh issue edit <number> --add-assignee @me`) or post a claiming comment before starting work.
- **Resolve**: Post the outcome or link to the merged PR as a comment (`gh issue comment <number> --body ...`), close the issue (`gh issue close <number>`), and update the parent map issue's decisions/checklist.
