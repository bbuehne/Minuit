"""The project registry: which beads repos Minuit watches, and their optional layers.

The registry is a TOML file, by default %USERPROFILE%\\.minuit\\config.toml
(override with MINUIT_CONFIG). It lives in the home folder, not AppData,
because files the Claude desktop app writes under AppData can be private to
that app (docs/design.md, Companion Claude Code mod). Example:

    # bd = "C:/path/to/bd.exe"     # optional; found automatically otherwise
    port = 8765
    # host = "0.0.0.0"             # optional; 127.0.0.1 (this computer only) unless set

    [[project]]
    path = "C:/path/to/your-repo"
    name = "Your repo"             # optional; defaults to the folder name
    group = "Platform team"        # optional; the overview sections projects by group
    gate_label = "gate"            # optional layer
    lane_prefixes = ["model:", "layer:"]
    stale_minutes = 30
    poll_seconds = 5               # shared Dolt server projects only: how often to check for changes

    # A team that syncs beads through git: give the Dolt remote instead of a path.
    # Minuit keeps its own copy under %USERPROFILE%\\.minuit\\mirrors and pulls into
    # it; it never writes to anyone's repo and never pushes.
    [[project]]
    remote = "git+https://github.com/your-org/your-repo.git"
    name = "Team repo"
    pull_seconds = 60

    # Remote access through Cloudflare Tunnel (docs/design.md, Security).
    # Requests that arrive through the tunnel are refused unless they carry
    # a valid Cloudflare Access token for this application.
    [access]
    team_domain = "yourteam.cloudflareaccess.com"
    audience = "the Access application's AUD tag"

    # Optional: show what waits for you in Eponine, the docket server. The key
    # goes in eponine.key beside this file's folder, never here.
    [eponine]
    url = "https://docket.example.com"

Adding a repo needs no code change.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import string
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path
from urllib.parse import urlsplit

from minuit.identity import project_root

DEFAULT_PORT = 8765
DEFAULT_HOST = "127.0.0.1"  # this computer only; docs/configuration.md#host
DEFAULT_STALE_MINUTES = 30
MIN_HISTORY_DAYS = 30  # less would cut into what the pages show, and a slip can't be undone
MAX_HISTORY_DAYS = 36_500
DEFAULT_POLL_SECONDS = 5.0
DEFAULT_PULL_SECONDS = 60.0
EMBEDDED, SERVER = "embedded", "server"


class RegistryError(Exception):
    """The config file is missing, unreadable or describes an unusable project."""


@dataclass(frozen=True)
class Project:
    name: str
    path: Path
    project_id: str
    gate_label: str | None = None
    dismissed_label: str | None = None  # Insights: closes with this label count as dismissed
    verified_label: str | None = None  # closes with this label are shown as verified (opt-in)
    lane_prefixes: tuple[str, ...] = ()
    stale_minutes: int = DEFAULT_STALE_MINUTES
    group: str | None = None
    mode: str = EMBEDDED  # beads' dolt_mode: embedded (a local database) or server (a shared Dolt server)
    server: str | None = None  # server mode: "host:port/database", for display
    server_port: int | None = None
    poll_seconds: float = DEFAULT_POLL_SECONDS
    remote: str | None = None  # a team mirror: the Dolt remote Minuit pulls from into `path`
    pull_seconds: float = DEFAULT_PULL_SECONDS
    # Who may read it from elsewhere: emails, or "*@domain" for everyone at a domain.
    # Empty: everyone who gets past [auth]. Requests on this computer always may.
    readers: tuple[str, ...] = ()
    publish_issues: bool = False  # send its issues' ids, titles and states to Eponine (minuit.issuelists)
    root: str = ""  # its root folder by the rule shared with Eponine (minuit.identity); "" for a mirror

    def readable_by(self, user: str | None) -> bool:
        """Whether a request from elsewhere, signed in as user (None: anonymous), may see this project."""
        return may_read(self.readers, user)

    @property
    def slug(self) -> str:
        return slug_of(self.name)


ASCII_LOWER = str.maketrans(string.ascii_uppercase, string.ascii_lowercase)


def may_read(readers: tuple[str, ...], user: str | None) -> bool:
    if not readers:
        return True
    if not user:
        return False
    # Only A to Z: str.lower also turns some other letters into plain ones (the Kelvin sign
    # into "k"), which would make a different address match.
    user = user.strip().translate(ASCII_LOWER)
    local, at, domain = user.rpartition("@")
    if not (local and at and domain):
        return False  # not an email (a token's subject, say); readers lists emails only
    return user in readers or f"*@{domain}" in readers


def slug_of(name: str) -> str:
    """A URL-safe identifier for routes."""
    return "".join(c if c.isalnum() or c in "-_" else "-" for c in name.lower())


@dataclass(frozen=True)
class ProjectProblem:
    """A [[project]] entry Minuit can't use now: a missing or offline repo, or a mistake in it.
    Only this project is left out. It is tried again on a timer (projects.watch_config)."""

    name: str
    message: str
    readers: tuple[str, ...] | None = None  # None: its readers setting can't be read either
    publish_issues: bool = False  # it asks for its issue list in Eponine, or may

    @property
    def slug(self) -> str:
        return slug_of(self.name)

    def readable_by(self, user: str | None) -> bool:
        """Whether a request from elsewhere may see it: the project's own rule, or nobody if unknown."""
        return self.readers is not None and may_read(self.readers, user)


