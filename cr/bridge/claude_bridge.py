"""
Inkwell bridge: OpenAI-compatible API -> Claude Code CLI, done the CoVibeCode way.

Open WebUI sends the whole chat on every request (OpenAI style). Re-sending it as one big text
would defeat Claude's prompt cache and drop images. Instead the bridge keeps real Claude Code
sessions and only sends the NEW user message:

  * messages go in via `--input-format stream-json` as real Anthropic content blocks
    (text, images, PDFs), not as a flattened transcript;
  * after every turn we remember "conversation state -> Claude session id";
  * the next request whose history matches a remembered state resumes it with
    `--resume <id> --fork-session` and sends only the last user message, so the history
    is read from the prompt cache instead of being re-written;
  * forking makes every remembered state immutable, so regenerate / edit-last-message /
    branching in Open WebUI just fork from the right point;
  * no match (old chat, edited history, bridge restarted without its volume) -> one
    "replay" turn with the transcript, after which the chat is cached again.

The state key = system prompt + roles + assistant replies. User texts are left out on purpose:
Open WebUI injects RAG context into user messages, which would otherwise never match.

Auth for Claude: every Inkwell user signs in with their OWN Claude account on /claude-auth/
(see claude_login.py). Open WebUI tells us who is asking (ENABLE_FORWARD_USER_INFO_HEADERS ->
X-OpenWebUI-User-Id); each user's claude runs with their own CLAUDE_CONFIG_DIR. No shared account:
server-wide CLAUDE_CODE_OAUTH_TOKEN / ANTHROPIC_API_KEY are deliberately ignored.

Settings:
  BRIDGE_API_KEY           - if set, callers must send `Authorization: Bearer <key>`
  BRIDGE_HOST / PORT       - listen address (default 127.0.0.1:8765)
  BRIDGE_CONCURRENCY       - max parallel claude processes (default 4)
  BRIDGE_STATE_DIR         - where the state map lives (default ~/.claude)
  BRIDGE_SESSION_TTL_DAYS  - forget sessions not used for this long (default 30)
  CLAUDE_BIN               - path to the claude binary (default: found on PATH)
"""
import asyncio
import base64
import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import sqlite3
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

import claude_login

