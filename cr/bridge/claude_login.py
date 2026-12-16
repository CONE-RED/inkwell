"""
"Connect your Claude" page: every Inkwell user signs in with THEIR OWN Claude account, the same
OAuth sign-in Claude Code / CoVibeCode do (`claude auth login`), driven from the browser because
the bridge runs on a server. There is no shared account.

  GET  /claude-auth/         page; once connected it only says "Готово".
                             /claude-auth/?manage=1 has "other account" / "disconnect"
                             ?embed=1&theme=dark|light = the Settings > Claude panel
  GET  /claude-auth/status   {loggedIn, email, ...}; ?quick=1 = cached yes/no only (for the banner)
  POST /claude-auth/start    spawns `claude auth login` for the caller, returns the claude.ai URL
  POST /claude-auth/code     feeds the code claude.ai shows back into that process
  POST /claude-auth/logout   `claude auth logout` for the caller

Each user gets their own CLAUDE_CONFIG_DIR (users/<open-webui user id> in the claude-sessions
volume): credentials, sessions and prompt cache never mix between people, survive restarts, and the
CLI refreshes the token by itself.

Who is calling: the Open WebUI session (`token` cookie) is checked against Open WebUI itself
(BRIDGE_WEBUI_URL /api/v1/auths/); pending users are refused. POSTs must come from
BRIDGE_PUBLIC_ORIGIN (CSRF).
"""
import asyncio
import hashlib
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse

log = logging.getLogger("bridge.login")

WEBUI_URL = os.environ.get("BRIDGE_WEBUI_URL", "").rstrip("/")
PUBLIC_ORIGIN = os.environ.get("BRIDGE_PUBLIC_ORIGIN", "").rstrip("/")
LOGIN_TTL = 15 * 60
URL_RE = re.compile(r"https://\S+")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07")
# a server-wide token/key would silently put everyone on one account
SHARED_AUTH_ENV = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")

router = APIRouter(prefix="/claude-auth")
CLAUDE = WORKDIR = USERS_DIR = None  # set by init()


def init(claude_bin, workdir, users_dir: Path):
    global CLAUDE, WORKDIR, USERS_DIR
    CLAUDE, WORKDIR, USERS_DIR = claude_bin, workdir, users_dir
    USERS_DIR.mkdir(parents=True, exist_ok=True)


def _clean(s: str) -> str:
    return ANSI_RE.sub("", s).replace("\r", "").strip()


def _dir_name(uid: str) -> str:
    return uid if re.fullmatch(r"[A-Za-z0-9_-]{1,64}", uid) else hashlib.sha256(uid.encode()).hexdigest()


def user_dir(uid: str) -> Path:
    """The user's own CLAUDE_CONFIG_DIR (created on first use)."""
    d = USERS_DIR / _dir_name(uid)
    d.mkdir(parents=True, exist_ok=True)
    return d


def claude_env(uid: str) -> dict:
    env = {k: v for k, v in os.environ.items() if k not in SHARED_AUTH_ENV}
    env["CLAUDE_CONFIG_DIR"] = str(user_dir(uid))
    return env


def public_url(manage=False) -> str:
    return (PUBLIC_ORIGIN or "") + "/claude-auth/" + ("?manage=1" if manage else "")


# ---------------------------------------------------------------- who is calling

