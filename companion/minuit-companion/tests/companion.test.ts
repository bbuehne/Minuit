import { describe, expect, test } from 'claude-code/testing'
import {
  addActor, bdCalls, isTestRun, issueIdsIn, segments, testSummary,
} from '../hooks/shell'
import { minuitText } from '../hooks/status'

// ---- the command reader -------------------------------------------------

const withActor = (line: string, shell: 'bash' | 'powershell' = 'bash') => {
  const parsed = segments(line, shell)
  return parsed === undefined ? undefined : addActor(line, bdCalls(parsed), 'general-purpose-ab12cd')
}

describe('adding --actor', () => {
  test('goes after the command words', async () => {
    expect(withActor('bd update mi-1 --claim')).toBe('bd update mi-1 --claim --actor general-purpose-ab12cd')
  })

  test('reaches every bd command and keeps quoted separators', async () => {
    expect(withActor('bd update mi-1 --claim && bd close mi-1 --reason "done; ok" | cat')).toBe(
      'bd update mi-1 --claim --actor general-purpose-ab12cd && bd close mi-1 --reason "done; ok" --actor general-purpose-ab12cd | cat',
    )
  })

  test('goes before a redirection', async () => {
    expect(withActor('bd list --json > out.txt 2>&1')).toBe('bd list --json --actor general-purpose-ab12cd > out.txt 2>&1')
    expect(withActor('bd ready 2>/dev/null')).toBe('bd ready --actor general-purpose-ab12cd 2>/dev/null')
  })

  test('goes before a bare --, not a quoted one', async () => {
    expect(withActor('bd comments add mi-1 -- "-x starts it"')).toBe(
      'bd comments add mi-1 --actor general-purpose-ab12cd -- "-x starts it"',
    )
    expect(withActor('bd comments add mi-1 "a -- b"')).toBe('bd comments add mi-1 "a -- b" --actor general-purpose-ab12cd')
  })

  test('leaves a command that already names an actor', async () => {
    expect(withActor('bd --actor me update mi-1 --claim')).toBe('bd --actor me update mi-1 --claim')
    expect(withActor('bd update mi-1 --actor=me')).toBe('bd update mi-1 --actor=me')
  })

  test('leaves other commands and lines it cannot read', async () => {
    expect(withActor('git status && npm test')).toBe('git status && npm test')
    expect(withActor('echo bd update mi-1')).toBe('echo bd update mi-1')
    expect(withActor('bd update $(cat id) --claim')).toBeUndefined()
    expect(withActor('(cd x && bd ready)')).toBeUndefined()
    expect(withActor('bd create --title "unclosed')).toBeUndefined()
    expect(withActor("bd comments add mi-1 <<'EOF'\nhi\nEOF")).toBeUndefined()
  })

  test('reads environment prefixes and paths to bd', async () => {
    expect(withActor('BEADS_DIR=x bd ready')).toBe('BEADS_DIR=x bd ready --actor general-purpose-ab12cd')
    expect(withActor('/c/tools/bd.exe ready')).toBe('/c/tools/bd.exe ready --actor general-purpose-ab12cd')
  })

  test('goes before a trailing comment, never into it', async () => {
    expect(withActor('bd close mi-1 # all done')).toBe('bd close mi-1 --actor general-purpose-ab12cd # all done')
    expect(withActor('bd ready # one\nbd list', 'powershell')).toBe(
      'bd ready --actor general-purpose-ab12cd # one\nbd list --actor general-purpose-ab12cd',
    )
    expect(withActor("# don't stop\nbd ready")).toBe("# don't stop\nbd ready --actor general-purpose-ab12cd")
    expect(withActor('bd update mi-1 --add-label a#b')).toBe(
      'bd update mi-1 --add-label a#b --actor general-purpose-ab12cd',
    )
    expect(withActor('<# note #> bd ready', 'powershell')).toBeUndefined()
  })

  test('reads a command split over lines', async () => {
    const read = (line: string, shell: 'bash' | 'powershell') => bdCalls(segments(line, shell)!).map(c => [c.kind, c.ids])
    expect(read('bd \\\n  update mi-1 \\\r\n --claim', 'bash')).toEqual([['claim', ['mi-1']]])
    expect(read('bd `\n  update mi-1 `\r\n --claim', 'powershell')).toEqual([['claim', ['mi-1']]])
    expect(withActor('bd \\\n  close mi-1')).toBe('bd \\\n  close mi-1 --actor general-purpose-ab12cd')
    expect(withActor('bd ready`\n', 'powershell')).toBe('bd ready --actor general-purpose-ab12cd`\n')
  })

  test('finds bd in loops, conditions, and after sudo, time or env', async () => {
    const a = ' --actor general-purpose-ab12cd'
    expect(withActor('for i in mi-1 mi-2; do bd close $i; done')).toBe(`for i in mi-1 mi-2; do bd close $i${a}; done`)
    expect(withActor('if bd ready; then bd list; fi')).toBe(`if bd ready${a}; then bd list${a}; fi`)
    expect(withActor('time -p bd ready')).toBe(`time -p bd ready${a}`)
    expect(withActor('sudo -n -u me BEADS_DIR=x bd ready')).toBe(`sudo -n -u me BEADS_DIR=x bd ready${a}`)
    expect(withActor('env A=b bd ready')).toBe(`env A=b bd ready${a}`)
    expect(withActor('command -v bd')).toBe('command -v bd')
    expect(withActor('sudo echo bd ready')).toBe('sudo echo bd ready')
  })

  test('PowerShell: the call operator, backtick escapes and doubled quotes', async () => {
    expect(withActor('& "C:\\tools\\bd.exe" update mi-1 --claim; Write-Host ok', 'powershell')).toBe(
      '& "C:\\tools\\bd.exe" update mi-1 --claim --actor general-purpose-ab12cd; Write-Host ok',
    )
    expect(withActor("bd comments add mi-1 'it''s done'", 'powershell')).toBe(
      "bd comments add mi-1 'it''s done' --actor general-purpose-ab12cd",
    )
    expect(withActor('bd list | ForEach-Object { $_ }', 'powershell')).toBeUndefined()
  })
})

