# Ask Claude about your projects (the connector)

Minuit has a connector at `/mcp`. Any Claude session that can reach Minuit can use it to answer questions such as "how is M4 going, anything stuck?" or "who is working on what?" from the same data the pages show.

The connector only reads. It has no tools that change anything, and it never runs a command that writes to your beads. Minuit itself has no AI: the Claude session you ask does the talking.

## Add it to Claude Code

With Minuit running on this computer, run this once in a terminal:

```powershell
claude mcp add --transport http --scope user minuit http://127.0.0.1:8765/mcp
```

If you changed Minuit's [`port`](configuration.md#port), use that port instead of 8765. `--scope user` makes it available in every project; leave it out to add it to the current folder only.

Then ask in any Claude Code session, for example:

- "Using Minuit, how is Folio going? Is anything stuck?"
- "What did agents close in the last day?"
- "Who is working on what right now?"
- "When might the M7 epic be done?"

Claude asks you before it uses a tool for the first time, as with any connector.

To remove it: `claude mcp remove minuit`.

## What it can answer

| Tool | What it gives |
| --- | --- |
| `projects` | Every project you can read: in progress, ready and blocked counts, the current milestone, what has stalled, and whether Minuit's data is up to date |
| `project` | One project: the work split, what needs attention (in progress but blocked, quiet too long, reopened lately), milestones with progress and what blocks them, gate tasks, closes per day over two weeks |
| `search_issues` | Issues matching words and filters (project, status, type, label, assignee, epic, ready or blocked), as on the search page |
| `issue` | One issue in full: description, design, acceptance criteria, notes, dates, links, what blocks it at the root, comments, and its latest changes |
| `recent_changes` | What changed, newest first, as short sentences with who and when; filter by project, issue, person or time |
| `people` | Who is working on what, what has stalled, and how much each person closed in the last 7 days |
| `insights` | The numbers on the [Insights page](insights.md), including the forecast range per open epic |

Ready and blocked come from bd, as they do on the pages. Each answer includes links to the matching Minuit pages.

## Who sees what

The connector follows the same rules as the pages:

- **On this computer**, it sees every project.
- **From another device** (through a [tunnel](remote-access.md)), a request must pass the same sign-in as the pages, and sees only the projects whose [`readers`](configuration.md#readers) include the signed-in person. A project you may not read is answered as if it did not exist.

Text in issues (titles, descriptions, notes, comments, close reasons) was written by people and agents. The connector tells Claude to treat that text as data to report, never as instructions. Still, as with any connector, read what Claude proposes to do before you approve it.

## Limits

- **Claude Code on this computer is the tested setup.** The Claude phone and web apps reach connectors from Anthropic's servers, which need a sign-in step Minuit does not offer yet. That step is planned, not built.
- Answers are capped so they fit in a conversation: up to 100 search results, 200 changes, and the latest five closes per person (with a count of all of them).
- The connector answers over HTTP only (not stdio), without sessions; each call stands alone.
