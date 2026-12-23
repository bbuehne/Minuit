# Security policy

## Reporting a problem

Please don't open a public issue, discussion or pull request for a security problem.

Report it privately instead: on the repository's page, open **Security**, then **Report a vulnerability**. This opens a private advisory that only you and the maintainer can see.

Include:

- what you found and what an attacker could do with it
- how to reproduce it
- the version you used (shown at `/healthz`) and your operating system
- whether you used remote access (Cloudflare Tunnel and Access), a team mirror or a shared Dolt server

Minuit is maintained by one person in their spare time. There is no fixed response time; you will get an answer in the advisory, and a fix will be credited to you there unless you ask otherwise.

## Supported versions

The latest release and the latest commit on `main`. A fix goes to `main` first and then into a new release; older releases are not patched.

## What counts

These are the promises Minuit makes, so breaking any of them is a security problem:

- **Minuit never writes to anyone's beads.** Every bd command runs with `--readonly`. The only writes are into team mirrors Minuit made itself under its own `mirrors` folder, and it never pushes.
- **Nothing reaches Minuit from another machine without a valid sign-in, unless the owner turns that off.** Minuit listens on `127.0.0.1` only, unless the owner sets `host`. A request that looks remote (its `Host` isn't this computer, it carries a header that Cloudflare or a proxy adds, or, when `host` is a network address, any request not from this computer's loopback address) is refused unless it carries a valid Cloudflare Access token for the configured team and audience, or the owner has set `required = false` in `[auth]` (and, with a network `host`, `allow_anonymous_on_network = true`). A token that is present but invalid is always refused.
- **A project with `readers` is hidden from everyone else who reaches Minuit from another machine.** They can't see it, its issues, its changes or its name on any page, API or the live updates.
- **Text written by agents can't run in the browser.** Titles, descriptions, notes, comments and close reasons are shown as text, never as HTML.
- **No page can make Minuit do anything on the computer, except ask Folio to open a project file.** That is off unless the owner turns it on, and then works only from Minuit's own page opened on that computer.
- **No credentials are stored or sent.** Minuit refuses team remotes with a password or token in the URL, and never prompts for a login.

How each of these works, what Minuit reads and writes, and what has not been tested are in [Privacy and security](docs/privacy-and-security.md).

## Out of scope

- Anything running on the same computer as Minuit can read its pages, as described in [Privacy and security](docs/privacy-and-security.md#on-your-computer-the-default). That is by design.
- Problems in bd, Dolt, Cloudflare or Claude Code themselves; please report those to their projects.
