import os
import re
import glob
import asyncio
import tempfile
import json
import time
import math
import random
from collections import deque

import discord
from discord import app_commands
from discord.ext import tasks
from aiohttp import web
import requests
import yt_dlp
import botcfg
try:
    import voice_chat
except Exception as _ve:
    voice_chat = None
    print("voice_chat load nahi hua:", repr(_ve))
try:
    import panel as ctrl_panel
except Exception as _pe:
    ctrl_panel = None
    print("panel load nahi hua:", repr(_pe))

MAX_BYTES = 24 * 1024 * 1024
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )
}


class TooBig(Exception):
    pass


def is_pinterest(url: str) -> bool:
    return bool(
        re.match(r"https?://([a-z0-9-]+\.)?(pinterest\.[a-z.]+|pin\.it)/", url, re.I)
    )


def check_size(path: str) -> str:
    if os.path.getsize(path) > MAX_BYTES:
        raise TooBig()
    return path


def download_media(url: str, folder: str) -> str:
    # 1) Pehle yt-dlp (video ke liye)
    try:
        opts = {
            "outtmpl": os.path.join(folder, "media.%(ext)s"),
            "quiet": True,
            "noplaylist": True,
            "format": "best[ext=mp4]/best",
        }
        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download([url])
        files = glob.glob(os.path.join(folder, "media.*"))
        if files:
            return check_size(files[0])
    except TooBig:
        raise
    except Exception as e:
        print("yt-dlp error:", e)

    # 2) Photo ke liye page se image nikalo
    r = requests.get(url, headers=HEADERS, timeout=20, allow_redirects=True)
    html = r.text.replace("\\u002F", "/").replace("\\/", "/")

    vids = re.findall(r'https://v\d*\.pinimg\.com/[^"\'\s\\<>]+?\.mp4', html)
    if not vids:
        vm = re.search(r'<meta[^>]+property="og:video[^"]*"[^>]+content="([^"]+\.mp4[^"]*)"', html)
        if vm:
            vids = [vm.group(1).replace("&amp;", "&")]
    for vurl in vids[:3]:
        try:
            resp = requests.get(vurl, headers=HEADERS, timeout=60, stream=True)
            if resp.status_code != 200:
                continue
            path = os.path.join(folder, "media.mp4")
            size = 0
            with open(path, "wb") as f:
                for chunk in resp.iter_content(65536):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise TooBig()
                    f.write(chunk)
            return path
        except TooBig:
            raise
        except Exception as e:
            print("video fallback error:", e)
            continue

    m = re.search(r'<meta[^>]+property="og:image"[^>]+content="([^"]+)"', html)
    if not m:
        m = re.search(r'<meta[^>]+content="([^"]+)"[^>]+property="og:image"', html)
    if not m:
        raise ValueError("Media nahi mila")

    img_url = m.group(1).replace("&amp;", "&")
    candidates = [re.sub(r"pinimg\.com/\d+x/", "pinimg.com/originals/", img_url), img_url]

    for cand in candidates:
        try:
            resp = requests.get(cand, headers=HEADERS, timeout=30, stream=True)
            if resp.status_code != 200:
                continue
            ext = os.path.splitext(cand.split("?")[0])[1] or ".jpg"
            path = os.path.join(folder, "media" + ext)
            size = 0
            with open(path, "wb") as f:
                for chunk in resp.iter_content(65536):
                    size += len(chunk)
                    if size > MAX_BYTES:
                        raise TooBig()
                    f.write(chunk)
            return path
        except TooBig:
            raise
        except Exception:
            continue
    raise ValueError("Media download nahi hua")



# ================= AUTO POST (meme / funny / shayari) =================
INTERVAL_MIN = int(os.environ.get("INTERVAL_MIN", "30"))
CONFIG_FILE = os.environ.get("CONFIG_FILE", "autopost_channels.json")


def load_channels() -> list:
    ids = set()
    env_id = os.environ.get("CHANNEL_ID", "").strip()
    if env_id.isdigit():
        ids.add(int(env_id))
    try:
        with open(CONFIG_FILE) as f:
            ids.update(int(x) for x in json.load(f))
    except Exception:
        pass
    return list(ids)


def save_channels(ids: list):
    try:
        with open(CONFIG_FILE, "w") as f:
            json.dump(list(ids), f)
    except Exception as e:
        print("save error:", e)


AUTOPOST_CHANNELS = set(load_channels())

MEME_SUBS = ["memes", "dankmemes", "IndianDankMemes", "indiameme", "wholesomememes", "me_irl"]
FUNNY_SUBS = ["funny", "Jokes", "ProgrammerHumor", "IndianMeyMeys", "CleanMemes"]

SHAYARI = [
    "Tere bina bhi guzaara ho jaata hai,\nbas dil thoda sa aawara ho jaata hai.",
    "Waqt ki ek aadat achhi hai,\njaisa bhi ho, guzar jaata hai.",
    "Khwaab wahi sachche hote hain,\njo neend udaa kar aate hain.",
    "Muskurahat ka kya hai,\nbade se bada gham chhupa leti hai.",
    "Kuch rishte naam ke mohtaaj nahi hote,\nbas dil se nibhaaye jaate hain.",
    "Manzil door sahi, raaste apne hain,\nchalte rahe toh sab sapne apne hain.",
    "Dosti woh nahi jo roz yaad aaye,\ndosti woh hai jo bina kahe samajh jaaye.",
    "Hum bhi kabhi unke the,\nab apne hi hum aap ke hain.",
    "Raat lambi hai toh kya,\nsubah ko aana hi padta hai.",
    "Jo mila usme khush rehna seekh liya,\nwarna khwahishon ka kya, kabhi poori hoti nahi.",
    "Ishq mein haar ka bhi apna maza hai,\nkoi jeet ke bhi itna khush nahi hota.",
    "Chai thandi ho gayi intezaar mein,\nwoh aaye bhi toh der se aaye.",
    "Zindagi ek kitaab hai,\nhar din ek naya panna.",
    "Yaadon ki ek alag duniya hoti hai,\nwahan har cheez purani par pyari hoti hai.",
    "Dil ki baat labon tak aate aate ruk gayi,\nshayad woh sunne ke qaabil nahi tha.",
]



def fetch_reddit_post(subs):
    """meme-api.com se random post. NSFW skip, repeat skip."""
    for _ in range(6):
        sub = random.choice(subs)
        try:
            r = requests.get(f"https://meme-api.com/gimme/{sub}", headers=HEADERS, timeout=15)
            if r.status_code != 200:
                continue
            d = r.json()
            if d.get("nsfw") or d.get("spoiler"):
                continue
            url = d.get("url", "")
            if not url or already_sent("url:" + url):
                continue
            mark_sent("url:" + url)
            return {"title": d.get("title", ""), "url": url, "link": d.get("postLink", ""), "sub": d.get("subreddit", sub)}
        except Exception as e:
            print("meme fetch error:", e)
    return None


