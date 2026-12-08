"""
Inkwell bridge: OpenAI-compatible API -> Claude Code CLI.

Open WebUI talks to this service as if it were an OpenAI endpoint. Every request becomes a
one-shot `claude -p` call: no tools, no MCP, no CLAUDE.md, nothing saved on disk (the chat
history lives in Open WebUI).

Auth for Claude (whichever is set in the environment):
  CLAUDE_CODE_OAUTH_TOKEN  - Claude subscription token from `claude setup-token`
  ANTHROPIC_API_KEY        - Anthropic API key (pay per token; the right choice for a team)

Bridge settings:
  BRIDGE_API_KEY        - if set, callers must send `Authorization: Bearer <key>`
  BRIDGE_HOST / PORT    - listen address (default 127.0.0.1:8765)
  BRIDGE_CONCURRENCY    - max parallel claude processes (default 4)
  CLAUDE_BIN            - path to the claude binary (default: found on PATH)
"""
import asyncio
import hmac
import json
import os
import shutil
import time
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse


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
API_KEY = os.environ.get("BRIDGE_API_KEY", "")
SEM = asyncio.Semaphore(int(os.environ.get("BRIDGE_CONCURRENCY", "4")))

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

app = FastAPI(title="inkwell-bridge")


def _check_auth(req: Request):
    if not API_KEY:
        return
    got = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not hmac.compare_digest(got, API_KEY):
        raise HTTPException(status_code=401, detail="invalid bridge api key")


def _text(content) -> str:
    if isinstance(content, str):
        return content
    parts = []
    for p in content or []:
        if isinstance(p, dict) and p.get("type") == "text":
            parts.append(p.get("text", ""))
        elif isinstance(p, dict) and p.get("type") == "image_url":
            parts.append("[image omitted: the bridge passes text only]")
    return "\n".join(parts)


def build_prompt(messages):
    system = [_text(m["content"]) for m in messages if m.get("role") == "system"]
    convo = [m for m in messages if m.get("role") in ("user", "assistant")]
    if len(convo) == 1:
        prompt = _text(convo[0]["content"])
    else:
        lines = ["Below is our conversation so far. Reply to the last user message.\n"]
        for m in convo:
            tag = "user" if m["role"] == "user" else "assistant"
            lines.append(f"<{tag}>\n{_text(m['content'])}\n</{tag}>")
        prompt = "\n".join(lines)
    return ("\n\n".join(system) or DEFAULT_SYSTEM), prompt


async def run_claude(model_alias, system, prompt):
    args = [
        CLAUDE, "-p",
        "--output-format", "stream-json", "--verbose", "--include-partial-messages",
        "--model", model_alias,
        "--tools", "",
        "--safe-mode",
        "--strict-mcp-config",
        "--no-session-persistence",
        "--system-prompt", system,
    ]
    async with SEM:
        proc = await asyncio.create_subprocess_exec(
            *args, cwd=WORKDIR,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE, limit=16 * 1024 * 1024,
        )
        proc.stdin.write(prompt.encode("utf-8"))
        await proc.stdin.drain()
        proc.stdin.close()
        try:
            async for raw in proc.stdout:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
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
                err = (await proc.stderr.read()).decode("utf-8", "replace")
                if err.strip():
                    yield ("error", err.strip()[-2000:])
        finally:
            if proc.returncode is None:
                proc.kill()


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
    system, prompt = build_prompt(body.get("messages", []))
    cid = "chatcmpl-" + uuid.uuid4().hex
    created = int(time.time())

    def chunk(delta, finish=None):
        return "data: " + json.dumps({
            "id": cid, "object": "chat.completion.chunk", "created": created, "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }, ensure_ascii=False) + "\n\n"

    if body.get("stream"):
        async def gen():
            yield chunk({"role": "assistant"})
            async for kind, val in run_claude(alias, system, prompt):
                if kind == "text":
                    yield chunk({"content": val})
                elif kind == "error":
                    yield chunk({"content": f"\n\n[bridge error] {val}"})
            yield chunk({}, "stop")
            yield "data: [DONE]\n\n"
        return StreamingResponse(gen(), media_type="text/event-stream")

    out, usage = [], {}
    async for kind, val in run_claude(alias, system, prompt):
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