describe('reading bd commands', () => {
  const read = (line: string) => bdCalls(segments(line, 'bash')!).map(c => ({ kind: c.kind, ids: c.ids, dir: c.dir }))

  test('claims, closes and comments', async () => {
    expect(read('bd update mi-1.2 --claim')).toEqual([{ kind: 'claim', ids: ['mi-1.2'], dir: undefined }])
    expect(read('bd update mi-1 --status in_progress')).toEqual([{ kind: 'claim', ids: ['mi-1'], dir: undefined }])
    expect(read('bd update mi-1 -s=in_progress')).toEqual([{ kind: 'other', ids: ['mi-1'], dir: undefined }])
    expect(read('bd update mi-1 --notes "see mi-2" --status blocked')).toEqual([{ kind: 'other', ids: ['mi-1'], dir: undefined }])
    expect(read('bd close mi-1 mi-2 --reason "fixed it"')).toEqual([{ kind: 'close', ids: ['mi-1', 'mi-2'], dir: undefined }])
    expect(read('bd -C ../other comments add mi-1 "tests passing"')).toEqual([{ kind: 'comment', ids: ['mi-1'], dir: '../other' }])
    expect(read('bd show mi-1')).toEqual([{ kind: 'other', ids: [], dir: undefined }])
  })
})

describe('tests and briefs', () => {
  test('spots test runs', async () => {
    expect(isTestRun('uv run pytest -q')).toBe(true)
    expect(isTestRun('cd x && npm run test')).toBe(true)
    expect(isTestRun('cargo test --all')).toBe(true)
    expect(isTestRun('git commit -m "pytest fix"')).toBe(false)
    expect(isTestRun('npm run build')).toBe(false)
  })

  test("takes the runner's summary line", async () => {
    expect(testSummary('....\n======= 1 failed, 179 passed in 40.12s =======\n', true)).toBe('1 failed, 179 passed in 40.12s')
    expect(testSummary('test result: ok. 5 passed; 0 failed; 0 ignored', false)).toBe('test result: ok. 5 passed; 0 failed; 0 ignored')
    expect(testSummary('no summary here', false)).toBe('passed')
    expect(testSummary('', true)).toBe('failed')
  })

  test('finds issue ids with the project prefix', async () => {
    expect(issueIdsIn('Work on folio-4x5.1. Read folio-4x5 first; see built-in docs.', 'folio')).toEqual(['folio-4x5.1', 'folio-4x5'])
    expect(issueIdsIn('Claim minuit-oik.2 and nothing else', 'minuit')).toEqual(['minuit-oik.2'])
    expect(issueIdsIn('pre-minuit-abc is not one', 'minuit')).toEqual([])
  })
})