@dataclass(frozen=True)
class Access:
    team_domain: str
    audience: str


NO_SIGN_IN = "none"
CLOUDFLARE_ACCESS = "cloudflare-access"
JWT = "jwt"
PROVIDERS = (NO_SIGN_IN, CLOUDFLARE_ACCESS, JWT)

# Signed with a private key and checked with the public one. No HS* (a shared secret)
# and never "none": the keys come from a public URL, so only these mean anything.
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA")
DEFAULT_ALGORITHMS = ("RS256", "ES256")
DEFAULT_TOKEN_HEADER = "Authorization"
CLOUDFLARE_TOKEN_HEADER = "Cf-Access-Jwt-Assertion"


@dataclass(frozen=True)
class Token:
    """A signed token (JWT) that a sign-in service in front of Minuit adds to each request."""

    jwks_url: str  # where the service publishes its public keys
    issuer: str
    audience: str
    header: str = DEFAULT_TOKEN_HEADER  # "Authorization" means "Authorization: Bearer <token>"
    algorithms: tuple[str, ...] = DEFAULT_ALGORITHMS


def cloudflare_token(access: Access) -> Token:
    """Cloudflare Access is the jwt provider with its settings filled in."""
    team = f"https://{access.team_domain}"
    return Token(jwks_url=f"{team}/cdn-cgi/access/certs", issuer=team, audience=access.audience,
                 header=CLOUDFLARE_TOKEN_HEADER, algorithms=("RS256",))


@dataclass(frozen=True)
class Auth:
    """[auth]: how requests from other machines prove who they are (docs/design.md, Security).

    Minuit has no login of its own; it trusts a sign-in done in front of it.
    `required` is the owner's switch: off, a request with no sign-in is let in
    anonymously (a sign-in that is present but invalid is still refused).
    """

    provider: str = NO_SIGN_IN
    required: bool = True
    access: Access | None = None  # the cloudflare-access provider's settings
    jwt: Token | None = None  # the jwt provider's settings
    # Owner's decision (minuit-j5u): with a host other computers can reach, required = false
    # is refused unless this says it is meant.
    allow_anonymous_on_network: bool = False
    # The only host names a request from elsewhere may use; empty: any (minuit.access).
    hostnames: tuple[str, ...] = ()

    @property
    def anonymous_allowed(self) -> bool:
        return not self.required

    @property
    def token(self) -> Token | None:
        """The token a request from elsewhere signs in with, or None for provider "none"."""
        if self.jwt:
            return self.jwt
        return cloudflare_token(self.access) if self.access else None


