# Run Minuit at login (optional)

This is optional. Without it, Minuit runs while you keep `uv run minuit` open in a terminal, and stops when you close it.

## Windows

A script in the repository registers a Task Scheduler task named **Minuit**. The task:

- starts Minuit when you log on, under your own account, so bd sees your `PATH`, settings and repos;
- runs with no window;
- starts Minuit again if it stops: after 5 seconds, then waiting longer each time it stops again soon after starting, up to 60 seconds;
- stops Minuit completely when you stop the task.

It runs `uv run minuit` in your clone of the repository, so it needs a clone (see [getting started](getting-started.md)) and `uv` on your `PATH`. No administrator rights are needed.

### Install

In PowerShell, from the repository folder:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-startup.ps1
```

Then start it now, without logging off:

```powershell
Start-ScheduledTask -TaskName Minuit
```

Open <http://127.0.0.1:8765/> to check it is running.

Run the install script again whenever you want to replace the task, for example after moving the repository. If you first created the task from an administrator PowerShell window, you have to replace it from one too; otherwise Windows says "Access is denied" (0x80070005).

### Stop, start and remove

Stop Minuit:

```powershell
Stop-ScheduledTask -TaskName Minuit
```

Start it again:

```powershell
Start-ScheduledTask -TaskName Minuit
```

Remove the task, so Minuit no longer starts at login:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\install-startup.ps1 -Remove
```

### Seeing what it is doing

The task has no window, so Minuit's log isn't shown anywhere. To see the log, stop the task and run Minuit in a terminal instead:

```powershell
Stop-ScheduledTask -TaskName Minuit
uv run minuit
```

When you're done, close the terminal and start the task again. More help is in [troubleshooting](troubleshooting.md).

### Updating Minuit

After you update the clone (`git pull`), restart the task so Minuit runs the new code. Changes to `config.toml` don't need a restart (see the [configuration reference](configuration.md#changes-while-minuit-runs)).

## macOS and Linux

> **Untested.** These steps have not been run on a Mac or a Linux computer. The files the script writes are checked automatically on each change (`plutil -lint` on macOS, `systemd-analyze verify` on Linux), but nobody has yet logged in and seen Minuit start. If you try it, please report what happens.

A script in the repository installs a **launchd agent** on macOS or a **systemd user unit** on Linux. Either one:

- starts Minuit when you log in, under your own account;
- runs `uv run minuit` in your clone, with the `PATH` you had when you ran the script, so bd is found the same way as in your terminal;
- starts Minuit again if it stops (after 10 seconds on macOS, 5 on Linux);
- stops Minuit and everything it started when you stop it.

It needs a clone (see [getting started](getting-started.md)) and `uv` on your `PATH`. No administrator rights are needed.

### Install

In a terminal, from the repository folder:

```sh
sh scripts/install-startup.sh
```

It installs the file and starts Minuit now. Open <http://127.0.0.1:8765/> to check it is running.

- **macOS:** the file is `~/Library/LaunchAgents/minuit.plist`, and Minuit's log goes to `~/Library/Logs/minuit.log`.
- **Linux:** the file is `~/.config/systemd/user/minuit.service`, and the log is in the journal: `journalctl --user -u minuit`. A user unit runs while you are logged in. To keep Minuit running after you log out, run `loginctl enable-linger` once.

To see the file without installing anything:

```sh
sh scripts/install-startup.sh --print
```

Run the install again after moving the repository, or after your `PATH` changes in a way bd depends on.

### Stop, start and remove

| | macOS | Linux |
|---|---|---|
| Stop | `launchctl bootout gui/$(id -u)/minuit` | `systemctl --user stop minuit` |
| Start | `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/minuit.plist` | `systemctl --user start minuit` |
| Restart | stop, then start | `systemctl --user restart minuit` |

Remove it, so Minuit no longer starts at login:

```sh
sh scripts/install-startup.sh --remove
```

### Updating Minuit

After you update the clone (`git pull`), restart Minuit so it runs the new code. Changes to `config.toml` don't need a restart.
