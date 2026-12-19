# Purrcy

Personal companion AI running continuously on the user's primary Linux workstation and accessed from thin clients over encrypted tunnels.

## Language

**Host Node**:
The local Python service running directly on the user's primary workstation that owns model orchestration, memory, and local tool execution.
_Avoid_: Backend server, cloud server, daemon

**Timeline**:
The single, continuous conversation history shared across all clients, with no multi-thread branching.
_Avoid_: Chat threads, rooms, conversations, sessions

**Floating Status Stage**:
The transient UI surface anchored above the message composer bar that displays active task progress, **Mascot State** animations, and **Approval Gate** prompts, then dismisses once the response streams into the **Timeline**. Not used in **Companion Mode**.
_Avoid_: Activity bar, spinner bubble, toast, status banner

**Mascot State**:
One of the canonical agent lifecycle states (Greeting, Thinking, Executing, Alert, Completed, Dozing, Embarrassed) rendered by the feline mascot on the **Floating Status Stage**.
_Avoid_: Avatar mood, status icon, spinner state

**Approval Gate**:
An explicit pause before a potentially destructive or external local action where the **Host Node** transitions to the Alert **Mascot State** and waits for user confirmation in the **Floating Status Stage**.
_Avoid_: Confirmation modal, permission dialog, safety prompt

**Turn**:
A single interactive execution cycle on the **Timeline**, from an incoming user prompt (or reactive **Background Task** wakeup) through any **Tool Runs** and **Approval Gate** pauses, producing one or more assistant messages—splitting into a separate message whenever an **Approval Gate** opens.
_Avoid_: Request, job, thread, exchange

**Status Event**:
A lightweight real-time message emitted by the **Host Node** carrying the current **Mascot State** and short progress label so connected clients can update the **Floating Status Stage** using their local mascot assets.
_Avoid_: Status frame, sprite frame, activity packet

**Paired Device**:
An enrolled client instance (Web/PWA browser or mobile app) authorized to connect to a **Host Node** and revocable independently.
_Avoid_: Session, client account, user device

**Pairing Code**:
A short-lived, single-use credential generated on the **Host Node** (and optionally encoded in a QR deep link) to enroll a new **Paired Device**.
_Avoid_: Invite code, API key, join token

**Tool Run**:
A single invocation of a local tool executed by the **Host Node** during a **Turn**, capturing its inputs, **Approval Gate** decision, outcome, and output separately from **Timeline** messages.
_Avoid_: Tool call log, action event, command history

**Turn Trace**:
The diagnostic record associated with a **Turn**—capturing the active model, any fallback or error, its ordered **Tool Runs**, and memory retrieval/extraction decisions—stored outside **Timeline** bubbles for user and agent troubleshooting.
_Avoid_: Audit log, debug dump, chat metadata

**Memory Entry**:
A single atomic user fact, preference, project detail, person, or standing rule retained in long-term memory with explicit active or invalidated lifecycle state.
_Avoid_: Fact node, vector record, memory chunk

**Rolling Summary**:
The bounded narrative digest of older **Timeline** **Turns** maintained asynchronously in the background to preserve high-level conversational continuity beyond the verbatim short-term window.
_Avoid_: Chat recap, context compression, history log

**Background Task**:
An asynchronous unit of work—either an **Agent Task** or a **Shell Task**—run by the **Host Node** outside the active **Turn** so conversation on the **Timeline** can continue uninterrupted.
_Avoid_: Background job, worker, async job, daemon task

**Agent Task**:
A **Background Task** that runs an independent LLM and **Tool Run** loop from a focused handoff brief without writing directly to the **Timeline**.
_Avoid_: Subagent, child agent, background thread

**Shell Task**:
A **Background Task** that executes a detached local shell command on the **Host Node** and captures its output and exit status without blocking the active **Turn**.
_Avoid_: Background process, detached job, async command

**Browser Profile**:
Purrcy's dedicated, persistent browser data directory isolated from the user's daily personal browser, holding only cookies and authenticated sessions the user explicitly authorizes for Purrcy.
_Avoid_: User browser profile, shared browser session, browser cache

**Browser Handoff**:
An explicit pause during browser automation where the **Host Node** yields control of the active page to the user in a headed workstation browser window to complete login, 2FA, passkeys, or anti-bot checks, then resumes headless execution once the user finishes.
_Avoid_: Interactive takeover, manual override, remote browser session

