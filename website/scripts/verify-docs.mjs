#!/usr/bin/env node
/**
 * Foundational documentation verification script for https://purrcy.ai.
 *
 * Verifies the statically generated Nuxt output (`website/.output/public/`):
 * 1. All internal page links, `#anchor` targets, and local static assets resolve.
 * 2. All published pages and heading anchors match `website/url-manifest.json`,
 *    failing if any published URL or anchor disappears without a redirect/alias
 *    or if new pages/anchors have not been recorded in the manifest.
 *
 * 3. Reference coverage, cross-links and examples (see `check-reference.mjs`), checked
 *    against the real CLI/config surface from `introspect_surface.py` (needs `uv`),
 *    or a pre-dumped JSON via `--surface <file>`.
 *
 * Designed as a modular entrypoint so additional `/perfect-docs` checks
 * (coverage, cross-links, examples) can be composed cleanly.
 */

import fs from 'node:fs'
import path from 'node:path'
import { spawnSync } from 'node:child_process'
import { fileURLToPath } from 'node:url'
import { verifyReference } from './check-reference.mjs'

const SPECIAL_HTML_FILES = new Set(['200.html', '404.html'])
const EXTERNAL_PROTOCOLS = /^(?:https?:|mailto:|tel:|data:|javascript:|blob:)/i
const STATIC_ASSET_EXT = /\.(?:webp|png|jpe?g|gif|svg|ico|css|js|mjs|woff2?|ttf|eot|mp4|webm|json|xml|txt|webmanifest|pdf)$/i

export function normalizeRoute(routePath) {
  if (!routePath || routePath === '/') return '/'
  let normalized = routePath.replace(/\/+/g, '/')
  if (!normalized.startsWith('/')) normalized = `/${normalized}`
  if (normalized.length > 1 && normalized.endsWith('/')) {
    normalized = normalized.slice(0, -1)
  }
  return normalized
}

function walkFiles(dir, baseDir = dir) {
  const results = []
  if (!fs.existsSync(dir)) return results
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const abs = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      results.push(...walkFiles(abs, baseDir))
    } else if (entry.isFile()) {
      results.push({
        absPath: abs,
        relPath: path.relative(baseDir, abs).split(path.sep).join('/'),
      })
    }
  }
  return results
}

function htmlFileToRoute(relPath) {
  if (relPath === 'index.html') return '/'
  if (relPath.endsWith('/index.html')) {
    return normalizeRoute(`/${relPath.slice(0, -'/index.html'.length)}`)
  }
  if (relPath.endsWith('.html')) {
    return normalizeRoute(`/${relPath.slice(0, -'.html'.length)}`)
  }
  return null
}

function stripScriptAndStyle(html) {
  return html
    .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '')
    .replace(/<style\b[^>]*>[\s\S]*?<\/style>/gi, '')
}

function extractAnchors(html) {
  const cleaned = stripScriptAndStyle(html)
  const allIds = new Set()
  const headingIds = []
  const seenHeadingIds = new Set()

  // Extract all id attributes across elements for fragment target resolution
  const anyIdRe = /\bid=(?:"([^"]+)"|'([^']+)')/gi
  let match
  while ((match = anyIdRe.exec(cleaned)) !== null) {
    const id = (match[1] ?? match[2] ?? '').trim()
    if (id) allIds.add(id)
  }

  // Extract heading ids (h1..h6) for the canonical URL manifest
  const headingRe = /<h[1-6]\b([^>]*)>/gi
  while ((match = headingRe.exec(cleaned)) !== null) {
    const attrs = match[1] ?? ''
    const idMatch = /\bid=(?:"([^"]+)"|'([^']+)')/i.exec(attrs)
    if (idMatch) {
      const id = (idMatch[1] ?? idMatch[2] ?? '').trim()
      if (id && !seenHeadingIds.has(id)) {
        seenHeadingIds.add(id)
        headingIds.push(id)
      }
    }
  }

  return { allIds, headingIds }
}

function extractLinksAndAssets(html) {
  const cleaned = stripScriptAndStyle(html)
  const hrefs = []
  const srcs = []

  const hrefRe = /<a\b[^>]*\bhref=(?:"([^"]*)"|'([^']*)')/gi
  let match
  while ((match = hrefRe.exec(cleaned)) !== null) {
    const raw = (match[1] ?? match[2] ?? '').trim()
    if (raw) hrefs.push(raw)
  }

  const srcRe = /<(?:img|source|video)\b[^>]*\bsrc=(?:"([^"]*)"|'([^']*)')/gi
  while ((match = srcRe.exec(cleaned)) !== null) {
    const raw = (match[1] ?? match[2] ?? '').trim()
    if (raw) srcs.push(raw)
  }

  return { hrefs, srcs }
}

