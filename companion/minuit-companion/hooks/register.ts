// Minuit companion: heartbeats for beads work, and an actor name per subagent.
//
// - Each agent (the main conversation, or a subagent) that claims a bd issue
//   gets heartbeat lines in <heartbeat folder>/<beads project_id>.jsonl when it
//   claims, starts, runs tests, makes every N tool calls, closes, and stops.
//   An agent with no known issue writes nothing: the design says a heartbeat
//   needs an issue id.
// - Only if the user opts in (setActor): bd commands a subagent runs get
//   `--actor <agent type>-<short id>` added, so beads records which agent
//   claimed, commented and closed. The main conversation's get the
//   orchestratorActor option, if set. Both are off by default.
// - The mod never runs bd itself and never writes into beads.

import type { EngineInterface, Register } from 'claude-code'
import { minuitCommand, minuitPort } from './command'
import { type ProjectStatus, minuitText } from './status'
import {
  actorName, addActor, bdCalls, isTestRun, issueIdsIn, segments, testSummary,
  type BdCall, type Shell,
} from './shell'

type Project = { id: string; prefix?: string; dir: string; doltMode?: unknown }

type Loop = {
  actor: string
  issue?: string
  projectId?: string
  calls: number
  tests?: string
}

type Pending = { type: string; issue: string; projectId: string }

type Companion = {
  everyN: number
  orchestrator: string
  setActor: boolean
  statusLine: boolean
  folder: string
  loops: Map<string, Loop>
  pending: Pending[]
  projects: Map<string, Promise<Project | undefined>>
  minuit: { checkedAt: number; text?: string } // Minuit's numbers for this repo, for the status line
}


type Ran = { deny?: string; isError?: boolean; result?: unknown; text?: string }

const MAIN = 'main'
const KEEP_MAX = 1024 * 1024 // past this (Minuit not running to rotate it) keep the newest half
const KEEP_TAIL = 512 * 1024
const STEP_LIMIT = 300
const MINUIT_EVERY_MS = 30_000 // ask Minuit for its numbers at most this often
const MINUIT_TIMEOUT_MS = 1500

