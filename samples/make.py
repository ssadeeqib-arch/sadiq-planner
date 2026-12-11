"""Short samples of candidate prayer voices, to choose by ear. Temporary: lives only on this branch."""
import asyncio, json
from pathlib import Path
import edge_tts

OUT = Path(__file__).parent
DUA = "اللَّهُمَّ اكْفِنِي بِحَلَالِكَ عَنْ حَرَامِكَ، وَأَغْنِنِي بِفَضْلِكَ عَمَّنْ سِوَاكَ"
EN = ("O Allah, suffice me with what You have made lawful, and keep me from what You have forbidden. "
      "Make me independent, by Your grace, of all besides You. "
      "Bless the work of my hands today, open doors of honest provision for my family, and free me from every debt.")
CANDIDATES = [
    ("1-saudi-hamed", "ar-SA-HamedNeural"),
    ("2-emirati-hamdan", "ar-AE-HamdanNeural"),
    ("3-jordanian-taim", "ar-JO-TaimNeural"),
    ("4-egyptian-shakir", "ar-EG-ShakirNeural"),
    ("5-multilingual-andrew", "en-US-AndrewMultilingualNeural"),
]

async def main():
    voices = await edge_tts.list_voices()
    (OUT / "voices.json").write_text(json.dumps(sorted(v["ShortName"] for v in voices if v["Locale"].startswith("ar-") or "Multilingual" in v["ShortName"]), indent=1))
    for name, voice in CANDIDATES:
        for part, text in (("dua", DUA), ("english", EN)):
            await edge_tts.Communicate(text, voice, rate="-8%").save(str(OUT / f"{name}-{part}.mp3"))
        print("made", name, flush=True)

asyncio.run(main())
