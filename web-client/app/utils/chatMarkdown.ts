import linkify from '@comark/vue/plugins/linkify'
import taskList from '@comark/vue/plugins/task-list'
import externalLinks from '@comark/vue/plugins/external-links'
import security from '@comark/vue/plugins/security'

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
  // Never auto-load remote images/embeds from model output (privacy + injection hygiene)
  security({ blockedTags: ['img', 'iframe', 'script', 'style', 'object', 'embed'] }),
]
