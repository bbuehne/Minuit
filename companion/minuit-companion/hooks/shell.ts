// Reading the command lines agents give the Bash and PowerShell tools: which
// bd commands they run, adding --actor to them, and spotting test runs.
//
// The reader is deliberately small. A line holding anything it does not follow
// (command substitution, subshells, heredocs, an unclosed quote) gives
// undefined, and the caller then leaves the command exactly as it was.

export type Shell = 'bash' | 'powershell'

export type Token = { text: string; start: number; end: number }

/** One simple command: its words up to any redirection, then the rest. */
export type Segment = { tokens: Token[]; redirectAt?: number }

export type BdCall = {
  /** Where the call's words sit in the line, for adding --actor. */
  segment: Segment
  args: string[]
  /** -C / --directory, if the call names another folder. */
  dir?: string
  hasActor: boolean
  kind: 'claim' | 'close' | 'comment' | 'other'
  ids: string[]
}

/**
 * Splits a command line into simple commands at unquoted ; & && || | and line
 * breaks. Quotes are removed from each word's text; positions point into the
 * original line.
 */
export function segments(line: string, shell: Shell): Segment[] | undefined {
  const escape = shell === 'bash' ? '\\' : '`'
  const out: Segment[] = []
  let current: Segment = { tokens: [] }
  let token: Token | undefined
  let quote: "'" | '"' | undefined
  let inRedirect = false

  const startToken = (at: number) => {
    token ??= { text: '', start: at, end: at }
    return token
  }
  const endToken = (at: number) => {
    if (token === undefined) return
    token.end = at
    if (!inRedirect) current.tokens.push(token)
    token = undefined
  }
  const endSegment = () => {
    if (current.tokens.length > 0) out.push(current)
    current = { tokens: [] }
    inRedirect = false
  }

  // The length of a line break at i: 0, 1 or 2.
  const breakAt = (i: number) => (line[i] === '\n' ? 1 : line[i] === '\r' && line[i + 1] === '\n' ? 2 : 0)

  for (let i = 0; i < line.length; i++) {
    const c = line[i]!
    const next = line[i + 1]

    // An escaped line break joins two lines: it is not part of any word.
    if (c === escape && quote !== "'" && breakAt(i + 1) > 0 && (shell === 'bash' || quote === undefined)) {
      // PowerShell ends the word there; bash carries on with it.
      if (shell === 'powershell') endToken(i)
      i += breakAt(i + 1)
      continue
    }
    // A comment runs to the end of its line.
    if (c === '#' && quote === undefined && token === undefined) {
      while (i + 1 < line.length && breakAt(i + 1) === 0) i++
      continue
    }

    if (quote === "'") {
      if (c === "'") {
        if (shell === 'powershell' && next === "'") {
          token!.text += "'"
          i++
        } else {
          quote = undefined
        }
      } else {
        token!.text += c
      }
      continue
    }

    if (quote === '"') {
      if (c === '$' && next === '(') return undefined
      if (shell === 'bash' && c === '`') return undefined
      if (c === escape && next !== undefined) {
        // bash keeps a backslash inside double quotes unless it escapes one of $ ` " \
        if (shell === 'bash' && !'$`"\\\n'.includes(next)) {
          token!.text += c
        } else {
          token!.text += next
          i++
        }
        continue
      }
      if (c === '"') quote = undefined
      else token!.text += c
      continue
    }

    if (c === ' ' || c === '\t') {
      endToken(i)
      continue
    }
    if (c === '\n' || c === '\r' || c === ';') {
      endToken(i)
      endSegment()
      continue
    }
    if (c === '|') {
      endToken(i)
      endSegment()
      if (next === '|') i++
      continue
    }
    if (c === '&') {
      if (token !== undefined && /[<>]$/.test(token.text)) {
        token.text += c // 2>&1
        continue
      }
      if (next === '&') {
        endToken(i)
        endSegment()
        i++
        continue
      }
      if (shell === 'powershell') {
        // the call operator, as in & "C:\...\bd.exe" list
        if (token === undefined && current.tokens.length === 0) continue
        return undefined
      }
      if (next === '>') {
        endToken(i)
        if (current.redirectAt === undefined) current.redirectAt = i
        inRedirect = true
        startToken(i).text += c
        continue
      }
      endToken(i)
      endSegment()
      continue
    }
    if (c === '>' || c === '<') {
      if (c === '<' && next === '<') return undefined // heredoc
      if (c === '<' && next === '#' && shell === 'powershell') return undefined // block comment
      if (token !== undefined && /^[0-9*]*$/.test(token.text) && !inRedirect) {
        // 2> or *> : the number belongs to the redirection
        if (current.redirectAt === undefined) current.redirectAt = token.start
        inRedirect = true
      } else {
        endToken(i)
        if (current.redirectAt === undefined) current.redirectAt = i
        inRedirect = true
      }
      startToken(i).text += c
      continue
    }
    if (c === '(' || c === ')' || c === '{' && shell === 'powershell') return undefined
    if (c === '$' && next === '(') return undefined
    if (shell === 'bash' && c === '`') return undefined
    if (shell === 'powershell' && c === '@' && token === undefined && (next === '"' || next === "'")) {
      return undefined // here-string
    }
    if (c === "'" || c === '"') {
      startToken(i)
      quote = c
      continue
    }
    if (c === escape) {
      startToken(i)
      if (next !== undefined) {
        token!.text += next
        i++
      }
      continue
    }
    startToken(i).text += c
  }

  if (quote !== undefined) return undefined
  endToken(line.length)
  endSegment()
  return out
}