def fetch_joke():
    try:
        r = requests.get(
            "https://v2.jokeapi.dev/joke/Any?blacklistFlags=nsfw,religious,political,racist,sexist,explicit",
            timeout=15,
        )
        d = r.json()
        if d.get("type") == "single":
            return d["joke"]
        return f"{d['setup']}\n\n||{d['delivery']}||"
    except Exception as e:
        print("joke fetch error:", e)
        return None



# ---------- Pinterest search + no-repeat memory ----------
SENT_FILE = os.environ.get("SENT_FILE", "sent_posts.json")
SENT_MAX = 3000


def _load_sent():
    try:
        with open(SENT_FILE) as f:
            return deque(json.load(f), maxlen=SENT_MAX)
    except Exception:
        return deque(maxlen=SENT_MAX)


SENT = _load_sent()
SENT_SET = set(SENT)


def already_sent(key: str) -> bool:
    return key in SENT_SET


def mark_sent(key: str):
    if key in SENT_SET:
        return
    if len(SENT) == SENT.maxlen:
        SENT_SET.discard(SENT[0])
    SENT.append(key)
    SENT_SET.add(key)
    try:
        with open(SENT_FILE, "w") as f:
            json.dump(list(SENT), f)
    except Exception as e:
        print("sent save error:", e)


PIN_QUERIES = [
    "funny memes", "funny videos", "funny reels", "hindi memes", "desi memes",
    "funny indian memes", "relatable memes", "funny animals", "funny jokes hindi",
    "meme templates funny", "funny shorts", "dank memes", "funny whatsapp status",
]


def pinterest_search(query: str):
    """Pinterest search se pins ki list: [{'id','image'}]. Do tareeke try karta hai."""
    pins = []
    # Tareeka 1: internal API
    try:
        opts = {"options": {"query": query, "scope": "pins", "rs": "typed"}, "context": {}}
        r = requests.get(
            "https://www.pinterest.com/resource/BaseSearchResource/get/",
            params={"source_url": f"/search/pins/?q={query}", "data": json.dumps(opts)},
            headers={**HEADERS, "X-Requested-With": "XMLHttpRequest", "X-Pinterest-AppState": "active"},
            timeout=20,
        )
        if r.status_code == 200:
            for p in r.json().get("resource_response", {}).get("data", {}).get("results", []) or []:
                pid = str(p.get("id", ""))
                img = ((p.get("images") or {}).get("orig") or {}).get("url")
                if pid and img:
                    pins.append({"id": pid, "image": img})
    except Exception as e:
        print("pin api error:", e)

    # Tareeka 2: HTML page se pin ids
    if not pins:
        try:
            r = requests.get("https://www.pinterest.com/search/pins/", params={"q": query}, headers=HEADERS, timeout=20)
            html = r.text.replace("\\u002F", "/").replace("\\/", "/")
            for pid in dict.fromkeys(re.findall(r"/pin/(\d{6,})", html)):
                pins.append({"id": pid, "image": None})
        except Exception as e:
            print("pin html error:", e)
    return pins


def fetch_pinterest_post():
    """Ek naya (pehle na bheja hua) pin chuno. Return: {'id','url','image'} ya None."""
    for _ in range(3):
        pins = pinterest_search(random.choice(PIN_QUERIES))
        random.shuffle(pins)
        for p in pins[:25]:
            key = "pin:" + p["id"]
            if already_sent(key):
                continue
            return {"id": p["id"], "url": f"https://www.pinterest.com/pin/{p['id']}/", "image": p["image"], "key": key}
    return None


async def send_pinterest(channel):
    """Pinterest se funny pin download karke bhejo. True = bhej diya."""
    p = await asyncio.to_thread(fetch_pinterest_post)
    if not p:
        return False
    with tempfile.TemporaryDirectory() as folder:
        try:
            path = await asyncio.to_thread(download_media, p["url"], folder)
            await channel.send(file=discord.File(path))
            mark_sent(p["key"])
            return True
        except TooBig:
            mark_sent(p["key"])
            return False
        except Exception as e:
            print("pin send error:", e)
            return False


def build_post(kind: str):
    """Returns (embed or None, text or None)."""
    if kind == "shayari":
        fresh = [s for s in SHAYARI if not already_sent("shayari:" + s)] or SHAYARI
        s = random.choice(fresh)
        mark_sent("shayari:" + s)
        e = discord.Embed(description=f"*{s}*", color=0xE91E63)
        e.set_author(name="Shayari")
        return e, None

    if kind == "joke":
        j = fetch_joke()
        if j:
            e = discord.Embed(description=j, color=0xFFC107)
            e.set_author(name="Funny Joke")
            return e, None
        kind = "funny"

    subs = MEME_SUBS if kind == "meme" else FUNNY_SUBS
    p = fetch_reddit_post(subs)
    if not p:
        return None, None
    e = discord.Embed(title=p["title"][:250], url=p["link"] or None, color=0x5865F2)
    if re.search(r"\.(jpe?g|png|gif|webp)(\?|$)", p["url"], re.I):
        e.set_image(url=p["url"])
    else:
        e.description = p["url"]
    e.set_footer(text=f"r/{p['sub']}")
    return e, None


async def post_random(channel, kind=None):
    kind = kind or random.choice(["pin", "pin", "pin", "meme", "joke", "shayari"])
    if kind in ("pin", "funny_pin"):
        if await send_pinterest(channel):
            return
        kind = "meme"  # Pinterest na chale to Reddit meme
    embed, text = await asyncio.to_thread(build_post, kind)
    if embed is None and text is None:
        embed, text = await asyncio.to_thread(build_post, "shayari")
    await channel.send(content=text, embed=embed)



# ================= XP / LEVEL SYSTEM =================
XP_FILE = os.environ.get("XP_FILE", "xp_data.json")
XP_COOLDOWN = 60          # ek user ko 60 sec mein sirf ek baar XP
XP_MIN, XP_MAX = 15, 25   # har message pe itna XP

# data[guild_id][user_id] = xp
XP_DATA = {}
_last_xp = {}


def load_xp():
    global XP_DATA
    try:
        with open(XP_FILE) as f:
            XP_DATA = json.load(f)
    except Exception:
        XP_DATA = {}


def save_xp():
    try:
        with open(XP_FILE, "w") as f:
            json.dump(XP_DATA, f)
    except Exception as e:
        print("xp save error:", e)


load_xp()


def xp_for_level(level: int) -> int:
    """Total XP jo is level tak pahunchne ke liye chahiye."""
    return 5 * level * level + 50 * level + 100 * 0 if level > 0 else 0


def level_from_xp(xp: int) -> int:
    lvl = 0
    while xp >= xp_for_level(lvl + 1):
        lvl += 1
    return lvl


def get_xp(guild_id, user_id) -> int:
    return int(XP_DATA.get(str(guild_id), {}).get(str(user_id), 0))


def set_xp(guild_id, user_id, xp: int):
    XP_DATA.setdefault(str(guild_id), {})[str(user_id)] = max(0, int(xp))
    save_xp()
    try:
        _dirty["v"] = True
    except NameError:
        pass


