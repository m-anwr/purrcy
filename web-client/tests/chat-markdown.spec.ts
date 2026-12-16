import { parseMarkdown } from '@comark/vue/parse'
import type { ElementNode, Node } from '@comark/vue'
import { describe, expect, it } from 'vitest'
import { CHAT_MARKDOWN_OPTIONS, CHAT_MARKDOWN_PLUGINS } from '../app/utils/chatMarkdown'

async function parseChatMarkdown(markdown: string) {
  return parseMarkdown(markdown, {
    ...CHAT_MARKDOWN_OPTIONS,
    plugins: CHAT_MARKDOWN_PLUGINS,
  })
}

function collectElements(nodes: Node[], tag?: string): ElementNode[] {
  const result: ElementNode[] = []
  for (const node of nodes) {
    if (typeof node === 'string' || node[0] === null) {
      continue
    }
    if (!tag || node[0] === tag) {
      result.push(node)
    }
    result.push(...collectElements(node.slice(2) as Node[], tag))
  }
  return result
}

function collectText(nodes: Node[]): string {
  let out = ''
  for (const node of nodes) {
    if (typeof node === 'string') {
      out += node
    }
    else if (node[0] !== null) {
      out += collectText(node.slice(2) as Node[])
    }
  }
  return out
}

describe('chatMarkdown', () => {
  it('renders a remote https markdown image with alt text as an external link', async () => {
    const doc = await parseChatMarkdown('![  CachyOS banner  ](https://example.com/cachyos.png)')

    expect(collectElements(doc.nodes, 'img')).toHaveLength(0)

    const links = collectElements(doc.nodes, 'a')
    expect(links).toHaveLength(1)
    expect(links[0]).toEqual([
      'a',
      {
        href: 'https://example.com/cachyos.png',
        target: '_blank',
        rel: 'noopener noreferrer',
      },
      'CachyOS banner',
    ])
  })

  it('falls back to the validated URL when alt text is empty or whitespace and allows http:', async () => {
    const doc = await parseChatMarkdown(
      '![](https://example.com/no-alt.png) and ![   ](http://example.com/http-only.jpg)',
    )

    expect(collectElements(doc.nodes, 'img')).toHaveLength(0)

    const links = collectElements(doc.nodes, 'a')
    expect(links).toEqual([
      [
        'a',
        {
          href: 'https://example.com/no-alt.png',
          target: '_blank',
          rel: 'noopener noreferrer',
        },
        'https://example.com/no-alt.png',
      ],
      [
        'a',
        {
          href: 'http://example.com/http-only.jpg',
          target: '_blank',
          rel: 'noopener noreferrer',
        },
        'http://example.com/http-only.jpg',
      ],
    ])
  })

  it.each([
    ['data:', '![inline](data:image/png;base64,iVBORw0KGgo=)', 'inline'],
    ['relative URL', '![local](/images/cat.png)', 'local'],
    ['malformed URL', '![broken](not-a-valid-url)', 'broken'],
  ])('rejects %s image src and falls back to plain alt text', async (_label, markdown, expectedAlt) => {
    const doc = await parseChatMarkdown(markdown)

    expect(collectElements(doc.nodes, 'img')).toHaveLength(0)
    expect(collectElements(doc.nodes, 'a')).toHaveLength(0)
    expect(collectText(doc.nodes)).toBe(expectedAlt)
  })

  it.each([
    ['javascript:', '![xss](javascript:alert(1))'],
    ['vbscript:', '![vb](vbscript:msgbox(1))'],
  ])('never creates img or link nodes for %s markdown images', async (_label, markdown) => {
    const doc = await parseChatMarkdown(markdown)

    expect(collectElements(doc.nodes, 'img')).toHaveLength(0)
    expect(collectElements(doc.nodes, 'a')).toHaveLength(0)
  })

  it.each([
    ['javascript: with alt', '<img src="javascript:alert(1)" alt="xss">', 'xss'],
    ['vbscript: with alt', '<img src="vbscript:msgbox(1)" alt="vb">', 'vb'],
    ['javascript: without alt', '<img src="javascript:alert(1)">', ''],
  ])('security tagFallback rejects %s when an img element reaches the security plugin', async (_label, html, expectedText) => {
    const doc = await parseMarkdown(html, { plugins: CHAT_MARKDOWN_PLUGINS })

    expect(collectElements(doc.nodes, 'img')).toHaveLength(0)
    expect(collectElements(doc.nodes, 'a')).toHaveLength(0)
    expect(collectText(doc.nodes)).toBe(expectedText)
  })

  it('drops rejected image src completely when alt text is empty', async () => {
    const doc = await parseChatMarkdown('![](data:image/png;base64,iVBORw0KGgo=)')

    expect(collectElements(doc.nodes, 'img')).toHaveLength(0)
    expect(collectElements(doc.nodes, 'a')).toHaveLength(0)
    expect(collectText(doc.nodes)).toBe('')
  })

  it('keeps other blocked tags (iframe, script, style, object, embed) dropped', async () => {
    const rawHtml = [
      '<iframe src="https://evil.example"></iframe>',
      '<script>alert(1)</script>',
      '<style>body { display: none; }</style>',
      '<object data="https://evil.example/a.swf"></object>',
      '<embed src="https://evil.example/a.swf">',
      'Safe text',
    ].join('\n\n')

    // With CHAT_MARKDOWN_OPTIONS (default plugins disabled), none become elements.
    const chatDoc = await parseChatMarkdown(rawHtml)
    for (const tag of ['iframe', 'script', 'style', 'object', 'embed']) {
      expect(collectElements(chatDoc.nodes, tag)).toHaveLength(0)
    }

    // Even when HTML parsing is enabled, CHAT_MARKDOWN_PLUGINS security drops every blocked tag.
    const htmlParsedDoc = await parseMarkdown(rawHtml, {
      plugins: CHAT_MARKDOWN_PLUGINS,
    })
    for (const tag of ['iframe', 'script', 'style', 'object', 'embed']) {
      expect(collectElements(htmlParsedDoc.nodes, tag)).toHaveLength(0)
    }
    expect(collectText(htmlParsedDoc.nodes)).toContain('Safe text')
    expect(collectText(htmlParsedDoc.nodes)).not.toContain('alert(1)')
  })
})
