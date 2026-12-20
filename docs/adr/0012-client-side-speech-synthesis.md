# Client-Side Speech Synthesis in the Web Client

Purrcy speaks replies aloud through the browser's built-in **SpeechSynthesis** API inside the web client only: no **Host Node** route, no shared contract change, no new dependencies, no API keys, and no network calls. The `speech` utilities stay pure and dependency-free, pick an installed voice from the browser list (Arabic first for Arabic-script text, otherwise a soft feminine-sounding English voice), apply a higher-pitched cat-companion rate/pitch tuning, and turn assistant markdown into sentences under ~200 characters while skipping code blocks and reading link labels instead of URLs. The **Settings Drawer** gains a Voice tab with an enabled switch, an off-by-default "Speak replies automatically" switch, a language-grouped voice picker, rate and pitch sliders, and a preview line; assistant **Timeline** bubbles get a hover-revealed speak/stop control, and auto-speak fires only for the final assistant message after a **Turn** completes. Server-side TTS was rejected for now because it would require backend provider integration and credentials, new **Host Node** work to stream audio over the existing WebSocket protocol, and schema churn in shared contracts; the browser already ships voices for free.

## Consequences

- Speech preferences are a **Device Setting** stored in localStorage on this **Paired Device** only; there is no backend setting and nothing syncs across devices.
- Voice quality depends on the OS and browser's installed voices, and Arabic voices may be absent, in which case Arabic text falls back to the best available voice instead of failing.
- When `speechSynthesis` is unsupported, the feature degrades silently: the Timeline speak control is not rendered and the Voice tab shows a short unavailable note instead of an error.
- No audio is bundled or synthesized by Purrcy itself; purrs and meows are not faked, and the character comes only from voice choice, pitch, rate, and naming.
