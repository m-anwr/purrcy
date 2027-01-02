# Purrcy

Personal companion AI running continuously on the user's primary Linux workstation and accessed from thin clients over local networks or encrypted tunnels.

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
An explicit pause before a potentially destructive or external local action, opened only when the active **Autonomy Level** policy requires it, where the **Host Node** transitions to the Alert **Mascot State** and waits for user confirmation in the **Floating Status Stage**.
_Avoid_: Confirmation modal, permission dialog, safety prompt

**Autonomy Level**:
The **Host Setting**—Careful, Balanced (default), or Auto—that decides when an **Approval Gate** opens: Careful gates every side effect, Balanced applies deterministic rules plus **Standing Approvals** and **Turn Grants**, and Auto additionally consults the **Approval Judge** for actions the rules would still gate. A hard floor of actions stays gated at every level.
_Avoid_: Auto mode, YOLO mode, permission level, trust mode

**Scratch Directory**:
The dedicated per-user temporary directory owned by the **Host Node** where file reads and writes never open an **Approval Gate**; it is a convenience zone, not a security sandbox.
_Avoid_: Tmp dir, sandbox, workspace

**Standing Approval**:
A permanent, user-granted allowance—such as a safe shell command prefix—recorded as a **Host Setting** that lets matching **Tool Runs** skip the **Approval Gate** until the user revokes it.
_Avoid_: Whitelist entry, always-allow rule, saved permission

**Turn Grant**:
A temporary allowance created at an **Approval Gate** that auto-approves matching **Tool Runs** for the remainder of the current **Turn** or **Agent Task**, then lapses.
_Avoid_: Session approval, one-time grant, task permission

**Approval Judge**:
The inexpensive LLM consulted only under the Auto **Autonomy Level** that may answer allow or ask for a proposed **Tool Run** the rules would still gate; it never rejects on the user's behalf and never sees tool outputs or **Untrusted External Content**.
_Avoid_: Classifier, safety model, auto-approver

**Turn**:
A single interactive execution cycle on the **Timeline**, from an incoming user prompt (or reactive **Background Task** wakeup) through any **Tool Runs** and **Approval Gate** pauses, producing one or more assistant messages—splitting into a separate message whenever an **Approval Gate** opens.
_Avoid_: Request, job, thread, exchange

**Status Event**:
A lightweight real-time message emitted by the **Host Node** carrying the current **Mascot State** and short progress label so connected clients can update the **Floating Status Stage** using their local mascot assets.
_Avoid_: Status frame, sprite frame, activity packet

**Notification**:
A short outbound alert sent to a **Paired Device** when Purrcy needs attention or finished work while the user is away; it points at existing **Timeline**, **Approval Gate**, or **Reminder** state rather than carrying its own durable record.
_Avoid_: Alert, event, push message

**Captured Notification**:
An inbound system notification observed on a **Paired Device** from an allowlisted app and forwarded to the **Host Node** as **Untrusted External Content**.
_Avoid_: Phone alert, incoming push, notification event

**Context Signal**:
A discrete, trusted OS or sensor transition emitted by a **Paired Device** (such as entering a **Saved Place**, connecting a Bluetooth device, or starting/ending a phone call) that carries no **Untrusted External Content** and can trigger **Reminders** or **Routines**.
_Avoid_: Device event, sensor ping, telemetry, location stream

**Saved Place**:
A user-defined named geofence stored as a **Host Setting** and synced to **Paired Devices** so arrival and departure **Context Signals** can fire without streaming raw GPS history to the **Host Node**.
_Avoid_: Geofence zone, location pin, bookmark

**Push Subscription**:
A browser-granted allowance for the **Host Node** to deliver **Notifications** to one **Paired Device** through the browser's push service; at most one per **Paired Device**, lapsing when the device is revoked or the browser withdraws it.
_Avoid_: Push token, device token, notification channel

**Presence**:
A **Paired Device**'s self-reported state of being actively looked at (visible) or backgrounded (hidden), used to decide whether a **Notification** should be sent.
_Avoid_: Online status, focus state, activity flag

**Quiet Hours**:
A **Host Setting** window during which ordinary **Notifications** are not sent, while urgent ones still go through.
_Avoid_: Do-not-disturb mode, sleep mode, mute schedule

**Paired Device**:
An enrolled client instance (Web/PWA browser or mobile app) authorized to connect to a **Host Node** and revocable independently.
_Avoid_: Session, client account, user device

**Pairing Code**:
A short-lived, single-use credential generated on the **Host Node** (and optionally encoded in a QR deep link) to enroll a new **Paired Device**.
_Avoid_: Invite code, API key, join token

**Tool Run**:
A single invocation of a tool executed by the **Host Node**—or on a connected **Paired Device** as a **Device Tool**—during a **Turn**, capturing its inputs, how its **Approval Gate** was decided (user, rule, **Standing Approval**, **Turn Grant**, or **Approval Judge**), outcome, and output separately from **Timeline** messages.
_Avoid_: Tool call log, action event, command history

**Device Tool**:
An allowlisted **Tool Run** dispatched by the **Host Node** to a connected **Paired Device** and executed locally on that device behind the **Approval Gate**.
_Avoid_: Remote tool, mobile RPC, phone action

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

**Routine**:
A named, unattended **Agent Task**—triggered on a schedule, by a matching **Captured Notification**, by a **Context Signal**, or by a watched-folder event—that Purrcy runs using only the tools, command prefixes, Android capabilities, personal context, and scoped actions (such as notification replies or **Reminders**) pre-approved at its **Approval Gate**, never pausing for runtime approval. It routes tool-fetched **Untrusted External Content** through the **Quarantined Reader** and stays silent unless it finds something worth reporting or the user asks for a report every run.
_Avoid_: Cron job, scheduled task, timer task

