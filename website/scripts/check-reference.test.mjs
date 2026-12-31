import assert from 'node:assert/strict'
import test from 'node:test'
import {
  checkCoverage,
  checkCrossLinks,
  checkExamples,
  parseMarkdown,
  slugify,
} from './check-reference.mjs'

const surface = {
  commands: [
    { command: 'pair', positionals: [], options: ['--host-url', '--pwa-url'] },
    { command: 'devices list', positionals: [], options: [] },
    { command: 'devices revoke', positionals: ['device_id'], options: [] },
  ],
  config: [
    { section: 'server', key: 'port', default: 8787, seededDefault: null, env: 'PURRCY_SERVER_PORT' },
    { section: 'tools', key: 'max_tool_iterations', default: 30, seededDefault: null, env: null },
    { section: 'background_tasks', key: 'agent_max_iterations', default: 40, seededDefault: 25, env: 'PURRCY_BACKGROUND_TASKS_AGENT_MAX_ITERATIONS' },
  ],
  otherEnvVars: ['PURRCY_HOME'],
}

const LEARN = 'See [Learn](/docs/learn/architecture-and-pairing).'
const refDoc = (rel, md) => ({ rel, route: `/docs/reference/${rel.split('/').pop().replace(/^\d+\.|\.md$/g, '')}`, isReference: true, ...parseMarkdown(md) })
const proseDoc = (md, rel = '3.guides/1.x.md') => ({ rel, route: '/docs/guides/x', isReference: false, ...parseMarkdown(md) })

const CLI = `
### \`purrcy pair\`
${LEARN}
Flags: \`--host-url\`, \`--pwa-url\`.
### \`purrcy devices\`
${LEARN}
### \`purrcy devices list\`
${LEARN}
### \`purrcy devices revoke\`
${LEARN} Argument: <device_id>.
`
const CONFIG = `
## \`[server]\`
${LEARN}
## \`[tools]\`
${LEARN}
## \`[background_tasks]\`
${LEARN}
### \`server.port\`
${LEARN} Default \`8787\`. Env: \`PURRCY_SERVER_PORT\`.
### \`tools.max_tool_iterations\`
${LEARN} Default \`30\`. No environment variable.
### \`background_tasks.agent_max_iterations\`
${LEARN} Default \`40\` (fresh config.toml writes \`25\`). Env: \`PURRCY_BACKGROUND_TASKS_AGENT_MAX_ITERATIONS\`.
### \`PURRCY_HOME\`
${LEARN} Home directory.
`
const goodRef = () => [refDoc('4.reference/1.cli.md', CLI), refDoc('4.reference/2.configuration.md', CONFIG)]

test('slugify matches Nuxt Content heading ids', () => {
  assert.equal(slugify('purrcy devices revoke'), 'purrcy-devices-revoke')
  assert.equal(slugify('server.port'), 'serverport')
  assert.equal(slugify('PURRCY_HOME'), 'purrcy_home')
  assert.equal(slugify('1. Install'), '_1-install')
})

test('coverage passes when Reference matches the code', () => {
  assert.deepEqual(checkCoverage(surface, goodRef()).errors, [])
})