export const register: Register = (on, options) => {
  const c: Companion = {
    everyN: Math.max(1, Math.floor(Number(options.everyN) || 10)),
    orchestrator: actorName(String(options.orchestratorActor ?? '')),
    setActor: options.setActor === true,  // opt in: it rewrites the user's bd commands
    statusLine: options.statusLine === true,
    folder: String(options.heartbeatDir ?? '').trim(),
    loops: new Map(),
    pending: [],
    projects: new Map(),
    minuit: { checkedAt: -Infinity },
  }

  on('tool.call', async ($, e, next) => {
    const fields = e as unknown as Record<string, unknown>
    const loop = loopOf(c, e.agentId)
    const cwd = await $.session.cwd() // the agent's own, read inside its hook
    const shell: Shell | undefined = e.tool === 'Bash' ? 'bash' : e.tool === 'PowerShell' ? 'powershell' : undefined
    const command = shell !== undefined && typeof fields.command === 'string' ? fields.command : undefined

    let calls: BdCall[] = []
    let call = e
    if (command !== undefined) {
      const parsed = segments(command, shell!)
      if (parsed !== undefined) {
        calls = bdCalls(parsed)
        const actor = e.agentId !== undefined ? (c.setActor ? loop.actor : '') : c.orchestrator
        if (actor !== '' && calls.length > 0) {
          const rewritten = addActor(command, calls, actor)
          if (rewritten !== command) call = { ...e, command: rewritten } as typeof e
        }
      }
    }

    let offered: Pending | undefined
    if (e.agentId === undefined && e.tool === 'Agent') {
      offered = await offerBrief(c, $, cwd, fields).catch(() => undefined)
    }

    const ran = await next(call)

    if (offered !== undefined && c.pending.includes(offered)) c.pending.splice(c.pending.indexOf(offered), 1)
    try {
      await observe(c, $, loop, e.tool, fields, cwd, calls, command, ran)
    } catch (error) {
      $.ui.log(`minuit-companion: ${String(error)}`)
    }
    return ran
  }).catch(($, e, next) => next(e))

  // /minuit register [name] | unregister | list: Minuit's project list, from the repo you are in.
  on('session.start', async ($, e, next) => {
    await $.command.register({
      name: 'minuit',
      description: 'Add this beads repo to Minuit, remove it, list what Minuit watches, keep its roadmap record, or see which features fit',
      argumentHint: 'register [name] | unregister | list | roadmap [update] | tour',
    }).catch(error => $.ui.log(`minuit-companion: ${String(error)}`))
    return next(e)
  })

  on('command.run', { command: 'minuit' }, async ($, e) => {
    const cwd = await $.session.cwd()
    const here = await lookUp($, cwd.replace(/\\/g, '/').replace(/\/+$/, '')).catch(() => undefined)
    const answer = await minuitCommand($, e.args, here, { setActor: c.setActor, statusLine: c.statusLine })
    return typeof answer === 'string' ? { text: answer } : answer
  })

  on('classic.SubagentStart', async ($, e, next) => {
    try {
      const loop = loopOf(c, e.agent_id)
      if (loop.calls === 0) loop.actor = subagentActor(e.agent_type, e.agent_id)
      const mine = c.pending.filter(p => p.type === e.agent_type)
      if (mine.length === 1 && loop.issue === undefined) {
        loop.issue = mine[0]!.issue
        loop.projectId = mine[0]!.projectId
        c.pending.splice(c.pending.indexOf(mine[0]!), 1)
      }
      await heartbeat(c, $, loop, `subagent started (${e.agent_type})`)
      await showStatus(c, $)
    } catch (error) {
      $.ui.log(`minuit-companion: ${String(error)}`)
    }
    return next(e)
  }).catch(($, e, next) => next(e))

  on('classic.SubagentStop', async ($, e, next) => {
    try {
      const loop = c.loops.get(e.agent_id)
      if (loop !== undefined) {
        await heartbeat(c, $, loop, 'subagent stopped')
        c.loops.delete(e.agent_id)
        await showStatus(c, $)
      }
    } catch (error) {
      $.ui.log(`minuit-companion: ${String(error)}`)
    }
    return next(e)
  }).catch(($, e, next) => next(e))
}

function subagentActor(type: string | undefined, agentId: string): string {
  return actorName(`${type ?? 'agent'}-${agentId.replace(/[^A-Za-z0-9]/g, '').slice(-6)}`)
}

function loopOf(c: Companion, agentId: string | undefined): Loop {
  const key = agentId ?? MAIN
  let loop = c.loops.get(key)
  if (loop === undefined) {
    loop = { actor: agentId === undefined ? c.orchestrator || MAIN : subagentActor(undefined, agentId), calls: 0 }
    c.loops.set(key, loop)
  }
  return loop
}

// A brief that names exactly one issue of this project is that subagent's
// issue, matched at SubagentStart by agent type when only one is waiting.
async function offerBrief(
  c: Companion, $: EngineInterface, cwd: string, fields: Record<string, unknown>,
): Promise<Pending | undefined> {
  const project = await findProject(c, $, cwd)
  if (project?.prefix === undefined) return undefined
  const ids = issueIdsIn(String(fields.prompt ?? ''), project.prefix)
  if (ids.length !== 1) return undefined
  const entry = { type: String(fields.subagent_type ?? 'general-purpose'), issue: ids[0]!, projectId: project.id }
  c.pending.push(entry)
  return entry
}

async function observe(
  c: Companion, $: EngineInterface, loop: Loop, tool: string, fields: Record<string, unknown>,
  cwd: string, calls: BdCall[], command: string | undefined, ran: Ran,
) {
  const isError = ran.deny !== undefined || ran.isError === true
  loop.calls++
  let wrote = false

  if (!isError) {
    for (const call of calls) {
      if (call.kind === 'other' || call.ids.length === 0) continue
      const project = await findProject(c, $, call.dir === undefined ? cwd : join(cwd, call.dir))
      if (project === undefined) continue
      if (call.kind === 'claim') {
        loop.issue = call.ids[0]
        loop.projectId = project.id
        await heartbeat(c, $, loop, 'claimed')
        wrote = true
      } else if (call.kind === 'comment' && loop.issue === undefined) {
        loop.issue = call.ids[0]
        loop.projectId = project.id
      } else if (call.kind === 'close' && loop.issue !== undefined && call.ids.includes(loop.issue)) {
        await heartbeat(c, $, loop, 'closed')
        loop.issue = undefined
        loop.projectId = undefined
        wrote = true
      }
    }
  }

  if (command !== undefined && isTestRun(command)) {
    loop.tests = testSummary(outputOf(ran), isError)
    if (!wrote) await heartbeat(c, $, loop, 'ran tests')
    wrote = true
  }

  if (!wrote && loop.calls >= c.everyN) await heartbeat(c, $, loop, `${loop.calls} tool calls, last ${describe(tool, fields)}`)
  await showStatus(c, $)
}

