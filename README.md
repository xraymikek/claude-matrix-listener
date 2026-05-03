# claude-matrix-listener

A tiny daemon that turns a Matrix account into a remote Claude Code REPL.

You DM `@claude:yourserver` from any Matrix client (Element on phone, FluffyChat, etc.) — the daemon runs your message as a one-shot `claude --print` task on the host machine and posts the result back, end-to-end encrypted.

```
You (phone, Element)  ──E2E──►  Matrix homeserver  ──►  listener.py
                                                              │
                                                              ▼
                                                       claude --print "<your msg>"
                                                              │
                                                              ▼
You (phone, Element)  ◄─E2E──   Matrix homeserver  ◄──   stdout
```

That's it. No web UI, no API keys to manage on the client, no SSH session to babysit. Your phone becomes a remote prompt for a Claude Code agent running on a real machine.

## Why this exists

Claude Code is great in a terminal, but you don't always have a terminal. With this daemon, anywhere you have Matrix you have Claude — and because the bridge is your *own* homeserver and a Matrix bot you control, no third-party service ever sees your messages or output.

Pairs especially well with self-hosted Conduit / Synapse on a tiny VPS or LAN box.

## Requirements

- Python 3.11+
- `matrix-nio[e2e]` (which pulls in `python-olm` for libolm)
- A Matrix homeserver you trust (self-hosted recommended)
- A dedicated Matrix user for the bot — e.g. `@claude:yourserver`
- Claude Code CLI (`claude`) installed and authenticated on the host

```bash
pip install 'matrix-nio[e2e]'
```

System packages typically needed for libolm:

```bash
apt install libolm-dev build-essential   # Debian/Ubuntu
brew install libolm                      # macOS
```

## Setup

1. **Create the bot's Matrix account** on your homeserver (e.g. Element → Register, or via your homeserver admin tool). Note the password.

2. **Pick allowlisted senders.** Only these Matrix user IDs will be allowed to invoke Claude. Everyone else is silently ignored.

3. **Stash the password.** The daemon reads it once, exchanges it for an access token, and never reads it again.

   ```bash
   sudo mkdir -p /var/lib/claude-matrix-listener
   sudo chmod 700 /var/lib/claude-matrix-listener
   sudo bash -c 'echo "your-bot-password" > /var/lib/claude-matrix-listener/password'
   sudo chmod 600 /var/lib/claude-matrix-listener/password
   ```

4. **Configure environment.** Copy `.env.example` to `.env` and fill in:

   ```bash
   MATRIX_HOMESERVER=https://matrix.example.com
   MATRIX_USER_ID=@claude:example.com
   MATRIX_ALLOWED_SENDERS=@you:example.com,@yourbot:example.com
   ```

5. **Run it.**

   ```bash
   set -a; source .env; set +a
   python3 listener.py
   ```

6. **Use it.** From your Element client, DM `@claude:yourserver` (or invite it to a private room). Anything you send becomes a `claude --print` invocation. The first message after deploy might take 5-10s (initial sync + key upload). Subsequent messages are near-instant.

## Running as a service

See `claude-matrix-listener.service.example` for a systemd unit. After copying:

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now claude-matrix-listener
sudo journalctl -u claude-matrix-listener -f
```

## Configuration reference

| Env var | Required | Default | Notes |
|---|---|---|---|
| `MATRIX_HOMESERVER` | yes | — | Full URL incl. https:// |
| `MATRIX_USER_ID` | yes | — | The bot's MXID |
| `MATRIX_ALLOWED_SENDERS` | yes | — | Comma-separated MXIDs |
| `MATRIX_DEVICE_NAME` | no | `claude-host-listener` | Shown in Element session list |
| `LISTENER_STATE_DIR` | no | `/var/lib/claude-matrix-listener` | Holds password, session, olm store |
| `CLAUDE_BIN` | no | `claude` | Path to Claude Code CLI |
| `CLAUDE_CWD` | no | `$HOME` | Working directory each task runs in |
| `TASK_TIMEOUT_SEC` | no | `300` | Per-task hard timeout |
| `MAX_OUTPUT_CHARS` | no | `30000` | Reply truncation cap |

## Security notes

- **TOFU device trust.** The daemon auto-trusts every device of every allowlisted sender. This is fine on a single-tenant homeserver you control, but if anyone on the homeserver besides you can mint accounts, an attacker could impersonate an allowlisted MXID. Use a private homeserver.
- **Allowlist by MXID, not display name.** Display names are spoofable.
- **Claude runs as whatever user the daemon runs as.** That user's environment, secrets, files, and shell access are all reachable from a Matrix message. Treat this exactly like SSH access — don't allowlist anyone you wouldn't give a shell to.
- **No rate limiting.** Each inbound message spawns a `claude` process. If one of your devices goes haywire and floods, you'll spawn N processes. Consider adding a per-sender rate limit if that worries you.

## License

MIT — see LICENSE.