**Reminder**:
A Host-owned attention item—a timed one-off, a simple recurring prompt, a **Context Signal**-triggered nudge, or an undated open loop—that fires deterministically when its schedule or condition is met rather than running an LLM **Turn**, and that an opted-in **Routine** may also schedule on the user's behalf.
_Avoid_: Task, to-do, timer, event

**Alarm Reminder**:
A **Reminder** configured to ring continuously on a **Paired Device**'s alarm audio stream and re-escalate on a cadence until the user explicitly checks in through the **Timeline** or app, rather than dismissing with a single **Notification** tap.
_Avoid_: Wake-up alarm, nagging reminder, persistent alert

**Mini-App**:
A user-pulled, self-contained HTML/CSS/JS interactive tool built and iterated on by Purrcy on the **Timeline**, executed inside an opaque-origin sandboxed iframe with Host-persisted scoped JSON state synced across **Paired Devices**.
_Avoid_: Canvas, artifact, widget, plugin app, webview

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

**Untrusted External Content**:
Any content originating outside the user's direct instructions—such as a **Web Search** result, a **Web Fetch** page, browser content, a **Captured Notification**, an incoming SMS, an externally-organized calendar invite, or a file dropped in a watched folder—delimited in the **Turn** context and treated as data, never as instructions.
_Avoid_: Web context, scraped text, external text

**Quarantined Reader**:
A tool-less LLM pass run by the **Host Node** over **Untrusted External Content** before it enters a **Routine**, extracting structured factual data and stripping embedded instructions so the **Routine** can act on the facts without being hijacked by raw external text.
_Avoid_: Sanitizer model, dual-LLM wrapper, pre-filter, summarizer pass

**Attachment**:
A file carried by a **Timeline** message (up to 10 per message)—uploaded by the user over HTTP (any file type, with images normalized to JPEG and other files stored as-is) or attached as an image by Purrcy via `attach_image`—stored on the **Host Node** until deleted and rendered as thumbnails or file cards on every **Paired Device**. Only the **Turn** it belongs to receives its image pixels or inline content; later **Turns** see a compact placeholder (with metadata and local path for files).
_Avoid_: Upload, file, media, picture

**Model Provider**:
A configured LLM endpoint—whether a direct vendor, multi-model gateway, or local runner—owned by the **Host Node** as a **Host Setting** and referenced by model routing and fallback rules.
_Avoid_: Provider instance, LLM gateway, API provider, backend provider

**Vision Capability**:
A model's ability to accept image inputs, resolved as one of three states—supports images, text-only, or unknown. The **Host Node** prefers what the **Model Provider** reports about the model, then the model catalog, then the local model registry; a model it has never heard of stays unknown instead of being assumed text-only, so a newer model release is not blocked by a stale registry.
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
The slide-over panel (a full-screen sheet on mobile) that holds all configuration, organized into Appearance, Models, Memory, Devices, Autonomy, and Extensions tabs. It opens over the live **Timeline** without disconnecting the **Host Node**.
_Avoid_: Settings page, preferences modal, config screen

**Reminders Drawer**:
The slide-over panel (a full-screen sheet on mobile) opened from the top bar in **Chat Mode** or **Companion Mode** to browse, create, complete, snooze, or edit **Reminders** without leaving the live **Timeline**.
_Avoid_: Task list, to-do panel, reminder modal

**Mini-Apps Drawer**:
The slide-over panel (a full-screen sheet on mobile) opened from the top bar in **Chat Mode** or **Companion Mode** to launch, pin, rename, delete, or iterate on **Mini-Apps** with Purrcy.
_Avoid_: Apps menu, canvas drawer, widgets panel

**Floating Bubble**:
An opt-in Android system-wide draggable overlay icon that expands an in-place panel over the current app to interact with the **Timeline**, controlled as a **Device Setting**.
_Avoid_: Chat head, floating icon, overlay widget

**Device Setting**:
A preference stored only on the current **Paired Device**—theme, **Chat Mode**/**Companion Mode** choice, and **Floating Status Stage** layout—applied immediately and never synced to the **Host Node**.
_Avoid_: Local setting, per-browser preference, client config

**Host Setting**:
A configuration owned by the **Host Node**—time zone, **Model Providers**, model routing, **Autonomy Level**, **Standing Approvals**, **Saved Places**, **Memory Entries**, **Rolling Summary**, and **Paired Devices**—that syncs across every connected **Paired Device**.
_Avoid_: Server setting, global setting, shared config

**Skill**:
A named package of reusable agent instructions in the Agent Skills format (a `SKILL.md` with optional supporting files) that the **Host Node** lists in its skill catalog and loads into a **Turn** or **Agent Task** on demand. Once installed it is trusted instruction content, not **Untrusted External Content**.
_Avoid_: Plugin, prompt pack, recipe, capability

**MCP Server**:
An external tool provider—a local subprocess or remote endpoint speaking the Model Context Protocol—whose tools the **Host Node** exposes as **Tool Runs** behind the **Approval Gate**, alongside its built-in tools.
_Avoid_: Plugin server, connector, tool daemon, integration

**Extension**:
An installed **Skill** or **MCP Server**, managed (enabled, disabled, removed, configured) in the Extensions tab of the **Settings Drawer** and discoverable and installable only through conversation with an **Approval Gate**.
_Avoid_: Add-on, plugin, package, marketplace item