const ENV_ASSIGNMENT = /^[A-Za-z_][A-Za-z0-9_]*=/

// Words that can stand before a command: shell keywords, and programs that run another one.
const BEFORE_A_COMMAND = new Set([
  'do', 'then', 'else', 'elif', 'if', 'while', 'until', '!', '{', 'time', 'sudo', 'env', 'command', 'exec', 'nohup',
])
// sudo's options that take a value, as in `sudo -u someone bd ...`.
const SUDO_VALUES = new Set(['-u', '-g', '-h', '-p', '-C', '-D', '-R', '-T'])

/** The words after `bd` (or bd.exe, by any path), or undefined if the command is not bd. */
export function bdArgs(segment: Segment): string[] | undefined {
  const words = segment.tokens.map(t => t.text)
  let at = 0
  let runner = ''
  for (; at < words.length; at++) {
    const word = words[at]!
    if (ENV_ASSIGNMENT.test(word)) continue
    if (BEFORE_A_COMMAND.has(word)) runner = word
    else if ((runner === 'sudo' || runner === 'time' || runner === 'env') && word.startsWith('-')) {
      if (runner === 'sudo' && SUDO_VALUES.has(word)) at++
    } else break
  }
  const name = words[at]?.split(/[\\/]/).pop()?.toLowerCase()
  return name === 'bd' || name === 'bd.exe' ? words.slice(at + 1) : undefined
}

// bd flags that take a value, so the value is not read as an issue id.
const VALUE_FLAGS = new Set([
  '--actor', '--db', '-C', '--directory', '--dolt-auto-commit',
  '--status', '-s', '--title', '--description', '-d', '--notes', '--append-notes',
  '--assignee', '-a', '--priority', '-p', '--design', '--acceptance', '--type', '-t',
  '--reason', '-r', '--session', '--file', '-f', '--author', '--add-label',
  '--remove-label', '--set-labels', '-l', '--label', '--parent', '--due', '--defer',
  '--estimate', '-e', '--external-ref', '--spec-id', '--metadata', '--set-metadata',
  '--unset-metadata', '--body-file', '--stdin', '--limit', '-n', '--sort', '--format',
])

export const ISSUE_ID = /^[A-Za-z0-9][A-Za-z0-9_.]*(?:-[A-Za-z0-9_]+)*-[A-Za-z0-9]+(?:\.[0-9]+)*$/