// ---- the hooks, through the engine ------------------------------------------
// The kit has no disk: the test answers fs.*, session.cwd and env beneath the
// plugin from memory, which also keeps these tests off the real home folder.

import { mock } from 'claude-code/testing'

const PROJECT_ID = 'aaaaaaaa-1111-2222-3333-444444444444'
const APP = 'C:/work/app'
const HB = `C:/Users/T/.minuit/heartbeats/${PROJECT_ID}.jsonl`
const OPTIONS = { everyN: 3, orchestratorActor: 'orchestrator', setActor: true }

type Line = { at: string; actor: string; issue_id: string; step: string; tests?: string }
type World = {
  files: Map<string, { text: string; version: number }>
  commands: string[]
  logs: string[]
  stdout: string
  answer?: (e: any) => Promise<unknown> | unknown
  cwd: string
  lines: () => Line[]
  statuses: (string | undefined)[]
}

const norm = (path: string) => path.replace(/\\/g, '/')
const missing = (path: string) => new Error(`fs.stat ${path} failed: ENOENT`)

function world(on: any, env: Record<string, string> = { USERPROFILE: 'C:/Users/T' }): World {
  const w: World = {
    files: new Map(),
    commands: [],
    logs: [],
    stdout: '',
    cwd: APP,
    statuses: [],
    lines: () => (w.files.get(HB)?.text ?? '').split('\n').filter(l => l !== '').map(l => JSON.parse(l)),
  }
  const put = (path: string, text: string) =>
    w.files.set(norm(path), { text, version: (w.files.get(norm(path))?.version ?? 0) + 1 })
  put(`${APP}/.beads/metadata.json`, JSON.stringify({ project_id: PROJECT_ID }))
  put(`${APP}/.beads/issues.jsonl`, '{"id":"tp-abc.1","title":"x"}\n')
  put('C:/work/wt/.git', 'gitdir: C:/work/app/.git/worktrees/wt\n')
  ;(w as any).put = put

  mock.env(on, env)
  on('session.cwd', () => ({ value: w.cwd }))
  on('ui.log', (_: unknown, e: any) => {
    w.logs.push(String(e.text ?? JSON.stringify(e)))
    return { value: undefined }
  })
  on('ui.status', (_: unknown, e: any) => {
    ;(w as any).statuses.push(e.text)
    return { value: undefined }
  })
  on('fs.exists', (_: unknown, e: any) => ({ value: w.files.has(norm(e.path)) }))
  on('fs.stat', (_: unknown, e: any) => {
    const file = w.files.get(norm(e.path))
    if (file === undefined) throw missing(e.path)
    const size = new TextEncoder().encode(file.text).length
    return { value: { kind: 'file', size, mtimeMs: 0, isLink: false, version: file.version } }
  })
  on('fs.read', (_: unknown, e: any) => {
    const file = w.files.get(norm(e.path))
    if (file === undefined) throw missing(e.path)
    const bytes = new TextEncoder().encode(file.text)
    const from = e.offset ?? 0
    return { value: new TextDecoder().decode(bytes.slice(from, e.length === undefined ? undefined : from + e.length)) }
  })
  on('fs.write', (_: unknown, e: any) => {
    const now = w.files.get(norm(e.path))?.version ?? 0
    if (e.ifVersion !== undefined && e.ifVersion !== now) return { value: { isSet: false, version: now } }
    put(e.path, e.text)
    return { value: e.ifVersion === undefined ? undefined : { isSet: true, version: now + 1 } }
  })
  on('classic.SubagentStart', () => ({}))
  on('classic.SubagentStop', () => ({}))
  on('tool.call', async (_: unknown, e: any) => {
    if (typeof e.command === 'string') w.commands.push(e.command)
    return (await w.answer?.(e)) ?? { result: { stdout: w.stdout, stderr: '' } }
  })
  return w
}

