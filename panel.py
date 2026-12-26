"""
panel.py  --  Bot control panel (opens in your phone browser).

You speak in the app -> Gemini understands and replies -> the bot speaks the reply
in the Discord voice channel. Listening inside Discord itself is not used.

Address:  https://<your-render-service>.onrender.com/panel
Required: set PANEL_PASSWORD in the Render environment (any password you choose).
Maintenance, feature toggles, messaging and code updates are all managed from this app.
"""
import asyncio
import base64
import hmac
import io
import math
import os
import re
import shutil
import subprocess
import tempfile
import time

import discord
import edge_tts
import requests
from aiohttp import web

import botcfg

START = time.time()

# ---------------------------------------------------------------- live logs
# Every print() line, like Render logs, is also collected here to display in the app.
import collections
import sys
import threading

LOGS = collections.deque(maxlen=1500)
_LOG_LOCK = threading.Lock()
_LOG_SEQ = [0]


class _Tee:
    """Let stdout/stderr work as usual and keep a copy of every line in LOGS."""

    def __init__(self, real, name):
        self._real = real
        self._name = name
        self._buf = ""

    def write(self, s):
        try:
            self._real.write(s)
        except Exception:
            pass
        try:
            self._buf += s
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                line = line.rstrip("\r")
                if line.strip():
                    with _LOG_LOCK:
                        _LOG_SEQ[0] += 1
                        LOGS.append({"i": _LOG_SEQ[0], "t": time.strftime("%H:%M:%S"),
                                     "e": self._name == "err", "m": line[:600]})
        except Exception:
            pass
        return len(s)

    def flush(self):
        try:
            self._real.flush()
        except Exception:
            pass

    def __getattr__(self, k):
        return getattr(self._real, k)


if not isinstance(sys.stdout, _Tee):
    sys.stdout = _Tee(sys.stdout, "out")
    sys.stderr = _Tee(sys.stderr, "err")

ALLOWED_FILES = {"bot.py", "voice_chat.py", "panel.py", "botcfg.py", "requirements.txt", "Procfile"}

try:
    import imageio_ffmpeg
    FFMPEG = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG = shutil.which("ffmpeg") or "ffmpeg"

GEMINI_MODELS = ["gemini-3.5-flash-lite", "gemini-flash-latest", "gemini-flash-lite-latest"]

VOICES = {
    "en-IN-PrabhatNeural": "Prabhat (male, Indian English)",
    "en-IN-NeerjaNeural": "Neerja (female, Indian English)",
    "hi-IN-MadhurNeural": "Madhur (male, Hindi)",
    "hi-IN-SwaraNeural": "Swara (female, Hindi)",
}

DEFAULT_PERSONA = (
    "You are a friendly voice bot with a warm, carefree, bhai-bhai kind of tone. "
    "Always reply in the same language the speaker uses, whatever it is: English, Hindi, Marathi, "
    "Gujarati, Punjabi or any other. If they speak Hindi or Hinglish, reply in Hinglish (Roman script). "
    "Use only 1-2 short sentences. Do not use emojis or markdown, because your reply is spoken aloud."
)

STATE = {
    "voice": os.environ.get("TTS_VOICE", "en-IN-PrabhatNeural"),
    "persona": DEFAULT_PERSONA,
    "history": [],   # [(role, text)] role = "user" or "model"
}
if STATE["voice"] not in VOICES:
    STATE["voice"] = "en-IN-PrabhatNeural"

AUDIO_INSTR = (
    "Listen to this audio carefully and reply to it.\n"
    "Output EXACTLY 2 lines:\nHEARD: <what you heard, in words>\nREPLY: <your short reply>"
)


# ---------------------------------------------------------------- helpers
def _keys():
    raw = os.environ.get("GEMINI_API_KEY", "")
    return [k.strip() for k in raw.split(",") if k.strip()]