@dataclass(frozen=True)
class Eponine:
    """[eponine]: read what waits for the owner in Eponine (minuit.eponine), and where projects
    with publish_issues send their issue lists (minuit.issuelists)."""

    url: str  # no trailing slash
    # Who may see the items from elsewhere. Unlike a project's readers, empty means nobody:
    # they are one person's own questions. This computer always may.
    readers: tuple[str, ...] = ()
    machine: str | None = None  # this computer's name in Eponine, when it isn't the system's
    waiting: bool = True  # False: don't read what waits; the section is for issue lists only

    def readable_by(self, user: str | None) -> bool:
        return bool(self.readers) and may_read(self.readers, user)


@dataclass(frozen=True)
class Folio:
    """[folio]: ask the Folio on this computer to open a project's file (minuit.openfile)."""

    ask_to_open: bool = False
    program: Path | None = None  # None: found on PATH, or where Folio installs itself


@dataclass(frozen=True)
class Config:
    projects: tuple[Project, ...] = ()
    problems: tuple[ProjectProblem, ...] = ()  # entries left out, and why
    bd: Path | None = None
    port: int = DEFAULT_PORT
    host: str = DEFAULT_HOST  # the address Minuit listens on; read at startup
    # A second port for a proxy or tunnel, where every request counts as coming from
    # elsewhere (minuit.access); read at startup. None: not used.
    proxy_port: int | None = None
    source: Path | None = None
    data_dir: Path = field(default_factory=lambda: default_home())
    auth: Auth = Auth()
    pwa: bool = False  # [features] pwa: the installable app and its offline copy
    eponine: Eponine | None = None  # None: off
    folio: Folio = Folio()
    history_days: int | None = None  # how long change history is kept; None: until it is deleted

    @property
    def access(self) -> Access | None:
        return self.auth.access


def default_home() -> Path:
    return Path(os.environ.get("MINUIT_HOME") or Path.home() / ".minuit")


def mirrors_root() -> Path:
    """Where Minuit keeps its own copies of teams' beads. The only place bd may write."""
    return default_home() / "mirrors"


def default_config_path() -> Path:
    return Path(os.environ.get("MINUIT_CONFIG") or default_home() / "config.toml")


def read_beads_metadata(repo: Path) -> dict:
    meta_file = repo / ".beads" / "metadata.json"
    if not repo.is_dir():
        raise RegistryError(f"{repo} was not found: it was moved or deleted, or its drive is offline")
    if not meta_file.is_file():
        raise RegistryError(f"{repo} is not a beads repo: {meta_file} not found")
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:  # ValueError: not JSON, or not UTF-8
        raise RegistryError(f"cannot read {meta_file}: {exc}") from exc
    if not isinstance(meta, dict):
        raise RegistryError(f"cannot read {meta_file}: it does not hold a JSON object")
    return meta


# Minuit names files after it, and it comes from the repo, so it must not hold a path.
PROJECT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def usable_project_id(value: object) -> str:
    """The project_id in a repo's metadata, or "" when it is missing or not a plain id."""
    return value if isinstance(value, str) and PROJECT_ID.fullmatch(value) else ""


