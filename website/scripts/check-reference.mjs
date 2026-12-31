/**
 * Reference-docs checks for https://purrcy.ai (`/perfect-docs` gates):
 *
 * 1. coverage   — every CLI command/flag, `config.toml` section/key and `PURRCY_*`
 *                 env var has a Reference entry; no stale entries remain.
 * 2. cross-link — every Reference entry links to Learn; every inline-code mention of
 *                 a command, config key or env var elsewhere links to its entry.
 * 3. examples   — TOML/JSON fences parse; `purrcy ...` examples use real subcommands/flags.
 *
 * The "surface" (the truth) comes from `introspect_surface.py`, which reads the real
 * argparse parser and Pydantic models. Docs are checked from their Markdown sources.
 */

import fs from 'node:fs'
import path from 'node:path'
import { parse as parseToml } from 'smol-toml'

const ENV_RE = /^(PURRCY_[A-Z0-9_]*[A-Z0-9])(?:=.*)?$/
const SHELL_LANGS = new Set(['bash', 'sh', 'shell', 'console'])
const SHELL_STOP = new Set(['|', '||', '&&', ';', '>', '>>', '2>&1', '&'])
const REFERENCE_DIR = '4.reference'

/** Mirrors the anchor ids Nuxt Content generates for headings. */
export function slugify(text) {
  const slug = text
    .toLowerCase()
    .replace(/[^\w\s-]/g, '')
    .trim()
    .replace(/\s+/g, '-')
  return /^\d/.test(slug) ? `_${slug}` : slug
}

export function docRoute(relPath) {
  const parts = relPath
    .replace(/\.md$/, '')
    .split('/')
    .map((p) => p.replace(/^\d+\./, ''))
  if (parts.at(-1) === 'index') parts.pop()
  return `/docs${parts.length ? `/${parts.join('/')}` : ''}`
}

/* ------------------------------ Markdown parsing ----------------------------- */