async function heartbeat(c: Companion, $: EngineInterface, loop: Loop, step: string) {
  if (loop.issue === undefined || loop.projectId === undefined) return
  const entry: Record<string, string> = {
    at: new Date().toISOString(), // milliseconds, so it sorts among bd's sub-second times
    actor: loop.actor,
    issue_id: loop.issue,
    step: step.length > STEP_LIMIT ? step.slice(0, STEP_LIMIT - 1) + '…' : step,
  }
  if (loop.tests !== undefined) entry.tests = loop.tests
  loop.calls = 0
  const folder = c.folder !== '' ? c.folder : await defaultFolder($)
  if (folder === undefined) return
  await append($, `${folder.replace(/[\\/]+$/, '')}/${loop.projectId}.jsonl`, JSON.stringify(entry))
}

async function showStatus(c: Companion, $: EngineInterface) {
  if (!c.statusLine) return
  await refreshMinuit(c, $).catch(() => undefined)
  const main = c.loops.get(MAIN)?.issue
  const others = [...c.loops.entries()].filter(([k, l]) => k !== MAIN && l.issue !== undefined).map(([, l]) => l.issue!)
  const parts: string[] = []
  if (c.minuit.text !== undefined) parts.push(c.minuit.text)
  if (main !== undefined) parts.push(`on ${main}`)
  if (others.length > 0) {
    parts.push(`${others.length} subagent${others.length === 1 ? '' : 's'} on ${[...new Set(others)].join(', ')}`)
  }
  $.ui.status(parts.length > 0 ? `minuit: ${parts.join(' · ')}` : undefined)
}

// Minuit's numbers for the repo this session is in: the current milestone, work in
// progress, and what needs a look. Left out when Minuit isn't running or doesn't watch it.
async function refreshMinuit(c: Companion, $: EngineInterface) {
  const now = await $.clock.now()
  if (now - c.minuit.checkedAt < MINUIT_EVERY_MS) return
  c.minuit.checkedAt = now
  const project = await findProject(c, $, (await $.session.cwd()).replace(/\\/g, '/').replace(/\/+$/, ''))
  if (project === undefined) {
    c.minuit.text = undefined
    return
  }
  try {
    const at = await minuitPort($)
    const answer = await $.http.fetch(`http://127.0.0.1:${at}/api/status`, { timeoutMs: MINUIT_TIMEOUT_MS })
    const all = answer.ok ? JSON.parse(answer.text) as ProjectStatus[] : []
    const mine = Array.isArray(all) ? all.find(p => p.project_id === project.id) : undefined
    c.minuit.text = mine === undefined ? undefined : minuitText(mine)
  } catch {
    c.minuit.text = undefined
  }
}

function findProject(c: Companion, $: EngineInterface, dir: string): Promise<Project | undefined> {
  const key = dir.replace(/\\/g, '/').replace(/\/+$/, '')
  let found = c.projects.get(key)
  if (found === undefined) {
    found = lookUp($, key).catch(() => undefined)
    c.projects.set(key, found)
  }
  return found
}