def _seconds(entry: dict, key: str, default: float, low: float, high: float, where: str) -> float:
    value = entry.get(key, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
        raise RegistryError(f"{where}: {key} must be a number from {low:g} to {high:g}")
    return float(value)


URL_USERINFO = re.compile(r"^([a-z][a-z0-9+.-]*)://([^/@]+)@", re.IGNORECASE)


def has_credentials(remote: str) -> bool:
    """True if the URL carries a secret: a password anywhere, or any user name outside SSH.

    Over SSH a user name alone (git+ssh://git@host/...) is the standard login and holds
    no secret: the key stays with the SSH agent. Over https a user name is often a token.
    """
    match = URL_USERINFO.match(remote)
    if not match:
        return False
    scheme, userinfo = match.group(1).lower(), match.group(2)
    if ":" in userinfo:
        return True
    return "ssh" not in scheme.split("+")


def _remote(entry: dict, where: str) -> str | None:
    remote = entry.get("remote")
    if remote is None:
        return None
    if not isinstance(remote, str) or not remote.strip():
        raise RegistryError(f"{where}: remote must be the team's Dolt remote URL, e.g. git+https://host/org/repo.git")
    remote = remote.strip()
    if has_credentials(remote):
        raise RegistryError(f"{where}: remote must not contain a user name or token; "
                            "let git's credential manager supply them")
    if "path" in entry:
        raise RegistryError(f"{where}: give either path (a repo on this computer) or remote (a team mirror), not both")
    return remote


def _remote_name(remote: str) -> str:
    tail = remote.rstrip("/").rsplit("/", 1)[-1]
    return tail.removesuffix(".git")


def mirror_path(name: str, remote: str) -> Path:
    """The folder for a mirror of `remote`. It names the remote too (as a short hash), so a
    project pointed at another remote never goes on reading the old team's copy."""
    return mirrors_root() / f"{slug_of(name)}-{hashlib.sha256(remote.encode()).hexdigest()[:8]}"


def _entry_name(entry: dict, index: int) -> str:
    """What to call an entry that may be broken. Never shows a secret put in its remote."""
    name, path, remote = entry.get("name"), entry.get("path"), entry.get("remote")
    if name:
        return str(name)
    if isinstance(remote, str) and remote.strip() and not has_credentials(remote.strip()):
        return _remote_name(remote.strip())
    if isinstance(path, str) and Path(path).name:
        return Path(path).name
    return f"project #{index + 1}"


def _projects(entries: list[dict], base: Path) -> tuple[tuple[Project, ...], tuple[ProjectProblem, ...]]:
    """Every entry Minuit can watch, and why it can't watch the others."""
    good: list[Project] = []
    problems: list[ProjectProblem] = []
    taken: set[str] = set()
    for i, entry in enumerate(entries):
        where, name = f"project #{i + 1}", _entry_name(entry, i)
        try:
            project = _project(entry, i, base)
            name = project.name
            # A name taken by an entry that is itself left out still counts: this one
            # must not stand in for it.
            if project.slug in taken:
                raise RegistryError(f"{where}: project names must be unique, and an earlier project "
                                    f"is already called {name!r}; give one of them another name")
            good.append(project)
        except Exception as exc:  # whatever is wrong with one entry, the others still load
            message = str(exc) if isinstance(exc, RegistryError) else f"{where}: {type(exc).__name__}: {exc}"
            try:
                readers = _readers(entry.get("readers", []), where)
            except RegistryError:
                readers = None
            problems.append(ProjectProblem(name, message, readers, publish_issues="remote" not in entry
                                           and entry.get("publish_issues", False) is not False))
        taken.add(slug_of(name))
    return tuple(good), tuple(problems)


def _project(entry: dict, index: int, base: Path) -> Project:
    where = f"project #{index + 1}"
    remote = _remote(entry, where)
    if remote is not None:
        name = str(entry.get("name") or _remote_name(remote))
        path = mirror_path(name, remote)
        meta_file = path / ".beads" / "metadata.json"
        # Before the first clone the mirror has no metadata; the monitor makes it.
        meta = read_beads_metadata(path) if meta_file.is_file() else {"dolt_mode": EMBEDDED}
        project_id = usable_project_id(meta.get("project_id"))
        mode = meta.get("dolt_mode")
        if mode != EMBEDDED:
            raise RegistryError(f"{where} ({path}): a mirror should be embedded mode, found {mode!r}")
    else:
        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path:
            raise RegistryError(f"{where}: 'path' (a repo on this computer) or 'remote' (a team mirror) is required")
        path = Path(raw_path)
        if not path.is_absolute():
            path = (base / path).resolve()
        meta = read_beads_metadata(path)
        mode = meta.get("dolt_mode")
        if mode not in (EMBEDDED, SERVER):
            raise RegistryError(
                f"{where} ({path}): dolt_mode is {mode!r}; Minuit reads embedded and server modes"
            )
        if not meta.get("project_id"):
            raise RegistryError(f"{where} ({path}): .beads/metadata.json has no project_id")
        project_id = usable_project_id(meta.get("project_id"))
        if not project_id:
            raise RegistryError(f"{where} ({path}): the project_id in .beads/metadata.json is not a plain id "
                                "(letters, digits, dots, dashes and underscores)")
        name = str(entry.get("name") or path.name)

    lanes = entry.get("lane_prefixes", [])
    if not isinstance(lanes, list) or not all(isinstance(x, str) for x in lanes):
        raise RegistryError(f"{where}: lane_prefixes must be a list of strings")
    stale = entry.get("stale_minutes", DEFAULT_STALE_MINUTES)
    if isinstance(stale, bool) or not isinstance(stale, int) or stale <= 0:
        raise RegistryError(f"{where}: stale_minutes must be a positive whole number")
    gate = entry.get("gate_label")
    if gate is not None and not isinstance(gate, str):
        raise RegistryError(f"{where}: gate_label must be text")
    dismissed = entry.get("dismissed_label")
    if dismissed is not None and (not isinstance(dismissed, str) or not dismissed.strip()):
        raise RegistryError(f"{where}: dismissed_label must be non-empty text")
    verified = entry.get("verified_label")
    if verified is not None and (not isinstance(verified, str) or not verified.strip()):
        raise RegistryError(f"{where}: verified_label must be non-empty text")
    group = entry.get("group")
    if group is not None and (not isinstance(group, str) or not group.strip()):
        raise RegistryError(f"{where}: group must be non-empty text")
    poll = _seconds(entry, "poll_seconds", DEFAULT_POLL_SECONDS, 1, 3600, where)
    readers = _readers(entry.get("readers", []), where)
    pull = _seconds(entry, "pull_seconds", DEFAULT_PULL_SECONDS, 10, 86400, where)
    publish_issues = entry.get("publish_issues", False)
    if not isinstance(publish_issues, bool):
        raise RegistryError(f"{where}: publish_issues must be true or false")
    if publish_issues and remote:
        raise RegistryError(f"{where}: publish_issues can't be used with remote: a team's issues are not "
                            "Minuit's to send")

    server: str | None = None
    port: int | None = None
    if mode == SERVER:
        given = meta.get("dolt_server_port")
        port = given if isinstance(given, int) else None
        host = meta.get("dolt_server_host") or "127.0.0.1"
        server = f"{host}:{port or '?'}/{meta.get('dolt_database') or '?'}"

    return Project(
        name=name,
        path=path,
        project_id=project_id,
        gate_label=gate,
        dismissed_label=dismissed.strip() if dismissed else None,
        verified_label=verified.strip() if verified else None,
        lane_prefixes=tuple(lanes),
        stale_minutes=stale,
        group=group.strip() if group else None,
        mode=mode,
        server=server,
        server_port=port,
        poll_seconds=poll,
        remote=remote,
        pull_seconds=pull,
        readers=readers,
        publish_issues=publish_issues,
        root="" if remote else project_root(path),
    )


def load_config(path: Path | None = None) -> Config:
    """Read and validate the registry. A missing file means no projects yet.

    An entry that can't be used is left out and listed in Config.problems. A problem with
    the file itself raises RegistryError, and only that, whatever the file holds: callers
    show it on the page and carry on, where any other error would end Minuit or stop it
    following the file."""
    path = Path(path) if path else default_config_path()
    try:
        return _load(path)
    except RegistryError:
        raise
    except Exception as exc:
        raise RegistryError(f"cannot read {path}: {type(exc).__name__}: {exc}") from exc


def _load(path: Path) -> Config:
    if not path.exists():
        return Config(source=None)
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise RegistryError(f"cannot read {path}: it is not UTF-8 text; save it as UTF-8") from exc
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise RegistryError(f"cannot read {path}: {exc}") from exc

    entries = data.get("project", [])
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise RegistryError(f"{path}: use [[project]] tables for projects")
    projects, problems = _projects(entries, path.parent)

    bd = data.get("bd")
    if bd is not None and not isinstance(bd, str):
        raise RegistryError(f"{path}: bd must be the path of the bd program, in quotes")
    port = data.get("port", DEFAULT_PORT)
    if isinstance(port, bool) or not isinstance(port, int) or not 0 < port < 65536:
        raise RegistryError(f"{path}: port must be a number from 1 to 65535")
    proxy_port = data.get("proxy_port")
    if proxy_port is not None and (isinstance(proxy_port, bool) or not isinstance(proxy_port, int)
                                   or not 0 < proxy_port < 65536 or proxy_port == port):
        raise RegistryError(f"{path}: proxy_port must be a number from 1 to 65535, and not the same as port")
    history = data.get("history_days")
    if history is not None and (isinstance(history, bool) or not isinstance(history, int)
                                or not MIN_HISTORY_DAYS <= history <= MAX_HISTORY_DAYS):
        raise RegistryError(f"{path}: history_days must be a whole number from {MIN_HISTORY_DAYS} to "
                            f"{MAX_HISTORY_DAYS}; leave it out to keep all history")
    host = data.get("host", DEFAULT_HOST)
    if not isinstance(host, str) or not _valid_host(host.strip()):
        raise RegistryError(f"{path}: host must be an IP address such as 127.0.0.1 or 0.0.0.0, or a host name")
    host = host.strip()
    auth = _auth(data.get("auth"), data.get("access"), path)
    problem = network_anonymity_problem(auth, host)
    if problem:
        raise RegistryError(f"{path}: {problem}")
    return Config(projects=projects, problems=problems, bd=Path(bd) if bd else None, port=port, host=host, source=path,
                  proxy_port=proxy_port, auth=auth, pwa=_features(data.get("features"), path),
                  eponine=_eponine(data.get("eponine"), path), folio=_folio(data.get("folio"), path),
                  history_days=history)


def is_loopback(host: str) -> bool:
    """Whether an address (or the name localhost) is this computer only."""
    host = host.strip().lower().strip("[]")
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_loopback


def _valid_host(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
        return True
    except ValueError:
        return host.lower() == "localhost" or bool(HOSTNAME.match(host.lower())) or bool(LABEL.match(host.lower()))


def network_anonymity_problem(auth: Auth, host: str) -> str | None:
    """Why listening on host with these [auth] settings is refused, or None.

    A host other computers can reach, with required = false, lets anyone on the
    network read everything without signing in. That needs saying on purpose.
    """
    if is_loopback(host) or auth.required or auth.allow_anonymous_on_network:
        return None
    return (f"host is {host}, so other computers on your network can reach Minuit, and [auth] required = false "
            "would let them in without signing in. Set required = true, or set allow_anonymous_on_network = true "
            "under [auth] if that is what you want")


HOSTNAME = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+$")
LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]*[a-z0-9])?$")  # a single name, such as a computer's