test('a subagent claim gets its actor and a heartbeat', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  await $.classic.SubagentStart({ agent_id: 'agent-0011aabbcc', agent_type: 'general-purpose' })
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim', agentId: 'agent-0011aabbcc' })

  expect(w.commands).toEqual(['bd update tp-abc --claim --actor general-purpose-aabbcc'])
  const written = w.lines()
  expect(written.map(l => [l.actor, l.issue_id, l.step])).toEqual([['general-purpose-aabbcc', 'tp-abc', 'claimed']])
  expect(written[0]!.at).toMatch(/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z$/)
  expect(w.logs).toEqual([])
})

test('every N calls, test results, close and stop', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const agentId = 'agent-77ff00ee11'
  await $.classic.SubagentStart({ agent_id: agentId, agent_type: 'Explore' })
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim', agentId })
  await $.tool.call({ tool: 'Read', file_path: 'C:/secret/place/notes.md', agentId })
  await $.tool.call({ tool: 'Read', file_path: 'a.md', agentId })
  await $.tool.call({ tool: 'Read', file_path: 'b.md', agentId })
  w.stdout = '===== 2 passed in 0.10s ====='
  await $.tool.call({ tool: 'Bash', command: 'uv run pytest -q', agentId })
  await $.tool.call({ tool: 'Bash', command: 'bd close tp-abc --reason done', agentId })
  await $.tool.call({ tool: 'Read', file_path: 'c.md', agentId }) // no issue now: nothing written
  await $.classic.SubagentStop({
    agent_id: agentId, agent_type: 'Explore', agent_transcript_path: '', stop_hook_active: false,
  })

  const written = w.lines()
  expect(written.map(l => [l.step, l.tests ?? null])).toEqual([
    ['claimed', null],
    ['3 tool calls, last Read b.md', null],
    ['ran tests', '2 passed in 0.10s'],
    ['closed', '2 passed in 0.10s'],
  ])
  expect(written.every(l => l.actor === 'Explore-00ee11')).toBe(true)
  expect(JSON.stringify(written)).not.toContain('secret')
  expect(w.logs).toEqual([])
})

test('an agent with no known issue writes nothing', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  await $.classic.SubagentStart({ agent_id: 'agent-1', agent_type: 'general-purpose' })
  for (let i = 0; i < 5; i++) await $.tool.call({ tool: 'Read', file_path: 'x.md', agentId: 'agent-1' })
  w.cwd = 'C:/elsewhere' // no beads project here
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim', agentId: 'agent-1' })
  expect(w.lines()).toEqual([])
  w.cwd = APP
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-zzz --claim', agentId: 'agent-1' })
  expect(w.lines().map(l => [l.issue_id, l.step])).toEqual([['tp-zzz', 'claimed']])
})

test('-C points bd, and the heartbeat, at another project', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  w.cwd = 'C:/elsewhere'
  await $.tool.call({ tool: 'Bash', command: `bd -C ${APP} update tp-abc --claim`, agentId: 'agent-c' })
  expect(w.lines().map(l => l.issue_id)).toEqual(['tp-abc'])
})

test('a git worktree reports to its main checkout', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  w.cwd = 'C:/work/wt/src'
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim', agentId: 'agent-w' })
  expect(w.lines().map(l => l.issue_id)).toEqual(['tp-abc'])
})

test('a failed claim does not count', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  w.answer = () => ({ result: { stdout: '', stderr: 'already claimed' }, isError: true })
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim', agentId: 'agent-2' })
  expect(w.lines()).toEqual([])
})

test('the main conversation gets the orchestrator actor', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim' })
  expect(w.commands).toEqual(['bd update tp-abc --claim --actor orchestrator'])
  expect(w.lines().map(l => [l.actor, l.step])).toEqual([['orchestrator', 'claimed']])
})

test('an empty orchestrator actor leaves the main conversation alone', { options: { ...OPTIONS, orchestratorActor: '' } }, async ($, on) => {
  const w = world(on)
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim' })
  expect(w.commands).toEqual(['bd update tp-abc --claim'])
  expect(w.lines().map(l => l.actor)).toEqual(['main'])
})

test('by default no bd command is changed', { options: { everyN: 3 } }, async ($, on) => {
  const w = world(on)
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim' })
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-xyz --claim', agentId: 'agent-s' })
  expect(w.commands).toEqual(['bd update tp-abc --claim', 'bd update tp-xyz --claim'])
  expect(w.lines().length).toBe(2)
})