// The nearest .beads/metadata.json above the folder. A git worktree has no
// .beads of its own (metadata.json is not committed), so its .git file is
// followed to the main checkout, which has the same project_id.
async function lookUp($: EngineInterface, start: string): Promise<Project | undefined> {
  for (let dir = start; ; ) {
    const project = await projectAt($, dir)
    if (project !== undefined) return project
    const git = `${dir}/.git`
    const stat = (await $.fs.exists(git)) ? await $.fs.stat(git).catch(() => undefined) : undefined
    if (stat?.kind === 'file') {
      const pointer = /gitdir:\s*(.+)/.exec(await $.fs.read(git))?.[1]?.trim().replace(/\\/g, '/')
      const cut = pointer?.search(/\/\.git\/worktrees\//) ?? -1
      if (pointer !== undefined && cut > 0) return projectAt($, pointer.slice(0, cut))
    }
    const up = dir.lastIndexOf('/')
    if (up <= 0) return undefined
    dir = dir.slice(0, up)
  }
}

async function projectAt($: EngineInterface, dir: string): Promise<Project | undefined> {
  const path = `${dir}/.beads/metadata.json`
  if (!(await $.fs.exists(path).catch(() => false))) return undefined
  const meta = JSON.parse(await $.fs.read(path))
  const id = meta?.project_id
  if (typeof id !== 'string' || !/^[A-Za-z0-9-]+$/.test(id)) return undefined
  // The issue prefix, for reading briefs: from the first exported issue.
  const head = await $.fs.read(`${dir}/.beads/issues.jsonl`, { length: 4096 }).catch(() => '')
  const first = /"id"\s*:\s*"([^"]+)"/.exec(head)?.[1]
  const cut = first?.lastIndexOf('-') ?? -1
  return { id, prefix: cut > 0 ? first!.slice(0, cut) : undefined, dir, doltMode: meta?.dolt_mode }
}

// The folder Minuit reads heartbeats from: MINUIT_HOME\heartbeats, else
// %USERPROFILE%\.minuit\heartbeats (registry.py, default_home).
async function defaultFolder($: EngineInterface): Promise<string | undefined> {
  const minuitHome = (await $.env.get('MINUIT_HOME'))?.trim()
  if (minuitHome) return `${minuitHome.replace(/[\\/]+$/, '')}/heartbeats`
  const home = (await $.env.get('USERPROFILE')) ?? (await $.env.get('HOME'))
  return home === undefined || home === '' ? undefined : `${home.replace(/[\\/]+$/, '')}/.minuit/heartbeats`
}

// $.fs has no append: read the file, write it back one line longer, only if
// nobody wrote it meanwhile. Minuit renames the file away to rotate it; the
// next append then starts a new file. A line written twice in a race is
// dropped by Minuit, which keys heartbeats by their content.
async function append($: EngineInterface, path: string, line: string) {
  for (let attempt = 0; attempt < 5; attempt++) {
    const exists = await $.fs.exists(path)
    const stat = exists ? await $.fs.stat(path).catch(() => undefined) : undefined
    if (exists && stat === undefined) continue // gone between the two looks (Minuit rotating it)
    let text = ''
    if (stat !== undefined && stat.size > 0) {
      if (stat.size > KEEP_MAX) {
        const tail = await $.fs.read(path, { offset: stat.size - KEEP_TAIL, length: KEEP_TAIL })
        text = tail.slice(tail.indexOf('\n') + 1)
      } else {
        text = await $.fs.read(path)
      }
      if (text !== '' && !text.endsWith('\n')) text += '\n'
    }
    const written = await $.fs.write(path, text + line + '\n', { ifVersion: stat?.version ?? 0 })
    if (written.isSet) return
  }
  throw new Error(`could not append to ${path} after 5 tries`)
}

function join(cwd: string, dir: string): string {
  return /^([A-Za-z]:)?[\\/]/.test(dir) ? dir : `${cwd.replace(/[\\/]+$/, '')}/${dir}`
}

function outputOf(ran: Ran): string {
  const result = ran.result as { stdout?: unknown; stderr?: unknown; output?: unknown } | undefined
  return [result?.stdout, result?.stderr, result?.output, ran.text].filter(x => typeof x === 'string').join('\n')
}

// What the last call was, without its arguments (commands and paths can hold
// things that should not leave the machine through Minuit's remote view).
function describe(tool: string, fields: Record<string, unknown>): string {
  const path = typeof fields.file_path === 'string' ? fields.file_path : undefined
  return path !== undefined ? `${tool} ${path.split(/[\\/]/).pop()}` : tool
}
