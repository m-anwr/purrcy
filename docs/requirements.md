# **Purrcy Personal AI Assistant — Product & Technical Requirements**

Comprehensive functional specifications, system architecture, client implementations, and security parameters for Purrcy.

# **1. Product Overview & Identity**

Purrcy is an omnipresent personal companion AI engineered to run continuously on a user's primary workstation while extending proactive context awareness and task execution across mobile and desktop environments.

* **Nomenclature:** Purrcy (strictly formatted with a double 'r').
* **Product Archetype:** Proactive personal companion and task orchestrator—operating beyond a purely reactive chatbot model. Purrcy continuously monitors local workstation changes and incoming mobile/system notifications to capture and save important data, autonomously initiate helpful low-impact actions, and proactively prompt the user for permission when confirmation is required. It maintains a warm, witty, and supportive tone while avoiding generic corporate service boilerplate, robotic pleasantries, and sterile enterprise conversational styles.
* **Interaction Paradigms:**
  * **Voice Conversation:** Low-latency conversational streaming with interruptibility.
  * **Unified Text Chat:** A single, persistent conversational timeline devoid of multi-thread fragmentation.
* **Visual Mascot Identity:** An illustrated feline assistant wearing a pilot-style communications headset and a pine-green neckerchief, working on a laptop debossed with an illuminated cat paw emblem. The mascot acts as the dynamic status visualizer for all agent actions.

# **2. UX & Interface Requirements**

The user experience prioritizes visual calmness, low cognitive friction, and state transparency without cluttering the chat history.

## **2.1 Single-Thread Timeline & Clean History**

* **Single Conversation History:** The user interacts within a single continuous timeline. Conversations do not require creating, naming, or branching into multiple chat threads.
* **Minimalist Historical Chat Bubbles:**
  * Completed bubbles render exclusively the author badge, markdown content, and message timestamp.
  * Mascot avatars, inline activity spinners, and intermediate tool call logs are forbidden from persisting inside historical message bubbles.
  * The timeline remains clutter-free regardless of how many tools or tasks were invoked to generate an answer.

## **2.2 Dynamic Floating Status Stage**

* **Anchored Positioning:** A transient UI surface that sits suspended directly above the message composer bar.
* **Viewport Isolation:** The stage is strictly constrained within the visible device viewport. Under no circumstances may it cause screen overflow or overlap physical interface navigation components.
* **Animation Lifecycle:**
  * The stage slides smoothly into view when an incoming user prompt initiates processing or when proactive background triggers (such as notification triage or local system event detection) initiate a task independently of user text input.
  * Displays intermediate task steps, elapsed execution time, and expressive mascot animations.
  * Automatically transitions to a completion state and slides out of view once the final message begins streaming into the main timeline.

## **2.3 Mascot Expression Matrix**

The agent state machine maps real-time backend updates to dedicated mascot visual assets and corresponding textual badges on the Floating Status Stage:

| Agent State | Visual Mascot Asset | Stage Status Label | Trigger Condition |
| :---- | :---- | :---- | :---- |
| **Greeting / Ready** | Sparkling eyes, raising paw in a wave | "Ready to help" | App launch, client reconnection, or returning from idle |
| **Thinking / Searching** | Head tilted, paw on chin, peering at laptop | "Searching context..." / "Reading..." | Multi-step memory lookup, web retrieval, or inference latency |
| **Executing Task** | Rapid typing posture on paw-print laptop | "Running desktop task..." | Desktop automation actions, local scripts, or API side-effects |
| **Alert / Attention** | Upright ears, exclamation mark above head | "Needs your approval" | High-impact actions, critical errors, permission gates, or proactive agent tasks requiring explicit user approval |
| **Completed** | Upright thumbs-up gesture with green badge | "All done!" | Final task resolution; displayed for 1.2s prior to stage dismissal |
| **Dozing / Idle** | Curled next to laptop with subtle "zZz" | *None (Hidden)* | Inactive timeline exceeding 5 minutes without active tasks |

## **2.4 Connection Resilience & Fallback Controls**

To prevent the user interface from locking into a perpetual thinking state during unexpected network splits or process exceptions:

* **State Machine Timers:** The client runs an independent watchdog timer for every submitted task.
* **Soft Timeout (15 seconds):** If no token, status frame, or heartbeat is received within 15 seconds, the floating status label updates to *"Purrcy is taking longer than usual..."* while maintaining connection retries.
* **Hard Timeout (35 seconds):** If silence reaches 35 seconds, the watchdog forcibly closes the active streaming session, transitions the mascot to an embarrassed/apologetic visual state, restores the input bar, and displays an inline toast: *"Connection lost while waiting for task completion. Click to retry."*

# **3. System Architecture & Repository Structure**

Purrcy uses a hybrid client-server distribution model where high-privilege automation stays tied to local bare metal, while lightweight clients connect securely over encrypted tunnels.

## **3.1 Split Client-Server Architecture**

