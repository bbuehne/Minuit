// /minuit: add the beads repo you are in to Minuit's project list, take it
// out, or list what Minuit watches. It edits Minuit's config.toml (never
// beads), then asks the running Minuit whether it picked the change up.

import type { EngineInterface } from 'claude-code'
import {
  NEW_FILE, addProject, displayName, entries, folderName, port, removeProject, samePath, slug,
} from './registry'
import { type ModOptions, type TourAnswer, tourText } from './tour'

export type Here = { id: string; dir: string; doltMode?: unknown }

const USAGE = 'Usage: /minuit register [name] | /minuit unregister | /minuit list | /minuit roadmap [update] [what you want] | /minuit tour'
const RELOAD_WAIT_MS = 8000 // Minuit checks the file every 2 s, then starts the project
const RELOAD_POLL_MS = 500

export type Answer = { text: string; context?: string[] }

export async function minuitCommand(
  $: EngineInterface, args: string, here: Here | undefined, mod: ModOptions = { setActor: false, statusLine: false },
): Promise<string | Answer> {
  const [verb = 'list', ...rest] = args.trim().split(/\s+/).filter(Boolean)
  if (verb.toLowerCase() === 'roadmap') return roadmap($, rest, here)
  const file = await configPath($)
  if (file === undefined) return 'Cannot find your home folder (USERPROFILE), so cannot find Minuit\'s config.toml.'
  const exists = await $.fs.exists(file)
  const stat = exists ? await $.fs.stat(file) : undefined
  const text = exists ? await $.fs.read(file) : ''
  // Minuit's own order: MINUIT_PORT, then the file's port, then 8765.
  const at = Number(await $.env.get('MINUIT_PORT')) || port(text === '' ? NEW_FILE : text)

  switch (verb.toLowerCase()) {
    case 'list':
    case 'status':
      return list($, file, text, here, at)
    case 'register':
    case 'add':
      return register($, file, text, stat?.version ?? 0, here, rest.join(' ').trim() || undefined, at)
    case 'unregister':
    case 'remove':
      return unregister($, file, text, stat?.version, here, at)
    case 'tour':
      return tour($, text, here, at, mod)
    default:
      return USAGE
  }
}

async function register(
  $: EngineInterface, file: string, text: string, version: number, here: Here | undefined, name: string | undefined, at: number,
): Promise<string> {
  if (here === undefined) return 'This folder is not in a beads repo (no .beads/metadata.json above it), so there is nothing to register.'
  if (here.doltMode !== 'embedded' && here.doltMode !== 'server') {
    return `${here.dir} uses beads in ${JSON.stringify(here.doltMode ?? 'an unknown')} mode; Minuit reads embedded and server modes only.`
  }
  const added = addProject(text === '' ? NEW_FILE : text, here.dir, name)
  if ('already' in added) return `Minuit already watches this repo, as "${displayName(added.already)}" (${file}).`
  if ('nameTaken' in added) {
    return `Minuit already has a project named "${displayName(added.nameTaken)}" (${added.nameTaken.path}). ` +
      `Give this one its own name: /minuit register <name>`
  }
  const written = await $.fs.write(file, added.text, { ifVersion: version })
  if (!written.isSet) return `${file} changed while this ran; nothing was written. Run the command again.`
  const label = name ?? folderName(here.dir)
  return `Added "${label}" (${here.dir}) to ${file}.\n${await reloaded($, at, label, true)}`
}

async function unregister(
  $: EngineInterface, file: string, text: string, version: number | undefined, here: Here | undefined, at: number,
): Promise<string> {
  if (here === undefined) return 'This folder is not in a beads repo, so there is nothing to unregister.'
  const removed = version === undefined ? undefined : removeProject(text, here.dir)
  if (removed === undefined) return `Minuit does not watch this repo (${here.dir}); nothing changed.`
  const written = await $.fs.write(file, removed.text, { ifVersion: version! })
  if (!written.isSet) return `${file} changed while this ran; nothing was written. Run the command again.`
  const label = displayName(removed.removed)
  return `Removed "${label}" from ${file}. Its history stays in Minuit and comes back if you register it again.\n` +
    await reloaded($, at, label, false)
}

async function list($: EngineInterface, file: string, text: string, here: Here | undefined, at: number): Promise<string> {
  const all = entries(text)
  const lines = [all.length === 0 ? `Minuit watches no projects yet (${file}).` : `Minuit's projects (${file}):`]
  for (const e of all) {
    const mark = here !== undefined && samePath(e.path, here.dir) ? '  ← this repo' : ''
    lines.push(`  ${displayName(e)}: ${e.path}${mark}`)
  }
  if (here === undefined) lines.push('This folder is not in a beads repo.')
  else if (!all.some(e => samePath(e.path, here.dir))) lines.push('This repo is not registered: /minuit register [name]')
  const health = await healthz($, at)
  lines.push(health === undefined
    ? `Minuit is not answering on port ${at}.`
    : health.config_error ? `Minuit reports a configuration problem: ${health.config_error}` : `Minuit is running on port ${at}.`)
  for (const [name, why] of Object.entries(health?.not_watched ?? {})) lines.push(`Minuit can't watch ${name}: ${why}`)
  return lines.join('\n')
}