def _features(raw: object, path: Path) -> bool:
    """[features]: optional parts, each off unless turned on. Returns pwa."""
    if raw is None:
        return False
    if not isinstance(raw, dict):
        raise RegistryError(f"{path}: [features] must be a table")
    unknown = sorted(set(raw) - {"pwa"})
    if unknown:
        raise RegistryError(f"{path}: [features] has no setting {', '.join(unknown)}; the one setting is pwa")
    pwa = raw.get("pwa", False)
    if not isinstance(pwa, bool):
        raise RegistryError(f"{path}: [features] pwa must be true or false")
    return pwa


def _eponine(raw: object, path: Path) -> Eponine | None:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise RegistryError(f"{path}: [eponine] must be a table")
    unknown = sorted(set(raw) - {"url", "readers", "machine", "waiting"})
    if unknown:
        # A key pasted here must not be repeated on the page, so only the setting's name is said.
        raise RegistryError(f"{path}: [eponine] has no setting {', '.join(unknown)}; the settings are machine, "
                            "readers, url and waiting (the key goes in the file eponine.key)")
    url = raw.get("url")
    if not isinstance(url, str) or not _keys_url(url.strip()) or urlsplit(url.strip()).query:
        raise RegistryError(f"{path}: [eponine] url must be Eponine's https:// address "
                            "(http:// only for this computer)")
    machine = raw.get("machine")
    if machine is not None and (not isinstance(machine, str) or not machine.strip()):
        raise RegistryError(f"{path}: [eponine] machine must be this computer's name in Eponine")
    waiting = raw.get("waiting", True)
    if not isinstance(waiting, bool):
        raise RegistryError(f"{path}: [eponine] waiting must be true or false")
    return Eponine(url=url.strip().rstrip("/"), readers=_readers(raw.get("readers", []), f"{path}: [eponine]"),
                   machine=machine.strip() if machine else None, waiting=waiting)


