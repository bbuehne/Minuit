// The status line's words for Minuit's numbers (the companion mod's statusLine option).

// What Minuit's /api/status says about one project (src/minuit/views.py, status_line).
export type ProjectStatus = {
  project_id?: string
  name?: string
  stale?: boolean
  in_progress?: number
  quiet?: number
  blocked_in_progress?: number
  milestone?: { id: string; title: string; closed: number; total: number } | null
}

export function minuitText(s: ProjectStatus): string {
  const parts: string[] = []
  const m = s.milestone
  if (m) parts.push(`${shortMilestone(m)} ${m.closed}/${m.total}`)
  parts.push(`${s.in_progress ?? 0} in progress`)
  if (s.quiet) parts.push(`${s.quiet} quiet`)
  if (s.blocked_in_progress) parts.push(`${s.blocked_in_progress} blocked`)
  if (s.stale) parts.push('not updating')
  return `${s.name ?? 'this repo'} ${parts.join(', ')}`
}

// "M4 Dependency explorer" shows as M4; other titles show as the epic's id.
function shortMilestone(m: { id: string; title: string }): string {
  const first = m.title.trim().split(/\s+/)[0] ?? ''
  return /^[A-Z]{1,3}\d+(\.\d+)?$/.test(first) ? first : m.id
}