test('coverage fails on missing command, flag, key and env var entries', () => {
  const cli = CLI.replace(/### `purrcy devices revoke`[\s\S]*/, '').replace('`--pwa-url`', '')
  const cfg = CONFIG.replace(/### `PURRCY_HOME`[\s\S]*/, '').replace(/### `server.port`[\s\S]*?(?=### `tools)/, '')
  const { errors } = checkCoverage(surface, [refDoc('4.reference/1.cli.md', cli), refDoc('4.reference/2.configuration.md', cfg)])
  const text = errors.join('\n')
  assert.match(text, /No Reference entry for CLI command `purrcy devices revoke`/)
  assert.match(text, /does not document flag `--pwa-url`/)
  assert.match(text, /No Reference entry for config key `server.port`/)
  assert.match(text, /No Reference entry for environment variable `PURRCY_HOME`/)
})

test('coverage fails on stale commands, flags, keys, env vars and defaults', () => {
  const cli = `${CLI}\n### \`purrcy gone\`\n${LEARN}\n`.replace('Flags:', 'Flags: `--old`,')
  const cfg = `${CONFIG}\n### \`server.removed\`\n${LEARN}\n`
    .replace('Env: `PURRCY_SERVER_PORT`', 'Env: `PURRCY_SERVER_PORT`, `PURRCY_NOPE`')
    .replace('Default `30`', 'Default `31`')
  const text = checkCoverage(surface, [refDoc('4.reference/1.cli.md', cli), refDoc('4.reference/2.configuration.md', cfg)]).errors.join('\n')
  assert.match(text, /documents `purrcy gone`/)
  assert.match(text, /documents flag `--old`/)
  assert.match(text, /documents `server.removed`/)
  assert.match(text, /mentions env var `PURRCY_NOPE`/)
  assert.match(text, /does not document default 30/)
})

test('coverage requires documenting both Pydantic and seeded defaults when they differ', () => {
  const cfg = CONFIG.replace('(fresh config.toml writes `25`)', '')
  assert.match(
    checkCoverage(surface, [refDoc('4.reference/1.cli.md', CLI), refDoc('4.reference/2.configuration.md', cfg)]).errors.join('\n'),
    /does not document default 25/,
  )
})

test('cross-links: Reference entries must link to Learn', () => {
  const cli = CLI.replace(`### \`purrcy pair\`\n${LEARN}`, '### `purrcy pair`\nNo link.')
  const { errors } = checkCrossLinks(surface, [refDoc('4.reference/1.cli.md', cli), refDoc('4.reference/2.configuration.md', CONFIG)])
  assert.equal(errors.length, 1)
  assert.match(errors[0], /entry `pair` has no link to a Learn page/)
})

test('cross-links: inline-code mentions elsewhere must link to their Reference entry', () => {
  const docs = [
    ...goodRef(),
    proseDoc(
      [
        '## Heading with `purrcy pair`',
        'Run [`purrcy pair`](/docs/reference/cli#purrcy-pair) then `purrcy devices list`.',
        'Set [`[server].port`](/docs/reference/configuration#serverport) or `PURRCY_SERVER_PORT=9000`.',
        'Set [`PURRCY_HOME`](/docs/reference/configuration#purrcy_home) and `PURRCY_HOME`.',
        'Wrong: [`tools.max_tool_iterations`](/docs/reference/cli#nope).',
        '```bash',
        'purrcy pair',
        '```',
      ].join('\n'),
    ),
  ]
  const text = checkCrossLinks(surface, docs).errors.join('\n')
  assert.match(text, /`purrcy devices list` must link to \/docs\/reference\/cli#purrcy-devices-list/)
  assert.match(text, /`PURRCY_SERVER_PORT=9000` must link to \/docs\/reference\/configuration#serverport/)
  assert.match(text, /`PURRCY_HOME` must link/)
  assert.match(text, /links to \/docs\/reference\/cli#nope, expected \/docs\/reference\/configuration#toolsmax_tool_iterations/)
  assert.doesNotMatch(text, /`purrcy pair` must/)
  assert.equal(checkCrossLinks(surface, docs).errors.length, 4)
})

test('examples: TOML/JSON syntax and config keys are validated', () => {
  const md = [
    '```toml', '[server]', 'port = 1', '```',
    '```toml', '[server', '```',
    '```toml', '[server]', 'bogus = 1', '```',
    '```json', '{"a": 1}', '```',
    '```json', '{"a": }', '```',
    '```toml', '[Unit]', 'x = 1', '```',
  ].join('\n')
  const text = checkExamples(surface, [proseDoc(md)]).errors.join('\n')
  assert.match(text, /invalid TOML/)
  assert.match(text, /unknown config key server.bogus/)
  assert.match(text, /invalid JSON/)
  assert.equal(checkExamples(surface, [proseDoc(md)]).errors.length, 3)
})

test('examples: purrcy commands are checked against real subcommands and flags', () => {
  const md = [
    '```bash',
    'purrcy pair --host-url https://x # fine',
    '$ purrcy devices revoke abc123 | cat',
    'purrcy pair \\',
    '  --bogus',
    'purrcy nothing',
    'purrcy devices',
    '```',
    'Inline `purrcy devices list --json` and `purrcy missing`.',
  ].join('\n')
  const text = checkExamples(surface, [proseDoc(md)]).errors.join('\n')
  assert.match(text, /unknown flag "--bogus" for "purrcy pair"/)
  assert.match(text, /unknown subcommand in "purrcy nothing"/)
  assert.match(text, /"purrcy devices" is a command group/)
  assert.match(text, /unknown flag "--json" for "purrcy devices list"/)
  assert.match(text, /unknown subcommand in "purrcy missing"/)
  assert.equal(checkExamples(surface, [proseDoc(md)]).errors.length, 5)
})

test('examples: unknown PURRCY_ env vars and bracketed keys are flagged', () => {
  const md = 'Use `PURRCY_BOGUS=1` and `[server].nope`.'
  assert.equal(checkExamples(surface, [proseDoc(md)]).errors.length, 2)
})
