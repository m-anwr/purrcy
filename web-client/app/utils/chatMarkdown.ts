import type { ElementNode, Node } from '@comark/vue'
import linkify from '@comark/vue/plugins/linkify'
import taskList from '@comark/vue/plugins/task-list'
import externalLinks from '@comark/vue/plugins/external-links'
import security from '@comark/vue/plugins/security'

const BLOCKED_TAGS = ['img', 'iframe', 'script', 'style', 'object', 'embed']

function parseSafeHttpUrl(raw: unknown): string | null {
  if (typeof raw !== 'string') {
    return null
  }
  const trimmed = raw.trim()
  if (!trimmed) {
    return null
  }
  try {
    const parsed = new URL(trimmed)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
      return null
    }
    return parsed.href
  }
  catch {
    return null
  }
}

function chatTagFallback(element: ElementNode): false | Node {
  if (element[0] !== 'img') {
    return false
  }
  const attrs = element[1]
  const alt = typeof attrs.alt === 'string' ? attrs.alt.trim() : ''
  const safeSrc = parseSafeHttpUrl(attrs.src)
  if (!safeSrc) {
    return alt || false
  }
  return [
    'a',
    {
      href: safeSrc,
      target: '_blank',
      rel: 'noopener noreferrer',
    },
    alt || safeSrc,
  ]
}

/**
 * Chat-safe Comark setup: plain CommonMark + GFM only.
 * Default plugins are disabled so MDC syntax (`[text]` spans, `{attrs}`, `::components`)
 * and raw HTML never swallow ordinary chat text such as `[DELAY_MS=250]` or `[1]`.
 */
export const CHAT_MARKDOWN_OPTIONS = { registerDefaultPlugins: false } as const

export const CHAT_MARKDOWN_PLUGINS = [
  linkify(),
  taskList(),
  externalLinks({ target: '_blank' }),
  // Never auto-load remote images/embeds from model output (privacy + injection hygiene);
  // render remote http(s) markdown images as safe external links instead.
  security({
    blockedTags: BLOCKED_TAGS,
    tagFallback: chatTagFallback,
  }),
]
