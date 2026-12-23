"""The feature tour: which of Minuit's optional features are in use, and which others fit.

Asked for, never offered: the Tour page and the companion mod's `/minuit tour`
show it only when someone opens them. It records nothing new. Every "in use"
comes from what Minuit already holds: the running config, the projects' issues,
the stored changes and heartbeats, and whether a roadmap record exists.

A feature is suggested only on a clear sign in that data that it would help
(for example closed issues that already carry a `verified` label). Features with
no such sign are listed as available, and things Minuit can't see (which pages
someone opens, whether the connector is used) are said to be unknown.

Rules here follow the owner's decisions in docs/design.md: Minuit never asks
anyone to add a label, so label settings are suggested only for labels a project
already uses; and nobody is nudged to keep a roadmap, so the roadmap record is
listed as available, never suggested.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from minuit.events import HEARTBEAT
from minuit.model import Graph
from minuit.registry import NO_SIGN_IN, SERVER, Config, Project, is_loopback

DOCS = "https://github.com/bbuehne/Minuit/blob/main/"
CONFIG = DOCS + "docs/configuration.md"
COMPANION = DOCS + "companion/minuit-companion/README.md"

# Labels that already mean what a setting would show. Minuit suggests a setting only
# when a project already uses one of these; it never asks anyone to add a label.
VERIFIED_WORDS = frozenset({"verified", "reviewed", "checked", "qa-passed", "qa-ok", "approved", "accepted"})
DISMISSED_WORDS = frozenset({"wontfix", "won't-fix", "wont-fix", "duplicate", "dropped", "dismissed",
                             "invalid", "obsolete", "not-planned", "out-of-scope"})
GATE_WORDS = frozenset({"gate", "checkpoint", "milestone-gate"})
GROUP_AT = 5  # projects before groups on the overview are worth a mention
SUBAGENT_NAME = re.compile(r"^.+-[A-Za-z0-9]{6}$")  # the companion mod's "<agent type>-<short id>"
LANE_PREFIX = re.compile(r"^([A-Za-z][\w-]*:)[^:]+$")


@dataclass(frozen=True)
class ProjectFacts:
    """What Minuit already holds about one project."""
    name: str
    project: Project
    graph: Graph | None
    has_roadmap: bool = False
    actor_counts: Mapping[tuple[str, str], int] = field(default_factory=dict)  # (source, actor) -> events


@dataclass
class Line:
    key: str
    title: str
    text: str  # what Minuit sees, and for a suggestion what the feature would add
    doc: str
    projects: list[str] = field(default_factory=list)  # empty: Minuit as a whole


@dataclass
class Tour:
    in_use: list[Line] = field(default_factory=list)
    suggested: list[Line] = field(default_factory=list)
    available: list[Line] = field(default_factory=list)
    unknown: list[Line] = field(default_factory=list)

    def without(self, key: str) -> Tour:
        return Tour(*([x for x in lines if x.key != key]
                      for lines in (self.in_use, self.suggested, self.available, self.unknown)))

    def as_dict(self) -> dict:
        def lines(items: list[Line]) -> list[dict]:
            return [{"key": x.key, "title": x.title, "text": x.text, "doc": x.doc, "projects": x.projects}
                    for x in items]
        return {"in_use": lines(self.in_use), "suggested": lines(self.suggested),
                "available": lines(self.available), "unknown": lines(self.unknown)}


def _names(items: Iterable[str], limit: int = 3) -> str:
    items = sorted(items)
    shown = ", ".join(f"'{x}'" for x in items[:limit])
    return shown + (f" and {len(items) - limit} more" if len(items) > limit else "")


def _labels(graph: Graph | None, closed_only: bool = False) -> dict[str, int]:
    counts: dict[str, int] = {}
    if graph is None:
        return counts
    for issue in graph.issues.values():
        if closed_only and not issue.is_closed:
            continue
        for label in issue.labels:
            counts[label] = counts.get(label, 0) + 1
    return counts


def _matching(labels: Mapping[str, int], words: frozenset[str]) -> dict[str, int]:
    return {k: n for k, n in labels.items() if k.strip().lower() in words}


class _Collect:
    """Lines per feature, merged across projects: one line names every project it applies to."""

    def __init__(self) -> None:
        self.lines: dict[tuple[str, str], Line] = {}
        self.order: list[tuple[str, str]] = []

    def add(self, bucket: str, key: str, title: str, text: str, doc: str, project: str | None = None) -> None:
        k = (bucket, key)
        if k not in self.lines:
            self.lines[k] = Line(key, title, text, doc)
            self.order.append(k)
        line = self.lines[k]
        if project is not None and project not in line.projects:
            line.projects.append(project)

    def tour(self) -> Tour:
        t = Tour()
        for bucket, key in self.order:
            getattr(t, bucket).append(self.lines[(bucket, key)])
        # A feature in use somewhere and suggested elsewhere shows in both, per project.
        return t


def _project_rules(c: _Collect, f: ProjectFacts, remote_readers: bool, several: bool) -> None:
    p, name = f.project, f.name
    heartbeat_actors = {a for (src, a), n in f.actor_counts.items() if src == HEARTBEAT and a and n}
    change_actors = {a for (src, a), n in f.actor_counts.items() if src != HEARTBEAT and a and n}
    changes = sum(n for (src, _), n in f.actor_counts.items() if src != HEARTBEAT)

    # Companion mod heartbeats.
    if heartbeat_actors or any(src == HEARTBEAT for src, _ in f.actor_counts):
        c.add("in_use", "heartbeats", "Agent updates (companion mod heartbeats)",
              "Agent updates reach Minuit: the feed and issue pages show which agent is on which issue.",
              COMPANION, name)
    elif changes:
        c.add("suggested", "heartbeats", "Agent updates (companion mod)",
              "Changes are recorded, but no agent updates have arrived. The companion mod for Claude Code "
              "sends one when an agent claims an issue, runs tests, every few tool calls and when it stops, "
              "so you can see who is on what between bd changes.", COMPANION, name)

    # One name per subagent on bd changes (the mod's setActor option).
    subagents = {a for a in heartbeat_actors if SUBAGENT_NAME.match(a)}
    if subagents & change_actors:
        c.add("in_use", "actor_names", "One name per subagent on bd changes",
              "Subagents' bd changes carry their own names, so the feed and People page credit each one.",
              COMPANION + "#options", name)
    elif subagents:
        c.add("suggested", "actor_names", "One name per subagent on bd changes",
              f"Subagents send agent updates under their own names (such as {_names(subagents, 2)}), "
              "but their bd changes don't carry those names. The companion mod's setActor option adds "
              "--actor to subagents' bd commands, so the feed and People page credit each one.",
              COMPANION + "#options", name)

    labels = _labels(f.graph)
    closed_labels = _labels(f.graph, closed_only=True)

    if p.verified_label:
        c.add("in_use", "verified", "Verified closes (verified_label)",
              "Closed issues with the project's verified label show a verified tag.", CONFIG + "#verified_label", name)
    elif found := _matching(closed_labels, VERIFIED_WORDS):
        c.add("suggested", "verified", "Verified closes (verified_label)",
              f"Closed issues already carry {_names(found)}. Naming it as verified_label shows a "
              "verified tag on them and counts verified closes on the card.", CONFIG + "#verified_label", name)

    if p.dismissed_label:
        c.add("in_use", "dismissed", "Dismissed closes (dismissed_label)",
              "The Insights page counts closes with the project's dismissed label as dropped, not done.",
              CONFIG + "#dismissed_label", name)
    elif found := _matching(closed_labels, DISMISSED_WORDS):
        c.add("suggested", "dismissed", "Dismissed closes (dismissed_label)",
              f"Closed issues already carry {_names(found)}. Naming it as dismissed_label has the Insights "
              "page count them as dropped work rather than done.", CONFIG + "#dismissed_label", name)

    if p.gate_label:
        c.add("in_use", "gates", "Gates (gate_label)",
              "The project page lists gate tasks and how many of their blockers are closed.", CONFIG + "#gate_label", name)
    elif found := _matching(labels, GATE_WORDS):
        c.add("suggested", "gates", "Gates (gate_label)",
              f"Issues already carry {_names(found)}. Naming it as gate_label lists each gate on the project "
              "page with how many of its blockers are closed.", CONFIG + "#gate_label", name)

    if p.lane_prefixes:
        c.add("in_use", "lanes", "Board lanes (lane_prefixes)",
              "The board splits issues into lanes by label prefix.", CONFIG + "#lane_prefixes", name)
    else:
        prefixes: dict[str, set[str]] = {}
        for label in labels:
            if m := LANE_PREFIX.match(label):
                prefixes.setdefault(m.group(1), set()).add(label)
        if shared := {k for k, v in prefixes.items() if len(v) >= 2}:
            c.add("suggested", "lanes", "Board lanes (lane_prefixes)",
                  f"Labels already share prefixes ({_names(shared)}). Naming them in lane_prefixes splits the "
                  "board into a lane per label.", CONFIG + "#lane_prefixes", name)

    if f.has_roadmap:
        c.add("in_use", "roadmap", "Roadmap record",
              "The project card shows the recorded milestones beside the epics.", COMPANION, name)
    else:
        c.add("available", "roadmap", "Roadmap record",
              "Milestones that aren't in beads yet, kept by your agent with the companion mod's "
              "/minuit roadmap and shown on the card beside the epics. Only if you want one.", COMPANION, name)

    if p.readers:
        c.add("in_use", "readers", "Who sees which project (readers)",
              "People signed in from other computers see only the projects that name them.", CONFIG + "#readers", name)
    elif remote_readers and several:
        # Available, not suggested: it matters only if other people sign in, which Minuit can't see.
        c.add("available", "readers", "Who sees which project (readers)",
              "Minuit can be reached from other computers, and everyone signed in sees every project. If "
              "other people sign in, readers limits each project to the people it names.", CONFIG + "#readers", name)

    if p.remote or p.mode == SERVER:
        c.add("in_use", "teams", "Team projects", "Minuit follows a team's beads "
              + ("through its own mirror of the team's remote." if p.remote else "on a shared Dolt server."),
              DOCS + "docs/teams.md", name)


def tour(config: Config, projects: list[ProjectFacts], listening_host: str | None = None) -> Tour:
    c = _Collect()
    host = listening_host or config.host
    signed_in = config.auth.provider != NO_SIGN_IN
    reachable = signed_in or not is_loopback(host)
    several = len(projects) > 1

    for f in projects:
        _project_rules(c, f, reachable, several)

    if not any(f.project.remote or f.project.mode == SERVER for f in projects):
        c.add("available", "teams", "Team projects",
              "A team's beads on a shared Dolt server, or synced through git, followed with a mirror Minuit "
              "keeps itself.", DOCS + "docs/teams.md")

    if any(f.project.group for f in projects):
        c.add("in_use", "groups", "Groups on the overview (group)",
              "The overview sorts projects under headings.", CONFIG + "#group")
    elif len(projects) >= GROUP_AT:
        c.add("suggested", "groups", "Groups on the overview (group)",
              f"Minuit watches {len(projects)} projects. A group per project, such as a team or client, sorts "
              "the overview under headings.", CONFIG + "#group")

    if reachable:
        c.add("in_use", "remote", "Remote access",
              "Minuit can be reached from other computers" + (" behind a sign-in." if signed_in else "."),
              DOCS + "docs/remote-access.md")
        if config.pwa:
            c.add("in_use", "pwa", "Installable app ([features] pwa)",
                  "Minuit can be installed on a phone and keeps an offline copy.", CONFIG + "#pwa")
        else:
            c.add("suggested", "pwa", "Installable app ([features] pwa)",
                  "Minuit is reachable from other computers. With pwa on it installs on a phone like an app "
                  "and shows the last pages it loaded when offline.", CONFIG + "#pwa")
    else:
        c.add("available", "remote", "Remote access",
              "See Minuit from your phone or another computer, through a tunnel with a sign-in in front.",
              DOCS + "docs/remote-access.md")

    if config.eponine and config.eponine.waiting:
        c.add("in_use", "eponine", "What waits for you ([eponine])",
              "Minuit reads your queue in Eponine and shows each project's waiting questions and tasks to you.",
              CONFIG + "#eponine-what-waits-for-you-optional")
    else:
        c.add("available", "eponine", "What waits for you ([eponine])",
              "If your sessions queue questions with CC-Docket through an Eponine server, each project's card "
              "can show how many wait for you.", CONFIG + "#eponine-what-waits-for-you-optional")

    publishing = [f for f in projects if f.project.publish_issues]
    for f in publishing:
        c.add("in_use", "issue_lists", "Issue lists in Eponine (publish_issues)",
              "Issue ids, titles and states are sent to Eponine, for programs that show what an issue id means.",
              CONFIG + "#publish_issues", f.name)
    if config.eponine and not publishing:
        c.add("available", "issue_lists", "Issue lists in Eponine (publish_issues)",
              "Minuit can send a project's issue ids, titles and states to your Eponine server, so a program "
              "such as Folio can show what an issue id in a document means.", CONFIG + "#publish_issues")

    c.add("in_use" if config.folio.ask_to_open else "available", "folio", "Open in Folio ([folio])",
          "An issue's page on this computer can ask Folio to open a project file the issue names. Folio asks "
          "you first. Only for a computer with one user.", CONFIG + "#folio-open-a-file-in-folio-optional")

    c.add("unknown", "pages", "Insights, People, Search and the issue explorer",
          "Always there. Minuit doesn't keep track of which pages anyone opens. Insights (on each project page) "
          "has flow, cycle time and a forecast; People shows who is on what; the explorer draws an issue's "
          "dependencies.", DOCS + "docs/insights.md")
    c.add("unknown", "connector", "Ask Claude about your projects (the connector)",
          "Minuit answers Claude Code at /mcp with the same data as its pages. Minuit doesn't keep track of "
          "whether anyone uses it.", DOCS + "docs/connector.md")
    return c.tour()