```
                    ┌────────────────────────────────────────────────────────┐
                    │                      User Machine                      │
┌──────────────┐    │  ┌───────────────────────┐   ┌──────────────────────┐  │
│Native Android│◄───┼──┤  Cloudflare Tunnel    ├───┤ FastAPI Core Server │  │
│(Kotlin)      │    │  │  (Zero-Trust Ingress) │   │                      │  │
└──────────────┘    │  └───────────────────────┘   │  LiteLLM Gateway     │  │
                    │                              │  Local Automations   │  │
┌──────────────┐    │                              │  Memory System       │  │
│Web / PWA     │◄───┼──────────────────────────────┤  Desktop GUI Control │  │
│(Cross-plat)  │    │                              └──────────────────────┘  │
└──────────────┘    └────────────────────────────────────────────────────────┘
```

* **Self-Hosted Host Node (Local Machine):** The Python core service resides directly on the user's primary operating system (macOS, Linux, or Windows). This host execution model grants Purrcy access to local shell environments, file systems, running processes, and screen automation drivers without virtualization sandboxes.
* **Client Edge Instances:** Mobile (Native Android) and web surfaces operate purely as thin client orchestrators, relaying voice/text inputs, capturing ambient mobile notifications, and visualizing state transitions streamed from the host node.

## **3.2 Repository Organization**

A hybrid multi-repository layout prevents Android build toolchain pollution while keeping web and backend models synchronized.

* **Core Monorepo (`purrcy-core`):**
  * `/backend`: FastAPI service, memory sub-systems, desktop automation executors, and LiteLLM configuration.
  * `/web-client`: Progressive Web Application (PWA) codebase.
  * `/shared`: JSON Schema definitions, OpenAPI contracts, WebSocket message definitions, and standardized mascot state enums shared between the Python backend and Web client.
* **Android Repository (`purrcy-android`):**
  * Isolated repository containing the native Kotlin Jetpack Compose implementation.
  * Consumes generated schema types from `purrcy-core` releases or git submodules, maintaining distinct continuous integration pipelines and Gradle dependency caches.

# **4. Client Applications Requirements**

## **4.1 Native Android Client (Kotlin)**

* **UI & Rendering Engine:** Built entirely with Jetpack Compose using Material 3 guidelines and a custom theme palette matching the desktop companion style.
* **Asynchronous Concurrency:** Kotlin Coroutines and cold/hot reactive streams (`StateFlow`, `SharedFlow`) handling asynchronous event reception from the host server.
* **Networking Layer:** Ktor HTTP/WebSocket client supporting auto-reconnect backoff logic, multiplexed event parsing, and low-latency Server-Sent Events (SSE).
* **System Event Listeners:**
  * `NotificationListenerService`: Intercepts specified incoming notifications (messaging apps, delivery alerts, calendars) and transmits sanitized summaries to the backend host to keep Purrcy aware of incoming communication.
  * `AccessibilityService`: Provides optional on-device contextual awareness and cross-application input triggers when explicitly granted by the user.
* **Proactive Mobile Ingestion Pipeline:** Intercepted mobile notifications and ambient device events are streamed in real time over the persistent tunnel to the host orchestrator for contextual triage, automated memory extraction, and proactive trigger evaluation.

## **4.2 Progressive Web App (PWA)**

* **Core Stack:** Modern component-driven framework (React or Vue/Nuxt) wrapped in a standard PWA manifest.
* **Device Portability:** Installable as a standalone app shell on iOS (Safari WebKit wrapper) and desktop platforms (Chromium, Firefox, Safari).
* **Feature Parity:** Provides complete feature parity with the standard chat interface: single-thread timeline, Floating Status Stage animations, voice recording, model switching, and full host-node configuration panels.

# **5. Backend Server & AI Orchestration (Python)**

The backend coordinator manages user intent parsing, tool routing, memory access, and language model invocations.

## **5.1 API & Real-Time Event Dispatcher**

* **FastAPI Service:** Handles incoming REST endpoints for historical context sync, file drops, and audio payload uploads.
* **Real-Time Duplex Gateway:** Exposes dual communication protocols:
  * **Server-Sent Events (SSE):** For low-overhead unidirectional token streaming and intermediate thinking text.
  * **WebSockets (`/ws/agent`):** For interactive full-duplex conversational sessions, client-side ping/pong health frames, and structural state notifications.
* **Status Frame Schema:** Every intermediate agent milestone broadcasts a structured frame containing `{ state: MascotState, stage_text: string, task_id: string, timestamp: float }` consumed by client stages.

## **5.2 Multi-Provider LLM Gateway (LiteLLM)**

* **Agnostic Driver Layer:** Leverages LiteLLM to eliminate vendor-lock and harmonize structural differences across diverse inference providers (OpenAI, Anthropic Claude, Google Gemini, OpenRouter, and local Ollama or vLLM runtimes).
* **Dynamic Model Switching:** Users can change their active reasoning and execution models on the fly through client settings or chat instructions (e.g., switching from Claude 3.5 Sonnet for coding to a local Llama 3 model for private queries).
* **Failover Logic:** Automatic fallbacks gracefully route around rate-limiting, token saturation, or temporary provider downtime.

## **5.3 Desktop GUI & Local OS Automation**

