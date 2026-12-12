# Project insights

Each project has an **Insights** page: how the project grows and how work gets done over time. Open a project from the overview, then **Insights** next to Board. The address is `/p/<project>/insights`.

The page only reads, like the rest of Minuit. It needs no setup; one setting, [`dismissed_label`](configuration.md#dismissed_label), is optional.

## Choosing the time range

Pick **4 weeks**, **3 months** or **All** at the top. All is the default. With a shorter range, running totals still include everything before it, so the lines start where the project already was.

The charts count **by day** when the range covers six weeks or less (always for 4 weeks, and for All while the project is younger than six weeks), and **by week** otherwise. Agents can close dozens of issues a day, so a young project needs days to show any shape. Days and weeks are in UTC; weeks start on Monday.

## What each part shows

### Opened vs resolved and dismissed

Running totals per day or week: how many issues were opened, resolved and dismissed so far. The gap between the opened line and the others is the open work. A second chart shows each day or week on its own: issues opened (left bar), and issues closed (right bar, dismissed stacked on resolved). Hover over a day or week to see its numbers, or open the table under the chart.

**Resolved** is every close that isn't dismissed. **Dismissed** counts only what bd records as dropped work:

- an issue in a custom status of bd's done category, such as `wontfix` (added with `bd config set status.custom "wontfix:done"`)
- an issue closed with `bd supersede`
- a close carrying your project's [`dismissed_label`](configuration.md#dismissed_label), if you set one

Minuit never reads the words of a close reason to decide this. A close whose reason says "duplicate" counts as resolved unless one of the signals above is there too.

### How fast work gets done

- **Resolved on a typical day (or week):** the median number of issues resolved per day or week in the range, with the best one and the current one so far.
- **Cycle time:** from when an issue was started to when it was closed. **Lead time:** from when it was created to when it was closed. Both show the typical (median) time and the slow end (90th percentile), over the issues resolved in the range. Issues never marked in progress count for lead time only.
- **Reopened:** how many closes were later reopened.
- **Blocked:** how often issues were blocked and for how long, and how many are blocked now.

### How old the open work is

The open issues by age (under a day, a week, a month, three months, or older), how old they typically are, and the five oldest.

### Mix by type

Issues opened each day or week by type (bug, feature, task and so on). The four most common types get their own color; the rest are grouped as "other". A growing share of bugs can be an early warning.

### Added after work began

For each epic, how many child issues it had when work started (the moment its first child was started) and how many were added after that. Added work is split where bd records why: issues linked with `discovered-from` or `caused-by` count as **found while working**, the rest as **other added**.

This says how much an epic grew, not whether that was a problem. Work added after the start is often the task turning out bigger than it looked, which dates alone can't tell apart from new scope.

### Forecast for open epics

When the rest of each open epic might be done, at the epic's own daily pace over its recent days (up to four weeks, not counting today): **earliest** at a good day's pace (the upper quartile), **typical** at its average day, **latest** at a slow day's (the lower quartile). If a quarter of those days closed nothing, there is no latest date. An epic with less than a week of history, or with nothing closed in its recent days, shows no forecast. It is an estimate, not a promise.

## Where the numbers come from

- Opened, resolved, dismissed, throughput, cycle and lead time, backlog age, type mix, added after work began and the forecast come from dates bd keeps on every issue (created, started, closed). They cover the project's whole history, including before Minuit was watching it.
- **Deferrals per day or week, reopens and blocked time** come from Minuit's own change log, so they start when that log does. The page says from which date. Earlier ones can't be recovered.
- An issue in a custom done status has no closed date in bd. Minuit takes its date from the change log, or else from when the issue was last updated.

## Limits

- Only direct children of an epic count toward its numbers.
- A long history makes a long table; the charts label at most eight days or weeks along the bottom.
