"""
voice_chat.py  --  bot ke saath voice mein baat karo.

Kaise kaam karta hai:
 1. Koi voice channel mein "pin test" (ya jaisa kuch) bolta hai -> bot us bande ki baat 5 minute tak sunta hai.
 2. Jab tak wo bolta rehta hai, 5 minute ki ghadi aage badhti rehti hai. 5 min chup = bot band.
 3. Awaaz -> Gemini (sunna + samajhna + Hinglish jawab) -> edge-tts (bolna).
"""
import io
import re
import time
import wave
import base64
import asyncio
import tempfile
import os
from collections import defaultdict

import discord
import requests
import edge_tts
from discord.ext import voice_recv

WAKE_SECS = 5 * 60            # 5 minute
SILENCE_GAP = 1.3             # itni der chup = ek vakya poora
MIN_SPEECH_SECS = 0.6         # isse chhoti awaaz ignore
MAX_SPEECH_SECS = 25          # itni lambi awaaz kaat do
TTS_VOICE = os.environ.get("TTS_VOICE", "en-IN-PrabhatNeural")

# "pin test" jaisa kuch bhi: pin/pinn/pen/pink/ping + test/text/taste/tes
WAKE_RE = re.compile(r"\b(pin+|pen|pink|ping|pinn?e?)\s*(test|text|tes|taste|testing|tast)\b", re.I)

VOICE_PROMPT = (
    "Tum ek dost jaisa voice bot ho, Hinglish mein (Hindi+English, Roman script) bolo, "
    "bhaichare wala, befikri aur apnapan wala lehja, 1-2 chhote vakya, emoji mat likho "
    "(kyunki tum bolte ho). Pehle audio ko dhyan se suno aur uska jawab do."
)

GEMINI_MODELS = ["gemini-2.0-flash", "gemini-flash-latest", "gemini-2.5-flash"]


def _keys():
    raw = os.environ.get("GEMINI_API_KEY", "")
    return [k.strip() for k in raw.split(",") if k.strip()]


def pcm_to_wav_bytes(pcm: bytes) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(48000)
        w.writeframes(pcm)
    return buf.getvalue()


def gemini_audio(wav: bytes, awake: bool):
    """Return (heard_text, reply_text). Ek hi call mein sunna + jawab."""
    keys = _keys()
    if not keys:
        return "", ""
    instr = (
        VOICE_PROMPT
        + "\n\nOutput EXACTLY in 2 lines:\nHEARD: <jo tumne suna, shabdon mein>\nREPLY: <tumhara chhota jawab>"
        + ("" if awake else "\nAgar audio mein 'pin test' jaisa kuch na ho to REPLY khali chhodo.")
    )
    body = {
        "contents": [{"role": "user", "parts": [
            {"text": instr},
            {"inline_data": {"mime_type": "audio/wav", "data": base64.b64encode(wav).decode()}},
        ]}],
        "generationConfig": {"maxOutputTokens": 200, "temperature": 0.8},
    }
    deadline = time.time() + 25
    while time.time() < deadline:
        for key in keys:
            for model in GEMINI_MODELS:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
                try:
                    r = requests.post(url, params={"key": key}, json=body, timeout=20)
                except Exception as ex:
                    print("voice gemini net error:", repr(ex))
                    continue
                if r.status_code == 200:
                    try:
                        out = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                    except Exception:
                        continue
                    heard = re.search(r"HEARD:\s*(.*)", out)
                    reply = re.search(r"REPLY:\s*(.*)", out, re.S)
                    return (heard.group(1).strip() if heard else ""), (reply.group(1).strip() if reply else "")
                print("voice gemini error:", model, r.status_code, r.text[:200])
        time.sleep(1)
    return "", ""


class UserSink(voice_recv.AudioSink):
    """Har bande ki awaaz alag jodta hai. Kharab tukda aaye to chhod deta hai, crash nahi hota."""

    def __init__(self, session):
        super().__init__()
        self.session = session
        self.buf = defaultdict(bytearray)
        self.last = {}
        self.decoders = {}

    def wants_opus(self) -> bool:
        return True   # decode hum khud karenge, try/except ke saath

    def write(self, user, data):
        if user is None or user.bot:
            return
        opus = getattr(data, "opus", None)
        if not opus:
            return
        dec = self.decoders.get(user.id)
        if dec is None:
            dec = self.decoders[user.id] = discord.opus.Decoder()
        try:
            pcm = dec.decode(opus, fec=False)
        except Exception:
            # corrupted stream: naya decoder banao aur ye tukda chhod do
            self.decoders[user.id] = discord.opus.Decoder()
            return
        if not pcm:
            return
        self.buf[user.id].extend(pcm)
        self.last[user.id] = time.time()
        if len(self.buf[user.id]) > 48000 * 4 * MAX_SPEECH_SECS:
            self.session.flush_threadsafe(user.id)

    def cleanup(self):
        pass