export function collectGeneratedSite(publicDir) {
  const files = walkFiles(publicDir)
  const fileSet = new Set(files.map((f) => `/${f.relPath}`))
  const pages = new Map()

  for (const file of files) {
    if (!file.relPath.endsWith('.html')) continue
    if (SPECIAL_HTML_FILES.has(file.relPath)) continue

    const route = htmlFileToRoute(file.relPath)
    if (!route) continue

    const html = fs.readFileSync(file.absPath, 'utf8')
    const { allIds, headingIds } = extractAnchors(html)
    const { hrefs, srcs } = extractLinksAndAssets(html)

    pages.set(route, {
      route,
      relPath: file.relPath,
      allIds,
      headingIds,
      hrefs,
      srcs,
    })
  }

  return { pages, fileSet }
}

function resolveInternalUrl(rawUrl, currentRoute) {
  const [withoutQuery] = rawUrl.split('?')
  const hashIndex = withoutQuery.indexOf('#')
  const pathPart = hashIndex >= 0 ? withoutQuery.slice(0, hashIndex) : withoutQuery
  const fragment = hashIndex >= 0 ? decodeURIComponent(withoutQuery.slice(hashIndex + 1)) : ''

  let resolvedPath
  if (!pathPart) {
    resolvedPath = currentRoute
  } else if (pathPart.startsWith('/')) {
    resolvedPath = normalizeRoute(pathPart)
  } else {
    const baseDir = currentRoute === '/' ? '/' : `${currentRoute}/`
    resolvedPath = normalizeRoute(path.posix.resolve(baseDir, pathPart))
  }

  return { resolvedPath, fragment }
}

export function buildManifestSnapshot(pages, existingManifest = {}) {
  const sortedRoutes = [...pages.keys()].sort((a, b) => a.localeCompare(b))
  const snapshotPages = {}
  for (const route of sortedRoutes) {
    snapshotPages[route] = [...pages.get(route).headingIds]
  }
  return {
    pages: snapshotPages,
    redirects: existingManifest.redirects ?? {},
    anchorAliases: existingManifest.anchorAliases ?? {},
  }
}

