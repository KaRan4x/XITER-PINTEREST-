"""
botcfg.py  --  bot ki settings (maintenance, feature on/off). App (panel) se badalti hain.

File mein save hoti hain aur backup mein bhi jaati hain, isliye Render restart ke baad bhi yaad rehti hain.
"""
import json
import os
import time

CFG_FILE = "bot_settings.json"

# feature id -> app mein dikhne wala naam
FEATURES = {
    "ai": "AI chat (/ask aur bot ko tag karke baat)",
    "xp": "XP aur level (rank, leaderboard)",
    "music": "Music (/play, /skip ...)",
    "media": "Pinterest, meme, funny, shayari, search",
    "autopost": "Autopost (auto meme/shayari)",
    "voice": "Voice (/vcjoin, /vcleave)",
    "nuke": "/nuke (channel saaf)",
}

# slash command ka naam -> feature id
FEATURE_OF = {
    "ask": "ai", "ask_reset": "ai",
    "rank": "xp", "leaderboard": "xp", "givexp": "xp", "removexp": "xp",
    "setlevel": "xp", "setxp": "xp", "resetxp": "xp",
    "play": "music", "skip": "music", "pause": "music", "resume": "music",
    "stop": "music", "queue": "music",
    "pinterest": "media", "meme": "media", "funny": "media",
    "shayari": "media", "search": "media",
    "autopost_start": "autopost", "autopost_stop": "autopost",
    "vcjoin": "voice", "vcleave": "voice",
    "nuke": "nuke",
}

# ye commands maintenance mein bhi chalti hain (backup kabhi band nahi hona chahiye)
ALWAYS = {"backup_here", "backup_now"}

DEFAULT_MSG = "Bot abhi maintenance par hai \U0001F527 Thodi der baad try karo."

CFG = {
    "maintenance": False,
    "maint_until": 0,          # 0 = jab tak haath se band na karo
    "maint_msg": DEFAULT_MSG,
    "features": {k: True for k in FEATURES},
    "voice": None,
    "persona": None,
    "status": "online",          # online / idle / dnd / invisible
    "activity_type": "playing",  # playing / listening / watching
    "activity_text": "",
}
FILE_EXISTED = False
on_change = None   # bot.py yahan backup "dirty" karne wala function rakhta hai


def _merge(d: dict):
    if not isinstance(d, dict):
        return
    for k in ("maintenance", "maint_until", "maint_msg", "voice", "persona",
              "status", "activity_type", "activity_text"):
        if k in d:
            CFG[k] = d[k]
    if isinstance(d.get("features"), dict):
        for k, v in d["features"].items():
            if k in FEATURES:
                CFG["features"][k] = bool(v)


def _load():
    global FILE_EXISTED
    try:
        with open(CFG_FILE, encoding="utf-8") as f:
            _merge(json.load(f))
        FILE_EXISTED = True
    except Exception:
        FILE_EXISTED = False


def save():
    try:
        with open(CFG_FILE, "w", encoding="utf-8") as f:
            json.dump(CFG, f)
    except Exception as ex:
        print("botcfg save error:", repr(ex), flush=True)
    if on_change:
        try:
            on_change()
        except Exception:
            pass


def restore(d: dict):
    """Backup se settings wapas lo, sirf tab jab local file nahi hai (Render wipe ke baad)."""
    if FILE_EXISTED:
        return
    _merge(d)
    try:
        with open(CFG_FILE, "w", encoding="utf-8") as f:
            json.dump(CFG, f)
    except Exception:
        pass
    print("botcfg: settings backup se wapas aayi", flush=True)


def maint_active() -> bool:
    if not CFG.get("maintenance"):
        return False
    until = CFG.get("maint_until") or 0
    if until and time.time() >= until:
        CFG["maintenance"] = False
        CFG["maint_until"] = 0
        save()
        return False
    return True


def maint_left() -> int:
    """Kitne second baaki (0 = koi timer nahi)."""
    until = CFG.get("maint_until") or 0
    return max(0, int(until - time.time())) if until else 0


def maint_message() -> str:
    msg = (CFG.get("maint_msg") or DEFAULT_MSG).strip()
    left = maint_left()
    if left:
        msg += f" (lagbhag {max(1, round(left / 60))} minute)"
    return msg


def on(feature: str) -> bool:
    """Ye feature abhi chalna chahiye?"""
    return (not maint_active()) and CFG["features"].get(feature, True)


def check(command_name: str):
    """Command roki jaani hai to user ko dikhane wala message do, warna None."""
    if command_name in ALWAYS:
        return None
    if maint_active():
        return maint_message()
    f = FEATURE_OF.get(command_name)
    if f and not CFG["features"].get(f, True):
        return f"Ye feature abhi band hai ({FEATURES[f]})."
    return None


_load()