test('setActor off leaves subagent commands alone', { options: { ...OPTIONS, setActor: false } }, async ($, on) => {
  const w = world(on)
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim', agentId: 'agent-s' })
  expect(w.commands).toEqual(['bd update tp-abc --claim'])
  expect(w.lines().length).toBe(1)
})

test('a brief naming one issue gives the subagent its issue at start', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  w.answer = async e => {
    if (e.tool !== 'Agent') return undefined
    await $.classic.SubagentStart({ agent_id: 'agent-b', agent_type: 'general-purpose' })
    return { result: { status: 'completed' } }
  }
  await $.tool.call({ tool: 'Agent', prompt: 'Work on tp-abc.1 only.', description: 'x', subagent_type: 'general-purpose' })
  expect(w.lines().map(l => [l.issue_id, l.step])).toEqual([['tp-abc.1', 'subagent started (general-purpose)']])
})

test('appends to what is there, and keeps a big file to its newest half', { options: OPTIONS }, async ($, on) => {
  const w = world(on)
  const old = '{"at":"2026-01-01T00:00:00Z","actor":"x","issue_id":"tp-old","step":"old"}'
  ;(w as any).put(HB, old) // no final newline
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim', agentId: 'agent-3' })
  expect(w.lines().map(l => l.issue_id)).toEqual(['tp-old', 'tp-abc'])

  ;(w as any).put(HB, `${old}\n`.repeat(20000)) // about 1.5 MB
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim', agentId: 'agent-4' })
  const size = new TextEncoder().encode(w.files.get(HB)!.text).length
  expect(size).toBeLessThan(600 * 1024)
  expect(w.lines().at(-1)!.actor).toBe('agent-agent4') // no SubagentStart seen: type unknown
  expect(w.logs).toEqual([])
})

// ---- /minuit: Minuit's project list ------------------------------------------

import { addProject, entries, port, removeProject } from '../hooks/registry'

const CONFIG = 'C:/Users/T/.minuit/config.toml'
const HAND_WRITTEN = `# my notes
port = 9001

[access]
team_domain = "x.cloudflareaccess.com"
audience = "aud"

# the main one
[[project]]
path = "C:/work/folio"
name = "Folio"
gate_label = "gate"

[[project]]
path = 'C:\\work\\other'
`

describe('editing config.toml', () => {
  test('reads the project tables and the port', async () => {
    expect(entries(HAND_WRITTEN).map(e => [e.path, e.name])).toEqual([['C:/work/folio', 'Folio'], ['C:\\work\\other', undefined]])
    expect(port(HAND_WRITTEN)).toBe(9001)
    expect(port('[[project]]\nport = 1\n')).toBe(8765)
  })

  test('appends a project and leaves the rest byte for byte', async () => {
    const added = addProject(HAND_WRITTEN, 'C:\\work\\Psi Mod', 'Psi')
    expect('text' in added && added.text).toBe(`${HAND_WRITTEN}\n[[project]]\npath = "C:/work/Psi Mod"\nname = "Psi"\n`)
  })

  test('refuses a repo already there (any case or slashes) and a name already taken', async () => {
    expect(addProject(HAND_WRITTEN, 'c:\\WORK\\other\\')).toHaveProperty('already')
    expect(addProject(HAND_WRITTEN, 'C:/elsewhere/folio')).toHaveProperty('nameTaken')
    expect(addProject(HAND_WRITTEN, 'C:/elsewhere/folio', 'Folio two')).toHaveProperty('text')
  })

  test('removes one table and keeps the comment that leads into the next', async () => {
    const out = removeProject(HAND_WRITTEN, 'C:/work/other')!
    expect(out.text).toBe(HAND_WRITTEN.slice(0, HAND_WRITTEN.indexOf('gate"\n') + 'gate"\n'.length))
    const first = removeProject(HAND_WRITTEN, 'C:/work/folio')!
    expect(entries(first.text).map(e => e.path)).toEqual(['C:\\work\\other'])
    expect(first.text).toContain('audience = "aud"\n\n[[project]]\npath = \'C:\\work\\other\'')
    expect(first.text).not.toContain('the main one')
    expect(removeProject(HAND_WRITTEN, 'C:/nope')).toBeUndefined()
  })
})