export function verifyDocsSite({ publicDir, manifestPath }) {
  const errors = []

  if (!fs.existsSync(publicDir)) {
    return {
      ok: false,
      errors: [`Generated public directory does not exist: ${publicDir}`],
      pageCount: 0,
    }
  }

  const { pages, fileSet } = collectGeneratedSite(publicDir)
  if (pages.size === 0) {
    return {
      ok: false,
      errors: [`No generated HTML pages found in ${publicDir}`],
      pageCount: 0,
    }
  }

  // 1. Verify internal page links, #anchor targets, and local static assets
  for (const [route, page] of pages.entries()) {
    for (const rawHref of page.hrefs) {
      if (EXTERNAL_PROTOCOLS.test(rawHref) || rawHref.startsWith('//')) continue

      const { resolvedPath, fragment } = resolveInternalUrl(rawHref, route)

      // Static asset href (e.g. downloadable file or icon)
      if (STATIC_ASSET_EXT.test(resolvedPath)) {
        if (!fileSet.has(resolvedPath)) {
          errors.push(`[broken-asset-link] ${route} links to missing static file "${rawHref}"`)
        }
        continue
      }

      const targetPage = pages.get(resolvedPath)
      if (!targetPage) {
        errors.push(`[broken-link] ${route} links to missing page "${rawHref}" (resolved: ${resolvedPath})`)
        continue
      }

      if (fragment && !targetPage.allIds.has(fragment)) {
        errors.push(
          `[broken-anchor] ${route} links to missing anchor "#${fragment}" on ${resolvedPath} (href: "${rawHref}")`,
        )
      }
    }

    for (const rawSrc of page.srcs) {
      if (EXTERNAL_PROTOCOLS.test(rawSrc) || rawSrc.startsWith('//')) continue
      const [cleanSrc] = rawSrc.split(/[?#]/)
      const normalizedSrc = cleanSrc.startsWith('/')
        ? cleanSrc.replace(/\/+/g, '/')
        : normalizeRoute(path.posix.resolve(route === '/' ? '/' : `${route}/`, cleanSrc))
      if (!fileSet.has(normalizedSrc)) {
        errors.push(`[broken-asset] ${route} references missing local asset "${rawSrc}"`)
      }
    }
  }

  // 2. Verify committed URL & heading anchor manifest
  if (!fs.existsSync(manifestPath)) {
    errors.push(
      `[missing-manifest] Committed URL manifest not found at ${manifestPath}. Run with --write-manifest to generate it.`,
    )
    return { ok: false, errors, pageCount: pages.size }
  }

  const manifest = JSON.parse(fs.readFileSync(manifestPath, 'utf8'))
  const committedPages = manifest.pages ?? {}
  const redirects = manifest.redirects ?? {}
  const anchorAliases = manifest.anchorAliases ?? {}

  // Check every redirect target still exists
  for (const [fromRoute, toRoute] of Object.entries(redirects)) {
    const target = normalizeRoute(toRoute.split('#')[0])
    if (!pages.has(target)) {
      errors.push(`[broken-redirect] Manifest redirect "${fromRoute}" -> "${toRoute}" points to missing page`)
    }
  }

  // Check every committed page and heading anchor still exists (or has redirect/alias)
  for (const [committedRoute, committedAnchors] of Object.entries(committedPages)) {
    const livePage = pages.get(committedRoute)
    if (!livePage) {
      if (!redirects[committedRoute]) {
        errors.push(
          `[removed-page] Published page "${committedRoute}" disappeared without a redirect in ${path.basename(manifestPath)}`,
        )
      }
      continue
    }

    for (const anchor of committedAnchors) {
      const fullKey = `${committedRoute}#${anchor}`
      if (!livePage.allIds.has(anchor)) {
        const aliasTarget = anchorAliases[fullKey]
        if (!aliasTarget) {
          errors.push(
            `[removed-anchor] Published anchor "${fullKey}" disappeared without an anchorAliases entry in ${path.basename(manifestPath)}`,
          )
        } else {
          const { resolvedPath, fragment } = resolveInternalUrl(aliasTarget, committedRoute)
          const aliasPage = pages.get(resolvedPath)
          if (!aliasPage || (fragment && !aliasPage.allIds.has(fragment))) {
            errors.push(
              `[broken-anchor-alias] Anchor alias "${fullKey}" -> "${aliasTarget}" does not resolve`,
            )
          }
        }
      }
    }
  }

  // Check for unrecorded new pages or heading anchors (drift detection)
  for (const [route, livePage] of pages.entries()) {
    if (!(route in committedPages)) {
      errors.push(
        `[manifest-drift] New generated page "${route}" is not recorded in ${path.basename(manifestPath)}. Run with --write-manifest to update.`,
      )
      continue
    }

    const committedSet = new Set(committedPages[route])
    for (const headingId of livePage.headingIds) {
      if (!committedSet.has(headingId)) {
        errors.push(
          `[manifest-drift] New heading anchor "${route}#${headingId}" is not recorded in ${path.basename(manifestPath)}. Run with --write-manifest to update.`,
        )
      }
    }
  }

  return {
    ok: errors.length === 0,
    errors,
    pageCount: pages.size,
  }
}

export function loadSurface(websiteDir, argv) {
  const flag = argv.indexOf('--surface')
  if (flag >= 0) return JSON.parse(fs.readFileSync(argv[flag + 1], 'utf8'))
  const opts = { cwd: websiteDir, encoding: 'utf8', maxBuffer: 16 * 1024 * 1024 }
  const venvPython = path.resolve(websiteDir, '../backend/.venv/bin/python')
  const attempts = fs.existsSync(venvPython)
    ? [
        [venvPython, ['scripts/introspect_surface.py']],
        ['uv', ['run', '--offline', '--project', '../backend', 'python', 'scripts/introspect_surface.py']],
        ['uv', ['run', '--project', '../backend', 'python', 'scripts/introspect_surface.py']],
      ]
    : [
        ['uv', ['run', '--offline', '--project', '../backend', 'python', 'scripts/introspect_surface.py']],
        ['uv', ['run', '--project', '../backend', 'python', 'scripts/introspect_surface.py']],
      ]
  let lastRun = null
  for (const [cmd, cmdArgs] of attempts) {
    const run = spawnSync(cmd, cmdArgs, opts)
    if (run.status === 0) return JSON.parse(run.stdout)
    lastRun = run
  }
  console.error(lastRun?.stderr || lastRun?.error)
  throw new Error('Could not introspect the Purrcy CLI/config surface (is `uv` installed?)')
}

function runCli() {
  const args = new Set(process.argv.slice(2))
  const scriptDir = path.dirname(fileURLToPath(import.meta.url))
  const websiteDir = path.resolve(scriptDir, '..')
  const publicDir = path.join(websiteDir, '.output', 'public')
  const manifestPath = path.join(websiteDir, 'url-manifest.json')

  if (args.has('--write-manifest')) {
    const { pages } = collectGeneratedSite(publicDir)
    const existing = fs.existsSync(manifestPath)
      ? JSON.parse(fs.readFileSync(manifestPath, 'utf8'))
      : {}
    const snapshot = buildManifestSnapshot(pages, existing)
    fs.writeFileSync(manifestPath, `${JSON.stringify(snapshot, null, 2)}\n`, 'utf8')
    console.log(
      `[verify-docs] Wrote ${manifestPath} with ${Object.keys(snapshot.pages).length} pages.`,
    )
    return
  }

  const result = verifyDocsSite({ publicDir, manifestPath })
  const surface = loadSurface(websiteDir, process.argv)
  result.errors.push(
    ...verifyReference({ surface, contentDir: path.join(websiteDir, 'content', 'docs') }).errors,
  )
  result.ok = result.errors.length === 0
  if (!result.ok) {
    console.error(`[verify-docs] Verification failed with ${result.errors.length} error(s):`)
    for (const err of result.errors) {
      console.error(`  - ${err}`)
    }
    process.exit(1)
  }

  console.log(
    `[verify-docs] OK: verified ${result.pageCount} generated page(s), all internal links/anchors/assets, url-manifest.json, and Reference coverage/cross-links/examples.`,
  )
}

const isDirectRun =
  process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)

if (isDirectRun) {
  runCli()
}
