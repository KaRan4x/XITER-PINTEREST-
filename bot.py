import os
import re
import glob
import asyncio
import tempfile

import discord
from discord import app_commands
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


class PinBot(discord.Client):
    def __init__(self):
        super().__init__(intents=discord.Intents.default())
        self.tree = app_commands.CommandTree(self)

    async def setup_hook(self):
        await self.tree.sync()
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


@bot.event
async def on_ready():
    print(f"Logged in as {bot.user}")


token = os.environ.get("DISCORD_TOKEN")
if not token:
    raise SystemExit("DISCORD_TOKEN set nahi hai")
bot.run(token)