def is_admin(interaction: discord.Interaction) -> bool:
    p = interaction.user.guild_permissions
    return p.administrator or p.manage_guild


def xp_bar(xp: int) -> str:
    lvl = level_from_xp(xp)
    cur = xp - xp_for_level(lvl)
    need = xp_for_level(lvl + 1) - xp_for_level(lvl)
    filled = int(10 * cur / need) if need else 10
    return "\u2588" * filled + "\u2591" * (10 - filled) + f"  {cur}/{need}"



# ================= MUSIC (YouTube search -> voice channel) =================
import shutil

try:
    import imageio_ffmpeg
    FFMPEG_EXE = imageio_ffmpeg.get_ffmpeg_exe()
except Exception:
    FFMPEG_EXE = shutil.which("ffmpeg") or "ffmpeg"

COOKIE_PATH = "/tmp/yt_cookies.txt"


def setup_yt_cookies():
    """Auto sign-in: cookies.txt ko Secret File ya YT_COOKIES env se uthao."""
    for p in ("/etc/secrets/cookies.txt", "cookies.txt"):
        if os.path.exists(p):
            shutil.copy(p, COOKIE_PATH)
            return COOKIE_PATH
    data = os.environ.get("YT_COOKIES", "").strip()
    if data:
        with open(COOKIE_PATH, "w") as f:
            f.write(data.replace("\\n", "\n") if "\n" not in data else data)
        return COOKIE_PATH
    return None


YT_COOKIE_FILE = setup_yt_cookies()
print("YouTube cookies:", "loaded" if YT_COOKIE_FILE else "NOT set")

# guild_id -> {"queue": deque, "current": dict|None, "text": channel}
MUSIC = {}


def mstate(gid):
    return MUSIC.setdefault(gid, {"queue": deque(), "current": None, "text": None, "idle": None})


def _extract(target: str, use_cookies: bool = True):
    opts = {
        "format": "bestaudio/best",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    if use_cookies and YT_COOKIE_FILE:
        opts["cookiefile"] = YT_COOKIE_FILE
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(target, download=False)
    if info and "entries" in info:
        entries = [e for e in info["entries"] if e]
        if not entries:
            return None
        info = entries[0]
    if not info:
        return None
    return {
        "title": info.get("title", "Unknown"),
        "stream": info["url"],
        "headers": info.get("http_headers", {}),
        "duration": info.get("duration") or 0,
        "page": info.get("webpage_url", ""),
    }


def yt_lookup(query: str):
    """YouTube pehle; agar block ho to SoundCloud se gaana lo."""
    is_url = re.match(r"https?://", query)
    try:
        return _extract(query if is_url else f"ytsearch1:{query}")
    except Exception as e:
        print("yt error:", str(e)[:300])
        if is_url:
            raise
    # YouTube fail hua: SoundCloud fallback
    print("SoundCloud fallback try kar raha hu:", query)
    return _extract(f"scsearch1:{query}", use_cookies=False)


def make_source(track):
    hdr = "".join(f"{k}: {v}\r\n" for k, v in track["headers"].items())
    before = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
    if hdr:
        before += f' -headers "{hdr}"'
    return discord.FFmpegOpusAudio(
        track["stream"], executable=FFMPEG_EXE, bitrate=128,
        before_options=before, options="-vn",
    )


def fmt_dur(s):
    s = int(s or 0)
    return f"{s // 60}:{s % 60:02d}" if s else "live"


async def play_next(guild: discord.Guild):
    st = mstate(guild.id)
    vc = guild.voice_client
    if not vc or not vc.is_connected():
        st["current"] = None
        return
    if not st["queue"]:
        st["current"] = None
        # 2 min koi gaana nahi to voice se nikal jao
        async def leave_later():
            await asyncio.sleep(120)
            v = guild.voice_client
            if v and not v.is_playing() and not v.is_paused() and not st["queue"]:
                await v.disconnect()
        if st["idle"]:
            st["idle"].cancel()
        st["idle"] = asyncio.create_task(leave_later())
        return
    track = st["queue"].popleft()
    st["current"] = track
    try:
        source = await asyncio.to_thread(make_source, track)
    except Exception as e:
        print("source error:", e)
        await play_next(guild)
        return

    def after(err):
        if err:
            print("player error:", err)
        asyncio.run_coroutine_threadsafe(play_next(guild), bot.loop)

    vc.play(source, after=after)
    if st["text"]:
        try:
            await st["text"].send(f"\U0001F3B6 Ab baj raha hai: **{track['title']}** ({fmt_dur(track['duration'])})")
        except Exception:
            pass



# ================= AUTO BACKUP (har 12 ghante, Discord channel mein) =================
BACKUP_CFG = "backup_channel.json"
BACKUP_HOURS = int(os.environ.get("BACKUP_HOURS", "12"))
BACKUP_TAG = "XPBACKUP"


def load_backup_channel():
    env = os.environ.get("BACKUP_CHANNEL_ID", "").strip()
    if env.isdigit():
        return int(env)
    try:
        with open(BACKUP_CFG) as f:
            return int(json.load(f))
    except Exception:
        return None


def save_backup_channel(cid):
    try:
        with open(BACKUP_CFG, "w") as f:
            json.dump(cid, f)
    except Exception as e:
        print("backup cfg save error:", e)


BACKUP_CHANNEL = load_backup_channel()


async def send_backup(channel):
    import io
    payload = {
        "version": 2,
        "saved_at": int(time.time()),
        "xp": XP_DATA,
        "autopost": list(AUTOPOST_CHANNELS),
        "sent": list(SENT),
        "backup_channel": BACKUP_CHANNEL,
        "cfg": botcfg.CFG,
    }
    data = json.dumps(payload).encode()
    await channel.send(
        content=f"{BACKUP_TAG} {int(time.time())}",
        file=discord.File(io.BytesIO(data), filename="bot_backup.json"),
    )


async def restore_from_backup():
    """Start hote hi sabse naya backup padho aur merge karo (jiska XP zyada, wahi rakho)."""
    global XP_DATA
    if not BACKUP_CHANNEL:
        return
    try:
        ch = bot.get_channel(BACKUP_CHANNEL) or await bot.fetch_channel(BACKUP_CHANNEL)
        async for m in ch.history(limit=100):
            if m.author.id == bot.user.id and m.content.startswith(BACKUP_TAG) and m.attachments:
                raw = await m.attachments[0].read()
                d = json.loads(raw)
                for gid, users in d.get("xp", {}).items():
                    cur = XP_DATA.setdefault(gid, {})
                    for uid, xp in users.items():
                        if int(xp) > int(cur.get(uid, 0)):
                            cur[uid] = int(xp)
                save_xp()
                for cid in d.get("autopost", []):
                    AUTOPOST_CHANNELS.add(int(cid))
                save_channels(list(AUTOPOST_CHANNELS))
                for k in d.get("sent", []):
                    mark_sent(k)
                if d.get("cfg"):
                    botcfg.restore(d["cfg"])
                print("Backup restore ho gaya:", m.created_at)
                return
    except Exception as e:
        print("restore error:", e)


_dirty = {"v": False}
botcfg.on_change = lambda: _dirty.__setitem__("v", True)


async def _flush_backup():
    """Restart / code update se pehle abhi ka backup bhej do."""
    if not BACKUP_CHANNEL:
        return
    ch = bot.get_channel(BACKUP_CHANNEL) or await bot.fetch_channel(BACKUP_CHANNEL)
    await send_backup(ch)


@tasks.loop(minutes=5)
async def dirty_backup_loop():
    """XP badla ho to 5 min ke andar backup bhejo (12 ghante ka wait nahi)."""
    if not BACKUP_CHANNEL or not _dirty["v"]:
        return
    _dirty["v"] = False
    try:
        ch = bot.get_channel(BACKUP_CHANNEL) or await bot.fetch_channel(BACKUP_CHANNEL)
        await send_backup(ch)
        # purane backups saaf: sirf latest 20 rakho
        keep = 0
        async for m in ch.history(limit=200):
            if m.author.id == bot.user.id and m.content.startswith(BACKUP_TAG):
                keep += 1
                if keep > 20:
                    try:
                        await m.delete()
                    except Exception:
                        pass
    except Exception as e:
        print("dirty backup error:", e)
        _dirty["v"] = True


@dirty_backup_loop.before_loop
async def _dirty_wait():
    await bot.wait_until_ready()



BACKUP_CH_NAME = "bot-backup"


async def ensure_backup_channel():
    """Backup channel khud dhundo ya banao (private, sirf admin + bot dekh sake)."""
    global BACKUP_CHANNEL
    # 1) pehle se set channel abhi bhi hai?
    if BACKUP_CHANNEL:
        try:
            ch = bot.get_channel(BACKUP_CHANNEL) or await bot.fetch_channel(BACKUP_CHANNEL)
            if ch:
                return
        except Exception:
            BACKUP_CHANNEL = None
    for guild in bot.guilds:
        # 2) naam se dhundo (Render wipe ke baad bhi mil jayega)
        found = discord.utils.get(guild.text_channels, name=BACKUP_CH_NAME)
        if found:
            BACKUP_CHANNEL = found.id
            save_backup_channel(found.id)
            return
    for guild in bot.guilds:
        # 3) nahi mila to naya private channel banao
        try:
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False),
                guild.me: discord.PermissionOverwrite(
                    view_channel=True, send_messages=True, attach_files=True, read_message_history=True),
            }
            ch = await guild.create_text_channel(
                BACKUP_CH_NAME, overwrites=overwrites,
                topic="Bot ka automatic backup. Is channel ko delete mat karna.")
            BACKUP_CHANNEL = ch.id
            save_backup_channel(ch.id)
            await ch.send("Backup channel ban gaya. Yahan bot apne aap backup bhejega, isko delete mat karna.")
            return
        except Exception as e:
            print("backup channel create error:", e)