class VoiceSession:
    def __init__(self, bot, guild, vc, text_channel=None):
        self.bot = bot
        self.guild = guild
        self.vc = vc
        self.text = text_channel
        self.awake = {}          # user_id -> last_active time
        self.sink = UserSink(self)
        self.busy = False
        self.loop = bot.loop
        self._task = None

    def start(self):
        self.vc.listen(self.sink)
        self._task = self.loop.create_task(self._watch())

    def stop(self):
        try:
            self.vc.stop_listening()
        except Exception:
            pass
        if self._task:
            self._task.cancel()

    def flush_threadsafe(self, uid):
        asyncio.run_coroutine_threadsafe(self._process(uid), self.loop)

    async def _watch(self):
        while True:
            await asyncio.sleep(0.4)
            now = time.time()
            for uid in list(self.sink.buf.keys()):
                last = self.sink.last.get(uid, 0)
                if self.sink.buf[uid] and now - last >= SILENCE_GAP:
                    await self._process(uid)

    async def _process(self, uid):
        pcm = bytes(self.sink.buf.get(uid, b""))
        self.sink.buf[uid] = bytearray()
        secs = len(pcm) / (48000 * 4)
        if secs < MIN_SPEECH_SECS:
            return
        now = time.time()
        awake = True   # wake word hata diya: bot hamesha sunta hai
        if self.busy:
            return
        self.busy = True
        try:
            wav = pcm_to_wav_bytes(pcm)
            heard, reply = await asyncio.to_thread(gemini_audio, wav, awake)
            if not awake:
                if not WAKE_RE.search(heard or ""):
                    return
                self.awake[uid] = time.time()
                if not reply:
                    reply = "Haan bhai, bol, sun raha hoon."
            else:
                self.awake[uid] = time.time()   # bolta raha to ghadi aage
            if reply:
                await self.speak(reply)
        except Exception as ex:
            print("voice process error:", repr(ex))
        finally:
            self.busy = False

    async def speak(self, text):
        if self.vc.is_playing():
            return
        path = tempfile.mktemp(suffix=".mp3")
        try:
            await edge_tts.Communicate(text, TTS_VOICE).save(path)
            src = discord.FFmpegPCMAudio(path)
            done = asyncio.Event()
            self.vc.play(src, after=lambda e: self.loop.call_soon_threadsafe(done.set))
            await asyncio.wait_for(done.wait(), timeout=40)
        finally:
            try:
                os.remove(path)
            except Exception:
                pass


SESSIONS = {}   # guild_id -> VoiceSession


async def join_and_listen(bot, interaction: discord.Interaction):
    voice = getattr(interaction.user, "voice", None)
    if not voice or not voice.channel:
        await interaction.response.send_message("Pehle kisi voice channel mein jao.", ephemeral=True)
        return
    guild = interaction.guild
    await interaction.response.defer(thinking=True)
    old = guild.voice_client
    if old and not isinstance(old, voice_recv.VoiceRecvClient):
        await old.disconnect(force=True)
        old = None
    try:
        vc = old or await voice.channel.connect(cls=voice_recv.VoiceRecvClient)
    except Exception as ex:
        print("voice join error:", repr(ex))
        await interaction.followup.send("Voice channel join nahi ho paya.")
        return
    if guild.id in SESSIONS:
        SESSIONS[guild.id].stop()
    s = VoiceSession(bot, guild, vc, interaction.channel)
    SESSIONS[guild.id] = s
    s.start()
    await interaction.followup.send("Aa gaya bhai \U0001F3A7 \"pin test\" bolo, phir 5 minute tak sunta rahunga.")


async def leave(bot, interaction: discord.Interaction):
    s = SESSIONS.pop(interaction.guild_id, None)
    if s:
        s.stop()
    vc = interaction.guild.voice_client
    if vc:
        await vc.disconnect(force=True)
    await interaction.response.send_message("Chalta hoon bhai \U0001F44B")
