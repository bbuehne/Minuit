"""The roadmap record: milestones a person's own agent keeps for a project, shown on
the project card next to the epics beads has (docs/design.md, Roadmap record).

The record is optional and lives in Minuit's folder, never the repo:
<MINUIT_HOME or ~/.minuit>/roadmaps/<beads project_id>.toml, named like the
heartbeat files so a checkout and a mirror of one project share it. The companion
mod's /minuit roadmap has the person's agent write it; Minuit only reads it, and
never infers anything. Its text is agent-written (untrusted): clipped here, escaped
by the templates.
"""

from __future__ import annotations

import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any

from minuit.model import Graph

STATUSES = ("planned", "active", "done")
KNOWN = ("stated", "inferred")
TITLE_LIMIT = 200
TEXT_LIMIT = 500
MILESTONE_LIMIT = 100
FILE_LIMIT = 256 * 1024


@dataclass(frozen=True)
class Milestone:
    title: str
    status: str
    known: str
    epic: str | None = None
    note: str | None = None
    target: str | None = None
    source: str | None = None
    reason: str | None = None
    evidence_gone: str | None = None


@dataclass(frozen=True)
class Roadmap:
    """What the record says, or why it can't be read (`error`)."""

    milestones: tuple[Milestone, ...] = ()
    updated: str | None = None
    error: str | None = None
    problems: tuple[str, ...] = field(default=())  # milestones left out, and why


def roadmap_path(folder: Path, project_id: str) -> Path | None:
    if not project_id or any(c in project_id for c in "/\\:") or project_id.startswith("."):
        return None
    return folder / f"{project_id}.toml"


def _clip(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    if not text:
        return None
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _date(value: Any) -> str | None:
    """A TOML date or datetime, or text in ISO form, as YYYY-MM-DD; else None."""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value.strip()[:10]).isoformat()
        except ValueError:
            return None
    return None


def parse(text: str) -> Roadmap:
    try:
        data = tomllib.loads(text)
    except (tomllib.TOMLDecodeError, RecursionError) as exc:
        return Roadmap(error=f"not valid TOML: {exc}")
    raw = data.get("milestone", [])
    if not isinstance(raw, list):
        return Roadmap(error="use [[milestone]] tables for milestones")
    milestones: list[Milestone] = []
    problems: list[str] = []
    for n, entry in enumerate(raw[:MILESTONE_LIMIT], start=1):
        if not isinstance(entry, Mapping):
            problems.append(f"milestone #{n} is not a table")
            continue
        title = _clip(entry.get("title"), TITLE_LIMIT)
        status = str(entry.get("status", "")).strip().lower()
        known = str(entry.get("known", "")).strip().lower()
        if title is None:
            problems.append(f"milestone #{n} has no title")
            continue
        if status not in STATUSES:
            problems.append(f"milestone #{n} ({title}): status must be planned, active or done")
            continue
        if known not in KNOWN:
            problems.append(f"milestone #{n} ({title}): known must be stated or inferred")
            continue
        epic = _clip(entry.get("epic"), 100)
        milestones.append(Milestone(
            title=title, status=status, known=known,
            epic=epic.split()[0] if epic else None,
            note=_clip(entry.get("note"), TEXT_LIMIT),
            target=_date(entry.get("target")),
            source=_clip(entry.get("source"), TEXT_LIMIT),
            reason=_clip(entry.get("reason"), TEXT_LIMIT),
            evidence_gone=_clip(entry.get("evidence_gone"), TEXT_LIMIT),
        ))
    if len(raw) > MILESTONE_LIMIT:
        problems.append(f"only the first {MILESTONE_LIMIT} milestones are shown")
    return Roadmap(milestones=tuple(milestones), updated=_date(data.get("updated")), problems=tuple(problems))


def load(path: Path | None) -> Roadmap | None:
    """The record at `path`, or None when there is none (the card shows epics only)."""
    if path is None:
        return None
    try:
        size = path.stat().st_size
        if size > FILE_LIMIT:
            return Roadmap(error=f"the file is {size // 1024} KB; Minuit reads records up to {FILE_LIMIT // 1024} KB")
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        return Roadmap(error=f"cannot read it: {exc}")
    return parse(text)


def view(roadmap: Roadmap | None, graph: Graph | None, epics: list[dict]) -> dict | None:
    """What the card shows: recorded milestones in the record's order, each with its
    linked epic's real progress, then the open epics the record doesn't name. Where
    the record and beads disagree, both are shown with a warning; beads is never
    overridden. `epics` are the dashboard's epic dicts (views.milestone_list)."""
    if roadmap is None:
        return None
    by_id = {e["id"]: e for e in epics}
    linked: set[str] = set()
    rows = []
    for m in roadmap.milestones:
        epic = by_id.get(m.epic) if m.epic else None
        warnings = []
        if m.epic and epic is None:
            in_beads = graph is not None and m.epic in graph.issues
            warnings.append(f"{m.epic} isn't an epic in beads" if not in_beads else f"{m.epic} isn't an epic")
        if epic is not None:
            linked.add(epic["id"])
            open_work = epic["children_total"] - epic["children_closed"]
            if m.status == "done" and (not epic["closed"] or open_work):
                left = f"{open_work} of {epic['children_total']} still open" if open_work else "the epic is still open"
                warnings.append(f"The roadmap says done; in beads {left}.")
            if m.status != "done" and epic["closed"]:
                warnings.append(f"The roadmap says {m.status}; in beads the epic is closed.")
        if m.evidence_gone:
            warnings.append(f"The evidence for this inferred milestone is gone: {m.evidence_gone}")
        rows.append({"m": m, "epic": epic, "warnings": warnings})
    others = [e for e in epics if e["id"] not in linked and not e["closed"]]
    return {"rows": rows, "others": others, "updated": roadmap.updated,
            "error": roadmap.error, "problems": list(roadmap.problems)}