@tasks.loop(hours=12)
async def backup_loop():
    if not BACKUP_CHANNEL or backup_loop.current_loop == 0:
        return
    try:
        ch = bot.get_channel(BACKUP_CHANNEL) or await bot.fetch_channel(BACKUP_CHANNEL)
        await send_backup(ch)
    except Exception as e:
        print("backup error:", e)


@backup_loop.before_loop
async def _backup_wait():
    await bot.wait_until_ready()


# ================= RANK CARD (image) =================
import io
from PIL import Image, ImageDraw, ImageFont, ImageFilter

FONT_URL_BOLD = "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-Bold.ttf"
FONT_URL_REG = "https://github.com/google/fonts/raw/main/ofl/poppins/Poppins-Medium.ttf"
_font_cache = {}


def _get_font(kind: str, size: int):
    key = (kind, size)
    if key in _font_cache:
        return _font_cache[key]
    path = f"/tmp/poppins_{kind}.ttf"
    if not os.path.exists(path):
        try:
            r = requests.get(FONT_URL_BOLD if kind == "bold" else FONT_URL_REG, timeout=20)
            if r.status_code == 200:
                with open(path, "wb") as f:
                    f.write(r.content)
        except Exception as e:
            print("font download error:", e)
    candidates = [path,
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if kind == "bold" else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                  "DejaVuSans-Bold.ttf" if kind == "bold" else "DejaVuSans.ttf"]
    for p in candidates:
        try:
            f = ImageFont.truetype(p, size)
            _font_cache[key] = f
            return f
        except Exception:
            continue
    f = ImageFont.load_default()
    _font_cache[key] = f
    return f


def _gradient(w, h, c1, c2):
    base = Image.new("RGB", (w, h), c1)
    top = Image.new("RGB", (w, h), c2)
    mask = Image.linear_gradient("L").resize((w, h)).rotate(90, expand=False).transpose(Image.FLIP_LEFT_RIGHT)
    return Image.composite(top, base, mask)


def _fmt(n):
    n = int(n)
    return f"{n/1000:.1f}K" if n >= 10000 else str(n)