function minuitWorld(on: any, health: () => unknown, onSleep: () => void = () => {}) {
  const w = world(on)
  ;(w as any).put(`${APP}/.beads/metadata.json`, JSON.stringify({ project_id: PROJECT_ID, dolt_mode: 'embedded' }))
  const fetched: string[] = []
  on('session.start', (_: unknown, e: any) => ({ cwd: e.cwd }))
  on('command.register', () => ({ value: { command: 'minuit' } }))
  on('clock.sleep', () => {
    onSleep()
    return { value: undefined }
  })
  on('http.fetch', (_: unknown, e: any) => {
    fetched.push(e.url)
    const body = health()
    if (body === undefined) return { value: { status: 502, ok: false, headers: {}, text: '' } } // nothing listening
    return { value: { status: 200, ok: true, headers: {}, text: JSON.stringify(body) } }
  })
  return { w, fetched, config: () => w.files.get(CONFIG)?.text }
}

const run = async ($: any, args: string) => (await $.command.run({ command: 'minuit', args })).text as string

test('/minuit register creates the config and waits for Minuit to watch it', async ($, on) => {
  let projects: Record<string, unknown> = {}
  let polls = 0
  const { config, fetched } = minuitWorld(on, () => ({ config_error: null, projects }), () => {
    if (++polls === 2) projects = { app: { stale: false } } // Minuit's next look at the file
  })
  await $.session.start({ cwd: APP, surface: 'terminal', isInteractive: true })

  const text = await run($, 'register')
  expect(config()).toContain('port = 8765\n\n[[project]]\npath = "C:/work/app"\n')
  expect(text).toContain('Added "app" (C:/work/app)')
  expect(text).toContain('Minuit is watching it now: http://127.0.0.1:8765/')
  expect(fetched[0]).toBe('http://127.0.0.1:8765/healthz')

  expect(await run($, 'register')).toContain('already watches this repo')
})

test('/minuit register from a worktree registers the main checkout, by name', async ($, on) => {
  const { w, config } = minuitWorld(on, () => ({ config_error: null, projects: { 'my-app': {} } }))
  ;(w as any).put(CONFIG, HAND_WRITTEN)
  w.cwd = 'C:/work/wt/src'
  expect(await run($, 'register My App')).toContain('Minuit is watching it now: http://127.0.0.1:9001/')
  expect(config()).toBe(`${HAND_WRITTEN}\n[[project]]\npath = "C:/work/app"\nname = "My App"\n`)
})

test('/minuit register says why it did not take', async ($, on) => {
  let health: unknown = undefined
  const { w, config } = minuitWorld(on, () => health)
  expect(await run($, 'register')).toContain('Minuit is not answering on port 8765; it will pick this up when it next starts.')

  ;(w as any).put(CONFIG, NEW_CONFIG_BROKEN)
  health = { config_error: 'project #1: bad', projects: {} }
  ;(w as any).put(`${APP}/.beads/metadata.json`, JSON.stringify({ project_id: PROJECT_ID, dolt_mode: 'sqlite' }))
  expect(await run($, 'register')).toContain('Minuit reads embedded and server modes only')
  expect(config()).toBe(NEW_CONFIG_BROKEN)

  ;(w as any).put(CONFIG, NEW_CONFIG_BROKEN)
  ;(w as any).put(`${APP}/.beads/metadata.json`, JSON.stringify({ project_id: PROJECT_ID, dolt_mode: 'embedded' }))
  health = { config_error: null, projects: {}, not_watched: { app: 'project #1: stale_minutes is wrong' } }
  expect(await run($, 'register')).toContain("Minuit can't watch it: project #1: stale_minutes is wrong")
  expect(await run($, 'list')).toContain("Minuit can't watch app: project #1: stale_minutes is wrong")

  w.cwd = 'C:/nowhere'
  expect(await run($, 'register')).toContain('not in a beads repo')
  expect(await run($, 'frobnicate')).toContain('Usage: /minuit register')
})

const NEW_CONFIG_BROKEN = 'port = 8765\n'

