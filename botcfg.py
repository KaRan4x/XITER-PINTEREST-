"""
botcfg.py  --  Bot settings (maintenance, feature toggles), managed from the control panel.

Settings are saved to a file and included in backups, so they survive Render restarts.
"""
import json
import os
import time

CFG_FILE = "bot_settings.json"

# feature id -> display name shown in the panel
FEATURES = {
    "ai": "AI chat (/ask and mentioning the bot)",
    "xp": "XP and levels (rank, leaderboard)",
    "music": "Music (/play, /skip, ...)",
    "media": "Media (Pinterest, memes, jokes, search)",
    "autopost": "Autopost (automatic memes and jokes)",
    "voice": "Voice chat (/vcjoin, /vcleave)",
    "nuke": "/nuke (clear channel)",
}

# slash command name -> feature id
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

# These commands keep working during maintenance (backups must never be blocked)
ALWAYS = {"backup_here", "backup_now"}

DEFAULT_MSG = "The bot is under maintenance \U0001F527 Please try again shortly."

CFG = {
    "maintenance": False,
    "maint_until": 0,          # 0 = until turned off manually
    "maint_msg": DEFAULT_MSG,
    "features": {k: True for k in FEATURES},
    "voice": None,
    "persona": None,
    "status": "online",          # online / idle / dnd / invisible
    "activity_type": "playing",  # playing / listening / watching
    "activity_text": "",
}
FILE_EXISTED = False
on_change = None   # bot.py stores its backup "dirty" callback here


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
    """Restore settings from a backup, only when the local file is missing (after a Render wipe)."""
    if FILE_EXISTED:
        return
    _merge(d)
    try:
        with open(CFG_FILE, "w", encoding="utf-8") as f:
            json.dump(CFG, f)
    except Exception:
        pass
    print("botcfg: settings restored from backup", flush=True)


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
    """Seconds remaining (0 = no timer)."""
    until = CFG.get("maint_until") or 0
    return max(0, int(until - time.time())) if until else 0


def maint_message() -> str:
    msg = (CFG.get("maint_msg") or DEFAULT_MSG).strip()
    left = maint_left()
    if left:
        msg += f" (about {max(1, round(left / 60))} min left)"
    return msg


def on(feature: str) -> bool:
    """Should this feature be running right now?"""
    return (not maint_active()) and CFG["features"].get(feature, True)


def check(command_name: str):
    """Return the message to show the user if the command is blocked, else None."""
    if command_name in ALWAYS:
        return None
    if maint_active():
        return maint_message()
    f = FEATURE_OF.get(command_name)
    if f and not CFG["features"].get(f, True):
        return f"This feature is currently turned off ({FEATURES[f]})."
    return None


_load()
