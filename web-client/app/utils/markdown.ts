function escapeHtml(raw: string): string {
  return raw
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;')
}

function renderInline(escaped: string): string {
  // Inline code spans first so formatting inside code is untouched
  const codeTokens: string[] = []
  let out = escaped.replace(/`([^`]+)`/g, (_match, code: string) => {
    const idx = codeTokens.length
    codeTokens.push(`<code>${code}</code>`)
    return `%%PURRCY_CODE_${idx}%%`
  })

  // Safe http/https links
  out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, (_m, label: string, url: string) => {
    return `<a href="${url}" target="_blank" rel="noopener noreferrer" class="underline decoration-current/70 underline-offset-2 hover:opacity-80">${label}</a>`
  })

  // Bold and italic
  out = out.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
  out = out.replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, '$1<em>$2</em>')

  // Restore inline code
  out = out.replace(/%%PURRCY_CODE_(\d+)%%/g, (_m, idx: string) => codeTokens[Number(idx)] ?? '')
  return out
}

/**
 * Lightweight, XSS-safe Markdown-to-HTML renderer for Timeline bubbles.
 * Escapes all HTML before applying block and inline markdown formatting.
 */
export function renderSafeMarkdown(markdown: string): string {
  if (!markdown) {
    return ''
  }

  const normalized = markdown.replace(/\r\n/g, '\n')
  const blocks: string[] = []
  const fenceRegex = /```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g

  let lastIndex = 0
  let match: RegExpExecArray | null
  while ((match = fenceRegex.exec(normalized)) !== null) {
    if (match.index > lastIndex) {
      blocks.push(renderTextBlocks(normalized.slice(lastIndex, match.index)))
    }
    const lang = escapeHtml(match[1] ?? '')
    const code = escapeHtml(match[2] ?? '')
    const langAttr = lang ? ` data-lang="${lang}"` : ''
    blocks.push(
      `<pre class="my-2 overflow-x-auto rounded-lg bg-slate-900 p-3 text-xs font-mono text-emerald-100 dark:bg-slate-950/80 [&_code]:bg-transparent [&_code]:p-0 [&_code]:text-inherit"><code${langAttr}>${code}</code></pre>`,
    )
    lastIndex = fenceRegex.lastIndex
  }

  if (lastIndex < normalized.length) {
    blocks.push(renderTextBlocks(normalized.slice(lastIndex)))
  }

  return blocks.filter(Boolean).join('')
}

function renderTextBlocks(text: string): string {
  const paragraphs = text.split(/\n{2,}/)
  const htmlParts: string[] = []

  for (const rawBlock of paragraphs) {
    const trimmed = rawBlock.trim()
    if (!trimmed) {
      continue
    }

    const lines = trimmed.split('\n')
    const isUnordered = lines.every((line) => /^[-*]\s+/.test(line.trim()))
    if (isUnordered) {
      const items = lines
        .map((line) => `<li>${renderInline(escapeHtml(line.trim().replace(/^[-*]\s+/, '')))}</li>`)
        .join('')
      htmlParts.push(`<ul class="my-1.5 list-disc space-y-1 pl-5">${items}</ul>`)
      continue
    }

    const isOrdered = lines.every((line) => /^\d+\.\s+/.test(line.trim()))
    if (isOrdered) {
      const items = lines
        .map((line) => `<li>${renderInline(escapeHtml(line.trim().replace(/^\d+\.\s+/, '')))}</li>`)
        .join('')
      htmlParts.push(`<ol class="my-1.5 list-decimal space-y-1 pl-5">${items}</ol>`)
      continue
    }

    const renderedLines = lines.map((line) => renderInline(escapeHtml(line))).join('<br>')
    htmlParts.push(`<p class="my-1 first:mt-0 last:mb-0">${renderedLines}</p>`)
  }

  return htmlParts.join('')
}
