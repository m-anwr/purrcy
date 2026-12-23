# Tool-Agnostic Routines and Scoped Pre-Approval

The **Host Node** must not contain code, constants, schemas, or UI for third-party or user-swappable CLIs (such as `gwscli`). Core Linux/workstation primitives (`SAFE_COMMANDS` in [ADR-0011](./0011-autonomy-levels-and-layered-approval-policy.md)) and built-in browser automation ([ADR-0006](./0006-browser-automation-via-playwright-mcp.md)) stay built-in, while external CLIs and services remain entirely user-managed through **Skills**, **MCP Servers**, and user-approved command prefixes. To support this, **Routines** drop hardcoded source modes (`workspace_read` / `gwscli_read` and `source_file`) in favor of Routine-scoped pre-approval granted at the `routine_create` / `routine_edit` **Approval Gate**.

## Decision

- **No transient CLI code in the Host Node**: Remove `workspace_read.py`, `gwscli_read`, `workspace_read`, and `source_file` from **Routines**, OpenAPI contracts, and Settings UI. Any external CLI a user adopts or swaps out later is taught via a **Skill** (or wrapped in an **MCP Server**) and invoked through standard tools.
- **Routine-scoped pre-approval**: When Purrcy proposes creating or editing a **Routine**, the definition may include `allowed_commands` (shell command prefixes) and `allowed_mcp_servers` (enabled **MCP Server** names), displayed on the **Approval Gate** card. Approving the **Routine** pre-approves those grants for that **Routine** alone—without inheriting unrelated global **Standing Approvals** and regardless of whether interactive chat is in Careful, Balanced, or Auto **Autonomy Level**.
- **Read-focused Routine toolset**: Every **Routine** receives `skill_load` (plus the installed **Skill** catalog), `file_read` (subject to credential-path blocks), `web_search` / `web_fetch`, `shell_run` (evaluated per pipeline/chain segment by `shell_policy.py` against `SAFE_COMMANDS` + the Routine's `allowed_commands` + ADR-0011's hard floor), and `readOnlyHint: true` tools from the Routine's `allowed_mcp_servers`. **Routines** still never open a runtime **Approval Gate**, and do not receive `file_write` or browser automation (state across runs uses `carry_over`).
- **Dynamic web-taint isolation**: Instead of mutually exclusive source modes, a **Routine** can access web and local tools, but the moment a run ingests **Untrusted Web Content**, web-taint blocks `shell_run`, `file_read`, and **MCP Server** calls for the remainder of that run.

## Considered Options

- **Keep bespoke CLI wrappers like `gwscli_read` (previous design)**: Dropped. Hardcoding a non-standard CLI in the **Host Node** couples schemas, prompts, tests, and UI to a single user's current tool choice and forces codebase changes whenever the user swaps tools.
- **Inherit global Standing Approvals in Routines**: Rejected. A **Routine** created to check mail should not silently inherit unrelated global **Standing Approvals** granted for interactive workstation tasks, and the user shouldn't have to maintain global allowlists just to schedule a **Routine** they already approved at creation time.
- **Broad or unrestricted shell access for approved Routines**: Rejected. Unattended **Routines** read untrusted external data (emails, invites, web pages); without Routine-scoped prefixes and ADR-0011's hard floor, a prompt injection could pivot to arbitrary commands or data exfiltration.
- **Keep `source_file` as a dedicated Scratch Directory source mode**: Rejected. With generic `file_read`, a **Routine**'s brief can simply reference a file in the **Scratch Directory** without maintaining a parallel schema field, pre-read path, and UI branch.

## Consequences

- Existing SQLite `routines` rows carrying obsolete `workspace_read` or `source_file` fields strip those fields cleanly on load/migration and remain enabled; if a previously workspace-backed **Routine** needs command prefixes approved, it fails cleanly with an actionable error until edited.
- **Settings → Autonomy → Routines** displays each **Routine**'s pre-approved `allowed_commands` and `allowed_mcp_servers` so the user can audit what an unattended **Routine** is authorized to run.
- Because the **Host Node** cannot independently prove whether an arbitrary third-party CLI subcommand is read-only, the **Approval Gate** on `routine_create` / `routine_edit` is the trust boundary where the user vets the proposed command prefixes.
