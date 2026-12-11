"""Record the planner's prayer points in a natural voice, so the app never falls back to the phone's robotic one.

Runs in GitHub Actions (.github/workflows/prayer-audio.yml). It reads the prayer points from the planner's
Firebase data (the same FIREBASE_SERVICE_ACCOUNT secret as scripts/notify.py), records any point that has
no recording yet, was edited, or was recorded in an older voice, and writes:
  audio/prayer/<id>.bin   the MP3, encrypted with the planner's own private key (AES-GCM), as before
  audio/prayer/index.json which recording belongs to which prayer point
Each recording: the English prayer point, then the Arabic du'a and its meaning when the point has one.

Voice: Andrew (en-US-AndrewMultilingualNeural), fluent in English and clear in Arabic, through the free
Microsoft Edge read-aloud service (edge-tts).
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from notify import Store  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DIR = ROOT / "audio" / "prayer"
INDEX = DIR / "index.json"
VOICE = "en-US-AndrewMultilingualNeural"
VOICE_TAG = "andrew-1"  # change to re-record everything
RATE = "-8%"
LIMIT = int(os.environ.get("PRAYER_AUDIO_LIMIT", "80"))  # recordings per run


def log(*a):
    print(*a, flush=True)


def fingerprint(text: str, dua: str) -> str:
    """The same check the app makes before it plays a recording."""
    return hashlib.sha256(f"{text} {dua}".encode()).hexdigest()[:16]


def fields(rec: dict) -> tuple[str, str, str]:
    """Text, du'a and meaning, cleaned exactly as the app cleans them."""
    s = lambda v: v[:2000] if isinstance(v, str) else (str(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else "")
    text = s(rec.get("text")).strip() or "Prayer point"
    return text, s(rec.get("dua")), s(rec.get("meaning"))


async def speak(text: str, path: Path):
    import edge_tts

    for attempt in range(3):
        try:
            await edge_tts.Communicate(text, VOICE, rate=RATE).save(str(path))
            if path.stat().st_size > 0:
                return
        except Exception as e:  # the service sometimes drops a request; try again
            if attempt == 2:
                raise
            log("  retrying:", e)
        await asyncio.sleep(2 + attempt * 3)


def build_mp3(parts: list[Path], out: Path):
    """Join the parts with short pauses into one steady-volume MP3."""
    inputs, filters = [], []
    for i, p in enumerate(parts):
        inputs += ["-i", str(p)]
        filters.append(f"[{i}:a]aresample=24000,aformat=channel_layouts=mono,apad=pad_dur=0.9[a{i}]")
    concat = "".join(f"[a{i}]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=0:a=1,loudnorm=I=-18:TP=-1.5[out]"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *inputs, "-filter_complex", ";".join(filters) + ";" + concat,
                    "-map", "[out]", "-ac", "1", "-ar", "24000", "-b:a", "64k", str(out)], check=True)


def duration(path: Path) -> float:
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return round(float(out.strip()), 1)


def encrypt(data: bytes, key_b64: str) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    key = base64.urlsafe_b64decode(key_b64 + "=" * (-len(key_b64) % 4))
    iv = os.urandom(12)
    return iv + AESGCM(key).encrypt(iv, data, None)


async def main() -> int:
    sa = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip()
    if not sa:
        log("::notice::Prayer recordings need the FIREBASE_SERVICE_ACCOUNT secret.")
        return 0
    store = Store(sa)

    key, prayers = None, []
    for uid in store.user_ids():
        records = store.records(uid)
        prefs = sorted((rid, r) for rid, r in records if r.get("kind") == "prefs")
        k = prefs[0][1].get("vaultKey") if prefs else None
        if isinstance(k, str) and len(k) == 43:
            key = k
            prayers = [(rid, r) for rid, r in records if r.get("kind") == "prayer"]
            break
    if not key:
        log("::warning::No planner with a private key found; nothing recorded.")
        return 0

    index = json.loads(INDEX.read_text(encoding="utf-8")) if INDEX.exists() else {}
    todo = []
    for rid, rec in sorted(prayers, key=lambda p: (not p[1].get("active", True), p[1].get("order", 0))):
        text, dua, meaning = fields(rec)
        h = fingerprint(text, dua)
        cur = index.get(rid)
        if cur and cur.get("h") == h and cur.get("v") == VOICE_TAG and (DIR / f"{rid}.bin").exists():
            continue
        todo.append((rid, text, dua, meaning, h))
    log(f"{len(prayers)} prayer points; {len(todo)} to record.")

    DIR.mkdir(parents=True, exist_ok=True)
    done = 0
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for rid, text, dua, meaning, h in todo[:LIMIT]:
            parts = []
            for n, piece in enumerate(p for p in (text, dua, meaning) if p.strip()):
                path = tmp / f"{rid}-{n}.mp3"
                await speak(piece.strip(), path)
                parts.append(path)
            out = tmp / f"{rid}.mp3"
            try:
                build_mp3(parts, out)
            except Exception as e:
                log(f"  {rid}: could not record: {e}")
                continue
            (DIR / f"{rid}.bin").write_bytes(encrypt(out.read_bytes(), key))
            index[rid] = {"ar": bool(dua.strip()), "h": h, "s": duration(out), "v": VOICE_TAG}
            done += 1
            log(f"  recorded {rid} ({index[rid]['s']}s)")

    # Recordings of prayer points that no longer exist.
    live = {rid for rid, _ in prayers}
    if live:
        for rid in list(index):
            if rid not in live:
                index.pop(rid)
                (DIR / f"{rid}.bin").unlink(missing_ok=True)
                log(f"  removed {rid}")

    INDEX.write_text(json.dumps(dict(sorted(index.items())), ensure_ascii=False, indent=0), encoding="utf-8")
    log(f"Recorded {done}.")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