// ---- /minuit tour: optional features in use, and others that fit (hooks/tour.ts) ----

async function tour($: EngineInterface, text: string, here: Here | undefined, at: number, mod: ModOptions): Promise<Answer> {
  let answer: TourAnswer | undefined
  try {
    const query = here === undefined ? '' : `?project_id=${encodeURIComponent(here.id)}`
    const reply = await $.http.fetch(`http://127.0.0.1:${at}/api/tour${query}`, { timeoutMs: 3000 })
    answer = reply.ok ? JSON.parse(reply.text) as TourAnswer : undefined
  } catch {
    answer = undefined
  }
  const registered = here !== undefined && entries(text).some(e => samePath(e.path, here.dir))
  const shown = tourText(answer, mod, at, registered)
  // Also given to Claude, so it can answer questions about the tour.
  return { text: shown, context: [`The person ran /minuit tour. Minuit's companion mod answered:\n${shown}`] }
}

type Health = {
  config_error?: string | null
  projects?: Record<string, unknown>
  not_watched?: Record<string, string> // registered, but Minuit can't read them: why, by slug
}

// Ask the running Minuit until it shows the change, or say why it did not.
async function reloaded($: EngineInterface, at: number, label: string, wantPresent: boolean): Promise<string> {
  const key = slug(label)
  let last: Health | undefined
  for (let tries = RELOAD_WAIT_MS / RELOAD_POLL_MS; ; tries--) {
    last = await healthz($, at)
    if (last !== undefined) {
      const why = last.not_watched?.[key]
      if (wantPresent && why !== undefined) return `Minuit can't watch it: ${why}`
      const present = last.projects !== undefined && key in last.projects
      if (present === wantPresent && !last.config_error) {
        return wantPresent ? `Minuit is watching it now: http://127.0.0.1:${at}/` : 'Minuit has stopped watching it.'
      }
    }
    if (tries <= 0) break
    await $.clock.sleep(RELOAD_POLL_MS)
  }
  if (last === undefined) return `Minuit is not answering on port ${at}; it will pick this up when it next starts.`
  if (last.config_error) return `Minuit did not apply it: ${last.config_error}`
  return 'Minuit has not picked it up yet. A Minuit started before this version reads the file only at startup: restart it.'
}

// Where Minuit listens: MINUIT_PORT, then the config file's port, then 8765 (Minuit's own order).
export async function minuitPort($: EngineInterface): Promise<number> {
  const fromEnv = Number(await $.env.get('MINUIT_PORT'))
  if (fromEnv) return fromEnv
  const file = await configPath($)
  const text = file !== undefined && (await $.fs.exists(file).catch(() => false)) ? await $.fs.read(file).catch(() => '') : ''
  return port(text === '' ? NEW_FILE : text)
}

async function healthz($: EngineInterface, at: number): Promise<Health | undefined> {
  try {
    const answer = await $.http.fetch(`http://127.0.0.1:${at}/healthz`, { timeoutMs: 2000 })
    return answer.ok ? JSON.parse(answer.text) as Health : undefined
  } catch {
    return undefined
  }
}

// ---- /minuit roadmap: the roadmap record (docs/design.md, Roadmap record) ---------
// The person's own agent keeps the record; this command only hands it the agreed
// rules. Nothing is offered or inferred unasked, and nothing is created in beads.

async function roadmap($: EngineInterface, rest: string[], here: Here | undefined): Promise<string | Answer> {
  if (here === undefined) return 'This folder is not in a beads repo (no .beads/metadata.json above it), so it has no roadmap record.'
  const update = rest[0]?.toLowerCase() === 'update'
  const words = (update ? rest.slice(1) : rest).join(' ').trim()
  const folder = await minuitFolder($, 'roadmaps')
  if (folder === undefined) return 'Cannot find your home folder (USERPROFILE), so cannot find Minuit\'s folder.'
  const file = `${folder}/${here.id}.toml`
  const exists = await $.fs.exists(file)
  const text = exists || update
    ? `Asked Claude to re-check the roadmap record against its sources: ${file}`
    : `Asked Claude to collect this project's stated milestones into a roadmap record: ${file}`
  const prompt = roadmapPrompt(here, file, exists, update, words)
  // Not from inside command.run: that would wait on the turn the hook holds. Once
  // the command's answer is shown, the prompt starts a turn of its own.
  void (async () => {
    await $.clock.sleep(50)
    await $.prompt.submit({ text: prompt })
  })().catch(error => $.ui.log(`minuit-companion: roadmap prompt not sent: ${String(error)}`))
  return text
}

