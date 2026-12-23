"""What the settings page shows: the settings Minuit is running with, read-only.

A pure function of the running config and a few facts the app gathers (where
the file is, when it was loaded, which bd was found). The page never changes a
setting: `bd` names the program Minuit runs, so a route that wrote settings
would let anyone who can reach Minuit choose what runs (docs/design.md).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from minuit.eponine import EponineClient
from minuit.issuelists import ListPublisher
from minuit.openfile import find_program
from minuit.registry import (
    DEFAULT_HOST,
    DEFAULT_POLL_SECONDS,
    DEFAULT_PORT,
    DEFAULT_PULL_SECONDS,
    DEFAULT_STALE_MINUTES,
    Config,
    Project,
    ProjectProblem,
    is_loopback,
)

# Every environment variable Minuit reads (docs/configuration.md, Environment variables).
ENVIRONMENT = ("MINUIT_HOME", "MINUIT_CONFIG", "MINUIT_PORT", "MINUIT_BD", "MINUIT_BD_METRICS")


@dataclass(frozen=True)
class Setting:
    name: str
    value: str
    is_default: bool = False
    anchor: str | None = None  # the entry in docs/configuration.md
    note: str | None = None


@dataclass
class Section:
    title: str
    settings: list[Setting]
    anchor: str | None = None
    note: str | None = None


@dataclass
class ProjectSettings:
    name: str
    slug: str
    settings: list[Setting]


@dataclass
class SettingsPage:
    file: Path
    file_found: bool
    file_chosen_by: str
    loaded_at: datetime | None
    error: str | None
    sections: list[Section] = field(default_factory=list)
    projects: list[ProjectSettings] = field(default_factory=list)
    environment: list[Setting] = field(default_factory=list)
    problems: list[ProjectProblem] = field(default_factory=list)


def shorten(text: str, keep: int = 6) -> str:
    """Show the start and end of a long identifier, such as the Access audience tag."""
    return text if len(text) <= 2 * keep + 3 else f"{text[:keep]}…{text[-4:]}"


def _seconds(value: float) -> str:
    return f"{value:g} s"


def _project(p: Project, elsewhere: bool = False) -> ProjectSettings:
    rows = []
    if p.remote:
        rows.append(Setting("remote", p.remote, anchor="remote",
                            note=None if elsewhere else f"Minuit's copy is in {p.path}"))
        rows.append(Setting("pull_seconds", _seconds(p.pull_seconds), p.pull_seconds == DEFAULT_PULL_SECONDS,
                            "pull_seconds"))
    else:
        rows.append(Setting("path", "shown only on the computer Minuit runs on" if elsewhere else str(p.path),
                            anchor="path"))
    rows.append(Setting("name", p.name, anchor="name"))
    rows.append(Setting("group", p.group or "none", p.group is None, "group"))
    rows.append(Setting("gate_label", p.gate_label or "none", p.gate_label is None, "gate_label"))
    rows.append(Setting("dismissed_label", p.dismissed_label or "none", p.dismissed_label is None,
                        "dismissed_label"))
    rows.append(Setting("verified_label", p.verified_label or "none", p.verified_label is None, "verified_label"))
    rows.append(Setting("lane_prefixes", ", ".join(p.lane_prefixes) or "none", not p.lane_prefixes,
                        "lane_prefixes"))
    rows.append(Setting("stale_minutes", f"{p.stale_minutes} min", p.stale_minutes == DEFAULT_STALE_MINUTES,
                        "stale_minutes"))
    rows.append(Setting("readers", ", ".join(p.readers) or "everyone who gets in", not p.readers, "readers",
                        "who sees it from another computer; this computer sees every project"))
    if not p.remote and not elsewhere:  # whether the owner uses Eponine is not told to other readers
        rows.append(Setting("publish_issues", "on" if p.publish_issues else "off", not p.publish_issues,
                            "publish_issues",
                            "its issues' ids, titles and states are sent to Eponine" if p.publish_issues else None))
    if p.mode == "server":
        rows.append(Setting("poll_seconds", _seconds(p.poll_seconds), p.poll_seconds == DEFAULT_POLL_SECONDS,
                            "poll_seconds", note=f"shared Dolt server {p.server}" if p.server else None))
    return ProjectSettings(name=p.name, slug=p.slug, settings=rows)


def settings_page(
    config: Config,
    *,
    config_path: Path,
    file_exists: bool,
    loaded_at: datetime | None,
    error: str | None,
    problems: list[ProjectProblem],
    listening_port: int | None,
    listening_host: str = DEFAULT_HOST,
    listening_proxy_port: int | None = None,
    bd_path: Path | None,
    bd_error: str | None,
    bd_versions: set[str],
    tested_bd_versions: tuple[str, ...],
    environ: Mapping[str, str],
    eponine: EponineClient | None = None,
    issue_lists: ListPublisher | None = None,
    elsewhere: bool = False,  # the reader is on another device: leave out the projects' folders
) -> SettingsPage:
    if environ.get("MINUIT_CONFIG"):
        chosen = "set by MINUIT_CONFIG"
    elif environ.get("MINUIT_HOME"):
        chosen = "in the folder MINUIT_HOME names"
    else:
        chosen = "the default place"

    port_note = None
    if environ.get("MINUIT_PORT"):
        port_note = f"MINUIT_PORT overrides this; Minuit listens on {listening_port}" if listening_port else \
            "MINUIT_PORT overrides this"
    elif listening_port and listening_port != config.port:
        port_note = f"Minuit is listening on {listening_port}; restart it to use this port"

    if listening_host != config.host:
        host_note = f"Minuit is listening on {listening_host}; restart it to use this address"
    elif is_loopback(config.host):
        host_note = "this computer only"
    else:
        host_note = "other computers on your network can reach Minuit; [auth] decides what they need"

    if listening_proxy_port != config.proxy_port:
        now = f"listening on {listening_proxy_port} for a proxy" if listening_proxy_port else "not listening for a proxy"
        proxy_note = f"Minuit is {now}; restart it to use this"
    elif config.proxy_port:
        proxy_note = "every request on this port counts as coming from elsewhere"
    else:
        proxy_note = None

    if bd_path is not None:
        found = "the bd setting" if config.bd else ("MINUIT_BD" if environ.get("MINUIT_BD") else "PATH")
        bd_value = str(bd_path)
        if bd_versions:
            versions = ", ".join(sorted(bd_versions))
            found += f"; version {versions}"
            if not bd_versions <= set(tested_bd_versions):
                found += f" (Minuit was tested with {' and '.join(tested_bd_versions)})"
        bd_note: str | None = f"found through {found}"
    else:
        bd_value, bd_note = str(config.bd) if config.bd else "not found", bd_error

    general = Section("General", [
        Setting("port", str(config.port), config.port == DEFAULT_PORT, "port", port_note),
        Setting("host", config.host, config.host == DEFAULT_HOST, "host", host_note),
        Setting("proxy_port", str(config.proxy_port) if config.proxy_port else "none", config.proxy_port is None,
                "proxy_port", proxy_note),
        Setting("bd", bd_value, config.bd is None, "bd", bd_note),
        Setting("history_days", str(config.history_days) if config.history_days else "keep all",
                config.history_days is None, "history_days",
                "older changes are deleted; status changes are kept without names or reasons, for Insights"
                if config.history_days else None),
        Setting("data folder", str(config.data_dir), not environ.get("MINUIT_HOME"),
                note="minuit.db (history), minuit.log, heartbeats and mirrors live here"
                     + ("; set by MINUIT_HOME" if environ.get("MINUIT_HOME") else "")),
    ], anchor="top-level-settings")

    auth = config.auth
    rows = [
        Setting("provider", auth.provider, auth.provider == "none", "provider",
                {"none": "no sign-in is checked", "cloudflare-access": "Cloudflare Access checks who you are"}
                .get(auth.provider, "a sign-in service in front of Minuit checks who you are")),
        Setting("required", "yes" if auth.required else "no", auth.required, "required",
                "a request from elsewhere with no sign-in is refused" if auth.required else
                "a request from elsewhere with no sign-in is let in, anonymously"),
    ]
    if auth.allow_anonymous_on_network:
        rows.append(Setting("allow_anonymous_on_network", "yes", False, "allow_anonymous_on_network",
                            "required = false is allowed while other computers on your network can reach Minuit"))
    if auth.hostnames:
        rows.append(Setting("hostnames", ", ".join(auth.hostnames), False, "hostnames",
                            "a request from elsewhere under any other host name is refused"))
    if auth.jwt:
        t = auth.jwt
        rows += [
            Setting("header", t.header, t.header == "Authorization", "header",
                    "as Authorization: Bearer <token>" if t.header.lower() == "authorization" else None),
            Setting("jwks_url", t.jwks_url, anchor="jwks_url", note="Minuit fetches the public keys from here"),
            Setting("issuer", t.issuer, anchor="issuer"),
            Setting("audience", t.audience, anchor="audience"),
            Setting("algorithms", ", ".join(t.algorithms), t.algorithms == ("RS256", "ES256"), "algorithms"),
        ]
    if auth.access:
        rows += [
            Setting("team_domain", auth.access.team_domain, anchor="team_domain"),
            Setting("audience", shorten(auth.access.audience), anchor="audience",
                    note="shortened; it is an identifier, not a secret"),
        ]
    if auth.provider == "none" and auth.required:
        auth_note = "Requests from other machines are refused. Minuit works on this computer only."
    elif auth.required:
        auth_note = "Requests from other machines need a valid sign-in. Requests on this computer don't."
    elif auth.provider == "none":
        auth_note = "Open: anyone who can reach Minuit from another computer can read everything in it."
    else:
        auth_note = ("Anyone who can reach Minuit can read everything in it. A valid sign-in only says who someone is; "
                     "a sign-in that is present but invalid is still refused.")
    access = Section("Sign-in", rows, anchor="auth-sign-in-optional", note=auth_note)

    features = Section("Features", [
        Setting("pwa", "on" if config.pwa else "off", not config.pwa, "pwa",
                "installable app with offline copies on devices" if config.pwa else
                "not installable; nothing kept on devices"),
    ], anchor="features-optional-parts-optional")

    sections = [general, access, features]
    if eponine is not None and eponine.settings is not None:  # on, and this reader may see it
        e, status = eponine.settings, eponine.status
        state = "connected" if status.connected else "not connected" if status.error else "connecting"
        sections.append(Section("Eponine", [
            Setting("url", e.url, anchor="eponine-what-waits-for-you-optional"),
            Setting("connection", state, note="; ".join(x for x in (status.error, status.note) if x) or None),
            Setting("key file", str(eponine.key_file), note="the key itself is never shown"),
            Setting("machine", eponine.machine, e.machine is None, "machine",
                    "sessions on this computer are matched to projects by folder"),
            Setting("readers", ", ".join(e.readers) or "only this computer", not e.readers, "eponine-readers",
                    "who sees the waiting items from another computer"),
        ], anchor="eponine-what-waits-for-you-optional",
            note="What waits for you in Eponine, shown on each project's card and page. Minuit only reads it."))

    if issue_lists is not None and issue_lists.in_use and not elsewhere:
        sections.append(Section("Issue lists in Eponine", [
            Setting("key file", str(issue_lists.key_file), note="the key itself is never shown"),
            Setting("problem", issue_lists.error or "none", note="Minuit keeps trying" if issue_lists.error else None),
            *(Setting(line.name, line.value, note=line.note) for line in issue_lists.lines()),
        ], anchor="publish_issues",
            note="The ids, titles and states of these projects' issues, sent to Eponine for programs that show "
                 "what an issue id means. Turning publish_issues off deletes a project's list there."))

    if config.folio.ask_to_open and not elsewhere:
        program = find_program(config.folio)
        sections.append(Section("Open in Folio", [
            Setting("ask_to_open", "on", False, "ask_to_open",
                    None if listening_proxy_port else
                    "not offered yet: it needs proxy_port, and a restart after setting it"),
            Setting("program", str(program or config.folio.program or "not found"), config.folio.program is None, "program",
                    None if program else "no such file" if config.folio.program else
                    "Folio is not on PATH or in its usual place"),
        ], anchor="folio-open-a-file-in-folio-optional",
            note="An issue's page on this computer can ask Folio to open a file it names. Folio asks you first. "
                 "Your tunnel or proxy must use proxy_port; Minuit can't check that it does."))

    environment = [
        Setting(name, environ[name] if environ.get(name) else "not set", not environ.get(name),
                note=None)
        for name in ENVIRONMENT
    ]

    return SettingsPage(
        file=config.source or config_path,
        file_found=file_exists,
        file_chosen_by=chosen,
        loaded_at=loaded_at,
        error=error,
        problems=problems,
        sections=sections,
        projects=[_project(p, elsewhere) for p in config.projects],
        environment=environment,
    )