export function parseMarkdown(source) {
  const lines = source.replace(/\r\n/g, '\n').split('\n')
  let i = 0
  if (lines[0]?.trim() === '---') {
    i = lines.findIndex((l, idx) => idx > 0 && l.trim() === '---') + 1
  }
  const headings = []
  const fences = []
  const spans = []
  let fence = null
  for (; i < lines.length; i++) {
    const line = lines[i]
    const fm = /^\s*(```+|~~~+)\s*([\w-]*)/.exec(line)
    if (fence) {
      if (fm && fm[1][0] === fence.marker[0] && fm[1].length >= fence.marker.length && !fm[2]) {
        fences.push({ ...fence, code: fence.lines.join('\n') })
        fence = null
      } else {
        fence.lines.push(line)
      }
      continue
    }
    if (fm) {
      fence = { marker: fm[1], lang: fm[2].toLowerCase(), line: i + 1, lines: [] }
      continue
    }
    const hm = /^(#{1,6})\s+(.*?)\s*#*\s*$/.exec(line)
    if (hm) headings.push({ level: hm[1].length, raw: hm[2], line: i + 1, index: i })
    const links = []
    const linkRe = /\[((?:`[^`]*`|[^\]\\`]|\\.)*)\]\(([^)\s]+)[^)]*\)/g
    let m
    while ((m = linkRe.exec(line)) !== null) {
      links.push({ start: m.index, end: m.index + m[0].length, href: m[2] })
    }
    const spanRe = /`([^`]+)`/g
    while ((m = spanRe.exec(line)) !== null) {
      const link = links.find((l) => m.index > l.start && m.index < l.end)
      spans.push({ text: m[1], href: link?.href ?? null, line: i + 1, inHeading: Boolean(hm) })
    }
  }
  for (let h = 0; h < headings.length; h++) {
    const next = headings.slice(h + 1).find((x) => x.level <= headings[h].level)
    const end = next ? next.index : lines.length
    headings[h].body = lines.slice(headings[h].index + 1, end).join('\n')
    headings[h].endLine = end
    headings[h].slug = slugify(headings[h].raw.replace(/`/g, '').replace(/\[([^\]]*)\]\([^)]*\)/g, '$1'))
  }
  return { headings, fences, spans }
}

export function loadDocs(contentDir) {
  const docs = []
  const walk = (dir) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const abs = path.join(dir, e.name)
      if (e.isDirectory()) walk(abs)
      else if (e.name.endsWith('.md')) {
        const rel = path.relative(contentDir, abs).split(path.sep).join('/')
        docs.push({
          rel,
          route: docRoute(rel),
          isReference: rel.startsWith(`${REFERENCE_DIR}/`),
          ...parseMarkdown(fs.readFileSync(abs, 'utf8')),
        })
      }
    }
  }
  walk(contentDir)
  return docs
}

/* ------------------------------ Surface helpers ------------------------------ */

function indexSurface(surface) {
  const commands = new Map(surface.commands.map((c) => [c.command, c]))
  const groups = new Set()
  for (const c of surface.commands) {
    const parts = c.command.split(' ')
    for (let n = 1; n < parts.length; n++) groups.add(parts.slice(0, n).join(' '))
  }
  const sections = new Set(surface.config.map((f) => f.section))
  const keys = new Map(surface.config.map((f) => [`${f.section}.${f.key}`, f]))
  const keyCount = new Map()
  for (const f of surface.config) keyCount.set(f.key, (keyCount.get(f.key) ?? 0) + 1)
  const uniqueKeys = new Map(
    surface.config.filter((f) => keyCount.get(f.key) === 1).map((f) => [f.key, `${f.section}.${f.key}`]),
  )
  const mappedEnv = new Map(surface.config.filter((f) => f.env).map((f) => [f.env, `${f.section}.${f.key}`]))
  const otherEnv = new Set(surface.otherEnvVars)
  return { commands, groups, sections, keys, uniqueKeys, mappedEnv, otherEnv }
}

/** Longest known command path at the start of `tokens` (non-flag tokens only). */
function resolveCommand(tokens, idx) {
  let best = null
  const words = []
  for (const t of tokens) {
    if (t.startsWith('-')) break
    words.push(t)
    const candidate = words.join(' ')
    if (idx.commands.has(candidate) || idx.groups.has(candidate)) best = candidate
  }
  return best
}

function shellTokens(text) {
  const tokens = []
  for (const t of text.trim().split(/\s+/)) {
    if (SHELL_STOP.has(t) || t.startsWith('#')) break
    tokens.push(t)
  }
  return tokens
}

/**
 * Validate one `purrcy ...` command line. Returns { path, errors }.
 * `requireLeaf` rejects a bare command group (e.g. `purrcy browser`).
 */
export function validateCommandLine(text, idx, { requireLeaf }) {
  const tokens = shellTokens(text)
  if (tokens[0] !== 'purrcy' || tokens.length < 2 || tokens[1].startsWith('-') || tokens[1].startsWith('<')) {
    return { path: null, errors: [] }
  }
  const rest = tokens.slice(1)
  const cmdPath = resolveCommand(rest, idx)
  if (!cmdPath) return { path: null, errors: [`unknown subcommand in "${tokens.join(' ')}"`] }
  const errors = []
  const leaf = idx.commands.get(cmdPath)
  if (!leaf) {
    if (requireLeaf) errors.push(`"purrcy ${cmdPath}" is a command group; add a subcommand`)
    return { path: cmdPath, errors }
  }
  const allowed = new Set([...leaf.options, '-h', '--help'])
  for (const t of rest.slice(cmdPath.split(' ').length)) {
    if (!t.startsWith('-')) continue
    const flag = t.split('=')[0]
    if (!allowed.has(flag)) errors.push(`unknown flag "${flag}" for "purrcy ${cmdPath}"`)
  }
  return { path: cmdPath, errors }
}

/** Classify an inline-code span as a reference-able thing. */
export function classifySpan(text, idx) {
  const t = text.trim()
  if (t.startsWith('purrcy ')) {
    const { path: p, errors } = validateCommandLine(t, idx, { requireLeaf: false })
    if (p) return { kind: 'command', id: p, errors }
    return errors.length ? { kind: 'bad-command', errors } : null
  }
  const env = ENV_RE.exec(t)
  if (env) {
    const name = env[1]
    if (idx.mappedEnv.has(name)) return { kind: 'key', id: idx.mappedEnv.get(name), via: name }
    if (idx.otherEnv.has(name)) return { kind: 'env', id: name }
    return { kind: 'bad-env', id: name }
  }
  const lhs = t.replace(/\s*=.*$/, '')
  const sec = /^\[([a-z_]+)\]$/.exec(lhs)
  if (sec) return idx.sections.has(sec[1]) ? { kind: 'section', id: sec[1] } : null
  const bracketKey = /^\[([a-z_]+)\]\.([a-z_]+)$/.exec(lhs)
  if (bracketKey) {
    const id = `${bracketKey[1]}.${bracketKey[2]}`
    if (idx.keys.has(id)) return { kind: 'key', id }
    return idx.sections.has(bracketKey[1]) ? { kind: 'bad-key', id } : null
  }
  if (idx.keys.has(lhs)) return { kind: 'key', id: lhs }
  if (idx.uniqueKeys.has(lhs)) return { kind: 'key', id: idx.uniqueKeys.get(lhs) }
  return null
}

/* ------------------------------- Entry model --------------------------------- */

function buildEntries(referenceDocs, idx) {
  const entries = []
  const errors = []
  for (const doc of referenceDocs) {
    for (const h of doc.headings) {
      const m = /^`([^`]+)`$/.exec(h.raw)
      if (!m) continue
      const c = classifySpan(m[1], idx)
      const where = `${doc.rel}:${h.line}`
      if (!c || c.kind === 'bad-command' || c.kind === 'bad-env' || c.kind === 'bad-key') {
        errors.push(`[stale-reference] ${where} documents \`${m[1]}\`, which does not exist in the code`)
        continue
      }
      if (c.kind === 'key' && c.via) {
        errors.push(`[stale-reference] ${where}: ${c.via} is documented on its config key entry (${c.id}), not separately`)
        continue
      }
      const entryKey = `${c.kind}:${c.id}`
      entries.push({ key: entryKey, kind: c.kind, id: c.id, doc, heading: h, where, route: doc.route })
    }
  }
  return { entries, errors }
}

function formatDefaults(value) {
  if (value === null || value === undefined) return []
  if (Array.isArray(value)) return value.map(String)
  if (typeof value === 'boolean') return [String(value)]
  if (typeof value === 'number') return [String(value), Number.isInteger(value) ? `${value}.0` : String(value)]
  return [JSON.stringify(value)]
}

/* ------------------------------- 1. Coverage --------------------------------- */

export function checkCoverage(surface, referenceDocs) {
  const idx = indexSurface(surface)
  const { entries, errors } = buildEntries(referenceDocs, idx)
  const byKey = new Map()
  for (const e of entries) {
    if (byKey.has(e.key)) errors.push(`[duplicate-reference] ${e.where} duplicates ${byKey.get(e.key).where} (${e.key})`)
    else byKey.set(e.key, e)
  }
  const need = (key, label) => {
    if (!byKey.has(key)) errors.push(`[missing-reference] No Reference entry for ${label}`)
  }

  for (const c of surface.commands) need(`command:${c.command}`, `CLI command \`purrcy ${c.command}\``)
  for (const g of idx.groups) need(`command:${g}`, `CLI command group \`purrcy ${g}\``)
  for (const s of idx.sections) need(`section:${s}`, `config section \`[${s}]\``)
  for (const f of surface.config) need(`key:${f.section}.${f.key}`, `config key \`${f.section}.${f.key}\``)
  for (const v of surface.otherEnvVars) need(`env:${v}`, `environment variable \`${v}\``)

  for (const e of entries) {
    const body = e.heading.body
    const bodySpans = e.doc.spans.filter((s) => s.line > e.heading.line && s.line <= e.heading.endLine)
    const codes = bodySpans.map((s) => s.text.trim())
    if (e.kind === 'command' && idx.commands.has(e.id)) {
      const cmd = idx.commands.get(e.id)
      for (const opt of cmd.options) {
        if (!codes.some((c) => c === opt || c.startsWith(`${opt} `) || c.startsWith(`${opt}=`))) {
          errors.push(`[missing-reference] ${e.where} \`purrcy ${e.id}\` does not document flag \`${opt}\``)
        }
      }
      for (const pos of cmd.positionals) {
        if (!body.includes(pos)) errors.push(`[missing-reference] ${e.where} \`purrcy ${e.id}\` does not document argument \`${pos}\``)
      }
      const allowed = new Set([...cmd.options, '-h', '--help'])
      for (const c of codes) {
        const flag = /^(--?[a-z][\w-]*)/.exec(c)?.[1]
        if (flag && !allowed.has(flag)) errors.push(`[stale-reference] ${e.where} \`purrcy ${e.id}\` documents flag \`${flag}\`, which does not exist`)
      }
    }
    if (e.kind === 'key') {
      const f = idx.keys.get(e.id)
      if (f.env) {
        if (!codes.includes(f.env)) errors.push(`[missing-reference] ${e.where} \`${e.id}\` does not document its env var \`${f.env}\``)
      } else if (!/no environment variable/i.test(body)) {
        errors.push(`[missing-reference] ${e.where} \`${e.id}\` has no env var; say "No environment variable" explicitly`)
      }
      for (const c of codes) {
        const ev = ENV_RE.exec(c)?.[1]
        if (ev && ev !== f.env) errors.push(`[stale-reference] ${e.where} \`${e.id}\` mentions env var \`${ev}\`, which does not map to it`)
      }
      const wanted = [f.default, ...(f.seededDefault !== null && f.seededDefault !== undefined && JSON.stringify(f.seededDefault) !== JSON.stringify(f.default) ? [f.seededDefault] : [])]
      for (const d of wanted) {
        const forms = formatDefaults(d)
        const scalar = !Array.isArray(d)
        const ok = scalar ? forms.some((x) => codes.includes(x)) : forms.every((x) => body.includes(x))
        if (d !== null && d !== undefined && !ok) {
          errors.push(`[stale-reference] ${e.where} \`${e.id}\` does not document default ${JSON.stringify(d)}`)
        }
      }
    }
    if (e.kind === 'env' && !/^\s*\S/.test(body)) {
      errors.push(`[missing-reference] ${e.where} \`${e.id}\` has no description`)
    }
  }
  return { errors, entries: byKey }
}

/* ------------------------------ 2. Cross-links ------------------------------- */

export function checkCrossLinks(surface, docs) {
  const idx = indexSurface(surface)
  const referenceDocs = docs.filter((d) => d.isReference)
  const { entries } = buildEntries(referenceDocs, idx)
  const byKey = new Map(entries.map((e) => [e.key, e]))
  const errors = []

  for (const e of entries) {
    if (!/\]\(\/docs\/learn\/[^)\s]+\)/.test(e.heading.body)) {
      errors.push(`[reference-no-learn-link] ${e.where} entry \`${e.id}\` has no link to a Learn page`)
    }
  }

  for (const doc of docs) {
    if (doc.isReference) continue
    for (const s of doc.spans) {
      if (s.inHeading) continue
      const c = classifySpan(s.text, idx)
      if (!c || c.errors?.length || c.kind.startsWith('bad-')) continue
      const entry = byKey.get(`${c.kind}:${c.id}`)
      if (!entry) continue // coverage check reports the missing entry
      const expected = `${entry.route}#${entry.heading.slug}`
      if (!s.href) {
        errors.push(`[unlinked-mention] ${doc.rel}:${s.line} \`${s.text}\` must link to ${expected}`)
      } else if (s.href !== expected) {
        errors.push(`[wrong-link] ${doc.rel}:${s.line} \`${s.text}\` links to ${s.href}, expected ${expected}`)
      }
    }
  }
  return { errors }
}

/* ------------------------------- 3. Examples --------------------------------- */

function checkTomlKeys(parsed, idx, where, errors) {
  if (!Object.keys(parsed).some((k) => idx.sections.has(k))) return
  for (const [section, table] of Object.entries(parsed)) {
    if (!idx.sections.has(section)) {
      errors.push(`[example-config] ${where} unknown config section [${section}]`)
      continue
    }
    for (const key of Object.keys(table ?? {})) {
      if (!idx.keys.has(`${section}.${key}`)) errors.push(`[example-config] ${where} unknown config key ${section}.${key}`)
    }
  }
}

export function checkExamples(surface, docs) {
  const idx = indexSurface(surface)
  const errors = []
  for (const doc of docs) {
    for (const f of doc.fences) {
      const where = `${doc.rel}:${f.line}`
      if (f.lang === 'toml') {
        try {
          checkTomlKeys(parseToml(f.code), idx, where, errors)
        } catch (err) {
          errors.push(`[example-syntax] ${where} invalid TOML: ${String(err.message).split('\n')[0]}`)
        }
      } else if (f.lang === 'json') {
        try {
          JSON.parse(f.code)
        } catch (err) {
          errors.push(`[example-syntax] ${where} invalid JSON: ${err.message}`)
        }
      } else if (SHELL_LANGS.has(f.lang)) {
        const joined = f.code.replace(/\\\n/g, ' ')
        for (const raw of joined.split('\n')) {
          const line = raw.trim().replace(/^\$\s+/, '')
          if (!line.startsWith('purrcy ')) continue
          const { errors: errs } = validateCommandLine(line, idx, { requireLeaf: true })
          for (const m of errs) errors.push(`[example-command] ${where} ${m}`)
        }
      }
    }
    for (const s of doc.spans) {
      const t = s.text.trim()
      if (!t.startsWith('purrcy ')) continue
      const { errors: errs } = validateCommandLine(t, idx, { requireLeaf: false })
      for (const m of errs) errors.push(`[example-command] ${doc.rel}:${s.line} ${m}`)
    }
    for (const s of doc.spans) {
      const c = classifySpan(s.text, idx)
      if (c && (c.kind === 'bad-env' || c.kind === 'bad-key')) {
        errors.push(`[example-config] ${doc.rel}:${s.line} \`${s.text}\` does not exist in the code`)
      }
    }
  }
  return { errors }
}

/* ------------------------------- Aggregate ----------------------------------- */

export function verifyReference({ surface, contentDir }) {
  const docs = loadDocs(contentDir)
  const referenceDocs = docs.filter((d) => d.isReference)
  if (referenceDocs.length === 0) {
    return { ok: false, errors: [`[missing-reference] No Reference pages found under ${contentDir}/${REFERENCE_DIR}`] }
  }
  const errors = [
    ...checkCoverage(surface, referenceDocs).errors,
    ...checkCrossLinks(surface, docs).errors,
    ...checkExamples(surface, docs).errors,
  ]
  return { ok: errors.length === 0, errors }
}