def _folio(raw: object, path: Path) -> Folio:
    if raw is None:
        return Folio()
    if not isinstance(raw, dict):
        raise RegistryError(f"{path}: [folio] must be a table")
    unknown = sorted(set(raw) - {"ask_to_open", "program"})
    if unknown:
        raise RegistryError(f"{path}: [folio] has no setting {', '.join(unknown)}; the settings are ask_to_open and program")
    ask = raw.get("ask_to_open", False)
    if not isinstance(ask, bool):
        raise RegistryError(f"{path}: [folio] ask_to_open must be true or false")
    program = raw.get("program")
    if program is not None and (not isinstance(program, str) or not Path(program).is_absolute()):
        raise RegistryError(f"{path}: [folio] program must be the full path of the folio program, in quotes")
    return Folio(ask_to_open=ask, program=Path(program) if program else None)


CLOUDFLARE_KEYS = {"team_domain"}
JWT_KEYS = {"jwks_url", "issuer", "header", "algorithms"}
AUTH_KEYS = {"provider", "required", "audience", "allow_anonymous_on_network", "hostnames"} | CLOUDFLARE_KEYS | JWT_KEYS
HEADER_NAME = re.compile(r"^[A-Za-z0-9-]+$")


def _auth(raw: object, access_raw: object, path: Path) -> Auth:
    """[auth], with the older [access] as shorthand for provider = "cloudflare-access", required."""
    if raw is not None and not isinstance(raw, dict):
        raise RegistryError(f"{path}: [auth] must be a table")
    if access_raw is not None and not isinstance(access_raw, dict):
        raise RegistryError(f"{path}: [access] must be a table")
    raw = raw or {}
    unknown = sorted(set(raw) - AUTH_KEYS)
    if unknown:
        raise RegistryError(f"{path}: [auth] has no setting {', '.join(unknown)}; "
                            f"the settings are {', '.join(sorted(AUTH_KEYS))}")
    required = raw.get("required", True)
    if not isinstance(required, bool):
        raise RegistryError(f"{path}: [auth] required must be true or false")
    allow = raw.get("allow_anonymous_on_network", False)
    if not isinstance(allow, bool):
        raise RegistryError(f"{path}: [auth] allow_anonymous_on_network must be true or false")
    base = Auth(required=required, allow_anonymous_on_network=allow, hostnames=_hostnames(raw.get("hostnames"), path))
    in_auth = {"team_domain", "audience"} & set(raw)
    if in_auth and access_raw is not None:
        raise RegistryError(f"{path}: give team_domain and audience in [auth] or in [access], not both")
    provider = raw.get("provider", CLOUDFLARE_ACCESS if access_raw is not None or in_auth else NO_SIGN_IN)
    if provider not in PROVIDERS:
        raise RegistryError(f"{path}: [auth] provider must be one of {', '.join(PROVIDERS)}")
    jwt_given = sorted(JWT_KEYS & set(raw))
    if provider != JWT and jwt_given:
        raise RegistryError(f'{path}: [auth] {", ".join(jwt_given)} only apply with provider = "jwt"')
    if provider == JWT:
        if access_raw is not None or "team_domain" in raw:
            raise RegistryError(f'{path}: [auth] provider is "jwt", but Cloudflare Access settings are given; '
                                'set provider = "cloudflare-access", or remove team_domain and [access]')
        return replace(base, provider=JWT, jwt=_token(raw, path))
    if provider == NO_SIGN_IN:
        if access_raw is not None or in_auth:
            raise RegistryError(f'{path}: [auth] provider is "none", but Cloudflare Access settings are given; '
                                'set provider = "cloudflare-access" or remove them')
        return replace(base, provider=NO_SIGN_IN)
    where = "[access]" if access_raw is not None else "[auth]"
    return replace(base, provider=CLOUDFLARE_ACCESS, access=_access(access_raw or raw, path, where))


