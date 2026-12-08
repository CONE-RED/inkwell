"""
"Connect Claude" page for the bridge: the same OAuth sign-in CoVibeCode does locally
(`claude auth login`), driven from the browser because the bridge runs on a server.

  GET  /claude-auth/         page (admin of Inkwell only)
  GET  /claude-auth/status   {loggedIn, email, ...} from `claude auth status`
  POST /claude-auth/start    spawns `claude auth login`, returns the claude.ai URL
  POST /claude-auth/code     feeds the code claude.ai shows back into that process
  POST /claude-auth/logout   `claude auth logout`

Credentials land in CLAUDE_CONFIG_DIR (the claude-sessions volume), so they survive restarts
and the CLI refreshes the token by itself, exactly like a local Claude Code install.

Who may use it: the caller's Open WebUI session (the `token` cookie) is checked against
Open WebUI itself (BRIDGE_WEBUI_URL /api/v1/auths/) and must belong to an admin.
POSTs must also come from BRIDGE_PUBLIC_ORIGIN (CSRF).
"""
import asyncio
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

log = logging.getLogger("bridge.login")

WEBUI_URL = os.environ.get("BRIDGE_WEBUI_URL", "").rstrip("/")
PUBLIC_ORIGIN = os.environ.get("BRIDGE_PUBLIC_ORIGIN", "").rstrip("/")
LOGIN_TTL = 15 * 60
URL_RE = re.compile(r"https://\S+")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")

router = APIRouter(prefix="/claude-auth")


def _clean(s: str) -> str:
    return ANSI_RE.sub("", s).replace("\r", "").strip()


# ---------------------------------------------------------------- access control

def _webui_user(token: str):
    req = urllib.request.Request(WEBUI_URL + "/api/v1/auths/", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r)
    except urllib.error.HTTPError:
        return None


async def require_admin(req: Request, mutating: bool = False):
    if not WEBUI_URL:
        raise HTTPException(503, "BRIDGE_WEBUI_URL is not set")
    if mutating and PUBLIC_ORIGIN and req.headers.get("origin", "").rstrip("/") != PUBLIC_ORIGIN:
        raise HTTPException(403, "bad origin")
    token = req.cookies.get("token") or req.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not token:
        raise HTTPException(401, "not signed in to Inkwell")
    user = await asyncio.to_thread(_webui_user, token)
    if not user:
        raise HTTPException(401, "not signed in to Inkwell")
    if user.get("role") != "admin":
        raise HTTPException(403, "admins only")
    return user


# ---------------------------------------------------------------- claude CLI

