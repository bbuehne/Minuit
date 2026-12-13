// /minuit tour: which of Minuit's optional features this repo uses, and which
// others fit. Minuit works it out (src/minuit/tour.py, GET /api/tour) from what
// it already holds; the mod adds what only it knows (its own options) and
// writes it as text. Shown only when asked; nothing is tracked to make it.

export type TourLine = { key: string; title: string; text: string; doc: string; projects: string[] }
export type TourAnswer = {
  projects: string[]; in_use: TourLine[]; suggested: TourLine[]; available: TourLine[]; unknown: TourLine[]
}
export type ModOptions = { setActor: boolean; statusLine: boolean }

const COMPANION = 'https://github.com/bbuehne/Minuit/blob/main/companion/minuit-companion/README.md#options'

// The tour as text. `answer` is undefined when Minuit didn't answer.
export function tourText(answer: TourAnswer | undefined, mod: ModOptions, at: number, registered: boolean): string {
  const out: string[] = []
  const suggested: TourLine[] = []
  const available: TourLine[] = []
  const inUse: string[] = []
  if (answer === undefined) {
    out.push(`Minuit is not answering on port ${at}, so this covers only the companion mod. Start Minuit and run /minuit tour again for the rest.`)
  } else if (answer.projects.length === 0) {
    out.push(registered
      ? 'Minuit has this repo in its config.toml but isn\'t showing it yet (still starting, or a problem): /minuit list says more.'
      : 'Minuit doesn\'t watch this repo yet: /minuit register adds it. The tour below covers Minuit as a whole.')
  } else {
    out.push(`Minuit feature tour for ${answer.projects.join(', ')}. Worked out from what Minuit already holds; nothing new is tracked.`)
  }
  if (answer !== undefined) {
    // setActor is on: Minuit's evidence is older changes, made before it was.
    suggested.push(...answer.suggested.filter(x => !(x.key === 'actor_names' && mod.setActor)))
    available.push(...answer.available)
    inUse.push(...answer.in_use.map(x => x.title))
  }
  if (mod.setActor && !inUse.some(t => t.startsWith('One name per subagent'))) inUse.push('One name per subagent on bd changes (setActor)')
  if (mod.statusLine) inUse.push('Status line (statusLine)')
  else available.push({
    key: 'status_line', title: 'Status line (the mod\'s statusLine option)', doc: COMPANION, projects: [],
    text: 'Shows in Claude Code\'s status line which issues the conversation and its subagents are on, and Minuit\'s numbers for this project.',
  })

  if (suggested.length > 0) {
    out.push('', 'Might help:')
    for (const x of suggested) out.push(`- ${x.title}: ${x.text}`, `  ${x.doc}`)
  }
  out.push('', inUse.length > 0 ? `In use: ${inUse.join('; ')}.` : 'In use: none of the optional features yet.')
  if (available.length > 0) {
    out.push('', 'Also available:')
    for (const x of available) out.push(`- ${x.title}: ${x.text}`, `  ${x.doc}`)
  }
  if (answer !== undefined) {
    if (answer.unknown.length > 0) out.push('', `Always there: ${answer.unknown.map(x => x.title).join('; ')}.`)
    out.push('', `The same as a page: http://127.0.0.1:${at}/tour`)
  }
  return out.join('\n')
}