Because the backend runs directly on bare-metal hardware, Purrcy houses a suite of native desktop orchestration toolsets:

* **Direct GUI Automation:** PyAutoGUI integrations for coordinate-based mouse moves, text insertion, key combo execution, and active window capturing.
* **System Script Execution:** Controlled shell commands (`subprocess`) for file organization, media playback control, application launch scripts, and developer environment management.
* **Confirmation Safety Gates:** Any action classified as potentially destructive (e.g., file deletion, outbound messaging, system reboot) immediately triggers the mascot's *Alert* expression state, requiring an explicit user approval click in the floating status stage before running.
* **Local Machine Monitors:** Host daemon maintains local file system watchers, clipboard observers, active window/process trackers, and scheduled event listeners to detect relevant workstation changes in real time.
* **Proactive Triage, Memory Persistence & Permission Gating:** Ingested local and mobile events undergo real-time LLM triage to automatically extract and persist structured facts into the memory layer, execute safe low-impact workflows autonomously, or transition the floating stage to the *Alert* state ("Needs your approval") on connected clients whenever high-impact or external actions require confirmation.

# **6. Memory Layer Requirements**

To combine multi-month context retention with instant response times, Purrcy relies on a tiered memory architecture.

```
Incoming User Query
         │
         ├───► Tier 1: Short-Term Working Context (Last N conversation turns)
         │
         ├───► Tier 2: Semantic Recall (Vector search via Qdrant / Mem0)
         │
         └───► Tier 3: Structured Knowledge Graph (Cognee entity triples)
```

## **6.1 Tier 1: Short-Term Active Context**

* Keeps the most recent conversation exchanges in memory, formatted verbatim.
* Handles immediate pronouns, references, and conversation context.
* Bounded by a dynamic token budget configured according to the active language model's context window.

## **6.2 Tier 2: Long-Term Semantic & Episodic Memory**

* Powered by a specialized memory management framework (such as Mem0, Letta, or Zep/Graphiti) with a local vector database instance (e.g., embedded Qdrant).
* Stores facts, recurring tasks, preferences, and autobiographical user details extracted from previous discussions.
* Before passing a prompt to the LLM, the system performs a vector search against the user's input, injecting the top matching memory nodes into the system prompt.

## **6.3 Tier 3: Structured Graph Memory**

* Employs entity-relationship mapping (e.g., via Cognee) to track interrelated data that vector similarity often misses (e.g., family member names, preferred developer toolchains, hardware configurations).
* Ensures consistent adherence to established rules without relying solely on semantic probability.

## **6.4 Asynchronous Rolling Summarization**

* A lightweight background worker runs every 10 conversation turns.
* Condenses older historical turns into compact narrative summaries, storing them as persistent high-level context.
* Runs entirely out-of-band to prevent adding latency to active conversational exchanges.

# **7. Networking, Remote Access & Security**

Connecting mobile clients to a home or office server requires a secure setup that works without manual router adjustments.

## **7.1 Zero-Port-Forwarding Remote Connectivity**

* **Cloudflare Tunnel (`cloudflared`):** Purrcy exposes its API and WebSocket endpoints to authenticated remote clients without requiring open router ports or dynamic DNS configs.
* **Process Lifecycle:** The backend manages the `cloudflared` process as a supervised daemon or provisions tunnels programmatically via the Cloudflare REST API during initial setup.
* **Encrypted Edge Routing:** Traffic routes over outbound TLS connections directly to Cloudflare's edge network, mapping to the user's configured subdomain (e.g., `https://purrcy-instance.userdomain.com`).

## **7.2 Security, Authentication & Access Control**

* **Cryptographic Handshake:** All client-to-server HTTP and WebSocket connections require an asymmetric signature or secure session token (Ed25519 signing keys or hardened JWTs with rotating secrets).
* **Local Origin Verification:** Requests passing through the reverse proxy undergo origin validation and IP/token binding checks to prevent unauthorized access.
* **Automation Sandboxing & Rate Limiting:** Inbound automation requests from mobile notifications are rate-limited to prevent loop conditions.
* **Credential Vaulting:** All external API tokens (Anthropic, OpenAI, Cloudflare) and local host secrets are stored using the OS's native key manager (Keychain, Secret Service API, or Windows Credential Manager) and never written in cleartext inside standard project files.

# **8. Requirements Traceability & Acceptance Criteria**

| Requirement Area | Acceptance Target | Verification Method |
| :---- | :---- | :---- |
| **Interface State** | Mascot state changes appear within 100ms of backend event emission | Automated WebSocket payload test checking client-side rendering speed |
| **Status Resilience** | Client UI resets within 35 seconds if connection is lost | Network cut test during an active task to verify the UI resets properly |
| **Automation** | System commands run cleanly without permission errors | Integration tests verifying shell commands and click operations on the host |
| **Memory Extraction** | Key user facts are saved to the vector store within 5 seconds | Test suite asserting memory extraction from sample conversation strings |
| **Tunnel Setup** | System connects to the tunnel within 10 seconds of starting | Daemon check verifying valid DNS response and healthy tunnel status |