class Login:
    """One pending `claude auth login` at a time."""

    def __init__(self, claude_bin, workdir):
        self.claude, self.workdir = claude_bin, workdir
        self.proc = None
        self.out = ""
        self.started = 0.0
        self.lock = asyncio.Lock()

    async def _drain(self, proc):
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            self.out += chunk.decode("utf-8", "replace")

    def _kill(self):
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
        self.proc = None

    async def start(self) -> str:
        async with self.lock:
            self._kill()
            self.out = ""
            self.started = time.time()
            self.proc = await asyncio.create_subprocess_exec(
                self.claude, "auth", "login", "--claudeai", cwd=self.workdir,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, env={**os.environ, "BROWSER": "true"},
            )
            asyncio.create_task(self._drain(self.proc))
            deadline = time.time() + 30
            while time.time() < deadline:
                m = URL_RE.search(_clean(self.out))
                if m and ("Paste code" in self.out or self.proc.returncode is not None):
                    return m.group(0)
                if self.proc.returncode is not None:
                    break
                await asyncio.sleep(0.2)
            out = _clean(self.out)
            self._kill()
            raise HTTPException(502, f"claude auth login did not print a sign-in URL: {out[-500:]}")

    async def submit(self, code: str) -> dict:
        async with self.lock:
            proc = self.proc
            if not proc or proc.returncode is not None or time.time() - self.started > LOGIN_TTL:
                self._kill()
                raise HTTPException(409, "sign-in expired, press Connect again")
            mark = len(self.out)
            proc.stdin.write(code.strip().encode() + b"\n")
            await proc.stdin.drain()
            try:
                await asyncio.wait_for(proc.wait(), 90)
            except asyncio.TimeoutError:
                self._kill()
                raise HTTPException(504, "claude auth login did not finish")
            await asyncio.sleep(0.1)  # let the drain task pick up the last output
            msg = _clean(self.out[mark:])
            self.proc = None
            if proc.returncode != 0:
                raise HTTPException(400, msg or f"login failed (exit {proc.returncode})")
            log.info("claude sign-in completed")
            return {"ok": True, "message": msg}

    async def run(self, *args, timeout=20) -> str:
        p = await asyncio.create_subprocess_exec(
            self.claude, *args, cwd=self.workdir,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT,
        )
        try:
            out, _ = await asyncio.wait_for(p.communicate(), timeout)
        except asyncio.TimeoutError:
            p.kill()
            return ""
        return out.decode("utf-8", "replace")

    async def status(self) -> dict:
        raw = await self.run("auth", "status")
        try:
            s = json.loads(raw[raw.index("{"):])
        except ValueError:
            return {"loggedIn": False, "error": _clean(raw)[-300:]}
        return s

    # cached for the chat error path, so a broken login doesn't spawn a status check per message
    _cache = (0.0, None)

    async def logged_in(self) -> bool:
        t, v = self._cache
        if v is None or time.time() - t > 30:
            v = bool((await self.status()).get("loggedIn"))
            self._cache = (time.time(), v)
        return v


LOGIN: Login = None  # set by the bridge


def init(claude_bin, workdir):
    global LOGIN
    LOGIN = Login(claude_bin, workdir)


def public_url() -> str:
    return (PUBLIC_ORIGIN or "") + "/claude-auth/"


# ---------------------------------------------------------------- HTTP

@router.get("/status")
async def status(req: Request):
    await require_admin(req)
    s = await LOGIN.status()
    LOGIN._cache = (time.time(), bool(s.get("loggedIn")))
    keep = ("loggedIn", "authMethod", "email", "orgName", "subscriptionType", "loginExpiresAt", "error")
    return {k: s[k] for k in keep if k in s}


@router.post("/start")
async def start(req: Request):
    await require_admin(req, mutating=True)
    return {"url": await LOGIN.start()}


@router.post("/code")
async def code(req: Request):
    await require_admin(req, mutating=True)
    body = await req.json()
    c = str(body.get("code", "")).strip()
    if not c or len(c) > 2000:
        raise HTTPException(400, "empty code")
    res = await LOGIN.submit(c)
    LOGIN._cache = (0.0, None)
    return res


@router.post("/logout")
async def logout(req: Request):
    await require_admin(req, mutating=True)
    out = await LOGIN.run("auth", "logout")
    LOGIN._cache = (0.0, None)
    return {"ok": True, "message": _clean(out)}


@router.get("/", response_class=HTMLResponse)
async def page():
    # The page itself is static; every API call behind it checks the admin session.
    return PAGE


PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Inkwell · Подключение Claude</title>
<style>
 :root{color-scheme:light dark;--fg:#1a1a1a;--mut:#6b6b6b;--bg:#fafaf9;--card:#fff;--bd:#e5e5e3;--acc:#c96442}
 @media(prefers-color-scheme:dark){:root{--fg:#ececec;--mut:#9a9a9a;--bg:#171717;--card:#212121;--bd:#333;--acc:#d97757}}
 *{box-sizing:border-box}body{margin:0;font:16px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--fg);
  display:grid;place-items:center;min-height:100vh;padding:24px}
 .card{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:28px;max-width:520px;width:100%}
 h1{font-size:20px;margin:0 0 4px}.mut{color:var(--mut);font-size:14px}
 .st{margin:20px 0;padding:12px 14px;border-radius:10px;border:1px solid var(--bd)}
 .ok{border-color:#3a9a5b}.bad{border-color:var(--acc)}
 button{font:inherit;padding:10px 16px;border-radius:10px;border:0;background:var(--acc);color:#fff;cursor:pointer}
 button.sec{background:transparent;color:var(--fg);border:1px solid var(--bd)}
 button:disabled{opacity:.5;cursor:default}
 input{font:inherit;width:100%;padding:10px 12px;border-radius:10px;border:1px solid var(--bd);background:transparent;color:inherit;margin:8px 0 12px}
 ol{padding-left:20px}li{margin:6px 0}a{color:var(--acc)}.err{color:var(--acc);white-space:pre-wrap;font-size:14px}
 .row{display:flex;gap:8px;flex-wrap:wrap}[hidden]{display:none!important}
</style></head><body><div class="card">
 <h1>Подключение Claude</h1>
 <div class="mut">Inkwell отвечает через вашу подписку Claude — как Claude Code на компьютере.</div>
 <div id="st" class="st">Проверяю…</div>
 <div id="connect" hidden>
  <div class="row"><button id="go">Подключить Claude</button>
   <button id="out" class="sec" hidden>Отключить</button></div>
 </div>
 <div id="step2" hidden>
  <ol><li><a id="link" target="_blank" rel="noopener">Откройте claude.ai</a> и разрешите доступ.</li>
   <li>Скопируйте код, который покажет claude.ai, и вставьте сюда:</li></ol>
  <input id="code" placeholder="Код авторизации" autocomplete="off">
  <div class="row"><button id="send">Готово</button><button id="cancel" class="sec">Отмена</button></div>
 </div>
 <div id="err" class="err"></div>
 <p class="mut"><a href="/">← В Inkwell</a></p>
</div><script>
const $=id=>document.getElementById(id), B='/claude-auth/';
async function api(p,body){
 const r=await fetch(B+p,{method:body?'POST':'GET',credentials:'same-origin',
  headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined});
 const j=await r.json().catch(()=>({}));
 if(r.status===401){location.href='/auth?redirect='+encodeURIComponent(B);throw 0}
 if(!r.ok)throw new Error(j.detail||('HTTP '+r.status));return j}
function err(e){if(e)$('err').textContent=e.message||String(e)}
async function refresh(){
 $('err').textContent='';
 try{const s=await api('status');const st=$('st');
  if(s.loggedIn){st.className='st ok';st.textContent='✓ Claude подключён'+(s.email?' — '+s.email:'')+
    (s.subscriptionType?' ('+s.subscriptionType+')':'')+(s.authMethod&&s.authMethod!=='claude.ai'?' · '+s.authMethod:'');
   $('go').textContent='Переподключить';$('out').hidden=false}
  else{st.className='st bad';st.textContent='Claude не подключён — чат не будет отвечать.';
   $('go').textContent='Подключить Claude';$('out').hidden=true}
  $('connect').hidden=false;$('step2').hidden=true}catch(e){err(e)}}
$('go').onclick=async()=>{$('go').disabled=true;$('err').textContent='';
 try{const {url}=await api('start',{});$('link').href=url;$('connect').hidden=true;$('step2').hidden=false;
  $('code').value='';window.open(url,'_blank','noopener');$('code').focus()}catch(e){err(e)}
 $('go').disabled=false};
$('send').onclick=async()=>{const c=$('code').value.trim();if(!c)return;$('send').disabled=true;
 try{await api('code',{code:c});await refresh()}catch(e){err(e)}$('send').disabled=false};
$('code').onkeydown=e=>{if(e.key==='Enter')$('send').click()};
$('cancel').onclick=refresh;
$('out').onclick=async()=>{if(!confirm('Отключить Claude? Чат перестанет отвечать.'))return;
 try{await api('logout',{});await refresh()}catch(e){err(e)}};
refresh();
</script></body></html>"""
