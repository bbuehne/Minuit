// /minuit: add the beads repo you are in to Minuit's project list, take it
// out, or list what Minuit watches. It edits Minuit's config.toml (never
// beads), then asks the running Minuit whether it picked the change up.

import type { EngineInterface } from 'claude-code'
import {
  NEW_FILE, addProject, displayName, entries, folderName, port, removeProject, samePath, slug,
} from './registry'

export type Here = { id: string; dir: string; doltMode?: unknown }

const USAGE = 'Usage: /minuit register [name] | /minuit unregister | /minuit list'
const RELOAD_WAIT_MS = 8000 // Minuit checks the file every 2 s, then starts the project
const RELOAD_POLL_MS = 500

export async function minuitCommand($: EngineInterface, args: string, here: Here | undefined): Promise<string> {
  const [verb = 'list', ...rest] = args.trim().split(/\s+/).filter(Boolean)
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
  return lines.join('\n')
}

type Health = { config_error?: string | null; projects?: Record<string, unknown> }

// Ask the running Minuit until it shows the change, or say why it did not.
async function reloaded($: EngineInterface, at: number, label: string, wantPresent: boolean): Promise<string> {
  const key = slug(label)
  let last: Health | undefined
  for (let tries = RELOAD_WAIT_MS / RELOAD_POLL_MS; ; tries--) {
    last = await healthz($, at)
    if (last !== undefined) {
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
