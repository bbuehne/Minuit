# Remote access (optional)

Remote access is optional. Without it, Minuit works only on the computer it runs on: it listens on `127.0.0.1`, and it refuses any request that arrives from outside. (To reach it from your own network without a tunnel, see [`host`](configuration.md#host); that is plain HTTP, with no sign-in unless you put one in front.)

This page sets up the one supported way in from another device, such as a phone: a **Cloudflare Tunnel** that carries requests to Minuit, with **Cloudflare Access** in front of it to decide who may sign in. Minuit then checks every request from the tunnel again itself, so a mistake in the tunnel or the Access policy doesn't leave it open. How that check works is in [privacy and security](privacy-and-security.md#from-other-devices-optional).

The steps below were done on Windows, with `cloudflared` as a Windows service. You need a Cloudflare account and a domain on Cloudflare.

## 1. Create the tunnel

1. Install `cloudflared` and run it as a Windows service, following Cloudflare's tunnel documentation.
2. Create a tunnel and give it a public hostname, for example `minuit.example.com`, routed to:

   ```
   http://127.0.0.1:8765
   ```

   Use your own port if you changed it (see [`port`](configuration.md#port)).
3. Leave the tunnel's **HTTP Host Header** setting alone. Minuit recognises a request from the tunnel by its host name and by the headers Cloudflare adds.

As an extra safeguard you can set [`proxy_port`](configuration.md#proxy_port) in `config.toml`, restart Minuit, and route the tunnel to that port instead. Minuit then treats everything that arrives there as coming from outside, whatever its headers say. [Open in Folio](configuration.md#folio-open-a-file-in-folio-optional) needs this.

At this point, opening the hostname gives **Forbidden: remote access is not configured**. That is Minuit refusing the request, which is what you want until the next steps are done.

## 2. Put Cloudflare Access in front

1. In Cloudflare Zero Trust, create a **self-hosted application** for the same hostname.
2. Give it a policy that allows only you (or only the people who should see your projects), for example by email address.
3. Note two values:
   - your **team domain**, such as `yourteam.cloudflareaccess.com`
   - the application's **Application Audience (AUD) tag**

## 3. Tell Minuit about it

Add an `[auth]` section to Minuit's `config.toml`:

```toml
[auth]
provider = "cloudflare-access"
team_domain = "yourteam.cloudflareaccess.com"
audience = "the application's AUD tag"
```

Save the file. Minuit applies it within a few seconds; no restart is needed. The settings are described in the [configuration reference](configuration.md#auth-sign-in-optional). Neither value is a secret. (An older `[access]` section with the same two values works the same way.)

Now:

- A request through the tunnel is let in only if it carries a valid Cloudflare Access token for that application. Anything else gets **403 Forbidden**.
- Requests made on this computer don't need a token.
- Without `[auth]` or `[access]`, every request through the tunnel is refused.
- If you set `required = false`, a request through the tunnel with no token is let in too. Cloudflare Access still stops people at Cloudflare's edge, so that mostly matters if the Access policy is wrong or missing. Also set [`hostnames`](configuration.md#hostnames) then, so that no web page can reach Minuit under a name of its own. Leave `required` at its default unless you have a reason.

## 4. Install it on your phone (optional)

You can use Minuit in the phone's browser without installing it. To install it as an app:

1. Turn the app on in `config.toml` (it applies within a few seconds):

   ```toml
   [features]
   pwa = true
   ```

2. Open the hostname in the phone's browser and sign in through Cloudflare Access.
3. Use the browser's **Add to Home screen** (or **Install app**).

The installed app opens like any other app. When it can't reach Minuit (the computer is asleep or off), it keeps showing the last state it saw, with a **PC offline since …** banner. It reconnects by itself when the computer is back.

The installed app keeps copies of the pages it has shown, including issue titles and text, on the phone. Setting `pwa = false` later removes them from each device the next time it opens Minuit. See [privacy and security](privacy-and-security.md#data-kept-on-your-devices).

## Keeping `cloudflared` updated

`cloudflared` doesn't update itself on Windows, however you installed it (Cloudflare's [run parameters](https://developers.cloudflare.com/tunnel/reference/run-parameters/#autoupdate-freq) say so). How you update it depends on how you installed it:

- **Installed with a package manager** (for example `winget install Cloudflare.cloudflared`): update it the same way, such as `winget upgrade Cloudflare.cloudflared`. Check afterwards that the Windows service still points at the installed program.
- **Installed by copying Cloudflare's standalone program**: nothing updates it for you. To update, download the new release from Cloudflare, check its checksum against the one Cloudflare publishes, stop the service, replace the program, and start the service again.

## If something goes wrong

The messages you may see, and their fixes, are in [troubleshooting](troubleshooting.md#remote-access-and-the-installed-app).

## What is untested

- macOS and Linux as the computer running Minuit and `cloudflared`.
- Ways in other than Cloudflare Tunnel and Access. Another sign-in service that passes a signed token can be used with [`provider = "jwt"`](configuration.md#another-sign-in-service-provider--jwt); the check is tested with tokens signed locally, not against any particular service. Point another proxy or port forward at [`proxy_port`](configuration.md#proxy_port), and read [what a proxy must do](configuration.md#what-a-proxy-must-do) first: on the ordinary port, one that hides where a request came from lets visitors in without signing in. Minuit refuses requests that don't come from this computer unless they carry a valid token, or you turn that off.