def make_rank_card(name: str, avatar_bytes: bytes, level: int, xp: int, cur: int, need: int, pos, status_color=(88, 101, 242)):
    W, H = 934, 300
    bg = _gradient(W, H, (24, 20, 48), (88, 40, 120)).convert("RGBA")

    # soft glow blobs
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse((-80, -120, 280, 200), fill=(255, 80, 160, 90))
    gd.ellipse((W - 300, H - 150, W + 100, H + 150), fill=(60, 200, 255, 80))
    glow = glow.filter(ImageFilter.GaussianBlur(60))
    bg = Image.alpha_composite(bg, glow)

    # glass panel
    panel = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    pd = ImageDraw.Draw(panel)
    pd.rounded_rectangle((20, 20, W - 20, H - 20), radius=28, fill=(10, 10, 25, 150), outline=(255, 255, 255, 40), width=2)
    bg = Image.alpha_composite(bg, panel)
    d = ImageDraw.Draw(bg)

    # avatar (round + ring)
    AV = 180
    ax, ay = 52, (H - AV) // 2
    try:
        av = Image.open(io.BytesIO(avatar_bytes)).convert("RGBA").resize((AV, AV))
    except Exception:
        av = Image.new("RGBA", (AV, AV), (80, 80, 120, 255))
    m = Image.new("L", (AV, AV), 0)
    ImageDraw.Draw(m).ellipse((0, 0, AV, AV), fill=255)
    ring = Image.new("RGBA", (AV + 16, AV + 16), (0, 0, 0, 0))
    rg = ImageDraw.Draw(ring)
    rg.ellipse((0, 0, AV + 15, AV + 15), fill=(255, 255, 255, 255))
    ring_grad = _gradient(AV + 16, AV + 16, (255, 90, 170), (70, 200, 255)).convert("RGBA")
    ring_grad.putalpha(ring.split()[3])
    bg.paste(ring_grad, (ax - 8, ay - 8), ring_grad)
    bg.paste(av, (ax, ay), m)

    tx = ax + AV + 50
    f_name = _get_font("bold", 40)
    f_small = _get_font("reg", 22)
    f_big = _get_font("bold", 54)
    f_mid = _get_font("bold", 28)

    # name (trim if long)
    nm = name
    while d.textlength(nm, font=f_name) > W - tx - 60 and len(nm) > 3:
        nm = nm[:-2]
    if nm != name:
        nm += "…"
    d.text((tx, 45), nm, font=f_name, fill=(255, 255, 255, 255))

    # RANK & LEVEL on right
    rank_txt = f"#{pos}"
    lvl_txt = str(level)
    rx = W - 60
    lw = d.textlength(lvl_txt, font=f_big)
    d.text((rx - lw, 40), lvl_txt, font=f_big, fill=(255, 215, 90, 255))
    d.text((rx - lw - d.textlength("LEVEL ", font=f_small), 66), "LEVEL ", font=f_small, fill=(255, 215, 90, 255))
    rw = d.textlength(rank_txt, font=f_mid)
    d.text((rx - rw, 105), rank_txt, font=f_mid, fill=(120, 220, 255, 255))
    d.text((rx - rw - d.textlength("RANK ", font=f_small), 111), "RANK ", font=f_small, fill=(120, 220, 255, 255))

    # XP text
    d.text((tx, 150), f"{_fmt(cur)} / {_fmt(need)} XP", font=f_small, fill=(210, 210, 235, 255))
    tot = f"Total {_fmt(xp)} XP"
    d.text((W - 60 - d.textlength(tot, font=f_small), 150), tot, font=f_small, fill=(210, 210, 235, 255))

    # progress bar
    bx0, by0, bx1, by1 = tx, 195, W - 60, 233
    d.rounded_rectangle((bx0, by0, bx1, by1), radius=19, fill=(255, 255, 255, 35))
    frac = 0 if need <= 0 else max(0.0, min(1.0, cur / need))
    fw = int((bx1 - bx0) * frac)
    if fw > 0:
        fw = max(fw, 38)
        bar = _gradient(fw, by1 - by0, (255, 90, 170), (70, 200, 255)).convert("RGBA")
        bm = Image.new("L", (fw, by1 - by0), 0)
        ImageDraw.Draw(bm).rounded_rectangle((0, 0, fw - 1, by1 - by0 - 1), radius=19, fill=255)
        bg.paste(bar, (bx0, by0), bm)
    pct = f"{int(frac * 100)}%"
    d.text(((bx0 + bx1) // 2 - d.textlength(pct, font=f_small) // 2, by0 + 3), pct, font=f_small, fill=(255, 255, 255, 255))

    out = io.BytesIO()
    bg.convert("RGB").save(out, format="PNG")
    out.seek(0)
    return out


# ================= AI CHAT (Gemini) : /ask + mention =================
GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-flash-latest").strip()
AI_PERSONA = os.environ.get(
    "AI_PERSONA",
    "Tum ek Gen Z style ka desi Discord bot ho, jo dosto ke group mein bhai-bhai wali vibe mein baat karta hai. "
    "Hinglish (Hindi + English, Roman script) mein bolo, bilkul ek close dost ki tarah: apnapan, befikri aur masti wala lehja. 'bhai', 'yaar', 'bro' jaise words kabhi-kabhi hi use karo, har line mein dohrao mat; zyada tar natural dost jaisa bolo, jaise 'arre kya baat kar raha hai', 'tension mat le, main hoon na', 'sahi pakde hain'. "
    "Har jawab mein 1-3 emojis daalo (jaise \U0001F602\U0001F525\U0001F60E\U0001F4AF\U0001F91D\U0001F64C). "
    "Chhote, funny, friendly jawab do, thodi masti aur halka roast chalega par kabhi kisi ko hurt mat karo. "
    "Jawab 1 se 4 chhote vakyon mein rakho jab tak koi lamba explanation na maange. "
    "Agar user Hindi script mein likhe to Hindi script mein jawab do, wahi bhai wali vibe aur emojis ke saath.",
)
AI_HISTORY = {}   # channel_id -> deque of (role, text)
_ai_session = {}  # (channel_id, user_id) -> last time
AI_SESSION_SECS = int(os.environ.get("AI_SESSION_MIN", "10")) * 60
_ai_last = {}


def _gemini_reply_old(channel_id: int, user_name: str, text: str) -> str:
    """Kai keys (comma se alag) aur kai models try karta hai. Error kabhi user ko nahi dikhata."""
    keys = [k.strip() for k in GEMINI_KEY.split(",") if k.strip()]
    if not keys:
        return ""
    hist = AI_HISTORY.setdefault(channel_id, deque(maxlen=12))
    contents = [{"role": r, "parts": [{"text": t}]} for r, t in hist]
    contents.append({"role": "user", "parts": [{"text": f"{user_name}: {text}"}]})
    body = {
        "systemInstruction": {"parts": [{"text": AI_PERSONA}]},
        "contents": contents,
        "generationConfig": {"maxOutputTokens": 300, "temperature": 0.9},
    }
    models = []
    for m in (GEMINI_MODEL, "gemini-flash-latest", "gemini-flash-lite-latest", "gemini-2.5-flash", "gemini-2.0-flash"):
        if m and m not in models:
            models.append(m)
    # Jab tak jawab na mile, keys aur models ghoomte raho (max ~45 sec)
    global _gem_key_i
    n = len(keys)
    deadline = time.time() + 45
    rnd = 0
    while time.time() < deadline:
        for step in range(n):
            ki = (_gem_key_i + step) % n
            key = keys[ki]
            for model in models:
                if time.time() >= deadline:
                    break
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                try:
                    r = requests.post(url, params={"key": key}, json=body, timeout=20)
                except Exception as ex:
                    print(f"gemini net error key#{ki+1}:", model, repr(ex))
                    continue
                if r.status_code == 200:
                    try:
                        out = r.json()["candidates"][0]["content"]["parts"][0]["text"].strip()
                    except Exception:
                        out = ""
                    if out:
                        _gem_key_i = ki
                        hist.append(("user", f"{user_name}: {text}"))
                        hist.append(("model", out))
                        return out[:1900]
                    continue
                print(f"gemini error key#{ki+1}:", model, r.status_code, r.text[:300])
                if r.status_code in (401, 403):
                    break  # is key mein dikkat, agli key try karo
        rnd += 1
        time.sleep(min(2 * rnd, 6))   # thoda ruk ke phir se sab try karo
    print("gemini: saari keys fail ho gayi")
    return ""


_gem_key_i = 0


def gemini_reply(channel_id: int, user_name: str, text: str) -> str:
    return _gemini_reply_old(channel_id, user_name, text)


class GuardTree(app_commands.CommandTree):
    """Har slash command se pehle maintenance / feature-off check."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        name = interaction.command.name if interaction.command else ""
        msg = botcfg.check(name)
        if msg:
            try:
                await interaction.response.send_message(msg, ephemeral=True)
            except Exception:
                pass
            return False
        return True


class PinBot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True
        intents.members = False
        super().__init__(intents=intents)
        self.tree = GuardTree(self)

    async def setup_hook(self):
        await self.tree.sync()
        autopost.change_interval(minutes=INTERVAL_MIN)
        autopost.start()
        backup_loop.change_interval(hours=BACKUP_HOURS)
        backup_loop.start()
        dirty_backup_loop.start()
        app = web.Application(client_max_size=20 * 1024 * 1024)
        app.router.add_get("/", lambda request: web.Response(text="Bot chal raha hai"))
        if ctrl_panel is not None:
            ctrl_panel.add_routes(app, self, flush_backup=_flush_backup)
        runner = web.AppRunner(app)
        await runner.setup()
        port = int(os.environ.get("PORT", "10000"))
        await web.TCPSite(runner, "0.0.0.0", port).start()


bot = PinBot()


@bot.tree.command(name="pinterest", description="Pinterest link se video ya photo download karo")
@app_commands.describe(link="Pinterest ka link")
async def pinterest(interaction: discord.Interaction, link: str):
    link = link.strip()
    if not is_pinterest(link):
        await interaction.response.send_message(
            "Ye Pinterest ka link nahi lag raha.", ephemeral=True
        )
        return

    await interaction.response.defer(thinking=True)
    with tempfile.TemporaryDirectory() as folder:
        try:
            path = await asyncio.to_thread(download_media, link, folder)
            await interaction.followup.send(file=discord.File(path))
        except TooBig:
            await interaction.followup.send("File 24 MB ki limit se badi hai.")
        except Exception:
            await interaction.followup.send(
                "Download nahi ho paya. Link check karo aur dobara try karo."
            )



@tasks.loop(minutes=30)
async def autopost():
    if not botcfg.on("autopost"):
        return
    for cid in list(AUTOPOST_CHANNELS):
        try:
            ch = bot.get_channel(cid) or await bot.fetch_channel(cid)
            await post_random(ch)
        except Exception as e:
            print("autopost error:", cid, e)


@autopost.before_loop
async def _wait_ready():
    await bot.wait_until_ready()


@bot.tree.command(name="meme", description="Ek meme abhi bhejo")
async def meme_cmd(interaction: discord.Interaction):
    await interaction.response.defer()
    embed, _ = await asyncio.to_thread(build_post, "meme")
    await interaction.followup.send(embed=embed) if embed else await interaction.followup.send("Meme nahi mila, dobara try karo.")


@bot.tree.command(name="funny", description="Pinterest se funny post (photo/video) abhi bhejo")
async def funny_cmd(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    ok = await send_pinterest(interaction.channel)
    if ok:
        await interaction.followup.send("Ye lo funny post!")
    else:
        embed, _ = await asyncio.to_thread(build_post, "meme")
        await interaction.followup.send(embed=embed) if embed else await interaction.followup.send("Kuch nahi mila, dobara try karo.")


@bot.tree.command(name="shayari", description="Ek shayari abhi bhejo")
async def shayari_cmd(interaction: discord.Interaction):
    embed, _ = build_post("shayari")
    await interaction.response.send_message(embed=embed)


@bot.tree.command(name="search", description="Subreddit se meme/funny search karo")
@app_commands.describe(subreddit="Jaise: memes, IndianDankMemes, ProgrammerHumor")
async def search_cmd(interaction: discord.Interaction, subreddit: str):
    await interaction.response.defer()
    sub = re.sub(r"[^A-Za-z0-9_]", "", subreddit)
    p = await asyncio.to_thread(fetch_reddit_post, [sub]) if sub else None
    if not p:
        await interaction.followup.send("Is subreddit se kuch nahi mila.")
        return
    e = discord.Embed(title=p["title"][:250], url=p["link"] or None, color=0x5865F2)
    e.set_image(url=p["url"])
    e.set_footer(text=f"r/{p['sub']}")
    await interaction.followup.send(embed=e)


@bot.tree.command(name="autopost_start", description="Is channel mein har 30 min meme/funny/shayari auto-post shuru karo")
@app_commands.default_permissions(manage_channels=True)
async def autopost_start(interaction: discord.Interaction):
    AUTOPOST_CHANNELS.add(interaction.channel_id)
    save_channels(list(AUTOPOST_CHANNELS))
    await interaction.response.send_message(
        f"Auto-post chalu! Ab is channel mein har {INTERVAL_MIN} minute mein meme, funny ya shayari aayegi."
    )
    try:
        await post_random(interaction.channel)
    except Exception as e:
        print("first post error:", e)


@bot.tree.command(name="autopost_stop", description="Is channel ka auto-post band karo")
@app_commands.default_permissions(manage_channels=True)
async def autopost_stop(interaction: discord.Interaction):
    AUTOPOST_CHANNELS.discard(interaction.channel_id)
    save_channels(list(AUTOPOST_CHANNELS))
    await interaction.response.send_message("Auto-post is channel mein band kar diya.")


@bot.tree.command(name="nuke", description="Is channel ke SAARE messages delete kar do (channel clone hoga)")
@app_commands.default_permissions(manage_channels=True)
@app_commands.guild_only()
async def nuke(interaction: discord.Interaction):
    ch = interaction.channel
    if not isinstance(ch, discord.TextChannel):
        await interaction.response.send_message("Ye sirf normal text channel mein chalega.", ephemeral=True)
        return
    perms = ch.permissions_for(interaction.user)
    if not (perms.manage_channels or perms.administrator):
        await interaction.response.send_message("Tumhare paas Manage Channels permission nahi hai.", ephemeral=True)
        return

    await interaction.response.send_message("Nuke ho raha hai...", ephemeral=True)
    old_id = ch.id
    try:
        new_ch = await ch.clone(reason=f"Nuke by {interaction.user}")
        await new_ch.edit(position=ch.position)
        await ch.delete(reason=f"Nuke by {interaction.user}")
    except discord.Forbidden:
        # Clone ki permission nahi: purane tareeke se purge karo
        try:
            await ch.purge(limit=None)
            await ch.send("Saare messages delete ho gaye.", delete_after=5)
        except Exception as e:
            print("nuke purge error:", e)
        return
    except Exception as e:
        print("nuke error:", e)
        return

    # Autopost wale channel ka ID naye channel pe shift karo
    if old_id in AUTOPOST_CHANNELS:
        AUTOPOST_CHANNELS.discard(old_id)
        AUTOPOST_CHANNELS.add(new_ch.id)
        save_channels(list(AUTOPOST_CHANNELS))
    await new_ch.send("Channel nuke ho gaya. Saaf!", delete_after=10)


_maint_note = {}


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot or not message.guild:
        return
    if botcfg.maint_active():
        if bot.user and bot.user in message.mentions and time.time() - _maint_note.get(message.channel.id, 0) > 60:
            _maint_note[message.channel.id] = time.time()
            try:
                await message.reply(botcfg.maint_message(), mention_author=False)
            except Exception:
                pass
        return
    # --- AI: bot ko tag kiya to jawab do, phir 10 min tak bina tag ke bhi ---
    nowt = time.time()
    ses_key = (message.channel.id, message.author.id)
    mentioned = bool(bot.user and bot.user in message.mentions)
    in_session = nowt - _ai_session.get(ses_key, 0) < AI_SESSION_SECS
    if botcfg.on("ai") and (mentioned or in_session):
        t = message.content
        if bot.user:
            t = t.replace(f"<@{bot.user.id}>", "").replace(f"<@!{bot.user.id}>", "")
        t = t.strip()
        if mentioned or t:
            _ai_session[ses_key] = nowt
        if t and nowt - _ai_last.get(message.author.id, 0) > 3:
            _ai_last[message.author.id] = nowt
            async with message.channel.typing():
                try:
                    reply = await asyncio.to_thread(gemini_reply, message.channel.id, message.author.display_name, t)
                except Exception as ex:
                    import traceback; traceback.print_exc(); print("ai error:", repr(ex))
                    reply = ""
            await message.reply(reply or "Ek second yaar, phir se bolna \U0001F605", mention_author=False, allowed_mentions=discord.AllowedMentions.none())
        elif not t and mentioned:
            await message.reply("Haan bolo, kya poochna hai?", mention_author=False)
    if not botcfg.on("xp"):
        return
    now = time.time()
    key = (message.guild.id, message.author.id)
    if now - _last_xp.get(key, 0) < XP_COOLDOWN:
        return
    _last_xp[key] = now
    before = get_xp(message.guild.id, message.author.id)
    after = before + random.randint(XP_MIN, XP_MAX)
    set_xp(message.guild.id, message.author.id, after)
    if level_from_xp(after) > level_from_xp(before):
        try:
            await message.channel.send(
                f"\U0001F389 {message.author.mention} level up! Ab tum **Level {level_from_xp(after)}** pe ho!"
            )
        except Exception:
            pass


@bot.tree.command(name="rank", description="Apna ya kisi ka rank card dekho")
@app_commands.describe(user="Jiska rank dekhna hai (khali chhodo to apna)")
@app_commands.guild_only()
async def rank_cmd(interaction: discord.Interaction, user: discord.Member = None):
    await interaction.response.defer()
    user = user or interaction.user
    xp = get_xp(interaction.guild_id, user.id)
    board = sorted(XP_DATA.get(str(interaction.guild_id), {}).items(), key=lambda x: -x[1])
    pos = next((i + 1 for i, (uid, _) in enumerate(board) if uid == str(user.id)), "-")
    lvl = level_from_xp(xp)
    cur = xp - xp_for_level(lvl)
    need = xp_for_level(lvl + 1) - xp_for_level(lvl)
    try:
        avatar = await user.display_avatar.replace(size=256, format="png").read()
        img = await asyncio.to_thread(make_rank_card, user.display_name, avatar, lvl, xp, cur, need, pos)
        await interaction.followup.send(file=discord.File(img, filename="rank.png"))
    except Exception as ex:
        print("rank card error:", ex)
        await interaction.followup.send(f"{user.display_name}: Level {lvl}, {xp} XP, Rank #{pos}")


@bot.tree.command(name="leaderboard", description="Server ke top 10 log")
@app_commands.guild_only()
async def leaderboard_cmd(interaction: discord.Interaction):
    board = sorted(XP_DATA.get(str(interaction.guild_id), {}).items(), key=lambda x: -x[1])[:10]
    if not board:
        await interaction.response.send_message("Abhi kisi ke paas XP nahi hai.")
        return
    medals = ["\U0001F947", "\U0001F948", "\U0001F949"]
    lines = []
    for i, (uid, xp) in enumerate(board):
        tag = medals[i] if i < 3 else f"`#{i + 1}`"
        lines.append(f"{tag} <@{uid}>  \u2014  Level {level_from_xp(xp)}  ({xp} XP)")
    e = discord.Embed(title="Leaderboard", description="\n".join(lines), color=0xFFC107)
    await interaction.response.send_message(embed=e, allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="givexp", description="[Admin] Kisi ko XP do")
@app_commands.describe(user="Kisko", amount="Kitna XP")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def givexp_cmd(interaction: discord.Interaction, user: discord.Member, amount: app_commands.Range[int, 1, 100000000]):
    if not is_admin(interaction):
        await interaction.response.send_message("Sirf admin ye kar sakta hai.", ephemeral=True)
        return
    new = get_xp(interaction.guild_id, user.id) + amount
    set_xp(interaction.guild_id, user.id, new)
    await interaction.response.send_message(
        f"{user.mention} ko **{amount} XP** mila. Ab: {new} XP, Level {level_from_xp(new)}.",
        allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="removexp", description="[Admin] Kisi ka XP kam karo")
@app_commands.describe(user="Kisko", amount="Kitna XP kam karna hai")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def removexp_cmd(interaction: discord.Interaction, user: discord.Member, amount: app_commands.Range[int, 1, 100000000]):
    if not is_admin(interaction):
        await interaction.response.send_message("Sirf admin ye kar sakta hai.", ephemeral=True)
        return
    new = max(0, get_xp(interaction.guild_id, user.id) - amount)
    set_xp(interaction.guild_id, user.id, new)
    await interaction.response.send_message(
        f"{user.mention} ka XP kam hua. Ab: {new} XP, Level {level_from_xp(new)}.",
        allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="setlevel", description="[Admin] Kisi ka level seedha set karo")
@app_commands.describe(user="Kisko", level="Kaunsa level (0 se 1000)")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def setlevel_cmd(interaction: discord.Interaction, user: discord.Member, level: app_commands.Range[int, 0, 1000]):
    if not is_admin(interaction):
        await interaction.response.send_message("Sirf admin ye kar sakta hai.", ephemeral=True)
        return
    set_xp(interaction.guild_id, user.id, xp_for_level(level))
    await interaction.response.send_message(
        f"{user.mention} ka level ab **{level}** hai ({xp_for_level(level)} XP).",
        allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="setxp", description="[Admin] Kisi ka XP seedha set karo")
@app_commands.describe(user="Kisko", amount="Kitna XP")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def setxp_cmd(interaction: discord.Interaction, user: discord.Member, amount: app_commands.Range[int, 0, 100000000]):
    if not is_admin(interaction):
        await interaction.response.send_message("Sirf admin ye kar sakta hai.", ephemeral=True)
        return
    set_xp(interaction.guild_id, user.id, amount)
    await interaction.response.send_message(
        f"{user.mention} ka XP ab **{amount}** hai, Level {level_from_xp(amount)}.",
        allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="resetxp", description="[Admin] Kisi ka XP zero karo")
@app_commands.describe(user="Kisko reset karna hai")
@app_commands.default_permissions(manage_guild=True)
@app_commands.guild_only()
async def resetxp_cmd(interaction: discord.Interaction, user: discord.Member):
    if not is_admin(interaction):
        await interaction.response.send_message("Sirf admin ye kar sakta hai.", ephemeral=True)
        return
    set_xp(interaction.guild_id, user.id, 0)
    await interaction.response.send_message(
        f"{user.mention} ka XP reset ho gaya.", allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="play", description="YouTube pe gaana search karke pehla result bajao")
@app_commands.describe(query="Gaane ka naam ya YouTube link")
@app_commands.guild_only()
async def play_cmd(interaction: discord.Interaction, query: str):
    voice = getattr(interaction.user, "voice", None)
    if not voice or not voice.channel:
        await interaction.response.send_message("Pehle kisi voice channel mein jao.", ephemeral=True)
        return
    await interaction.response.defer(thinking=True)
    try:
        track = await asyncio.to_thread(yt_lookup, query)
    except Exception as e:
        msg = str(e)
        print("yt error:", msg)
        if "Sign in" in msg or "bot" in msg.lower():
            await interaction.followup.send("YouTube ne block kiya aur SoundCloud pe bhi nahi mila. Thodi der baad ya dusra naam try karo.")
        else:
            await interaction.followup.send("Gaana nahi mila ya load nahi hua. Dobara try karo.")
        return
    if not track:
        await interaction.followup.send("Kuch nahi mila.")
        return

    guild = interaction.guild
    st = mstate(guild.id)
    st["text"] = interaction.channel
    if st["idle"]:
        st["idle"].cancel()
        st["idle"] = None
    vc = guild.voice_client
    try:
        if vc is None:
            vc = await voice.channel.connect()
        elif vc.channel != voice.channel:
            await vc.move_to(voice.channel)
    except Exception as e:
        print("voice connect error:", e)
        await interaction.followup.send("Voice channel join nahi ho paya (bot ko Connect/Speak permission chahiye).")
        return

    st["queue"].append(track)
    if vc.is_playing() or vc.is_paused():
        await interaction.followup.send(f"Queue mein joda: **{track['title']}** (#{len(st['queue'])})")
    else:
        await interaction.followup.send(f"Mil gaya: **{track['title']}**")
        await play_next(guild)


@bot.tree.command(name="skip", description="Abhi ka gaana skip karo")
@app_commands.guild_only()
async def skip_cmd(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    if vc and (vc.is_playing() or vc.is_paused()):
        vc.stop()
        await interaction.response.send_message("Skip kar diya.")
    else:
        await interaction.response.send_message("Kuch baj nahi raha.", ephemeral=True)


@bot.tree.command(name="pause", description="Gaana pause karo")
@app_commands.guild_only()
async def pause_cmd(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    if vc and vc.is_playing():
        vc.pause()
        await interaction.response.send_message("Pause.")
    else:
        await interaction.response.send_message("Kuch baj nahi raha.", ephemeral=True)


@bot.tree.command(name="resume", description="Gaana dobara chalu karo")
@app_commands.guild_only()
async def resume_cmd(interaction: discord.Interaction):
    vc = interaction.guild.voice_client
    if vc and vc.is_paused():
        vc.resume()
        await interaction.response.send_message("Resume.")
    else:
        await interaction.response.send_message("Pause kuch nahi hai.", ephemeral=True)


@bot.tree.command(name="stop", description="Gaana band karo, queue saaf karo aur voice se niklo")
@app_commands.guild_only()
async def stop_cmd(interaction: discord.Interaction):
    st = mstate(interaction.guild_id)
    st["queue"].clear()
    st["current"] = None
    vc = interaction.guild.voice_client
    if vc:
        vc.stop()
        await vc.disconnect()
    await interaction.response.send_message("Band kar diya.")


@bot.tree.command(name="queue", description="Gaano ki queue dekho")
@app_commands.guild_only()
async def queue_cmd(interaction: discord.Interaction):
    st = mstate(interaction.guild_id)
    lines = []
    if st["current"]:
        lines.append(f"Abhi: **{st['current']['title']}**")
    for i, t in enumerate(list(st["queue"])[:10], 1):
        lines.append(f"{i}. {t['title']} ({fmt_dur(t['duration'])})")
    await interaction.response.send_message("\n".join(lines) if lines else "Queue khali hai.")


@bot.tree.command(name="backup_here", description="[Admin] Is channel ko backup channel banao (har 12 ghante backup yahan aayega)")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def backup_here(interaction: discord.Interaction):
    global BACKUP_CHANNEL
    BACKUP_CHANNEL = interaction.channel_id
    save_backup_channel(BACKUP_CHANNEL)
    await interaction.response.send_message(
        f"Backup channel set! Ab har {BACKUP_HOURS} ghante mein yahan backup file aayegi. Is channel ko delete mat karna."
    )
    await send_backup(interaction.channel)


@bot.tree.command(name="backup_now", description="[Admin] Abhi backup bhejo")
@app_commands.default_permissions(administrator=True)
@app_commands.guild_only()
async def backup_now(interaction: discord.Interaction):
    if not BACKUP_CHANNEL:
        await interaction.response.send_message("Pehle `/backup_here` chalao.", ephemeral=True)
        return
    ch = bot.get_channel(BACKUP_CHANNEL) or await bot.fetch_channel(BACKUP_CHANNEL)
    await send_backup(ch)
    await interaction.response.send_message("Backup bhej diya.", ephemeral=True)


@bot.tree.command(name="ask", description="AI se kuch bhi pucho")
@app_commands.describe(question="Tumhara sawal")
async def ask_cmd(interaction: discord.Interaction, question: str):
    await interaction.response.defer(thinking=True)
    try:
        reply = await asyncio.to_thread(gemini_reply, interaction.channel_id, interaction.user.display_name, question)
    except Exception as ex:
        print("ask error:", ex)
        reply = ""
    await interaction.followup.send((reply or "Hmm, ek baar phir bolo na \U0001F605")[:1900], allowed_mentions=discord.AllowedMentions.none())


@bot.tree.command(name="ask_reset", description="Is channel ki AI baat-cheet ki yaad mita do")
async def ask_reset(interaction: discord.Interaction):
    AI_HISTORY.pop(interaction.channel_id, None)
    await interaction.response.send_message("AI ki yaad saaf ho gayi.", ephemeral=True)




@bot.tree.command(name="vcjoin", description="Bot voice channel mein aake sunega, 'pin test' bolo")
@app_commands.guild_only()
async def vcjoin_cmd(interaction: discord.Interaction):
    if voice_chat is None:
        await interaction.response.send_message("Voice chat abhi chalu nahi hai (library install nahi hui).", ephemeral=True)
        return
    await voice_chat.join_and_listen(bot, interaction)


@bot.tree.command(name="vcleave", description="Bot voice channel se nikal jaye")
@app_commands.guild_only()
async def vcleave_cmd(interaction: discord.Interaction):
    if voice_chat is None:
        await interaction.response.send_message("Voice chat chalu nahi hai.", ephemeral=True)
        return
    await voice_chat.leave(bot, interaction)

@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")
    await ensure_backup_channel()
    await restore_from_backup()


token = os.environ.get("DISCORD_TOKEN")
if not token:
    raise SystemExit("DISCORD_TOKEN set nahi hai")
try:
    bot.run(token)
except discord.LoginFailure:
    print("LOGIN FAIL: DISCORD_TOKEN galat hai. Developer Portal se naya token Reset karke Render mein daalo.")
    raise
except discord.PrivilegedIntentsRequired:
    print("INTENT ERROR: Developer Portal > Bot mein Message Content Intent ON karo.")
    raise
