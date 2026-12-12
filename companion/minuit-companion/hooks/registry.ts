// Reading and editing Minuit's project registry (config.toml) as text.
//
// Only [[project]] tables are touched: a new one is appended at the end, and
// unregistering removes one table from its header to the line before the next
// table header. Everything else in the file (comments, port, [access], other
// projects) is left byte for byte, so a hand-edited file stays as it was.
// Minuit validates the result when it reloads the file; these functions do the
// checks a person would want before that (already registered, name taken).

export type Entry = {
  path: string // as written
  name?: string
  start: number // index of the [[project]] header line
  end: number // index of the first line after the table
}

const HEADER = /^\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(#.*)?$/

// TOML strings as Minuit's config uses them: basic ("...") or literal ('...').
function stringValue(line: string, key: string): string | undefined {
  const m = new RegExp(`^\\s*${key}\\s*=\\s*(?:"((?:[^"\\\\]|\\\\.)*)"|'([^']*)')\\s*(#.*)?$`).exec(line)
  if (m === null) return undefined
  if (m[2] !== undefined) return m[2]
  try {
    return JSON.parse(`"${m[1]}"`) as string
  } catch {
    return m[1]
  }
}

export function entries(text: string): Entry[] {
  const lines = text.split('\n')
  const found: Entry[] = []
  let current: Entry | undefined
  lines.forEach((line, i) => {
    const header = HEADER.exec(line)
    if (header !== null) {
      if (current !== undefined) {
        current.end = i
        found.push(current)
        current = undefined
      }
      if (/^\s*\[\[\s*project\s*\]\]/.test(line)) current = { path: '', start: i, end: lines.length }
      return
    }
    if (current === undefined) return
    const path = stringValue(line, 'path')
    if (path !== undefined) current.path = path
    const name = stringValue(line, 'name')
    if (name !== undefined) current.name = name
  })
  if (current !== undefined) found.push(current)
  return found
}

// The same slug Minuit uses for routes (registry.py, Project.slug).
export function slug(name: string): string {
  return [...name.toLowerCase()].map(c => (/[\p{L}\p{N}_-]/u.test(c) ? c : '-')).join('')
}

export function folderName(path: string): string {
  return path.replace(/[\\/]+$/, '').split(/[\\/]/).pop() ?? path
}

// Windows paths compare without regard to case or slash direction.
export function samePath(a: string, b: string): boolean {
  const norm = (p: string) => p.replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase()
  return norm(a) === norm(b)
}

export function displayName(e: Entry): string {
  return e.name !== undefined && e.name !== '' ? e.name : folderName(e.path)
}

export type AddResult = { text: string } | { already: Entry } | { nameTaken: Entry }

export function addProject(text: string, path: string, name?: string): AddResult {
  const all = entries(text)
  const already = all.find(e => samePath(e.path, path))
  if (already !== undefined) return { already }
  const wanted = slug(name ?? folderName(path))
  const nameTaken = all.find(e => slug(displayName(e)) === wanted)
  if (nameTaken !== undefined) return { nameTaken }

  const block = ['[[project]]', `path = ${JSON.stringify(path.replace(/\\/g, '/'))}`]
  if (name !== undefined) block.push(`name = ${JSON.stringify(name)}`)
  let head = text
  if (head !== '' && !head.endsWith('\n')) head += '\n'
  if (head !== '' && !head.endsWith('\n\n')) head += '\n'
  return { text: head + block.join('\n') + '\n' }
}

export function removeProject(text: string, path: string): { text: string; removed: Entry } | undefined {
  const removed = entries(text).find(e => samePath(e.path, path))
  if (removed === undefined) return undefined
  const lines = text.split('\n')
  const comment = (i: number) => /^\s*#/.test(lines[i] ?? '')
  // Comment lines right above a table header describe that table: the removed
  // table's go with it, and the next table's stay.
  let start = removed.start
  while (start > 0 && comment(start - 1)) start--
  let end = removed.end
  while (end > removed.start + 1 && comment(end - 1)) end--
  const kept = [...lines.slice(0, start), ...lines.slice(end)]
  // Where the two sides meet, two blank lines become one.
  if (start > 0 && /^\s*$/.test(kept[start - 1] ?? '') && /^\s*$/.test(kept[start] ?? 'x')) kept.splice(start, 1)
  return { text: kept.join('\n'), removed }
}

export function port(text: string): number {
  for (const line of text.split('\n')) {
    if (HEADER.test(line)) break // top-level keys come before the first table
    const m = /^\s*port\s*=\s*(\d+)\s*(#.*)?$/.exec(line)
    if (m !== null) return Number(m[1])
  }
  return 8765
}

export const NEW_FILE = `# Minuit's project registry. Each [[project]] is a beads repo to watch.
# Minuit reloads this file by itself when it changes. See docs/design.md in the Minuit repo.

port = 8765
`