test('/minuit unregister and list', async ($, on) => {
  let projects: Record<string, unknown> = { folio: {}, other: {}, app: {} }
  const { w, config } = minuitWorld(on, () => ({ config_error: null, projects }))
  ;(w as any).put(CONFIG, `${HAND_WRITTEN}\n[[project]]\npath = "C:/work/app"\n`)

  const listed = await run($, 'list')
  expect(listed).toContain('  app: C:/work/app  ← this repo')
  expect(listed).toContain('  Folio: C:/work/folio')
  expect(listed).toContain('Minuit is running on port 9001.')

  projects = { folio: {}, other: {} }
  const text = await run($, 'unregister')
  expect(text).toContain('Removed "app"')
  expect(text).toContain('Minuit has stopped watching it.')
  expect(config()).toBe(HAND_WRITTEN)
  expect(await run($, 'unregister')).toContain('does not watch this repo')
  expect(await run($, '')).toContain('This repo is not registered: /minuit register [name]')
})

test('/minuit roadmap hands the agent the agreed rules and writes nothing itself', async ($, on) => {
  const { w } = minuitWorld(on, () => ({ config_error: null, projects: {} }))
  const prompts: string[] = []
  on('prompt.submit', (_: unknown, e: any) => {
    prompts.push(e.text)
    return { text: e.text }
  })
  const RECORD = `C:/Users/T/.minuit/roadmaps/${PROJECT_ID}.toml`
  const before = [...w.files.keys()]

  expect(await run($, 'roadmap')).toBe(`Asked Claude to collect this project's stated milestones into a roadmap record: ${RECORD}`)
  await new Promise(resolve => setTimeout(resolve, 0))
  expect(prompts).toHaveLength(1)
  const first = prompts[0]
  expect(first).toContain(`Write a new record at ${RECORD}`)
  expect(first).toContain('Record STATED milestones only')
  expect(first).toContain("Their words: (nothing more).")
  expect(first).toContain('Create nothing: no issues, epics or features in beads')
  expect(first).toContain('Do not suggest, offer or nudge')
  expect(first).not.toContain('Re-check every stated source')
  expect([...w.files.keys()]).toEqual(before) // the mod wrote no file: the agent keeps the record

  ;(w as any).put(RECORD, 'project = "app"\n')
  expect(await run($, 'roadmap update and infer from the issues')).toBe(`Asked Claude to re-check the roadmap record against its sources: ${RECORD}`)
  await new Promise(resolve => setTimeout(resolve, 0))
  expect(prompts[1]).toContain(`A record already exists at ${RECORD}. Read it first and re-check it.`)
  expect(prompts[1]).toContain('Their words: "and infer from the issues".')
  expect(prompts[1]).toContain('set evidence_gone')

  w.cwd = 'C:/elsewhere'
  expect(await run($, 'roadmap')).toContain('not in a beads repo')
})

test('/minuit tour asks Minuit for this project and writes what fits as text', async ($, on) => {
  const line = (key: string, title: string, text: string) => ({ key, title, text, doc: `https://docs/${key}`, projects: ['app'] })
  let answer: unknown = {
    projects: ['app'],
    in_use: [line('heartbeats', 'Agent updates (companion mod heartbeats)', 'x')],
    suggested: [line('verified', 'Verified closes (verified_label)', "Closed issues already carry 'verified'."),
                line('actor_names', 'One name per subagent on bd changes', 'setActor would credit each one.')],
    available: [line('roadmap', 'Roadmap record', 'Only if you want one.')],
    unknown: [line('connector', 'Ask Claude about your projects (the connector)', 'y')],
  }
  const { fetched } = minuitWorld(on, () => answer)
  const reply = await $.command.run({ command: 'minuit', args: 'tour' })
  const text = reply.text as string
  expect(fetched.at(-1)).toBe(`http://127.0.0.1:8765/api/tour?project_id=${PROJECT_ID}`)
  expect(text).toContain('Minuit feature tour for app.')
  expect(text).toContain("Might help:\n- Verified closes (verified_label): Closed issues already carry 'verified'.\n  https://docs/verified")
  expect(text).toContain('One name per subagent') // setActor is off, so Minuit's suggestion stands
  expect(text).toContain('In use: Agent updates (companion mod heartbeats).')
  expect(text).toContain("- Status line (the mod's statusLine option)")
  expect(text).toContain('- Roadmap record: Only if you want one.')
  expect(text).toContain('Always there: Ask Claude about your projects (the connector).')
  expect(text).toContain('http://127.0.0.1:8765/tour')
  expect(reply.context?.[0]).toContain('The person ran /minuit tour.')

  answer = undefined // Minuit not running
  const alone = await run($, 'tour')
  expect(alone).toContain('Minuit is not answering on port 8765, so this covers only the companion mod.')
  expect(alone).toContain("Status line (the mod's statusLine option)")
  expect(alone).not.toContain('/tour')
})