def _webui_user(token: str):
    req = urllib.request.Request(WEBUI_URL + "/api/v1/auths/", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return json.load(r)
    except urllib.error.HTTPError:
        return None


async def require_user(req: Request, mutating: bool = False) -> str:
    if not WEBUI_URL:
        raise HTTPException(503, "BRIDGE_WEBUI_URL is not set")
    if mutating and PUBLIC_ORIGIN and req.headers.get("origin", "").rstrip("/") != PUBLIC_ORIGIN:
        raise HTTPException(403, "bad origin")
    token = req.cookies.get("token") or req.headers.get("authorization", "").removeprefix("Bearer ").strip()
    user = await asyncio.to_thread(_webui_user, token) if token else None
    if not user or not user.get("id"):
        raise HTTPException(401, "not signed in to Inkwell")
    if user.get("role") not in ("admin", "user"):
        raise HTTPException(403, "your Inkwell account is not approved yet")
    return user["id"]


# ---------------------------------------------------------------- claude CLI, per user

class Login:
    """One user's sign-in: at most one pending `claude auth login`."""

    def __init__(self, uid: str):
        self.uid = uid
        self.proc = None
        self.out = ""
        self.started = 0.0
        self.url = None
        self.lock = asyncio.Lock()
        self.cache = (0.0, None)

    async def _drain(self, proc):
        while True:
            chunk = await proc.stdout.read(4096)
            if not chunk:
                break
            self.out += chunk.decode("utf-8", "replace")

    async def _expire(self, proc):
        await asyncio.sleep(LOGIN_TTL)
        if proc.returncode is None:
            proc.kill()

    def _kill(self):
        if self.proc and self.proc.returncode is None:
            self.proc.kill()
        self.proc = None
        self.url = None

    @property
    def pending(self) -> bool:
        """A sign-in is waiting for its code (survives the page reloading, e.g. on a phone)."""
        return bool(self.url and self.proc and self.proc.returncode is None
                    and time.time() - self.started < LOGIN_TTL)

    async def start(self) -> str:
        async with self.lock:
            self._kill()
            self.out = ""
            self.started = time.time()
            self.proc = await asyncio.create_subprocess_exec(
                CLAUDE, "auth", "login", "--claudeai", cwd=WORKDIR,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, env={**claude_env(self.uid), "BROWSER": "true"},
            )
            asyncio.create_task(self._drain(self.proc))
            asyncio.create_task(self._expire(self.proc))
            deadline = time.time() + 30
            while time.time() < deadline:
                m = URL_RE.search(_clean(self.out))
                if m and "Paste code" in self.out:
                    self.url = m.group(0)
                    return self.url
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
                raise HTTPException(409, "Вход устарел, нажмите «Подключить Claude» ещё раз")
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
            self.proc = self.url = None
            self.cache = (0.0, None)
            if proc.returncode != 0:
                raise HTTPException(400, msg or f"login failed (exit {proc.returncode})")
            log.info("claude sign-in completed for user %s", self.uid)
            return {"ok": True}

    async def run(self, *args, timeout=20) -> str:
        p = await asyncio.create_subprocess_exec(
            CLAUDE, *args, cwd=WORKDIR, env=claude_env(self.uid),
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
        self.cache = (time.time(), bool(s.get("loggedIn")))
        return s

    async def logged_in(self) -> bool:
        """Cached, so the banner and the chat error path don't spawn a check every time."""
        t, v = self.cache
        if v is None or time.time() - t > 60:
            await self.status()
        return bool(self.cache[1])


_LOGINS: dict = {}


def login_for(uid: str) -> Login:
    if uid not in _LOGINS:
        _LOGINS[uid] = Login(uid)
    return _LOGINS[uid]


# ---------------------------------------------------------------- HTTP

@router.get("/status")
async def status(req: Request, quick: int = 0):
    lg = login_for(await require_user(req))
    if quick:
        return {"loggedIn": await lg.logged_in()}
    s = await lg.status()
    keep = ("loggedIn", "authMethod", "email", "orgName", "subscriptionType", "error")
    out = {k: s[k] for k in keep if k in s}
    if lg.pending:
        out.update(pending=True, url=lg.url)
    return out


@router.post("/start")
async def start(req: Request):
    return {"url": await login_for(await require_user(req, mutating=True)).start()}


@router.post("/code")
async def code(req: Request):
    uid = await require_user(req, mutating=True)
    c = str((await req.json()).get("code", "")).strip()
    if not c or len(c) > 2000:
        raise HTTPException(400, "empty code")
    return await login_for(uid).submit(c)


@router.post("/cancel")
async def cancel(req: Request):
    lg = login_for(await require_user(req, mutating=True))
    async with lg.lock:
        lg._kill()
    return {"ok": True}


@router.post("/logout")
async def logout(req: Request):
    lg = login_for(await require_user(req, mutating=True))
    await lg.run("auth", "logout")
    lg.cache = (0.0, None)
    return {"ok": True}


@router.get("/", response_class=HTMLResponse)
async def page():
    # Static; every API call behind it checks the caller's Inkwell session.
    # framed only by Inkwell's own Settings > Claude
    return HTMLResponse(PAGE, headers={"X-Frame-Options": "SAMEORIGIN"})


# ---------------------------------------------------------------- cleanup of deleted users

def prune(existing_ids, dry_run=False) -> list:
    """Remove the Claude sign-in (and sessions) of every user dir that does not belong to an
    existing Inkwell user. Called by cr/scripts/prune-claude-accounts.sh with the ids from webui."""
    import shutil
    import subprocess

    ids = {i for i in existing_ids if i}
    if not ids:  # an empty list means the lookup failed, never "everybody was deleted"
        raise SystemExit("refusing to prune: empty user list")
    keep = {_dir_name(i) for i in ids}
    gone = [d for d in USERS_DIR.iterdir() if d.is_dir() and d.name not in keep]
    for d in gone:
        if dry_run:
            continue
        env = {k: v for k, v in os.environ.items() if k not in SHARED_AUTH_ENV}
        env["CLAUDE_CONFIG_DIR"] = str(d)
        try:  # best effort: let the CLI drop the login properly before the files go
            subprocess.run([CLAUDE, "auth", "logout"], env=env, cwd=WORKDIR, timeout=20,
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            pass
        shutil.rmtree(d, ignore_errors=True)
    return [d.name for d in gone]


PAGE = """<!doctype html>
<html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#fafaf9" media="(prefers-color-scheme: light)">
<meta name="theme-color" content="#171717" media="(prefers-color-scheme: dark)">
<meta name="robots" content="noindex,nofollow">
<link rel="icon" href="/static/favicon.svg" type="image/svg+xml"><link rel="apple-touch-icon" href="/static/apple-touch-icon.png">
<link rel="manifest" href="/manifest.json">
<title>Inkwell · Ваш Claude</title>
<style>
 :root{color-scheme:light dark;--fg:#1a1a1a;--mut:#6b6b6b;--bg:#fafaf9;--card:#fff;--bd:#e5e5e3;--acc:#c96442}
 @media(prefers-color-scheme:dark){:root{--fg:#ececec;--mut:#9a9a9a;--bg:#171717;--card:#212121;--bd:#333;--acc:#d97757}}
 *{box-sizing:border-box}body{margin:0;font:16px/1.5 system-ui,sans-serif;background:var(--bg);color:var(--fg);
  display:grid;place-items:center;min-height:100vh;min-height:100dvh;
  padding:max(24px,env(safe-area-inset-top)) max(16px,env(safe-area-inset-right)) max(24px,env(safe-area-inset-bottom)) max(16px,env(safe-area-inset-left));
  -webkit-text-size-adjust:100%}
 @media(max-width:480px){.card{padding:22px 18px}}
 .card{background:var(--card);border:1px solid var(--bd);border-radius:14px;padding:28px;max-width:520px;width:100%}
 h1{font-size:20px;margin:0 0 4px}.mut{color:var(--mut);font-size:14px}
 .st{margin:20px 0;padding:12px 14px;border-radius:10px;border:1px solid var(--bd)}
 .ok{border-color:#3a9a5b}.bad{border-color:var(--acc)}
 button,.btn{font:inherit;min-height:44px;padding:10px 16px;border-radius:10px;border:0;background:var(--acc);color:#fff;
  cursor:pointer;text-decoration:none;display:inline-flex;align-items:center;justify-content:center;touch-action:manipulation}
 button.sec,.btn.sec{background:transparent;color:var(--fg);border:1px solid var(--bd)}
 button:disabled{opacity:.5;cursor:default}
 input{font:inherit;font-size:16px;min-height:44px;width:100%;padding:10px 12px;border-radius:10px;border:1px solid var(--bd);background:transparent;color:inherit;margin:8px 0 12px}
 ol{padding-left:20px}li{margin:6px 0}a{color:var(--acc)}.err{color:var(--acc);white-space:pre-wrap;font-size:14px}
 .row{display:flex;gap:8px;flex-wrap:wrap}[hidden]{display:none!important}
 :root[data-theme=light]{color-scheme:light;--fg:#1a1a1a;--mut:#6b6b6b;--acc:#c96442;--bd:#e5e5e3}
 :root[data-theme=dark]{color-scheme:dark;--fg:#ececec;--mut:#9a9a9a;--acc:#d97757;--bd:#3a3a3a}
 .emb body{display:block;place-items:normal;min-height:0;background:transparent;padding:20px}.emb .card{border:0;background:none;padding:0;max-width:none}.emb #main{max-width:560px;margin:0 auto}
 .emb #done .btn,.emb .home,html:not(.emb) .emb-only{display:none!important}
 button.link{background:none;color:var(--mut);padding:0;font-size:14px;text-decoration:underline;margin-top:12px}
 #done{text-align:center;padding:20px 0 8px}#done svg{width:112px;height:112px;display:block;margin:0 auto 16px}
 #done h1{font-size:32px;margin:0 0 24px}#done .btn{width:100%;font-size:18px;min-height:52px}
</style></head><body><div class="card">
 <div id="done" hidden>
  <svg viewBox="0 0 112 112" aria-hidden="true"><circle cx="56" cy="56" r="56" fill="#2e9e5b"/>
   <path d="M33 58l16 16 31-34" fill="none" stroke="#fff" stroke-width="9" stroke-linecap="round" stroke-linejoin="round"/></svg>
  <h1 role="status">Готово</h1>
  <a class="btn" href="/">Перейти в чат</a>
  <div class="emb-only"><div id="who" class="mut"></div>
   <button id="more" class="link">Сменить или отключить аккаунт</button></div>
 </div>
 <div id="main">
 <h1>Ваш Claude</h1>
 <div class="mut">Inkwell отвечает через <b>вашу</b> подписку Claude — как Claude Code на компьютере.
  Аккаунт виден только вам, у каждого пользователя он свой.</div>
 <div id="st" class="st">Проверяю…</div>
 <div id="connect" hidden>
  <div class="row"><button id="go">Подключить Claude</button>
   <button id="out" class="sec" hidden>Отключить</button></div>
 </div>
 <div id="step2" hidden>
  <ol><li>Откройте claude.ai и разрешите доступ:<br>
    <a id="link" class="btn" target="_blank" rel="noopener" style="margin-top:8px">Открыть claude.ai ↗</a></li>
   <li>Скопируйте код, который покажет claude.ai, вернитесь сюда и вставьте его:</li></ol>
  <div class="row" style="flex-wrap:nowrap"><input id="code" placeholder="Код авторизации" autocomplete="off"
    autocapitalize="off" autocorrect="off" spellcheck="false" enterkeyhint="done">
   <button id="paste" class="sec" hidden style="margin:8px 0 12px">Вставить</button></div>
  <div class="row"><button id="send">Готово</button><button id="cancel" class="sec">Отмена</button></div>
 </div>
 <div id="err" class="err"></div>
 <button id="back" class="link" hidden>← Назад</button>
 <p class="mut home"><a href="/">← В Inkwell</a></p>
 </div>
</div><script>
const $=id=>document.getElementById(id), B='/claude-auth/';
// Connected = just "Готово": nothing to break by accident. Switch / disconnect live on ?manage=1 only.
const Q=new URLSearchParams(location.search),EMB=Q.has('embed');
let manage=Q.has('manage');
if(EMB){document.documentElement.classList.add('emb');document.documentElement.dataset.theme=Q.get('theme')==='dark'?'dark':'light';
 $('done').querySelector('h1').textContent='Claude подключён'}
function showDone(on){$('done').hidden=!on;$('main').hidden=on}
async function api(p,body){
 const r=await fetch(B+p,{method:body?'POST':'GET',credentials:'same-origin',
  headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined});
 const j=await r.json().catch(()=>({}));
 if(r.status===401){(EMB?top:window).location.href='/auth?redirect='+encodeURIComponent(B);throw 0}
 if(!r.ok)throw new Error(j.detail||('HTTP '+r.status));return j}
function err(e){if(e)$('err').textContent=e.message||String(e)}
async function refresh(){
 $('err').textContent='';
 try{const s=await api('status');const st=$('st');
  showDone(!!s.loggedIn&&!manage);$('who').textContent=s.email||'';$('back').hidden=!(EMB&&manage&&s.loggedIn);
  if(EMB)parent.postMessage('iw-claude-changed',location.origin);
  if(s.loggedIn&&!manage)return;
  if(s.loggedIn){st.className='st ok';st.textContent='✓ Подключён'+(s.email?': '+s.email:'')+
    (s.subscriptionType?' ('+s.subscriptionType+')':'');
   $('go').textContent='Подключить другой аккаунт';$('out').hidden=false}
  else{st.className='st bad';st.textContent='Claude не подключён — без него чат не отвечает.';
   $('go').textContent='Подключить Claude';$('out').hidden=true}
  if(s.pending&&s.url)showStep2(s.url,false);else{$('connect').hidden=false;$('step2').hidden=true}}catch(e){err(e)}}
function showStep2(url,fresh){$('link').href=url;$('connect').hidden=true;$('step2').hidden=false;if(fresh)$('code').value=''}
$('go').onclick=async()=>{$('go').disabled=true;$('err').textContent='';
 try{const {url}=await api('start',{});showStep2(url,true)}catch(e){err(e)}
 $('go').disabled=false};
if(navigator.clipboard&&navigator.clipboard.readText){$('paste').hidden=false;
 $('paste').onclick=async()=>{try{$('code').value=(await navigator.clipboard.readText()).trim()}catch(e){$('code').focus()}}}
// back from claude.ai (phones may have frozen or reloaded the page): re-check
document.addEventListener('visibilitychange',()=>{if(!document.hidden&&$('step2').hidden)refresh()});
$('send').onclick=async()=>{const c=$('code').value.trim();if(!c)return;$('send').disabled=true;
 try{await api('code',{code:c});manage=false;if(!EMB)history.replaceState(null,'',B);await refresh()}catch(e){err(e)}$('send').disabled=false};
$('code').onkeydown=e=>{if(e.key==='Enter')$('send').click()};
$('more').onclick=()=>{manage=true;refresh()};$('back').onclick=()=>{manage=false;refresh()};
$('cancel').onclick=async()=>{try{await api('cancel',{})}catch(e){}refresh()};
$('out').onclick=async()=>{if(!confirm('Отключить ваш Claude? Чат перестанет отвечать, пока не подключите снова.'))return;
 try{await api('logout',{});await refresh()}catch(e){err(e)}};
refresh();
</script></body></html>"""


if __name__ == "__main__":  # python claude_login.py prune [--dry-run] < ids.json
    import shutil
    import sys

    if sys.argv[1:2] != ["prune"]:
        raise SystemExit("usage: claude_login.py prune [--dry-run] < ids.json")
    home = Path.home()
    init(os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude",
         os.environ.get("BRIDGE_WORKDIR", str(home / "workdir")),
         Path(os.environ.get("BRIDGE_STATE_DIR", home / ".claude")) / "users")
    dry = "--dry-run" in sys.argv
    removed = prune(json.load(sys.stdin), dry_run=dry)
    print(json.dumps({"dry_run": dry, "removed": removed}))
