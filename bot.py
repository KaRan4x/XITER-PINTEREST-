import os
import re
import glob
import asyncio
import tempfile
import json
import random
from collections import deque

import discord
from discord import app_commands
from discord.ext import tasks
from aiohttp import web
import requests
import yt_dlp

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


class PinBot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()
        autopost.change_interval(minutes=INTERVAL_MIN)
        autopost.start()
        app = web.Application()
        app.router.add_get("/", lambda request: web.Response(text="Bot chal raha hai"))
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


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")


token = os.environ.get("DISCORD_TOKEN")
if not token:
    raise SystemExit("DISCORD_TOKEN set nahi hai")
bot.run(token)
