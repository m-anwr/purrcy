# Markdown Rendering via Nuxt UI's Comark and Image Attachments over HTTP Upload

> The image-only **Attachment** scope in this ADR is amended by [ADR-0016](./0016-generalized-file-attachments-and-hybrid-delivery.md) (generalized file attachments, hybrid delivery via `markitdown`, and `purrcy_readable` access). Comark markdown rendering, HTTP upload flow, **Vision Capability** routing, and `attach_image` remain unchanged.

The web client replaces the hand-rolled regex renderer (`utils/markdown.ts`, which cannot do headings or tables) with the `<Markdown>` component from Comark (`@comark/vue` Nuxt module; `@comark/nuxt` is deprecated), the renderer that Nuxt UI 4 documents for chat UIs (GFM, streaming-aware, no raw HTML). Remote images render as links only; no syntax highlighting in v1. Stored `Timeline` content stays raw Markdown, so existing messages re-render correctly.

Users attach images (**Attachment**) by uploading them first via authenticated HTTP `POST` (raw image body, no multipart dependency) (returns an attachment id); `prompt.send` then references ids, keeping ADR-0001's single WebSocket for events only. Attachments are limited to 4 per message (JPEG/PNG/WebP/GIF), normalized server-side (reusing the screenshot JPEG normalization), stored on the **Host Node** until the user deletes them, and counted in disk-usage diagnostics. Only the **Turn** that carries them gets the pixels; later **Turns** see a text placeholder. A **Turn** with images routes to a vision-capable model role, and fails with a clear error if no configured model supports vision (routing rule below). Purrcy itself also puts images on the **Timeline**: the read-only `attach_image` tool takes exactly one source—a local image `path`, `latest_screenshot: true` (the most recent browser screenshot of the current **Turn**), or `screenshot_tool_run_id`—normalizes it, and stores it like a user attachment so it renders as a thumbnail in the assistant bubble.

## Considered Options

- **Keep extending the regex renderer**: rejected, already failing on headings and tables.
- **markdown-it/marked + DOMPurify**: rejected for now, Nuxt UI's own Comark covers it without a separate sanitizer stack.
- **Base64 inline in `prompt.send`**: rejected, bloats WebSocket frames and complicates replay across **Paired Devices**.

## Implementation notes

- Comark's default plugins are disabled (`registerDefaultPlugins: false`): its MDC `[text]` span syntax silently swallowed chat text such as `[DELAY_MS=250]` or `[1]`. Only `linkify`, `task-list`, `external-links` (new tab) and `security` (blocks `img`, `iframe`, `script`, `style`, `object`, `embed`) are registered; see `web-client/app/utils/chatMarkdown.ts`.
- Remote `http(s)` markdown images render as safe external links (`target="_blank" rel="noopener noreferrer"`) via Comark's `security({ tagFallback })`; non-`http(s)` image URLs fall back to plain `alt` text (or are dropped if empty), and other blocked tags remain dropped.
- Foreground and promoted Turns keep the LLM role chosen at submission (`chat` or `vision`).
- **Vision routing rule** for a **Turn** that carries images: an explicitly configured `vision` role wins unless the provider reports that its model is text-only; otherwise the `chat` role is used when the chat model supports vision (per ADR-0003 an unset `vision` role inherits the chat model, so both resolve to the same model); otherwise a vision-capable `vision` role is used; if no configured model supports vision the **Turn** fails with `vision_unavailable`.
- **Vision Capability** is tri-state (supports images / text-only / unknown). The **Host Node** prefers provider-reported capabilities (OpenRouter's `architecture.input_modalities`, Ollama's `capabilities`) over LiteLLM's model registry, and a model neither knows about stays *unknown* rather than being assumed text-only—so a model released after the installed LiteLLM version still accepts images. Unknown models can still be trusted explicitly: configuring a `vision` role for one is taken as the user's statement that it can see images.
- **Attachment** display in the web client: thumbnails render in the **Timeline** bubble and open a shared image lightbox (`ImageLightbox`) that serves both user attachments (deletable) and browser trace screenshots (read-only).
- Status and open follow-ups live in `.scratch/image-attachments/spec.md`.
