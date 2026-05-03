#!/usr/bin/env python3
"""
Claude Matrix listener — bridges a Matrix room to a local Claude Code CLI.

When an allowlisted sender drops a message in any joined room, the daemon runs
the message body as a one-shot `claude --print` task and posts the result
back, end-to-end encrypted via matrix-nio + libolm.

Identity, homeserver, and allowlist are all env-configurable. See README.md.

Pattern: a single dedicated Matrix user ("the bot") is logged in once via
password (cached as an access token thereafter). It TOFU-trusts every device
of every allowlisted sender on a single-tenant homeserver — fine for
self-hosted, do NOT use as-is on a multi-tenant server.
"""
import asyncio
import json
import os
import subprocess
import sys
import time
import traceback
from pathlib import Path

STARTUP_MS = int(time.time() * 1000)

from nio import (
    AsyncClient,
    AsyncClientConfig,
    InviteMemberEvent,
    LoginResponse,
    MatrixRoom,
    MegolmEvent,
    RoomMessageText,
)

# --- config from environment ------------------------------------------------
HOMESERVER = os.environ["MATRIX_HOMESERVER"]            # e.g. https://matrix.example.com
USER_ID = os.environ["MATRIX_USER_ID"]                  # e.g. @claude:example.com
DEVICE_NAME = os.environ.get("MATRIX_DEVICE_NAME", "claude-host-listener")
ALLOWED_SENDERS = {s.strip() for s in os.environ["MATRIX_ALLOWED_SENDERS"].split(",") if s.strip()}

BASE_DIR = os.environ.get("LISTENER_STATE_DIR", "/var/lib/claude-matrix-listener")
PASSWORD_FILE = f"{BASE_DIR}/password"
SESSION_FILE = f"{BASE_DIR}/session.json"
STORE_DIR = f"{BASE_DIR}/store"

CLAUDE_BIN = os.environ.get("CLAUDE_BIN", "claude")
TASK_TIMEOUT = int(os.environ.get("TASK_TIMEOUT_SEC", "300"))
MAX_OUTPUT = int(os.environ.get("MAX_OUTPUT_CHARS", "30000"))


def log(msg):
    print(msg, flush=True)


def save_session(user_id, device_id, access_token):
    Path(SESSION_FILE).write_text(json.dumps({
        "user_id": user_id,
        "device_id": device_id,
        "access_token": access_token,
    }))
    os.chmod(SESSION_FILE, 0o600)


def load_session():
    if not os.path.exists(SESSION_FILE):
        return None
    return json.loads(Path(SESSION_FILE).read_text())


def trust_allowed_devices(client: AsyncClient) -> int:
    n = 0
    for sender in ALLOWED_SENDERS:
        if sender not in client.device_store.users:
            continue
        for device_id, device in client.device_store[sender].items():
            if not device.verified:
                client.verify_device(device)
                log(f"[trust] {sender}:{device_id} verified")
                n += 1
    return n


async def run_claude(prompt: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        CLAUDE_BIN, "--print", prompt,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env={**os.environ},
        cwd=os.environ.get("CLAUDE_CWD", os.path.expanduser("~")),
    )
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=TASK_TIMEOUT)
    except asyncio.TimeoutError:
        proc.kill()
        return f"[claude timed out after {TASK_TIMEOUT}s]"
    out = (stdout or b"").decode(errors="replace").strip()
    if not out:
        out = f"[no output, exit {proc.returncode}]"
    elif proc.returncode != 0:
        out = f"{out}\n[exit {proc.returncode}]"
    if len(out) > MAX_OUTPUT:
        out = out[:MAX_OUTPUT] + "\n…[truncated]"
    return out


async def main():
    Path(STORE_DIR).mkdir(parents=True, exist_ok=True)
    os.chmod(STORE_DIR, 0o700)

    config = AsyncClientConfig(
        store_sync_tokens=True,
        encryption_enabled=True,
    )

    sess = load_session()
    if sess:
        client = AsyncClient(
            HOMESERVER,
            sess["user_id"],
            device_id=sess["device_id"],
            store_path=STORE_DIR,
            config=config,
        )
        client.restore_login(
            user_id=sess["user_id"],
            device_id=sess["device_id"],
            access_token=sess["access_token"],
        )
        client.load_store()
        log(f"[start] resumed user={client.user_id} device={client.device_id}")
    else:
        client = AsyncClient(
            HOMESERVER,
            USER_ID,
            store_path=STORE_DIR,
            config=config,
        )
        password = Path(PASSWORD_FILE).read_text().strip()
        resp = await client.login(password, device_name=DEVICE_NAME)
        if not isinstance(resp, LoginResponse):
            log(f"[login-fail] {resp}")
            await client.close()
            sys.exit(1)
        save_session(client.user_id, client.device_id, client.access_token)
        log(f"[start] logged in user={client.user_id} device={client.device_id}")

    async def reply(room_id: str, text: str):
        await client.sync(timeout=5000)
        trust_allowed_devices(client)
        try:
            r = await client.room_send(
                room_id=room_id,
                message_type="m.room.message",
                content={"msgtype": "m.text", "body": text},
                ignore_unverified_devices=True,
            )
            log(f"[send] {room_id}: ok ({getattr(r, 'event_id', '?')})")
        except Exception as e:
            log(f"[send-fail] {room_id}: {e}\n{traceback.format_exc()}")

    async def on_invite(room: MatrixRoom, event: InviteMemberEvent):
        if event.state_key != client.user_id:
            return
        if event.sender not in ALLOWED_SENDERS:
            log(f"[invite-ignored] from {event.sender} to {room.room_id}")
            return
        log(f"[invite] joining {room.room_id} (from {event.sender})")
        result = await client.join(room.room_id)
        log(f"[invite] join result: {result}")

    async def on_text(room: MatrixRoom, event: RoomMessageText):
        if event.sender == client.user_id:
            return
        if event.sender not in ALLOWED_SENDERS:
            return
        ts = getattr(event, "server_timestamp", 0) or 0
        if ts and ts < STARTUP_MS:
            log(f"[skip-backlog] {room.room_id} {event.sender} ts={ts} startup={STARTUP_MS}")
            return
        body = (event.body or "").strip()
        if not body:
            return
        log(f"[recv] {room.room_id} {event.sender}: {body[:120]}")
        try:
            output = await run_claude(body)
        except Exception as e:
            output = f"[listener error] {e}"
            log(f"[run-fail] {e}\n{traceback.format_exc()}")
        await reply(room.room_id, output)

    async def on_megolm(room: MatrixRoom, event: MegolmEvent):
        log(f"[decrypt-fail] {room.room_id} from {event.sender}: {event}")

    client.add_event_callback(on_text, RoomMessageText)
    client.add_event_callback(on_invite, InviteMemberEvent)
    client.add_event_callback(on_megolm, MegolmEvent)

    log("[sync] initial full sync...")
    await client.sync(timeout=30000, full_state=True)
    if client.should_upload_keys:
        await client.keys_upload()
    if client.should_query_keys:
        await client.keys_query()
    trust_allowed_devices(client)
    log(f"[ready] listening for {sorted(ALLOWED_SENDERS)}; rooms={list(client.rooms.keys())}")

    try:
        await client.sync_forever(timeout=30000, full_state=False)
    except KeyboardInterrupt:
        pass
    finally:
        await client.close()


if __name__ == "__main__":
    asyncio.run(main())