log = logging.getLogger("bridge")
logging.basicConfig(level=os.environ.get("BRIDGE_LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(message)s")


def _find_claude() -> str:
    if os.environ.get("CLAUDE_BIN"):
        return os.environ["CLAUDE_BIN"]
    win_npm = r"C:\nvm4w\nodejs\node_modules\@anthropic-ai\claude-code\bin\claude.exe"
    if os.name == "nt" and os.path.exists(win_npm):
        return win_npm  # call the exe directly: claude.cmd mangles arguments
    return shutil.which("claude.exe") or shutil.which("claude") or "claude"


CLAUDE = _find_claude()
WORKDIR = os.environ.get(
    "BRIDGE_WORKDIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "claude_workdir")
)
os.makedirs(WORKDIR, exist_ok=True)
STATE_DIR = Path(os.environ.get("BRIDGE_STATE_DIR", Path.home() / ".claude"))
STATE_DIR.mkdir(parents=True, exist_ok=True)
API_KEY = os.environ.get("BRIDGE_API_KEY", "")
SEM = asyncio.Semaphore(int(os.environ.get("BRIDGE_CONCURRENCY", "4")))
TTL = float(os.environ.get("BRIDGE_SESSION_TTL_DAYS", "30")) * 86400

MODELS = {
    "claude-opus": "opus",
    "claude-sonnet": "sonnet",
    "claude-haiku": "haiku",
    "claude-fable": "fable",
}
DEFAULT_SYSTEM = (
    "You are Claude, a helpful assistant made by Anthropic. "
    "Answer in the user's language. Use Markdown when it helps."
)
IMAGE_TYPES = {"image/png", "image/jpeg", "image/gif", "image/webp"}
DATA_URL = re.compile(r"^data:([\w/+.-]+);base64,(.*)$", re.S)

app = FastAPI(title="inkwell-bridge")
claude_login.init(CLAUDE, WORKDIR, STATE_DIR / "users")
app.include_router(claude_login.router)


# ---------------------------------------------------------------- state map

class StateMap:
    def __init__(self, path: Path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.execute(
            "create table if not exists state (key text primary key, session text not null, used real not null)"
        )
        self.db.commit()

    def get(self, key):
        row = self.db.execute("select session from state where key=?", (key,)).fetchone()
        if row:
            self.db.execute("update state set used=? where key=?", (time.time(), key))
            self.db.commit()
        return row[0] if row else None

    def put(self, key, session):
        self.db.execute("insert or replace into state values (?,?,?)", (key, session, time.time()))
        self.db.commit()

    def drop(self, key):
        self.db.execute("delete from state where key=?", (key,))
        self.db.commit()

    def expire(self):
        cutoff = time.time() - TTL
        self.db.execute("delete from state where used < ?", (cutoff,))
        self.db.commit()
        live = {r[0] for r in self.db.execute("select session from state")}
        removed = 0
        # ONLY the bridge's own project dir (Claude Code names it after the cwd), never the
        # user's other Claude Code sessions.
        own = re.sub(r"[^A-Za-z0-9]", "-", os.path.abspath(WORKDIR))
        for f in (STATE_DIR / "users").glob(f"*/projects/{own}/*.jsonl"):
            if f.stem not in live and f.stat().st_mtime < time.time() - 3600:
                f.unlink(missing_ok=True)
                removed += 1
        return removed


STATE = StateMap(STATE_DIR / "bridge-state.sqlite")


def state_key(uid: str, system: str, convo: list) -> str:
    h = hashlib.sha256(uid.encode() + b"" + system.encode())
    for m in convo:
        h.update(b"\x00" + m["role"].encode())
        if m["role"] == "assistant":
            h.update(b"\x01" + _plain_text(m.get("content")).strip().encode())
    return h.hexdigest()


# ---------------------------------------------------------------- content conversion

def _plain_text(content) -> str:
    if isinstance(content, str):
        return content
    return "\n".join(p.get("text", "") for p in content or [] if isinstance(p, dict) and p.get("type") == "text")


def to_blocks(content) -> list:
    """OpenAI message content -> Anthropic content blocks (text, image, document)."""
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks = []
    for p in content or []:
        if not isinstance(p, dict):
            continue
        t = p.get("type")
        if t == "text" and p.get("text"):
            blocks.append({"type": "text", "text": p["text"]})
        elif t == "image_url":
            url = (p.get("image_url") or {}).get("url", "")
            m = DATA_URL.match(url)
            if m and m.group(1) in IMAGE_TYPES:
                blocks.append({"type": "image",
                               "source": {"type": "base64", "media_type": m.group(1), "data": m.group(2)}})
            elif url.startswith("http"):
                blocks.append({"type": "image", "source": {"type": "url", "url": url}})
        elif t == "file":
            data = (p.get("file") or {}).get("file_data", "")
            m = DATA_URL.match(data)
            if m and m.group(1) == "application/pdf":
                blocks.append({"type": "document",
                               "source": {"type": "base64", "media_type": "application/pdf", "data": m.group(2)}})
    return blocks


def transcript_blocks(convo: list) -> list:
    """Fallback when there is no session to resume: history as text + the last message's own blocks."""
    lines = ["Below is our conversation so far. Reply to the last user message.\n"]
    for m in convo[:-1]:
        lines.append(f"<{m['role']}>\n{_plain_text(m.get('content'))}\n</{m['role']}>")
    lines.append("<user> (the last message follows)")
    return [{"type": "text", "text": "\n".join(lines)}] + to_blocks(convo[-1].get("content"))


# ---------------------------------------------------------------- claude process

async def run_claude(uid, model_alias, system, blocks, resume=None):
    """Yields ("text", str) / ("session", id) / ("error", str) / ("usage", dict)."""
    args = [
        CLAUDE, "-p",
        "--input-format", "stream-json",
        "--output-format", "stream-json", "--verbose", "--include-partial-messages",
        "--model", model_alias,
        "--tools", "",
        "--safe-mode",
        "--strict-mcp-config",
        "--system-prompt", system,
    ]
    if resume:
        args += ["--resume", resume, "--fork-session"]
    msg = {"type": "user", "uuid": str(uuid.uuid4()),
           "message": {"role": "user", "content": blocks}}
    async with SEM:
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=WORKDIR, env=claude_login.claude_env(uid),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=64 * 1024 * 1024,
        )
        proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
        session_sent = False
        try:
            async for raw in proc.stdout:
                try:
                    ev = json.loads(raw)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                sid = ev.get("session_id")
                if sid and not session_sent:
                    session_sent = True
                    yield ("session", sid)
                if ev.get("type") == "stream_event":
                    e = ev.get("event", {})
                    if e.get("type") == "content_block_delta" and e["delta"].get("type") == "text_delta":
                        yield ("text", e["delta"]["text"])
                elif ev.get("type") == "result":
                    if ev.get("is_error"):
                        yield ("error", str(ev.get("result") or ev.get("subtype")))
                    yield ("usage", ev.get("usage") or {})
            await proc.wait()
            if proc.returncode not in (0, None):
                err = (await proc.stderr.read()).decode("utf-8", "replace").strip()
                yield ("error", err[-2000:] or f"claude exited with {proc.returncode}")
        finally:
            if proc.returncode is None:
                proc.kill()


async def converse(uid, model_alias, messages):
    """Resume when possible, fall back to a transcript replay; remember the new state."""
    system = "\n\n".join(_plain_text(m["content"]) for m in messages if m.get("role") == "system") or DEFAULT_SYSTEM
    convo = [m for m in messages if m.get("role") in ("user", "assistant")]
    if not convo or convo[-1]["role"] != "user":
        yield ("error", "last message must be from the user")
        return

    prefix_key = state_key(uid, system, convo[:-1])
    resume = STATE.get(prefix_key) if len(convo) > 1 else None
    attempts = [("resume", resume)] if resume else []
    attempts.append(("replay" if len(convo) > 1 else "new", None))

    for mode, sid in attempts:
        blocks = to_blocks(convo[-1].get("content")) if mode != "replay" else transcript_blocks(convo)
        out, session, failed = [], None, None
        async for kind, val in run_claude(uid, model_alias, system, blocks, resume=sid):
            if kind == "session":
                session = val
            elif kind == "text":
                out.append(val)
                yield ("text", val)
            elif kind == "error":
                failed = val
            elif kind == "usage":
                log.info("turn mode=%s model=%s in=%s cache_read=%s cache_write=%s out=%s",
                         mode, model_alias, val.get("input_tokens"), val.get("cache_read_input_tokens"),
                         val.get("cache_creation_input_tokens"), val.get("output_tokens"))
                yield ("usage", val)
        if failed and not out and mode == "resume":
            log.warning("resume of %s failed (%s), replaying", sid, failed[:200])
            STATE.drop(prefix_key)
            continue
        if failed:
            if not out and not await claude_login.login_for(uid).logged_in():
                failed = ("Ваш Claude не подключён. Подключите свой аккаунт Claude: "
                          + claude_login.public_url())
            elif not out and re.search(r"\b401\b|authenticat|oauth|/login", failed, re.I):
                # credentials exist but Claude rejects them (revoked/expired): the plain page would
                # just say "Готово", so send the user to the one with the reconnect button
                log.warning("claude rejected the sign-in of user %s: %s", uid, failed[:200])
                failed = "Вход в Claude устарел. Подключите аккаунт заново: " + claude_login.public_url(manage=True)
            yield ("error", failed)
        if session and out and not failed:
            reply = {"role": "assistant", "content": "".join(out)}
            STATE.put(state_key(uid, system, convo + [reply]), session)
        return


async def _janitor():
    while True:
        try:
            n = STATE.expire()
            if n:
                log.info("janitor: removed %d stale session files", n)
        except Exception as e:  # never let cleanup kill the service
            log.warning("janitor: %s", e)
        await asyncio.sleep(3600)


@asynccontextmanager
async def _lifespan(_app):
    task = asyncio.create_task(_janitor())
    yield
    task.cancel()


app.router.lifespan_context = _lifespan


# ---------------------------------------------------------------- HTTP

def _check_auth(req: Request):
    if not API_KEY:
        return
    got = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(got, API_KEY):
        raise HTTPException(status_code=401, detail="invalid bridge api key")


@app.get("/health")
async def health():
    return {"status": True}


@app.get("/v1/models")
async def models(req: Request):
    _check_auth(req)
    now = int(time.time())
    return {"object": "list", "data": [
        {"id": k, "object": "model", "created": now, "owned_by": "anthropic"} for k in MODELS
    ]}


@app.post("/v1/chat/completions")
async def chat(req: Request):
    _check_auth(req)
    body = await req.json()
    model = body.get("model", "claude-sonnet")
    alias = MODELS.get(model, model)
    messages = body.get("messages", [])
    uid = req.headers.get("x-openwebui-user-id", "").strip()
    cid = "chatcmpl-" + uuid.uuid4().hex
    created = int(time.time())

    def chunk(delta, finish=None):
        return "data: " + json.dumps({
            "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }, ensure_ascii=False) + "\n\n"

    async def turns():
        if not uid:  # Open WebUI must forward the user (ENABLE_FORWARD_USER_INFO_HEADERS)
            yield ("error", "bridge: request has no X-OpenWebUI-User-Id, cannot pick the user's Claude account")
            return
        async for ev in converse(uid, alias, messages):
            yield ev

    if body.get("stream"):
        async def gen():
            yield chunk({"role": "assistant"})
            async for kind, val in turns():
                if kind == "text":
                    yield chunk({"content": val})
                elif kind == "error":
                    yield chunk({"content": f"\n\n[bridge error] {val}"})
            yield chunk({}, "stop")
            yield "data: [DONE]\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    out, usage = [], {}
    async for kind, val in turns():
        if kind == "text":
            out.append(val)
        elif kind == "error":
            out.append(f"\n\n[bridge error] {val}")
        elif kind == "usage":
            usage = val
    return JSONResponse({
        "id": cid, "object": "chat.completion", "created": created, "model": model,
        "choices": [{"index": 0, "message": {"role": "assistant", "content": "".join(out)},
                     "finish_reason": "stop"}],
        "usage": {"prompt_tokens": usage.get("input_tokens", 0),
                  "completion_tokens": usage.get("output_tokens", 0),
                  "total_tokens": usage.get("input_tokens", 0) + usage.get("output_tokens", 0)},
    })


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=os.environ.get("BRIDGE_HOST", "127.0.0.1"),
                port=int(os.environ.get("BRIDGE_PORT", "8765")))