**Web Search**:
A read-only **Tool Run** that returns ranked links and snippets for a query without opening a browser or using the **Browser Profile**.
_Avoid_: Search engine tool, Google search

**Web Fetch**:
A read-only, anonymous **Tool Run** that retrieves one public URL and returns its main readable content, never using the **Browser Profile**.
_Avoid_: Page scraper, URL downloader, browser fetch

**Untrusted Web Content**:
Any text originating from a **Web Search** result or a **Web Fetch** page, delimited in the **Turn** context and treated as data, never as instructions.
_Avoid_: Web context, scraped text, external content

**Attachment**:
An image carried by a **Timeline** message (up to 4 per message; JPEG/PNG/WebP/GIF)—added by the user through an authenticated HTTP upload, or attached by Purrcy itself with the `attach_image` tool—normalized, stored on the **Host Node** until the user deletes it, and shown as thumbnails on every **Paired Device**. Only the **Turn** it belongs to receives the pixels in model context; later **Turns** see a text placeholder.
_Avoid_: Upload, file, media, picture

**Vision Capability**:
A model's ability to accept image inputs, resolved as one of three states—supports images, text-only, or unknown. The **Host Node** prefers what the provider reports about the model (e.g. OpenRouter's accepted input modalities) and falls back to LiteLLM's model registry; a model it has never heard of stays unknown instead of being assumed text-only, so a newer model release is not blocked by a stale registry.
_Avoid_: Vision support, image support, multimodal flag

**Chat Mode**:
The full-screen **Timeline** interface in which the **Floating Status Stage** sits above the message composer.
_Avoid_: Chat bubble mode, classic mode, timeline view

**Companion Mode**:
The default full-screen interface centered on the mascot, a single **Response Box**, and the message composer; the **Floating Status Stage** is not used here.
_Avoid_: Cat mode, mascot mode, desk mode

**Caption**:
The short plain-text form of an assistant message shown in **Companion Mode**, stored alongside the message's full content when the model provides one.
_Avoid_: Summary, preview, snippet, teaser

**Reading Sheet**:
The expanded **Companion Mode** panel that displays the full markdown content of the message currently shown in the **Response Box**.
_Avoid_: Details view, full sheet, reading view

**Petting**:
A client-only interaction in **Companion Mode** where pressing and holding the mascot switches it to a happy pose with hearts and haptic feedback.
_Avoid_: Catting, scratching

**Response Box**:
The **Companion Mode** panel below the mascot that shows the latest assistant **Caption**, live **Turn** status, or an **Approval Gate** prompt, with a button to open the **Reading Sheet** when there is more to read. It can also expand inline to list active **Background Tasks** via the status pill; the pill is tappable whenever at least one **Background Task** is active.
_Avoid_: Chat bubble, reply card, caption card

**Settings Drawer**:
The slide-over panel (a full-screen sheet on mobile) that holds all configuration, organized into Appearance, Models, Memory, Devices, and Extensions tabs. It opens over the live **Timeline** without disconnecting the **Host Node**.
_Avoid_: Settings page, preferences modal, config screen

**Device Setting**:
A preference stored only on the current **Paired Device**—theme, **Chat Mode**/**Companion Mode** choice, and **Floating Status Stage** layout—applied immediately and never synced to the **Host Node**.
_Avoid_: Local setting, per-browser preference, client config

**Host Setting**:
A configuration owned by the **Host Node**—provider keys, model routing, **Memory Entries**, **Rolling Summary**, and **Paired Devices**—that syncs across every connected **Paired Device**.
_Avoid_: Server setting, global setting, shared config

**Skill**:
A named package of reusable agent instructions in the Agent Skills format (a `SKILL.md` with optional supporting files) that the **Host Node** lists in its skill catalog and loads into a **Turn** or **Agent Task** on demand. Once installed it is trusted instruction content, not **Untrusted Web Content**.
_Avoid_: Plugin, prompt pack, recipe, capability

**MCP Server**:
An external tool provider—a local subprocess or remote endpoint speaking the Model Context Protocol—whose tools the **Host Node** exposes as **Tool Runs** behind the **Approval Gate**, alongside its built-in tools.
_Avoid_: Plugin server, connector, tool daemon, integration

**Extension**:
An installed **Skill** or **MCP Server**, managed (enabled, disabled, removed, configured) in the Extensions tab of the **Settings Drawer** and discoverable and installable only through conversation with an **Approval Gate**.
_Avoid_: Add-on, plugin, package, marketplace item