test('/minuit tour leaves out the setActor suggestion once the option is on', { options: { ...OPTIONS, setActor: true, statusLine: true } }, async ($, on) => {
  const line = (key: string, title: string) => ({ key, title, text: 't', doc: 'd', projects: ['app'] })
  minuitWorld(on, () => ({ projects: ['app'], in_use: [], suggested: [line('actor_names', 'One name per subagent on bd changes')],
    available: [], unknown: [] }))
  const text = await run($, 'tour')
  expect(text).not.toContain('Might help')
  expect(text).toContain('In use: One name per subagent on bd changes (setActor); Status line (statusLine).')
  expect(text).not.toContain('Also available')
})

test('heartbeats go where Minuit reads them when MINUIT_HOME moves its folder', { options: OPTIONS }, async ($, on) => {
  const w = world(on, { USERPROFILE: 'C:/Users/T', MINUIT_HOME: 'D:/minuit-data/' })
  await $.classic.SubagentStart({ agent_id: 'agent-0011aabbcc', agent_type: 'general-purpose' })
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim', agentId: 'agent-0011aabbcc' })

  expect(w.files.has(HB)).toBe(false)
  const moved = w.files.get(`D:/minuit-data/heartbeats/${PROJECT_ID}.jsonl`)?.text ?? ''
  expect(moved.split('\n').filter(l => l !== '').map(l => JSON.parse(l).step)).toEqual(['claimed'])
})

function statusWorld(on: any, answer: () => unknown) {
  const w = world(on)
  const shown = w.statuses
  const fetched: string[] = []
  let now = 1_000_000
  on('clock.now', () => ({ value: now }))
  on('http.fetch', (_: unknown, e: any) => {
    fetched.push(e.url)
    const body = answer()
    if (body === undefined) throw new Error('connection refused')
    return { value: { status: 200, ok: true, headers: {}, text: JSON.stringify(body) } }
  })
  return { w, shown, fetched, later: (ms: number) => { now += ms } }
}

const STATUS = [
  { project_id: 'someone-else', name: 'Other', in_progress: 9 },
  { project_id: PROJECT_ID, name: 'App', stale: false, in_progress: 2, quiet: 1, blocked_in_progress: 0,
    milestone: { id: 'tp-m4', title: 'M4 Dependency explorer', closed: 3, total: 7 } },
]

test('the status line shows Minuit\'s numbers for this repo', { options: { ...OPTIONS, statusLine: true } }, async ($, on) => {
  const { shown, fetched, later } = statusWorld(on, () => STATUS)
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim' })
  expect(fetched).toEqual(['http://127.0.0.1:8765/api/status'])
  expect(shown.at(-1)).toBe('minuit: App M4 3/7, 2 in progress, 1 quiet · on tp-abc')

  await $.tool.call({ tool: 'Read', file_path: 'a.md' })
  expect(fetched.length).toBe(1) // asked at most every 30 s
  later(31_000)
  await $.tool.call({ tool: 'Read', file_path: 'b.md' })
  expect(fetched.length).toBe(2)
})

test('the status line leaves Minuit out when it is not running or not watching', { options: { ...OPTIONS, statusLine: true } }, async ($, on) => {
  let answer: unknown = undefined
  const { shown, later } = statusWorld(on, () => answer)
  await $.tool.call({ tool: 'Bash', command: 'bd update tp-abc --claim' })
  expect(shown.at(-1)).toBe('minuit: on tp-abc') // nothing listening

  answer = [STATUS[0]] // running, but not watching this repo
  later(31_000)
  await $.tool.call({ tool: 'Read', file_path: 'a.md' })
  expect(shown.at(-1)).toBe('minuit: on tp-abc')
})

test('milestone names: M-numbers stay short, other epics show their id', { options: OPTIONS }, async () => {
  expect(minuitText({ name: 'A', in_progress: 0, milestone: { id: 'x-1', title: 'Launch the beta', closed: 0, total: 2 } }))
    .toBe('A x-1 0/2, 0 in progress')
  expect(minuitText({ name: 'A', in_progress: 1, stale: true, blocked_in_progress: 2, milestone: null }))
    .toBe('A 1 in progress, 2 blocked, not updating')
})