export function roadmapPrompt(here: Here, file: string, exists: boolean, update: boolean, words: string): string {
  const asked = words === '' ? '(nothing more)' : JSON.stringify(words)
  const lines = [
    `Minuit roadmap record for the beads project in ${here.dir} (project id ${here.id}).`,
    exists
      ? `A record already exists at ${file}. Read it first and re-check it${update ? '' : ' (this is an update)'}.`
      : `Write a new record at ${file} (create the folder if needed). It is not in the repo, and only Minuit reads it.`,
    '',
    'Rules (agreed with the person; follow them exactly):',
    '- Record STATED milestones only: plans written down somewhere (a roadmap or plan document, milestone lists in design docs, beads epics) or things the person told you. Give each a `source`: a file and section, an epic id, or "told me on YYYY-MM-DD".',
    `- Infer milestones only if the person's own words for this command ask you to. Their words: ${asked}. If they do, infer only from evidence (a cluster of issues, a run of commits), show each inferred milestone to the person with its reason, and add it only after they say yes to that one. Mark it known = "inferred" with a one-line \`reason\`.`,
    '- Create nothing: no issues, epics or features in beads, and no files other than the record. Run bd only to read (for example bd list --type epic --all --json, bd show <id>).',
    '- Do not suggest, offer or nudge the person to keep or extend a roadmap.',
    '- Keep the plan\'s own order. status is planned, active or done as the source states it; a milestone with a beads epic gets epic = "<id>". Do not copy beads\' state over the source: Minuit shows the epic\'s real progress and flags any disagreement itself.',
    '- target only when the source states a date. note: one short line, or none.',
  ]
  if (exists || update) {
    lines.push(
      '- Re-check every stated source: update titles, statuses and epics; drop a stated milestone its source no longer lists, and say so.',
      '- Add no new inferred milestones unless the person\'s words above ask for it. Keep the inferred ones already there; if the evidence for one is gone, set evidence_gone to a short line and tell the person, but delete it only if they say so.',
      '- An inferred milestone that has since been written into a plan, or got its epic, becomes stated: set known = "stated" and its source.',
    )
  }
  lines.push(
    '',
    'Format (TOML):',
    '  # Roadmap record, kept by your agent with /minuit roadmap. Minuit only reads it.',
    '  project = "<project name>"',
    '  updated = YYYY-MM-DD   # today',
    '',
    '  [[milestone]]',
    '  title = "..."',
    '  status = "planned"     # planned, active or done',
    '  known = "stated"       # stated or inferred',
    '  source = "..."         # stated: where it is written down',
    '  epic = "<issue id>"    # optional',
    '  note = "..."           # optional, one line',
    '  target = YYYY-MM-DD    # optional, only when the source states one',
    '  # inferred only: reason = "...", and evidence_gone = "..." when an update finds it gone',
    '',
    'Write the whole file, then tell the person in a few lines what you recorded and from where, and anything you left out. Minuit shows it on the project\'s card by itself.',
  )
  return lines.join('\n')
}

// Minuit's own folder for `name` (heartbeats, roadmaps): MINUIT_HOME\<name>, else
// %USERPROFILE%\.minuit\<name> (registry.py, default_home).
async function minuitFolder($: EngineInterface, name: string): Promise<string | undefined> {
  const home = (await $.env.get('MINUIT_HOME'))?.trim()
  if (home) return `${home.replace(/\\/g, '/').replace(/\/+$/, '')}/${name}`
  const user = (await $.env.get('USERPROFILE')) ?? (await $.env.get('HOME'))
  return user ? `${user.replace(/\\/g, '/').replace(/\/+$/, '')}/.minuit/${name}` : undefined
}

// The file Minuit reads: MINUIT_CONFIG, else MINUIT_HOME\config.toml, else
// %USERPROFILE%\.minuit\config.toml (registry.py, default_config_path).
async function configPath($: EngineInterface): Promise<string | undefined> {
  const explicit = await $.env.get('MINUIT_CONFIG')
  if (explicit) return explicit.replace(/\\/g, '/')
  const home = await $.env.get('MINUIT_HOME')
  if (home) return `${home.replace(/\\/g, '/').replace(/\/+$/, '')}/config.toml`
  const user = (await $.env.get('USERPROFILE')) ?? (await $.env.get('HOME'))
  return user ? `${user.replace(/\\/g, '/').replace(/\/+$/, '')}/.minuit/config.toml` : undefined
}