def _hostnames(raw: object, path: Path) -> tuple[str, ...]:
    if raw is None:
        return ()
    if (not isinstance(raw, list) or not raw
            or not all(isinstance(x, str) and _valid_host(x.strip()) for x in raw)):
        raise RegistryError(f"{path}: [auth] hostnames must be a list of host names without a port, such as "
                            '["minuit.example.com"]')
    return tuple(dict.fromkeys(x.strip().lower().strip("[]") for x in raw))


READER = re.compile(r"^(\*|[^@\s*]+)@[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*$")


def _readers(raw: object, where: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not all(isinstance(x, str) for x in raw):
        raise RegistryError(f"{where}: readers must be a list of emails, such as [\"alice@example.com\", \"*@example.com\"]")
    readers = [x.strip().lower() for x in raw]
    bad = [x for x in readers if not READER.match(x)]
    if bad:
        raise RegistryError(f"{where}: readers: {bad[0]!r} is not an email or *@domain")
    return tuple(dict.fromkeys(readers))


def _token(raw: dict, path: Path) -> Token:
    """[auth] with provider = "jwt"."""
    url = raw.get("jwks_url")
    if not isinstance(url, str) or not _keys_url(url.strip()):
        raise RegistryError(f"{path}: [auth] jwks_url must be the https:// address where your sign-in service "
                            "publishes its public keys (http:// only for this computer)")
    issuer, audience = raw.get("issuer"), raw.get("audience")
    if not isinstance(issuer, str) or not issuer.strip():
        raise RegistryError(f"{path}: [auth] issuer must be the iss your sign-in service puts in its tokens")
    if not isinstance(audience, str) or not audience.strip():
        raise RegistryError(f"{path}: [auth] audience must be the aud your sign-in service puts in its tokens")
    header = raw.get("header", DEFAULT_TOKEN_HEADER)
    if not isinstance(header, str) or not HEADER_NAME.match(header.strip()):
        raise RegistryError(f"{path}: [auth] header must be a header name such as Authorization")
    algorithms = raw.get("algorithms", list(DEFAULT_ALGORITHMS))
    if (not isinstance(algorithms, list) or not algorithms
            or not all(isinstance(a, str) and a in ALGORITHMS for a in algorithms)):
        raise RegistryError(f"{path}: [auth] algorithms must be a list from {', '.join(ALGORITHMS)}")
    return Token(jwks_url=url.strip(), issuer=issuer.strip(), audience=audience.strip(), header=header.strip(),
                 algorithms=tuple(dict.fromkeys(algorithms)))


def _keys_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if not parts.hostname or parts.username or parts.password:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and is_loopback(parts.hostname))


def _access(raw: dict, path: Path, where: str) -> Access:
    team, audience = raw.get("team_domain"), raw.get("audience")
    if not isinstance(team, str) or not HOSTNAME.match(team.strip().lower()):
        raise RegistryError(f"{path}: {where} team_domain must be a host name such as yourteam.cloudflareaccess.com")
    if not isinstance(audience, str) or not audience.strip():
        raise RegistryError(f"{path}: {where} audience must be the Access application's AUD tag")
    return Access(team_domain=team.strip().lower(), audience=audience.strip())