def gemini_call(parts):
    """Send to Gemini and return the text. Raises an exception on failure."""
    keys = _keys()
    if not keys:
        raise RuntimeError("GEMINI_API_KEY is not set in Render")
    contents = [{"role": r, "parts": [{"text": t}]} for r, t in STATE["history"]]
    contents.append({"role": "user", "parts": parts})
    body = {
        "systemInstruction": {"parts": [{"text": STATE["persona"]}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": 600, "temperature": 0.8},
    }
    last = "no response"
    deadline = time.time() + 30
    while time.time() < deadline:
        for key in keys:
            for model in GEMINI_MODELS:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                try:
                    r = requests.post(url, params={"key": key}, json=body, timeout=25)
                except Exception as ex:
                    last = "network error: " + repr(ex)[:100]
                    print("PANEL gemini", last, flush=True)
                    continue
                if r.status_code == 200:
                    try:
                        ps = r.json()["candidates"][0]["content"]["parts"]
                        text = "".join(p.get("text", "") for p in ps if not p.get("thought"))
                    except Exception:
                        last = "gemini returned 200 but no text"
                        print("PANEL", last, r.text[:200], flush=True)
                        continue
                    if text.strip():
                        return text.strip()
                    last = "gemini returned an empty reply"
                    continue
                last = f"gemini {model} error {r.status_code}"
                print("PANEL", last, r.text[:200], flush=True)
        time.sleep(1)
    raise RuntimeError(last)


def to_wav(data: bytes, mime: str) -> bytes:
    m = (mime or "").lower()
    ext = ".webm"
    if "mp4" in m or "aac" in m or "m4a" in m:
        ext = ".m4a"
    elif "ogg" in m:
        ext = ".ogg"
    elif "wav" in m:
        ext = ".wav"
    src = tempfile.mktemp(suffix=ext)
    dst = tempfile.mktemp(suffix=".wav")
    try:
        with open(src, "wb") as f:
            f.write(data)
        p = subprocess.run(
            [FFMPEG, "-y", "-i", src, "-ac", "1", "-ar", "16000", "-f", "wav", dst],
            capture_output=True, timeout=40,
        )
        if p.returncode != 0 or not os.path.exists(dst):
            tail = p.stderr.decode(errors="ignore")[-150:]
            raise RuntimeError("audio conversion failed: " + tail)
        with open(dst, "rb") as f:
            return f.read()
    finally:
        for x in (src, dst):
            try:
                os.remove(x)
            except Exception:
                pass


def clean_tts(text: str) -> str:
    text = re.sub(r"[\U00010000-\U0010ffff]", "", text)   # emoji
    text = re.sub(r"[*_`#>~]", "", text)
    return text.strip()


async def tts_bytes(text: str, voice: str) -> bytes:
    if not text:
        raise RuntimeError("there is no text to speak")
    path = tempfile.mktemp(suffix=".mp3")
    try:
        await edge_tts.Communicate(text, voice).save(path)
        with open(path, "rb") as f:
            return f.read()
    finally:
        try:
            os.remove(path)
        except Exception:
            pass


def play_bytes(vc, mp3: bytes):
    path = tempfile.mktemp(suffix=".mp3")
    with open(path, "wb") as f:
        f.write(mp3)
    if vc.is_playing():
        vc.stop()

    def after(err):
        try:
            os.remove(path)
        except Exception:
            pass
        if err:
            print("PANEL play error:", repr(err), flush=True)

    vc.play(discord.FFmpegPCMAudio(path, executable=FFMPEG), after=after)


def parse_heard_reply(out: str):
    heard = re.search(r"HEARD:\s*(.*)", out)
    reply = re.search(r"REPLY:\s*(.*)", out, re.S)
    h = heard.group(1).strip() if heard else ""
    r = reply.group(1).strip() if reply else ""
    if not r and not heard:
        r = out.strip()
    return h, r


def remember(user_text: str, bot_text: str):
    STATE["history"].append(("user", user_text))
    STATE["history"].append(("model", bot_text))
    STATE["history"] = STATE["history"][-12:]


_ICONS = {}


def make_icon(size: int) -> bytes:
    """Generate the app icon (PNG) on the fly, no separate file needed."""
    if size in _ICONS:
        return _ICONS[size]
    import io
    from PIL import Image, ImageDraw
    bg, fg = (17, 20, 26), (127, 183, 255)
    img = Image.new("RGB", (size, size), bg)
    d = ImageDraw.Draw(img)
    m = size // 8
    d.ellipse([m, m, size - m, size - m], outline=fg, width=max(4, size // 24))
    c = size // 2
    w = max(3, size // 28)
    d.rounded_rectangle([c - size // 11, int(size * 0.27), c + size // 11, int(size * 0.55)],
                        radius=size // 11, fill=fg)
    d.arc([c - size // 5, int(size * 0.36), c + size // 5, int(size * 0.65)], 0, 180, fill=fg, width=w)
    d.line([c, int(size * 0.65), c, int(size * 0.74)], fill=fg, width=w)
    d.line([c - size // 9, int(size * 0.74), c + size // 9, int(size * 0.74)], fill=fg, width=w)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    _ICONS[size] = buf.getvalue()
    return _ICONS[size]


MANIFEST = {
    "name": "Bot Control",
    "short_name": "Bot Control",
    "description": "Discord bot management app",
    "start_url": "/panel",
    "scope": "/",
    "display": "standalone",
    "orientation": "portrait",
    "background_color": "#070b14",
    "theme_color": "#070b14",
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png", "purpose": "any maskable"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png", "purpose": "any maskable"},
    ],
}

SW_JS = """
self.addEventListener('install', e => self.skipWaiting());
self.addEventListener('activate', e => e.waitUntil(self.clients.claim()));
self.addEventListener('fetch', e => {
  if (e.request.mode === 'navigate') {
    e.respondWith(fetch(e.request).catch(() => new Response(
      'The server is waking up or restarting. Please reopen in 1-2 minutes.',
      {headers: {'Content-Type': 'text/plain; charset=utf-8'}})));
  }
});
"""


def _gh(method, url, token, **kw):
    h = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    r = requests.request(method, url, headers=h, timeout=30, **kw)
    if r.status_code >= 300:
        try:
            m = r.json().get("message", "")
        except Exception:
            m = r.text[:100]
        raise RuntimeError(f"GitHub error {r.status_code}: {m}")
    return r.json()


def gh_commit_files(repo: str, token: str, files: dict, message: str) -> str:
    """Push all files to GitHub in a single commit (Render deploys once)."""
    api = f"https://api.github.com/repos/{repo}"
    branch = os.environ.get("GITHUB_BRANCH", "").strip() or _gh("GET", api, token)["default_branch"]
    head = _gh("GET", f"{api}/git/ref/heads/{branch}", token)["object"]["sha"]
    base_tree = _gh("GET", f"{api}/git/commits/{head}", token)["tree"]["sha"]
    items = []
    for name, data in files.items():
        blob = _gh("POST", f"{api}/git/blobs", token,
                   json={"content": base64.b64encode(data).decode(), "encoding": "base64"})
        items.append({"path": name, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    tree = _gh("POST", f"{api}/git/trees", token, json={"base_tree": base_tree, "tree": items})
    commit = _gh("POST", f"{api}/git/commits", token,
                 json={"message": message, "tree": tree["sha"], "parents": [head]})
    _gh("PATCH", f"{api}/git/refs/heads/{branch}", token, json={"sha": commit["sha"]})
    return commit["sha"]


# ---------------------------------------------------------------- routes
def add_routes(app: web.Application, bot, flush_backup=None):
    lock = asyncio.Lock()

    # restore the previously saved voice / persona
    if botcfg.CFG.get("voice") in VOICES:
        STATE["voice"] = botcfg.CFG["voice"]
    if botcfg.CFG.get("persona"):
        STATE["persona"] = botcfg.CFG["persona"]

    _pres = {"sig": None}

    def build_presence():
        if botcfg.maint_active():
            return ("m",), discord.Status.dnd, discord.Game("Maintenance")
        stname = botcfg.CFG.get("status") or "online"
        st = {"online": discord.Status.online, "idle": discord.Status.idle,
              "dnd": discord.Status.dnd, "invisible": discord.Status.invisible}.get(stname, discord.Status.online)
        text = (botcfg.CFG.get("activity_text") or "").strip()
        kind = botcfg.CFG.get("activity_type") or "playing"
        act = None
        if text:
            if kind == "listening":
                act = discord.Activity(type=discord.ActivityType.listening, name=text)
            elif kind == "watching":
                act = discord.Activity(type=discord.ActivityType.watching, name=text)
            else:
                act = discord.Game(text)
        return ("n", stname, kind, text), st, act

    async def apply_presence():
        if not bot.is_ready():
            return
        sig, st, act = build_presence()
        if sig == _pres["sig"]:
            return
        try:
            await bot.change_presence(status=st, activity=act)
            _pres["sig"] = sig
        except Exception as ex:
            print("PANEL presence error:", repr(ex), flush=True)

    async def presence_loop():
        await bot.wait_until_ready()
        while True:
            await apply_presence()
            await asyncio.sleep(10)

    asyncio.get_running_loop().create_task(presence_loop())

    def _dmsg(ex):
        return (getattr(ex, "text", None) or str(ex) or "something went wrong")[:160]

    def find_vc():
        for vc in bot.voice_clients:
            if vc.is_connected():
                return vc
        return None

    def state_payload():
        vc = find_vc()
        guilds = []
        for g in bot.guilds:
            chs = list(g.voice_channels) + list(g.stage_channels)
            guilds.append({
                "id": str(g.id),
                "name": g.name,
                "nick": g.me.nick if g.me else None,
                "channels": [{"id": str(c.id), "name": c.name} for c in chs],
                "text_channels": [{"id": str(c.id), "name": c.name} for c in g.text_channels],
            })
        conn = None
        if vc:
            conn = {
                "guild": vc.guild.name,
                "channel": vc.channel.name,
                "channel_id": str(vc.channel.id),
                "guild_id": str(vc.guild.id),
            }
        lat = bot.latency
        ff_ok = os.path.exists(FFMPEG) or bool(shutil.which(FFMPEG))
        gh_ok = bool(os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPO"))
        return {
            "bot": str(bot.user) if bot.user else "",
            "bot_name": bot.user.name if bot.user else "Bot",
            "avatar": str(bot.user.display_avatar.with_size(256).url) if bot.user else "",
            "latency": round(lat * 1000) if isinstance(lat, float) and math.isfinite(lat) else None,
            "status": botcfg.CFG.get("status") or "online",
            "activity_type": botcfg.CFG.get("activity_type") or "playing",
            "activity_text": botcfg.CFG.get("activity_text") or "",
            "health": [
                {"label": "Gemini key", "ok": bool(_keys())},
                {"label": "ffmpeg", "ok": ff_ok},
                {"label": "GitHub update", "ok": gh_ok},
                {"label": "in voice", "ok": vc is not None},
            ],
            "guilds": guilds,
            "connected": conn,
            "voice": STATE["voice"],
            "voices": [{"id": k, "name": v} for k, v in VOICES.items()],
            "persona": STATE["persona"],
            "default_persona": DEFAULT_PERSONA,
            "maint": {
                "active": botcfg.maint_active(),
                "left": botcfg.maint_left(),
                "msg": botcfg.CFG.get("maint_msg") or botcfg.DEFAULT_MSG,
            },
            "features": [
                {"id": k, "label": v, "on": botcfg.CFG["features"].get(k, True)}
                for k, v in botcfg.FEATURES.items()
            ],
            "uptime": int(time.time() - START),
            "github": {
                "on": bool(os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPO")),
                "repo": os.environ.get("GITHUB_REPO", ""),
            },
            "files": sorted(ALLOWED_FILES),
        }

    def guarded(fn):
        async def inner(request):
            pw = os.environ.get("PANEL_PASSWORD", "")
            if not pw:
                return web.json_response(
                    {"error": "Set PANEL_PASSWORD in the Render environment"}, status=503)
            key = request.headers.get("X-Key", "")
            if not hmac.compare_digest(key.encode(), pw.encode()):
                await asyncio.sleep(1.5)
                return web.json_response({"error": "wrong password"}, status=401)
            try:
                return await fn(request)
            except web.HTTPException:
                raise
            except Exception as ex:
                print("PANEL error:", repr(ex), flush=True)
                return web.json_response({"error": str(ex)[:200] or "something went wrong"}, status=500)
        return inner

    async def deliver(reply: str, want_app_audio: bool):
        """Turn the reply into speech and play it in Discord (and optionally send it to the app)."""
        mp3 = await tts_bytes(clean_tts(reply), STATE["voice"])
        out = {"spoken": False}
        vc = find_vc()
        if vc:
            play_bytes(vc, mp3)
            out["spoken"] = True
        if want_app_audio:
            out["audio"] = base64.b64encode(mp3).decode()
        return out

    async def page(request):
        return web.Response(text=HTML, content_type="text/html")

    async def api_state(request):
        return web.json_response(state_payload())

    async def api_join(request):
        d = await request.json()
        ch = bot.get_channel(int(d.get("channel_id", 0)))
        if ch is None or not hasattr(ch, "connect"):
            return web.json_response({"error": "channel not found"}, status=400)
        vc = ch.guild.voice_client
        if vc and vc.is_connected():
            if vc.channel.id != ch.id:
                await vc.move_to(ch)
        else:
            if vc:
                await vc.disconnect(force=True)
            await ch.connect(timeout=30)
        return web.json_response(state_payload())

    async def api_leave(request):
        for vc in list(bot.voice_clients):
            await vc.disconnect(force=True)
        return web.json_response(state_payload())

    async def api_stop(request):
        vc = find_vc()
        if vc and vc.is_playing():
            vc.stop()
        return web.json_response({"ok": True})

    async def api_settings(request):
        d = await request.json()
        v = d.get("voice")
        if v in VOICES:
            STATE["voice"] = v
            botcfg.CFG["voice"] = v
        p = d.get("persona")
        if isinstance(p, str) and p.strip():
            STATE["persona"] = p.strip()[:1500]
            botcfg.CFG["persona"] = STATE["persona"]
        if d.get("clear_history"):
            STATE["history"] = []
        botcfg.save()
        return web.json_response(state_payload())

    async def api_maint(request):
        d = await request.json()
        if d.get("on"):
            try:
                mins = int(d.get("minutes") or 0)
            except Exception:
                mins = 0
            botcfg.CFG["maintenance"] = True
            botcfg.CFG["maint_until"] = int(time.time() + mins * 60) if mins > 0 else 0
        else:
            botcfg.CFG["maintenance"] = False
            botcfg.CFG["maint_until"] = 0
        msg = d.get("msg")
        if isinstance(msg, str) and msg.strip():
            botcfg.CFG["maint_msg"] = msg.strip()[:300]
        botcfg.save()
        await apply_presence()
        return web.json_response(state_payload())

    async def api_presence(request):
        d = await request.json()
        if d.get("status") in ("online", "idle", "dnd", "invisible"):
            botcfg.CFG["status"] = d["status"]
        if d.get("activity_type") in ("playing", "listening", "watching"):
            botcfg.CFG["activity_type"] = d["activity_type"]
        if isinstance(d.get("activity_text"), str):
            botcfg.CFG["activity_text"] = d["activity_text"].strip()[:60]
        botcfg.save()
        await apply_presence()
        return web.json_response(state_payload())

    async def api_identity(request):
        d = await request.json()
        if not bot.user:
            return web.json_response({"error": "the bot is not ready yet"}, status=503)
        notes = []
        name = (d.get("username") or "").strip()
        if name and name != bot.user.name:
            try:
                if not 2 <= len(name) <= 32:
                    raise ValueError("the name must be 2 to 32 characters long")
                await bot.user.edit(username=name)
                notes.append("ok: bot name updated")
            except Exception as ex:
                notes.append("error: name was not changed. " + _dmsg(ex))
        b64 = d.get("avatar_b64")
        if b64:
            try:
                raw = base64.b64decode(b64)
                if not raw or len(raw) > 8_000_000:
                    raise ValueError("the image is empty or too large")
                await bot.user.edit(avatar=raw)
                notes.append("ok: bot avatar updated")
            except Exception as ex:
                notes.append("error: avatar was not changed. " + _dmsg(ex))
        if "nick" in d and d.get("guild_id"):
            try:
                g = bot.get_guild(int(d["guild_id"]))
                if g is None:
                    raise ValueError("server not found")
                await g.me.edit(nick=(d.get("nick") or "").strip()[:32] or None)
                notes.append("ok: nickname updated")
            except Exception as ex:
                notes.append("error: nickname was not changed (the bot needs the Change Nickname permission). " + _dmsg(ex))
        return web.json_response({"notes": notes, "state": state_payload()})

    async def api_feature(request):
        d = await request.json()
        fid = d.get("id")
        if fid not in botcfg.FEATURES:
            return web.json_response({"error": "unknown feature"}, status=400)
        botcfg.CFG["features"][fid] = bool(d.get("on"))
        botcfg.save()
        return web.json_response(state_payload())

    async def api_restart(request):
        if flush_backup:
            try:
                await flush_backup()
            except Exception as ex:
                print("PANEL backup before restart failed:", repr(ex), flush=True)
        asyncio.get_running_loop().call_later(1.5, os._exit, 0)
        return web.json_response({"ok": True})

    async def api_deploy(request):
        d = await request.json()
        repo = os.environ.get("GITHUB_REPO", "").strip()
        token = os.environ.get("GITHUB_TOKEN", "").strip()
        if not repo or not token:
            return web.json_response(
                {"error": "Set GITHUB_TOKEN and GITHUB_REPO in the Render environment"}, status=400)
        files = {}
        for f in (d.get("files") or [])[:6]:
            name = os.path.basename(str(f.get("name", "")))
            if name not in ALLOWED_FILES:
                return web.json_response(
                    {"error": f"{name} is not allowed. Allowed files: " + ", ".join(sorted(ALLOWED_FILES))}, status=400)
            raw = base64.b64decode(f.get("b64", ""))
            if not raw or len(raw) > 2_000_000:
                return web.json_response({"error": f"{name} is empty or too large"}, status=400)
            if name.endswith(".py"):
                try:
                    compile(raw.decode("utf-8"), name, "exec")
                except (SyntaxError, UnicodeDecodeError) as ex:
                    line = getattr(ex, "lineno", "?")
                    return web.json_response(
                        {"error": f"{name} has a syntax error (line {line}). Upload cancelled, the bot is safe."}, status=400)
            files[name] = raw
        if not files:
            return web.json_response({"error": "no file received"}, status=400)
        if flush_backup:
            try:
                await flush_backup()
            except Exception as ex:
                print("PANEL backup before deploy failed:", repr(ex), flush=True)
        sha = await asyncio.to_thread(gh_commit_files, repo, token, files, "Update from panel")
        return web.json_response({"ok": True, "files": list(files), "commit": sha[:7]})

    async def api_say(request):
        d = await request.json()
        text = (d.get("text") or "").strip()[:800]
        if not text:
            return web.json_response({"error": "please enter some text"}, status=400)
        async with lock:
            out = await deliver(text, bool(d.get("app")))
        out["reply"] = text
        return web.json_response(out)

    async def api_chat(request):
        d = await request.json()
        text = (d.get("text") or "").strip()[:1000]
        if not text:
            return web.json_response({"error": "please enter some text"}, status=400)
        async with lock:
            reply = await asyncio.to_thread(gemini_call, [{"text": text}])
            remember(text, reply)
            out = await deliver(reply, bool(d.get("app")))
        out["reply"] = reply
        return web.json_response(out)

    async def api_talk(request):
        data = await request.read()
        if len(data) < 1500:
            return web.json_response({"error": "the recording was too short, please try again"}, status=400)
        mime = request.headers.get("Content-Type", "")
        want_app = request.query.get("app") == "1"
        async with lock:
            wav = await asyncio.to_thread(to_wav, data, mime)
            parts = [
                {"text": AUDIO_INSTR},
                {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}},
            ]
            raw = await asyncio.to_thread(gemini_call, parts)
            heard, reply = parse_heard_reply(raw)
            if not reply:
                return web.json_response(
                    {"error": "could not understand the audio, please try again", "heard": heard}, status=422)
            remember(heard or "(audio)", reply)
            out = await deliver(reply, want_app)
        out["heard"] = heard
        out["reply"] = reply
        return web.json_response(out)

    async def api_members(request):
        """Search members of a server by name, for @mentions in the Send tab."""
        try:
            g = bot.get_guild(int(request.query.get("guild_id", "0")))
        except Exception:
            g = None
        if g is None:
            return web.json_response({"error": "server not found"}, status=400)
        q = (request.query.get("q") or "").strip().lstrip("@")[:32]
        found = []
        try:
            if q:
                found = await g.query_members(query=q, limit=8)
            else:
                found = list(g.members)[:8]
        except Exception:
            found = [m for m in g.members if q.lower() in (m.display_name + m.name).lower()][:8]
        items = [{"id": str(m.id), "name": m.display_name, "user": m.name, "bot": m.bot} for m in found]
        roles = [{"id": str(r.id), "name": r.name} for r in g.roles
                 if not r.is_default() and q.lower() in r.name.lower()][:5]
        return web.json_response({"members": items, "roles": roles})

    async def api_sendmsg(request):
        """Send a message / files to any text channel as the bot."""
        d = await request.json()
        try:
            cid = int(d.get("channel_id", 0))
        except Exception:
            cid = 0
        ch = bot.get_channel(cid)
        if ch is None or not hasattr(ch, "send") or isinstance(ch, discord.VoiceChannel):
            return web.json_response({"error": "channel not found"}, status=400)
        text = (d.get("text") or "").strip()[:2000]
        files = []
        for i, f in enumerate((d.get("files") or [])[:10]):
            try:
                raw = base64.b64decode(f.get("b64", ""))
            except Exception:
                return web.json_response({"error": "could not read the file"}, status=400)
            if not raw or len(raw) > 24 * 1024 * 1024:
                return web.json_response({"error": "the file is empty or larger than 24 MB"}, status=400)
            name = os.path.basename(str(f.get("name") or f"file{i}")) or f"file{i}"
            files.append(discord.File(io.BytesIO(raw), filename=name))
        if not text and not files:
            return web.json_response({"error": "enter a message or choose a file"}, status=400)
        try:
            await ch.send(content=text or None, files=files or None,
                          allowed_mentions=discord.AllowedMentions(users=True, roles=True, everyone=False))
        except discord.Forbidden:
            return web.json_response(
                {"error": "the bot does not have permission to send messages in that channel"}, status=403)
        return web.json_response({"ok": True, "channel": ch.name})

    async def api_logs(request):
        try:
            since = int(request.query.get("since", "0"))
        except ValueError:
            since = 0
        with _LOG_LOCK:
            items = [x for x in LOGS if x["i"] > since]
            last = _LOG_SEQ[0]
        return web.json_response({"logs": items[-600:], "last": last})

    async def manifest(request):
        return web.json_response(MANIFEST, content_type="application/manifest+json")

    async def sw(request):
        return web.Response(text=SW_JS, content_type="application/javascript",
                            headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"})

    def icon_handler(size):
        async def h(request):
            return web.Response(body=await asyncio.to_thread(make_icon, size),
                                content_type="image/png",
                                headers={"Cache-Control": "public, max-age=86400"})
        return h

    @web.middleware
    async def cors_mw(request, handler):
        hdr = {
            "Access-Control-Allow-Origin": (os.environ.get("PANEL_ORIGIN", "*").strip() or "*"),
            "Access-Control-Allow-Headers": "X-Key, Content-Type",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Max-Age": "86400",
        }
        is_api = request.path.startswith("/api/")
        if is_api and request.method == "OPTIONS":
            return web.Response(status=204, headers=hdr)
        try:
            resp = await handler(request)
        except web.HTTPException as ex:
            if is_api:
                ex.headers.update(hdr)
            raise
        if is_api:
            resp.headers.update(hdr)
        return resp

    app.middlewares.append(cors_mw)

    app.router.add_get("/panel", page)
    app.router.add_get("/manifest.webmanifest", manifest)
    app.router.add_get("/sw.js", sw)
    app.router.add_get("/icon-192.png", icon_handler(192))
    app.router.add_get("/icon-512.png", icon_handler(512))
    app.router.add_get("/api/state", guarded(api_state))
    app.router.add_get("/api/logs", guarded(api_logs))
    app.router.add_post("/api/join", guarded(api_join))
    app.router.add_post("/api/leave", guarded(api_leave))
    app.router.add_post("/api/stop", guarded(api_stop))
    app.router.add_post("/api/settings", guarded(api_settings))
    app.router.add_post("/api/maint", guarded(api_maint))
    app.router.add_post("/api/presence", guarded(api_presence))
    app.router.add_post("/api/identity", guarded(api_identity))
    app.router.add_post("/api/feature", guarded(api_feature))
    app.router.add_post("/api/restart", guarded(api_restart))
    app.router.add_post("/api/deploy", guarded(api_deploy))
    app.router.add_post("/api/say", guarded(api_say))
    app.router.add_post("/api/sendmsg", guarded(api_sendmsg))
    app.router.add_get("/api/members", guarded(api_members))
    app.router.add_post("/api/chat", guarded(api_chat))
    app.router.add_post("/api/talk", guarded(api_talk))
    print("PANEL: /panel route enabled", flush=True)


# ---------------------------------------------------------------- page
HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#070b14">
<link rel="manifest" href="manifest.webmanifest">
<link rel="icon" href="icon-192.png">
<link rel="apple-touch-icon" href="icon-192.png">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-title" content="Bot Control">
<title>Bot Control</title>
<style>
:root{
  --bg:#070b14;--glass:rgba(16,24,42,.66);--glass2:rgba(24,34,58,.7);
  --line:rgba(120,160,255,.16);--line2:rgba(120,160,255,.34);
  --text:#e6ecff;--dim:#8794b8;
  --cyan:#4de1ff;--violet:#8f7bff;--amber:#ffb454;--red:#ff6b81;--ok:#58f0b0;
  --mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace;
}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
html,body{margin:0;color:var(--text);font:16px/1.45 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif}
body{
  min-height:100vh;
  background:
    radial-gradient(800px 480px at 88% -8%,rgba(143,123,255,.24),transparent 60%),
    radial-gradient(640px 460px at -12% 8%,rgba(77,225,255,.17),transparent 55%),
    var(--bg);
  background-attachment:fixed;
  padding:max(14px,env(safe-area-inset-top)) 14px calc(92px + env(safe-area-inset-bottom));
}
.wrap{max-width:560px;margin:0 auto}
.mono{font-family:var(--mono)}
.view{display:none}.view.on{display:block}

/* cards with HUD corners */
.card{position:relative;background:var(--glass);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);
  border:1px solid var(--line);border-radius:18px;padding:16px;margin-bottom:12px}
.card::before,.card::after{content:"";position:absolute;width:15px;height:15px;pointer-events:none;border:1.5px solid var(--cyan);opacity:.75}
.card::before{top:-1px;left:-1px;border-right:0;border-bottom:0;border-radius:18px 0 0 0}
.card::after{bottom:-1px;right:-1px;border-left:0;border-top:0;border-radius:0 0 18px 0}
.card.amber::before,.card.amber::after{border-color:var(--amber)}
.card.flat::before,.card.flat::after{display:none}
h2{margin:0 0 12px;font:600 12.5px var(--mono);color:var(--dim);letter-spacing:.3px}
h2::before{content:"// ";color:var(--cyan)}
label.f{display:block;font-size:13px;color:var(--dim);margin:12px 0 5px}
select,input[type=text],input[type=password],input[type=number],textarea{
  width:100%;font:inherit;color:var(--text);background:rgba(6,10,20,.7);
  border:1px solid var(--line);border-radius:12px;padding:12px 13px;outline:none}
select:focus,input:focus,textarea:focus{border-color:var(--cyan)}
textarea{min-height:96px;resize:vertical}
input[type=file]{width:100%;color:var(--dim);font-size:14px}
input[type=file]::file-selector-button{font:inherit;color:var(--text);background:var(--glass2);border:1px solid var(--line2);border-radius:10px;padding:8px 12px;margin-right:10px}

.btn{font:inherit;color:var(--text);background:var(--glass2);border:1px solid var(--line2);border-radius:12px;padding:12px 14px;cursor:pointer}
.btn:active{transform:scale(.98)}
.btn:disabled{opacity:.5}
.btn.primary{background:linear-gradient(135deg,var(--cyan),var(--violet));color:#06101c;font-weight:650;border:0}
.btn.danger{border-color:rgba(255,107,129,.45);color:var(--red)}
.btn.block{width:100%}
.row{display:flex;gap:8px}.row>*{flex:1}
.gap{height:10px}

/* hero orb */
.hero{text-align:center;padding:10px 0 6px}
.orb{position:relative;width:138px;height:138px;margin:8px auto 14px;border-radius:50%}
.orb .ring{position:absolute;inset:0;border-radius:50%;border:1.5px solid var(--line2)}
.orb .r2{inset:-11px;border:1.5px dashed rgba(135,148,184,.4)}
.orb img{position:absolute;inset:12px;width:calc(100% - 24px);height:calc(100% - 24px);border-radius:50%;object-fit:cover;background:#0b1424}
.orb.live{filter:drop-shadow(0 0 22px rgba(77,225,255,.38))}
.orb.live .ring{border-color:var(--cyan)}
.orb.live .r2{border-color:rgba(77,225,255,.55);animation:spin 16s linear infinite}
.orb.maint{filter:drop-shadow(0 0 22px rgba(255,180,84,.4))}
.orb.maint .ring{border-color:var(--amber)}
.orb.maint .r2{border-color:rgba(255,180,84,.6);animation:spin 16s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.bname{font-size:25px;font-weight:700;letter-spacing:.2px}
.bsub{font:13px var(--mono);color:var(--dim);margin-top:4px}

/* stats */
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:12px}
.stat{background:var(--glass);border:1px solid var(--line);border-radius:14px;padding:11px 10px;text-align:center}
.stat b{display:block;font:600 18px var(--mono)}
.stat span{font-size:12px;color:var(--dim)}
.chips{display:flex;flex-wrap:wrap;gap:7px}
.chip{font:12.5px var(--mono);padding:6px 10px;border-radius:999px;border:1px solid var(--line);color:var(--dim)}
.chip::before{content:"";display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:7px;background:var(--dim)}
.chip.ok::before{background:var(--ok)}.chip.bad::before{background:var(--red)}

/* switches */
.line{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:11px 0;border-top:1px solid var(--line)}
.line:first-of-type{border-top:0}
.line .t{font-size:15.5px}.line .s{font-size:13px;color:var(--dim)}
.sw{position:relative;width:50px;height:30px;flex:none}
.sw input{position:absolute;inset:0;opacity:0;width:100%;height:100%;margin:0;cursor:pointer;z-index:2}
.sw i{position:absolute;inset:0;border-radius:999px;background:#1a2339;border:1px solid var(--line2);transition:.2s}
.sw i::after{content:"";position:absolute;top:3px;left:3px;width:22px;height:22px;border-radius:50%;background:var(--dim);transition:.2s}
.sw input:checked+i{background:rgba(77,225,255,.2);border-color:var(--cyan)}
.sw input:checked+i::after{left:23px;background:var(--cyan)}
.sw.amber input:checked+i{background:rgba(255,180,84,.2);border-color:var(--amber)}
.sw.amber input:checked+i::after{background:var(--amber)}

/* mic */
.micbox{display:flex;flex-direction:column;align-items:center;gap:10px;padding:6px 0 2px}
#mic{width:128px;height:128px;border-radius:50%;border:2px solid var(--cyan);background:radial-gradient(circle at 50% 38%,rgba(77,225,255,.2),rgba(6,10,20,.8) 70%);
  color:var(--cyan);font:600 15px var(--mono);cursor:pointer}
#mic.rec{border-color:var(--red);color:var(--red);animation:pulse 1.1s ease-in-out infinite}
#mic.busy{border-color:var(--line2);color:var(--dim)}
@keyframes pulse{0%,100%{box-shadow:0 0 0 0 rgba(255,107,129,.5)}50%{box-shadow:0 0 0 16px rgba(255,107,129,0)}}
#hint{font-size:13px;color:var(--dim);min-height:18px;text-align:center}

/* log */
#log{display:flex;flex-direction:column;gap:8px}
.m{padding:10px 12px;border-radius:12px;font-size:15px;white-space:pre-wrap;word-break:break-word}
.m small{display:block;color:var(--dim);font:11.5px var(--mono);margin-bottom:2px}
.m.you{background:rgba(6,10,20,.7);border:1px solid var(--line)}
.m.bot{background:rgba(77,225,255,.08);border:1px solid rgba(77,225,255,.28)}
.empty{color:var(--dim);font-size:14px}
#mlist{background:rgba(6,10,20,.95);border:1px solid var(--line2);border-radius:12px;overflow:hidden}
#mlist div{padding:10px 13px;border-top:1px solid var(--line);cursor:pointer;font-size:15px}
#mlist div:first-child{border-top:0}
#mlist div small{color:var(--dim);font:12px var(--mono);margin-left:8px}

/* identity */
.avrow{display:flex;gap:14px;align-items:center}
#avprev{width:84px;height:84px;border-radius:50%;object-fit:cover;border:1.5px solid var(--line2);background:#0b1424;flex:none}
.note{font-size:13px;color:var(--dim);margin-top:8px}

/* tabbar */
nav{position:fixed;left:0;right:0;bottom:0;z-index:20;padding:8px 10px calc(8px + env(safe-area-inset-bottom));
  background:rgba(7,11,20,.82);backdrop-filter:blur(16px);-webkit-backdrop-filter:blur(16px);border-top:1px solid var(--line)}
nav .in{max-width:560px;margin:0 auto;display:grid;grid-template-columns:repeat(6,1fr);gap:4px}
.tab{position:relative;background:none;border:0;color:var(--dim);font:12px var(--mono);padding:8px 0 4px;cursor:pointer;display:flex;flex-direction:column;align-items:center;gap:4px}
.tab svg{width:24px;height:24px;fill:none;stroke:currentColor;stroke-width:1.7;stroke-linecap:round;stroke-linejoin:round}
.tab.on{color:var(--cyan)}
.tab.on::before{content:"";position:absolute;top:-9px;left:28%;right:28%;height:2px;border-radius:2px;background:var(--cyan)}

/* toast */
#toasts{position:fixed;left:12px;right:12px;top:max(12px,env(safe-area-inset-top));z-index:50;display:flex;flex-direction:column;gap:8px;pointer-events:none;max-width:536px;margin:0 auto}
.toast{background:rgba(16,24,42,.96);border:1px solid var(--line2);border-radius:12px;padding:11px 14px;font-size:14.5px}
.toast.err{border-color:rgba(255,107,129,.6);color:#ffc4cd}
.toast.ok{border-color:rgba(88,240,176,.5)}

/* login */
#login{display:none;min-height:80vh;flex-direction:column;justify-content:center}
#login .card{padding:22px}
#loginmsg{color:var(--red);font-size:14px;margin-top:10px;min-height:18px}

/* live logs */
#logbox{background:#05080f;border:1px solid var(--line);border-radius:12px;padding:10px;height:320px;overflow:auto;font:11.5px/1.45 var(--mono);white-space:pre-wrap;word-break:break-word;color:#b9c4d6}
#logbox .e{color:#ff8a8a}
#logbox .dbg{color:#8fb8ff}
#logbox .t{color:#5d6b82;margin-right:6px}
</style>
</head>
<body>
<div id="toasts"></div>
<div class="wrap">

<div id="login">
  <div class="hero">
    <div class="orb"><div class="ring"></div><div class="ring r2"></div><img src="icon-192.png" alt=""></div>
    <div class="bname">Bot Control</div>
    <div class="bsub">Sign in with your password</div>
  </div>
  <div class="card">
    <div id="srvbox"><input id="srv" type="text" placeholder="Server URL: https://xxxx.onrender.com" autocapitalize="off" autocomplete="off" spellcheck="false"><div class="gap"></div></div>
    <input id="pw" type="password" placeholder="PANEL_PASSWORD" autocomplete="current-password">
    <div class="gap"></div>
    <button class="btn primary block" id="pwgo">Open</button>
    <div id="loginmsg"></div>
  </div>
</div>

<div id="app" style="display:none">

<!-- ================= HOME ================= -->
<main class="view on" id="v-home">
  <div class="hero">
    <div class="orb idle" id="orb"><div class="ring"></div><div class="ring r2"></div><img id="av" alt=""></div>
    <div class="bname" id="bname">...</div>
    <div class="bsub" id="bsub">...</div>
  </div>

  <div class="stats">
    <div class="stat"><b id="sping">-</b><span>ping</span></div>
    <div class="stat"><b id="supt">-</b><span>uptime</span></div>
    <div class="stat"><b id="ssrv">-</b><span>servers</span></div>
  </div>

  <div class="card" id="mcard">
    <div class="line" style="padding-top:0">
      <div><div class="t">Maintenance</div><div class="s" id="mstate">...</div></div>
      <label class="sw amber"><input type="checkbox" id="mquick"><i></i></label>
    </div>
    <div class="note" style="margin-top:0">Timer and message are set in the Control tab.</div>
  </div>

  <div class="card">
    <h2>system check</h2>
    <div class="chips" id="health"></div>
  </div>

  <div class="card" id="vquick">
    <h2>voice</h2>
    <div id="vqtxt" style="margin-bottom:10px">...</div>
    <div class="row">
      <button class="btn" data-go="voice">Open voice</button>
      <button class="btn danger" id="hleave">Leave</button>
    </div>
  </div>
</main>

<!-- ================= VOICE ================= -->
<main class="view" id="v-voice">
  <div class="card">
    <h2>channel</h2>
    <label class="f" for="gsel" style="margin-top:0">Server</label>
    <select id="gsel"></select>
    <label class="f" for="csel">Voice channel</label>
    <select id="csel"></select>
    <div class="gap"></div>
    <div class="row">
      <button class="btn primary" id="join">Join</button>
      <button class="btn danger" id="leave">Leave</button>
    </div>
  </div>

  <div class="card">
    <h2>speak, the AI replies</h2>
    <div class="micbox">
      <button id="mic">Speak</button>
      <div id="hint">Tap, speak, then tap again</div>
    </div>
    <div class="line" style="margin-top:8px">
      <div class="t">Also play the reply in this app</div>
      <label class="sw"><input type="checkbox" id="appplay"><i></i></label>
    </div>
  </div>

  <div class="card">
    <h2>type instead</h2>
    <input id="txt" type="text" placeholder="Type something">
    <div class="gap"></div>
    <div class="row">
      <button class="btn primary" id="chat">Ask the AI</button>
      <button class="btn" id="say">Make the bot say it</button>
    </div>
    <div class="gap"></div>
    <button class="btn danger block" id="stop">Stop speaking</button>
  </div>

  <div class="card">
    <h2>conversation</h2>
    <div id="log"><div class="empty" id="logempty">Nothing yet.</div></div>
  </div>

  <div class="card">
    <h2>voice and AI style</h2>
    <label class="f" for="vsel" style="margin-top:0">Bot voice</label>
    <select id="vsel"></select>
    <label class="f" for="persona">Persona</label>
    <textarea id="persona"></textarea>
    <div class="gap"></div>
    <div class="row">
      <button class="btn primary" id="save">Save</button>
      <button class="btn" id="reset">Default</button>
    </div>
    <div class="gap"></div>
    <button class="btn block" id="clear">Clear AI memory</button>
  </div>
</main>

<!-- ================= SEND ================= -->
<main class="view" id="v-send">
  <div class="card">
    <h2>send as the bot</h2>
    <label class="f" for="sg" style="margin-top:0">Server</label>
    <select id="sg"></select>
    <label class="f" for="sc">Channel</label>
    <select id="sc"></select>
    <label class="f" for="stext">Message (optional)</label>
    <textarea id="stext" placeholder="What the bot should send. Type @ to mention someone"></textarea>
    <div id="mlist" style="display:none;margin-top:6px"></div>
    <label class="f" for="sfiles">Photo / video</label>
    <input id="sfiles" type="file" accept="image/*,video/*" multiple>
    <div class="gap"></div>
    <button class="btn primary block" id="sgo">Send as bot</button>
    <div class="note">This is sent under the bot's name. The bot needs the Send Messages and Attach Files permissions in that channel. Up to 24 MB per send.</div>
  </div>
</main>

<!-- ================= CONTROL ================= -->
<main class="view" id="v-control">
  <div class="card amber" id="mcard2">
    <h2>maintenance</h2>
    <label class="f" for="mmin" style="margin-top:0">Duration in minutes (leave empty to keep it on until you turn it off)</label>
    <input id="mmin" type="number" inputmode="numeric" min="1" placeholder="e.g. 30">
    <label class="f" for="mmsg">Message shown to users</label>
    <input id="mmsg" type="text">
    <div class="gap"></div>
    <div class="row">
      <button class="btn danger" id="mon">Maintenance ON</button>
      <button class="btn primary" id="moff">Maintenance OFF</button>
    </div>
  </div>

  <div class="card">
    <h2>features</h2>
    <div id="feats"></div>
  </div>
</main>

<!-- ================= IDENTITY ================= -->
<main class="view" id="v-identity">
  <div class="card">
    <h2>bot identity</h2>
    <div class="avrow">
      <img id="avprev" alt="">
      <div style="flex:1">
        <label class="f" style="margin:0 0 5px">New avatar</label>
        <input id="avfile" type="file" accept="image/*">
      </div>
    </div>
    <label class="f" for="bnameIn">Bot name</label>
    <input id="bnameIn" type="text" maxlength="32">
    <label class="f" for="nickg">Server nickname (that server only)</label>
    <select id="nickg"></select>
    <div class="gap"></div>
    <input id="nickIn" type="text" maxlength="32" placeholder="Nickname (empty = remove)">
    <div class="gap"></div>
    <button class="btn primary block" id="saveid">Save identity</button>
    <div class="note">Discord limits how often a name or avatar can change (roughly twice per hour). Nicknames have no such limit.</div>
  </div>

  <div class="card">
    <h2>status</h2>
    <label class="f" for="stsel" style="margin-top:0">Visible status</label>
    <select id="stsel">
      <option value="online">Online</option>
      <option value="idle">Idle</option>
      <option value="dnd">Do Not Disturb</option>
      <option value="invisible">Invisible</option>
    </select>
    <label class="f" for="acttype">Activity</label>
    <select id="acttype">
      <option value="playing">Playing</option>
      <option value="listening">Listening to</option>
      <option value="watching">Watching</option>
    </select>
    <div class="gap"></div>
    <input id="acttext" type="text" maxlength="60" placeholder="e.g. music (empty = nothing)">
    <div class="gap"></div>
    <button class="btn primary block" id="savepres">Apply status</button>
    <div class="note">While maintenance is ON, the status automatically shows Do Not Disturb + Maintenance.</div>
  </div>
</main>

<!-- ================= SYSTEM ================= -->
<main class="view" id="v-system">
  <div class="card">
    <h2>bot</h2>
    <div class="m you" id="upt" style="margin-bottom:10px">...</div>
    <button class="btn danger block" id="restart">Restart bot</button>
  </div>

  <div class="card">
    <h2>code update</h2>
    <div class="note" id="ghhint" style="margin:0 0 10px"></div>
    <input id="files" type="file" multiple>
    <div class="gap"></div>
    <button class="btn primary block" id="deploy">Upload and deploy</button>
  </div>

  <div class="card">
    <h2>live logs</h2>
    <div class="row" style="margin-bottom:10px">
      <button class="btn" id="logpause">Pause</button>
      <button class="btn" id="logclear">Clear</button>
      <button class="btn" id="logcopy">Copy</button>
    </div>
    <input id="logfilter" type="text" placeholder="filter: e.g. error, PANEL, DBG (empty = all)">
    <div class="gap"></div>
    <div id="logbox">loading logs...</div>
    <div class="note" id="loginfo">The last 1500 lines are kept. Older lines are lost when the bot restarts.</div>
  </div>

  <div class="card flat">
    <h2>session</h2>
    <button class="btn block" id="logout">Log out</button>
  </div>
</main>

</div><!-- /app -->
</div><!-- /wrap -->

<nav id="tabs" style="display:none"><div class="in">
  <button class="tab on" data-t="home"><svg viewBox="0 0 24 24"><path d="M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z"/></svg>Home</button>
  <button class="tab" data-t="voice"><svg viewBox="0 0 24 24"><rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>Voice</button>
  <button class="tab" data-t="send"><svg viewBox="0 0 24 24"><path d="M4 12l16-8-6 16-3-7z"/></svg>Send</button>
  <button class="tab" data-t="control"><svg viewBox="0 0 24 24"><path d="M4 7h10M18 7h2M4 17h2M10 17h10"/><circle cx="16" cy="7" r="2"/><circle cx="8" cy="17" r="2"/></svg>Control</button>
  <button class="tab" data-t="identity"><svg viewBox="0 0 24 24"><circle cx="12" cy="8" r="4"/><path d="M4 21c1-4 4-6 8-6s7 2 8 6"/></svg>Identity</button>
  <button class="tab" data-t="system"><svg viewBox="0 0 24 24"><rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/></svg>System</button>
</div></nav>

<script>
const $=id=>document.getElementById(id);
const SAME=location.pathname.endsWith('/panel');
let API=SAME?'':(localStorage.getItem('pa')||'');
let KEY=localStorage.getItem('pk')||'';
let S=null, rec=null, recTimer=null, pendingAvatar=null;

function esc(s){return String(s).replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]))}
function toast(msg,kind){
  const t=document.createElement('div');t.className='toast '+(kind||'');t.textContent=msg;
  $('toasts').appendChild(t);setTimeout(()=>t.remove(),4300);
}
function hint(t){$('hint').textContent=t||''}
function addLog(kind,who,text){
  const e=$('logempty');if(e)e.remove();
  const d=document.createElement('div');d.className='m '+kind;
  if(who){const s=document.createElement('small');s.textContent=who;d.appendChild(s)}
  d.appendChild(document.createTextNode(text));
  $('log').prepend(d);
}
function fmtUp(s){
  const d=Math.floor(s/86400),h=Math.floor(s%86400/3600),m=Math.floor(s%3600/60);
  return d?`${d}d ${h}h`:h?`${h}h ${m}m`:`${m}m`;
}
function setVal(id,v){const el=$(id);if(el&&document.activeElement!==el)el.value=v==null?'':v}

/* ---------- send as bot ---------- */
function fillSendCh(){
  const g=(S.guilds||[]).find(x=>x.id===$('sg').value);
  $('sc').innerHTML=g?(g.text_channels||[]).map(c=>`<option value="${c.id}"># ${esc(c.name)}</option>`).join(''):'';
}
$('sg').onchange=fillSendCh;
$('sgo').onclick=()=>run($('sgo'),async()=>{
  const cid=$('sc').value;if(!cid){toast('Choose a channel','err');return}
  const text=$('stext').value.trim();
  const fs=[...$('sfiles').files];
  if(!text&&!fs.length){toast('Enter a message or choose a file','err');return}
  const arr=await Promise.all(fs.map(f=>new Promise((res,rej)=>{
    const r=new FileReader();r.onload=()=>res({name:f.name,b64:String(r.result).split(',')[1]});r.onerror=rej;r.readAsDataURL(f)
  })));
  const j=await post('/api/sendmsg',{channel_id:cid,text,files:arr});
  $('stext').value='';$('sfiles').value='';
  toast('Sent to #'+j.channel,'ok');
});

/* ---------- @mention autocomplete ---------- */
let _mt=null;
function closeM(){$('mlist').style.display='none';$('mlist').innerHTML=''}
$('stext').addEventListener('input',()=>{
  const ta=$('stext'), pos=ta.selectionStart;
  const m=ta.value.slice(0,pos).match(/@([^\s@]{0,32})$/);
  clearTimeout(_mt);
  if(!m||!$('sg').value){closeM();return}
  _mt=setTimeout(async()=>{
    try{
      const j=await api('/api/members?guild_id='+encodeURIComponent($('sg').value)+'&q='+encodeURIComponent(m[1]));
      const rows=[...j.members.map(x=>({tag:'<@'+x.id+'>',label:x.name,sub:x.user})),
                  ...j.roles.map(x=>({tag:'<@&'+x.id+'>',label:x.name,sub:'role'}))];
      const box=$('mlist');
      if(!rows.length){closeM();return}
      box.innerHTML=rows.map((r,i)=>`<div data-i="${i}">@${esc(r.label)}<small>${esc(r.sub)}</small></div>`).join('');
      box.style.display='block';
      box.onclick=e=>{
        const d=e.target.closest('[data-i]');if(!d)return;
        const r=rows[+d.dataset.i];
        const v=ta.value, p=ta.selectionStart;
        const before=v.slice(0,p).replace(/@([^\s@]{0,32})$/,r.tag+' ');
        ta.value=before+v.slice(p);
        ta.focus();ta.selectionStart=ta.selectionEnd=before.length;
        closeM();
      };
    }catch(e){closeM()}
  },250);
});
$('sg').addEventListener('change',closeM);

/* ---------- tabs ---------- */
function go(name){
  document.querySelectorAll('.view').forEach(v=>v.classList.toggle('on',v.id==='v-'+name));
  document.querySelectorAll('.tab').forEach(b=>b.classList.toggle('on',b.dataset.t===name));
  try{history.replaceState(null,'','#'+name)}catch(e){}
  window.scrollTo(0,0);
}
document.querySelectorAll('.tab').forEach(b=>b.onclick=()=>go(b.dataset.t));
document.querySelectorAll('[data-go]').forEach(b=>b.onclick=()=>go(b.dataset.go));

/* ---------- api ---------- */
function showLogin(msg){
  $('login').style.display='flex';$('app').style.display='none';$('tabs').style.display='none';
  $('loginmsg').textContent=msg||'';
  $('srvbox').style.display=SAME?'none':'block';
  if(!SAME&&!$('srv').value)$('srv').value=API;
}
async function api(path,opts={}){
  const r=await fetch(API+path,{...opts,headers:{'X-Key':KEY,...(opts.headers||{})}});
  const j=await r.json().catch(()=>({}));
  if(r.status===401){showLogin('Wrong password');throw new Error('wrong password')}
  if(!r.ok){const e=new Error(j.error||('error '+r.status));e.data=j;throw e}
  return j;
}
const post=(p,b)=>api(p,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b||{})});
async function run(btn,fn){
  if(btn)btn.disabled=true;
  try{await fn()}catch(e){toast(e.message,'err')}
  if(btn)btn.disabled=false;
}

/* ---------- render ---------- */
function fillChannels(){
  const g=(S.guilds||[]).find(x=>x.id===$('gsel').value);
  $('csel').innerHTML=g?g.channels.map(c=>`<option value="${c.id}">${esc(c.name)}</option>`).join(''):'';
}
function fillNick(){
  const g=(S.guilds||[]).find(x=>x.id===$('nickg').value);
  if(document.activeElement!==$('nickIn'))$('nickIn').value=g&&g.nick?g.nick:'';
}
function render(s){
  S=s;
  $('login').style.display='none';$('app').style.display='block';$('tabs').style.display='block';

  // hero
  const m=s.maint, c=s.connected;
  $('av').src=s.avatar||'icon-192.png';
  $('avprev').src=pendingAvatar?('data:image/png;base64,'+pendingAvatar):(s.avatar||'icon-192.png');
  $('bname').textContent=s.bot_name||'Bot';
  $('orb').className='orb '+(m.active?'maint':c?'live':'idle');
  $('bsub').textContent=m.active?'maintenance mode':c?`in voice: ${c.channel}`:'online, not in a voice channel';
  document.title=(s.bot_name||'Bot')+' Control';

  // stats + health
  $('sping').textContent=s.latency==null?'-':s.latency+'ms';
  $('supt').textContent=fmtUp(s.uptime);
  $('ssrv').textContent=s.guilds.length;
  $('health').innerHTML=s.health.map(h=>`<span class="chip ${h.ok?'ok':'bad'}">${esc(h.label)}</span>`).join('');

  // maintenance
  $('mquick').checked=m.active;
  $('mcard').classList.toggle('amber',m.active);
  $('mstate').textContent=m.active?(m.left?`ON, ${Math.ceil(m.left/60)} min left`:'ON until turned off manually'):'OFF, the bot is running normally';
  setVal('mmsg',m.msg);

  // voice quick + selects
  $('vqtxt').textContent=c?`Connected to: ${c.channel} (${c.guild})`:'The bot is not in a voice channel.';
  $('hleave').style.display=c?'':'none';
  const gv=$('gsel').value, cv=$('csel').value, nv=$('nickg').value;
  const opts=s.guilds.map(g=>`<option value="${g.id}">${esc(g.name)}</option>`).join('');
  $('gsel').innerHTML=opts;$('nickg').innerHTML=opts;
  if(c)$('gsel').value=c.guild_id;else if(gv)$('gsel').value=gv;
  if(nv)$('nickg').value=nv;
  fillChannels();
  { const sv=$('sg').value, scv=$('sc').value;
    $('sg').innerHTML=opts; if(sv)$('sg').value=sv;
    fillSendCh(); if(scv)$('sc').value=scv; }
  if(c)$('csel').value=c.channel_id;else if(cv)$('csel').value=cv;
  fillNick();
  $('vsel').innerHTML=s.voices.map(v=>`<option value="${v.id}">${esc(v.name)}</option>`).join('');
  $('vsel').value=s.voice;
  setVal('persona',s.persona);

  // features
  $('feats').innerHTML=s.features.map(f=>`<div class="line"><div class="t">${esc(f.label)}</div><label class="sw"><input type="checkbox" data-f="${f.id}" ${f.on?'checked':''}><i></i></label></div>`).join('');

  // identity
  setVal('bnameIn',s.bot_name);
  $('stsel').value=s.status;$('acttype').value=s.activity_type;setVal('acttext',s.activity_text);

  // system
  $('upt').textContent=`Uptime: ${fmtUp(s.uptime)}  |  ping: ${s.latency==null?'-':s.latency+' ms'}`;
  $('ghhint').textContent=s.github.on?`GitHub connected (${s.github.repo}). Allowed: ${s.files.join(', ')}`:'GitHub is not connected. Set GITHUB_TOKEN and GITHUB_REPO in the Render environment.';
}
let _first=true;
async function refresh(){
  let wake=null;
  if(_first){_first=false;wake=setTimeout(()=>toast('The server is waking up, this can take up to a minute...'),4000)}
  try{render(await api('/api/state'))}
  catch(e){
    if(e.message==='wrong password')return;
    const net=/fetch|network|load failed/i.test(e.message);
    if($('app').style.display==='block'){$('bsub').textContent='lost connection to the server (restart or deploy?)'}
    else showLogin(net?'Could not reach the server. Check the URL or wait a minute.':e.message);
  }
  if(wake)clearTimeout(wake);
}

/* ---------- login ---------- */
$('pwgo').onclick=()=>{
  if(!SAME){
    let u=$('srv').value.trim().replace(/\/+$/,'');
    if(!u){$('loginmsg').textContent='Enter your Render server URL';return}
    if(!/^https?:\/\//i.test(u))u='https://'+u;
    API=u;localStorage.setItem('pa',API);
  }
  KEY=$('pw').value;localStorage.setItem('pk',KEY);refresh();
};
$('pw').addEventListener('keydown',e=>{if(e.key==='Enter')$('pwgo').click()});
$('logout').onclick=()=>{localStorage.removeItem('pk');KEY='';showLogin('')};

/* ---------- voice ---------- */
$('gsel').onchange=fillChannels;
$('nickg').onchange=()=>{$('nickIn').blur();fillNick()};
$('join').onclick=()=>run($('join'),async()=>{hint('Joining...');render(await post('/api/join',{channel_id:$('csel').value}));hint('');toast('Joined','ok')});
const leave=()=>run(null,async()=>{render(await post('/api/leave'));toast('Left the voice channel','ok')});
$('leave').onclick=leave;$('hleave').onclick=leave;
$('stop').onclick=()=>run($('stop'),()=>post('/api/stop'));

function playApp(b64){
  if(!b64||!$('appplay').checked)return;
  try{new Audio('data:audio/mpeg;base64,'+b64).play().catch(()=>{})}catch(e){}
}
function afterReply(j){
  addLog('bot','AI',j.reply);
  if(!j.spoken&&S&&!S.connected)toast('The bot is not in a voice channel, so nothing was spoken in Discord.');
  playApp(j.audio);
}
$('chat').onclick=()=>run($('chat'),async()=>{
  const t=$('txt').value.trim();if(!t)return;
  addLog('you','You',t);$('txt').value='';
  afterReply(await post('/api/chat',{text:t,app:$('appplay').checked}));refresh();
});
$('say').onclick=()=>run($('say'),async()=>{
  const t=$('txt').value.trim();if(!t)return;
  addLog('you','Said by bot',t);$('txt').value='';
  const j=await post('/api/say',{text:t,app:$('appplay').checked});
  if(!j.spoken)toast('The bot is not in a voice channel.');
  playApp(j.audio);
});

function setMic(state){
  const m=$('mic');m.className=state==='idle'?'':state;
  m.textContent=state==='rec'?'Stop':state==='busy'?'thinking...':'Speak';
}
$('mic').onclick=async()=>{
  if(rec){rec.stop();return}
  if(!navigator.mediaDevices||!window.MediaRecorder){hint('This browser cannot record audio. Please use Chrome.');return}
  let stream;
  try{stream=await navigator.mediaDevices.getUserMedia({audio:true})}
  catch(e){hint('Please allow microphone access.');return}
  const types=['audio/webm;codecs=opus','audio/webm','audio/mp4','audio/ogg'];
  const mt=types.find(t=>MediaRecorder.isTypeSupported(t))||'';
  const chunks=[];
  const r=new MediaRecorder(stream,mt?{mimeType:mt}:{});
  rec=r;
  r.ondataavailable=e=>{if(e.data&&e.data.size)chunks.push(e.data)};
  r.onstop=async()=>{
    clearTimeout(recTimer);
    stream.getTracks().forEach(t=>t.stop());
    const type=r.mimeType||mt||'audio/webm';
    rec=null;setMic('busy');hint('');
    try{
      const blob=new Blob(chunks,{type});
      const j=await api('/api/talk?app='+($('appplay').checked?'1':'0'),{method:'POST',headers:{'Content-Type':type},body:blob});
      addLog('you','You (heard)',j.heard||'...');
      afterReply(j);refresh();
    }catch(e){
      if(e.data&&e.data.heard)addLog('you','You (heard)',e.data.heard);
      toast(e.message,'err');
    }
    setMic('idle');
  };
  r.start();setMic('rec');hint('Listening... tap "Stop" when you are done');
  recTimer=setTimeout(()=>{if(rec)rec.stop()},30000);
};

$('save').onclick=()=>run($('save'),async()=>{render(await post('/api/settings',{voice:$('vsel').value,persona:$('persona').value}));toast('Saved','ok')});
$('reset').onclick=()=>{if(S)$('persona').value=S.default_persona};
$('clear').onclick=()=>run($('clear'),async()=>{await post('/api/settings',{clear_history:true});toast('AI memory cleared','ok')});

/* ---------- maintenance + features ---------- */
async function maint(on){
  render(await post('/api/maint',{on,minutes:$('mmin').value,msg:$('mmsg').value}));
  toast(on?'Maintenance ON':'Maintenance OFF','ok');
}
$('mquick').onchange=e=>run(null,()=>maint(e.target.checked)).then(refresh);
$('mon').onclick=()=>run($('mon'),()=>maint(true));
$('moff').onclick=()=>run($('moff'),()=>maint(false));
$('feats').onchange=async e=>{
  const id=e.target.dataset&&e.target.dataset.f;if(!id)return;
  try{render(await post('/api/feature',{id,on:e.target.checked}))}
  catch(err){toast(err.message,'err');refresh()}
};

/* ---------- identity ---------- */
$('avfile').onchange=async e=>{
  const f=e.target.files[0];if(!f)return;
  try{
    const img=await new Promise((res,rej)=>{const i=new Image();i.onload=()=>res(i);i.onerror=rej;i.src=URL.createObjectURL(f)});
    const c=document.createElement('canvas');c.width=c.height=512;
    const x=c.getContext('2d'),sz=Math.min(img.width,img.height);
    x.drawImage(img,(img.width-sz)/2,(img.height-sz)/2,sz,sz,0,0,512,512);
    pendingAvatar=c.toDataURL('image/png').split(',')[1];
    $('avprev').src='data:image/png;base64,'+pendingAvatar;
    toast('Avatar selected. Tap "Save identity" to apply it.');
  }catch(err){toast('Could not read the image','err')}
};
$('saveid').onclick=()=>run($('saveid'),async()=>{
  const body={};
  const nm=$('bnameIn').value.trim();
  if(nm&&nm!==S.bot_name)body.username=nm;
  if(pendingAvatar)body.avatar_b64=pendingAvatar;
  const g=(S.guilds||[]).find(x=>x.id===$('nickg').value);
  const nk=$('nickIn').value.trim();
  if(g&&nk!==(g.nick||'')){body.guild_id=g.id;body.nick=nk}
  if(!Object.keys(body).length){toast('Nothing has changed');return}
  const j=await post('/api/identity',body);
  pendingAvatar=null;$('avfile').value='';
  (j.notes||[]).forEach(n=>toast(n.replace(/^(ok|error):\s*/,''),n.startsWith('error')?'err':'ok'));
  render(j.state);
});
$('savepres').onclick=()=>run($('savepres'),async()=>{
  render(await post('/api/presence',{status:$('stsel').value,activity_type:$('acttype').value,activity_text:$('acttext').value}));
  toast('Status applied','ok');
});

/* ---------- system ---------- */
$('restart').onclick=()=>{
  if(!confirm('The bot will restart and be offline for 1-2 minutes. Continue?'))return;
  run($('restart'),async()=>{await post('/api/restart');toast('Restarting, please reopen in 1-2 minutes')});
};
$('deploy').onclick=async()=>{
  const fs=[...$('files').files];
  if(!fs.length){toast('Choose a file first');return}
  if(!confirm(fs.map(f=>f.name).join(', ')+' will be pushed to GitHub and the bot will restart with the new code. Continue?'))return;
  const arr=await Promise.all(fs.map(f=>new Promise((res,rej)=>{
    const r=new FileReader();r.onload=()=>res({name:f.name,b64:String(r.result).split(',')[1]});r.onerror=rej;r.readAsDataURL(f)
  })));
  run($('deploy'),async()=>{
    const j=await post('/api/deploy',{files:arr});
    toast(`Pushed to GitHub (${j.commit}): ${j.files.join(', ')}. Render will deploy in 2-3 minutes.`,'ok');
    $('files').value='';
  });
};

/* ---------- start ---------- */
if('serviceWorker' in navigator)navigator.serviceWorker.register('sw.js').catch(()=>{});
const h0=(location.hash||'').slice(1);
if(['home','voice','send','control','identity','system'].includes(h0))go(h0);
if(KEY&&(SAME||API))refresh();else showLogin('');
setInterval(()=>{if(KEY&&(SAME||API)&&!rec&&document.visibilityState==='visible')refresh()},15000);

/* ---------- live logs ---------- */
let LOGSEQ=0, LOGPAUSED=false, LOGALL=[];
function logLine(x){
  const cls=x.e?'e':(/DBG:/.test(x.m)?'dbg':'');
  return `<div class="${cls}"><span class="t">${esc(x.t)}</span>${esc(x.m)}</div>`;
}
function drawLogs(stick){
  const q=($('logfilter').value||'').trim().toLowerCase();
  const rows=q?LOGALL.filter(x=>x.m.toLowerCase().includes(q)):LOGALL;
  const b=$('logbox');
  b.innerHTML=rows.length?rows.map(logLine).join(''):'(no lines)';
  if(stick)b.scrollTop=b.scrollHeight;
}
async function pullLogs(){
  if(LOGPAUSED||!KEY||!(SAME||API))return;
  if(!document.getElementById('v-system').classList.contains('on'))return;
  try{
    const j=await api('/api/logs?since='+LOGSEQ);
    if(j.last<LOGSEQ){LOGALL=[];LOGSEQ=0;return}   // bot restart hua
    if(j.logs.length){
      const b=$('logbox');
      const atEnd=b.scrollHeight-b.scrollTop-b.clientHeight<40;
      LOGALL=LOGALL.concat(j.logs).slice(-1500);
      LOGSEQ=j.last;
      drawLogs(atEnd);
    }else if(!LOGALL.length&&LOGSEQ===0){drawLogs(false)}
  }catch(e){}
}
$('logpause').onclick=()=>{LOGPAUSED=!LOGPAUSED;$('logpause').textContent=LOGPAUSED?'Resume':'Pause'};
$('logclear').onclick=()=>{LOGALL=[];drawLogs(false)};
$('logfilter').oninput=()=>drawLogs(true);
$('logcopy').onclick=async()=>{
  const q=($('logfilter').value||'').trim().toLowerCase();
  const rows=(q?LOGALL.filter(x=>x.m.toLowerCase().includes(q)):LOGALL).slice(-300);
  const txt=rows.map(x=>x.t+' '+x.m).join('\n');
  try{await navigator.clipboard.writeText(txt);toast('Copied','ok')}catch(e){toast('Copy failed','err')}
};
setInterval(pullLogs,2500);

</script>
</body>
</html>
"""