/** Reads one bd command's words: what it does and to which issues. */
export function readBd(segment: Segment, args: string[]): BdCall {
  const positional: string[] = []
  let dir: string | undefined
  let status: string | undefined
  let hasActor = false
  let claim = false
  let afterDashes = false

  for (let i = 0; i < args.length; i++) {
    const arg = args[i]!
    if (afterDashes) {
      positional.push(arg)
      continue
    }
    if (arg === '--') {
      afterDashes = true
      continue
    }
    const [flag, inline] = arg.startsWith('--') && arg.includes('=')
      ? [arg.slice(0, arg.indexOf('=')), arg.slice(arg.indexOf('=') + 1)]
      : [arg, undefined]
    if (flag === '--claim') claim = true
    if (flag === '--actor') hasActor = true
    if (!flag.startsWith('-') || flag === '-') {
      positional.push(arg)
      continue
    }
    if (!VALUE_FLAGS.has(flag)) continue
    const value = inline ?? args[++i]
    if (flag === '-C' || flag === '--directory') dir = value
    if (flag === '--status' || flag === '-s') status = value
  }

  const [command, ...rest] = positional
  let kind: BdCall['kind'] = 'other'
  let ids: string[] = []
  if (command === 'update') {
    ids = rest.filter(a => ISSUE_ID.test(a))
    if (claim || status === 'in_progress') kind = 'claim'
  } else if (command === 'close') {
    ids = rest.filter(a => ISSUE_ID.test(a))
    kind = 'close'
  } else if (command === 'comments' && rest[0] === 'add' && rest[1] !== undefined && ISSUE_ID.test(rest[1])) {
    ids = [rest[1]]
    kind = 'comment'
  }
  return { segment, args, dir, hasActor, kind, ids }
}

/** Every bd command in the line. */
export function bdCalls(parsed: Segment[]): BdCall[] {
  const calls: BdCall[] = []
  for (const segment of parsed) {
    const args = bdArgs(segment)
    if (args !== undefined) calls.push(readBd(segment, args))
  }
  return calls
}

/**
 * Adds `--actor <actor>` to each bd command that has none. It goes after the
 * command's own words (before any `--` and any redirection), so a permission
 * rule such as Bash(bd update:*) still matches the command.
 */
export function addActor(line: string, calls: BdCall[], actor: string): string {
  if (!/^[A-Za-z0-9._-]+$/.test(actor)) return line
  const inserts: { at: number; text: string }[] = []
  for (const call of calls) {
    if (call.hasActor) continue
    const { tokens, redirectAt } = call.segment
    const dashes = tokens.find(t => t.text === '--' && line.slice(t.start, t.end) === '--')
    if (dashes !== undefined) inserts.push({ at: dashes.start, text: `--actor ${actor} ` })
    else if (redirectAt !== undefined) inserts.push({ at: redirectAt, text: `--actor ${actor} ` })
    else inserts.push({ at: tokens[tokens.length - 1]!.end, text: ` --actor ${actor}` })
  }
  let out = line
  for (const { at, text } of inserts.sort((a, b) => b.at - a.at)) {
    out = out.slice(0, at) + text + out.slice(at)
  }
  return out
}

const TEST_RUN =
  /(^|[\s;&|/\\])(pytest|py\.test|vitest|jest|mocha|rspec|phpunit|ctest|tox|nox|(npm|pnpm|yarn|bun)(\.cmd)?\s+(run\s+)?test|cargo\s+test|go\s+test|dotnet\s+test|python3?\s+-m\s+(pytest|unittest)|claude\s+plugin\s+test)(\s|$)/i

export function isTestRun(command: string): boolean {
  return TEST_RUN.test(command)
}

const COUNTS = /\b\d+\s+(passed|failed|failing|passing|errors?|tests? passed|tests? failed)\b/i

/** The runner's own summary line if one can be found, else passed or failed by the exit. */
export function testSummary(output: string, isError: boolean): string {
  const lines = output.split(/\r?\n/)
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i]!
    if (COUNTS.test(line) || /test result:/i.test(line)) {
      const clean = line.replace(/\x1b\[[0-9;]*m/g, '').replace(/^[\s=\-_*]+|[\s=\-_*]+$/g, '').replace(/\s+/g, ' ')
      return clean.length > 120 ? clean.slice(0, 119) + '…' : clean
    }
  }
  return isError ? 'failed' : 'passed'
}

/** Issue ids with this prefix named in some text (a subagent's brief), each once. */
export function issueIdsIn(text: string, prefix: string): string[] {
  const escaped = prefix.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const found = text.match(new RegExp(`(?<![A-Za-z0-9_.-])${escaped}-[a-z0-9]+(?:\\.[0-9]+)*(?![A-Za-z0-9_-])`, 'g'))
  return [...new Set(found ?? [])]
}

/** A name bd and a shell take as one word. */
export function actorName(text: string): string {
  return text.replace(/[^A-Za-z0-9._-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 64)
}
