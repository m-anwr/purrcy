import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { verifyDocsSite } from './verify-docs.mjs'

function createFixtureSite(files, manifest) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'purrcy-docs-test-'))
  const publicDir = path.join(dir, 'public')
  fs.mkdirSync(publicDir, { recursive: true })

  for (const [relPath, content] of Object.entries(files)) {
    const absPath = path.join(publicDir, relPath)
    fs.mkdirSync(path.dirname(absPath), { recursive: true })
    fs.writeFileSync(absPath, content, 'utf8')
  }

  const manifestPath = path.join(dir, 'url-manifest.json')
  if (manifest !== undefined) {
    fs.writeFileSync(manifestPath, JSON.stringify(manifest, null, 2), 'utf8')
  }

  return {
    dir,
    publicDir,
    manifestPath,
    cleanup: () => fs.rmSync(dir, { recursive: true, force: true }),
  }
}

test('passes when all internal links, anchors, assets, and manifest entries are valid', () => {
  const fixture = createFixtureSite(
    {
      'index.html': `
        <html><body>
          <img src="/mascot/greeting.webp" />
          <h1 id="welcome">Welcome</h1>
          <a href="/docs/quick-start/linux#step-1">Start</a>
          <a href="https://app.purrcy.ai">App</a>
        </body></html>
      `,
      'docs/quick-start/linux/index.html': `
        <html><body>
          <h1 id="linux-quick-start">Linux Quick Start</h1>
          <h2 id="step-1">Step 1</h2>
          <a href="#linux-quick-start">Top</a>
          <a href="/">Home</a>
        </body></html>
      `,
      'mascot/greeting.webp': 'fake-webp',
    },
    {
      pages: {
        '/': ['welcome'],
        '/docs/quick-start/linux': ['linux-quick-start', 'step-1'],
      },
      redirects: {},
      anchorAliases: {},
    },
  )

  try {
    const result = verifyDocsSite({
      publicDir: fixture.publicDir,
      manifestPath: fixture.manifestPath,
    })
    assert.equal(result.ok, true, `Expected ok, got errors: ${result.errors.join('; ')}`)
    assert.deepEqual(result.errors, [])
  } finally {
    fixture.cleanup()
  }
})

test('fails when an internal page link does not resolve', () => {
  const fixture = createFixtureSite(
    {
      'index.html': `<html><body><a href="/docs/does-not-exist">Broken</a></body></html>`,
    },
    {
      pages: { '/': [] },
      redirects: {},
      anchorAliases: {},
    },
  )

  try {
    const result = verifyDocsSite({
      publicDir: fixture.publicDir,
      manifestPath: fixture.manifestPath,
    })
    assert.equal(result.ok, false)
    assert.ok(result.errors.some((e) => e.includes('/docs/does-not-exist')))
  } finally {
    fixture.cleanup()
  }
})

test('fails when an internal #anchor target does not exist on the target page', () => {
  const fixture = createFixtureSite(
    {
      'index.html': `<html><body><a href="/docs#missing-anchor">Broken anchor</a></body></html>`,
      'docs/index.html': `<html><body><h1 id="docs-home">Docs</h1></body></html>`,
    },
    {
      pages: { '/': [], '/docs': ['docs-home'] },
      redirects: {},
      anchorAliases: {},
    },
  )

  try {
    const result = verifyDocsSite({
      publicDir: fixture.publicDir,
      manifestPath: fixture.manifestPath,
    })
    assert.equal(result.ok, false)
    assert.ok(result.errors.some((e) => e.includes('#missing-anchor')))
  } finally {
    fixture.cleanup()
  }
})

test('fails when a committed page disappears from output without a redirect', () => {
  const fixture = createFixtureSite(
    {
      'index.html': `<html><body><h1 id="home">Home</h1></body></html>`,
    },
    {
      pages: {
        '/': ['home'],
        '/docs/old-page': ['intro'],
      },
      redirects: {},
      anchorAliases: {},
    },
  )

  try {
    const result = verifyDocsSite({
      publicDir: fixture.publicDir,
      manifestPath: fixture.manifestPath,
    })
    assert.equal(result.ok, false)
    assert.ok(result.errors.some((e) => e.includes('/docs/old-page')))
  } finally {
    fixture.cleanup()
  }
})

test('passes when a removed page has a valid redirect in the manifest', () => {
  const fixture = createFixtureSite(
    {
      'index.html': `<html><body><h1 id="home">Home</h1></body></html>`,
      'docs/new-page/index.html': `<html><body><h1 id="intro">New</h1></body></html>`,
    },
    {
      pages: {
        '/': ['home'],
        '/docs/new-page': ['intro'],
      },
      redirects: {
        '/docs/old-page': '/docs/new-page',
      },
      anchorAliases: {},
    },
  )

  try {
    const result = verifyDocsSite({
      publicDir: fixture.publicDir,
      manifestPath: fixture.manifestPath,
    })
    assert.equal(result.ok, true, `Expected ok, got errors: ${result.errors.join('; ')}`)
  } finally {
    fixture.cleanup()
  }
})

test('fails when a committed anchor disappears without an anchorAlias', () => {
  const fixture = createFixtureSite(
    {
      'docs/index.html': `<html><body><h1 id="new-heading">Docs</h1></body></html>`,
    },
    {
      pages: {
        '/docs': ['old-heading', 'new-heading'],
      },
      redirects: {},
      anchorAliases: {},
    },
  )

  try {
    const result = verifyDocsSite({
      publicDir: fixture.publicDir,
      manifestPath: fixture.manifestPath,
    })
    assert.equal(result.ok, false)
    assert.ok(result.errors.some((e) => e.includes('/docs#old-heading')))
  } finally {
    fixture.cleanup()
  }
})

test('fails when a new page or anchor is missing from the committed manifest', () => {
  const fixture = createFixtureSite(
    {
      'index.html': `<html><body><h1 id="home">Home</h1><h2 id="new-sec">New</h2></body></html>`,
    },
    {
      pages: {
        '/': ['home'],
      },
      redirects: {},
      anchorAliases: {},
    },
  )

  try {
    const result = verifyDocsSite({
      publicDir: fixture.publicDir,
      manifestPath: fixture.manifestPath,
    })
    assert.equal(result.ok, false)
    assert.ok(result.errors.some((e) => e.includes('new-sec')))
  } finally {
    fixture.cleanup()
  }
})

test('fails when a local static asset (like /mascot/...) referenced in HTML does not exist', () => {
  const fixture = createFixtureSite(
    {
      'index.html': `<html><body><img src="/mascot/nonexistent.webp" /></body></html>`,
    },
    {
      pages: { '/': [] },
      redirects: {},
      anchorAliases: {},
    },
  )

  try {
    const result = verifyDocsSite({
      publicDir: fixture.publicDir,
      manifestPath: fixture.manifestPath,
    })
    assert.equal(result.ok, false)
    assert.ok(result.errors.some((e) => e.includes('/mascot/nonexistent.webp')))
  } finally {
    fixture.cleanup()
  }
})
