"""Sadiq's newsroom: builds the daily bulletins and the SEC newscast, with a spoken version.

    python scripts/newsroom.py business      # business & economy, local and international (for 10:30)
    python scripts/newsroom.py politics      # politics & general news, Nigeria (for 17:45)
    python scripts/newsroom.py sec           # spoken version of new SEC circulars

Stories come from the outlets' public RSS feeds: only the headline and the opening sentence are used,
always with the outlet named and a link to the full story. There is no AI: stories are chosen by
recency and relevance rules, and plain-language explanations come from a fixed glossary.

The voice is Kokoro (open model, Apache-2.0), run on the GitHub server. Audio files are attached to the
repository's "media" release, so they never bloat the code history; data/news.json lists the editions.
"""
from __future__ import annotations

import hashlib
import html
import json
import os
import re
import subprocess
import sys
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
NEWS = ROOT / "data" / "news.json"
SEC = ROOT / "data" / "sec-circulars.json"
STATUS = ROOT / "data" / "newsroom-status.json"
LAGOS = ZoneInfo("Africa/Lagos")
REPO = os.environ.get("GITHUB_REPOSITORY", "ssadeeqib-arch/sadiq-planner")
RELEASE = "media"
AUDIO_BASE = f"https://github.com/{REPO}/releases/download/{RELEASE}/"
VOICE = os.environ.get("NEWS_VOICE", "af_heart")
MODEL_DIR = Path(os.environ.get("KOKORO_DIR", Path.home() / ".cache" / "kokoro"))
KEEP_EDITIONS = 16
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"

# Each outlet: (name, feeds to try in order, primary?, domain for the Google News fallback, topic words for that fallback).
# Primary outlets are the major ones Sadiq relies on; the rest only fill gaps.
WP = lambda d, cat: [f"https://{d}/category/{cat}/feed/", f"https://{d}/feed/"]  # WordPress-style feeds
FEEDS = {
    "business_local": [
        ("Channels TV", WP("www.channelstv.com", "business"), True, "channelstv.com", "business OR economy"),
        ("TVC News", WP("www.tvcnews.tv", "business"), True, "tvcnews.tv", "business OR economy"),
        ("Vanguard", WP("www.vanguardngr.com", "business"), True, "vanguardngr.com", "business OR economy"),
        ("Leadership", WP("leadership.ng", "business"), True, "leadership.ng", "business OR economy"),
        ("Daily Trust", WP("dailytrust.com", "business"), True, "dailytrust.com", "business OR economy"),
        ("Blueprint", WP("blueprint.ng", "business"), True, "blueprint.ng", "business OR economy"),
        ("Reuters", [], True, "reuters.com", "Nigeria"),
        ("Nairametrics", ["https://nairametrics.com/feed/"], False, None, ""),
        ("BusinessDay", ["https://businessday.ng/feed/"], False, None, ""),
    ],
    "business_world": [
        ("Reuters", [], True, "reuters.com", "economy OR markets OR oil OR \"central bank\" OR trade"),
        ("Al Jazeera", ["https://www.aljazeera.com/xml/rss/all.xml"], True, "aljazeera.com", "economy"),
        ("BBC News", ["https://feeds.bbci.co.uk/news/business/rss.xml"], False, None, ""),
        ("CNBC", ["https://www.cnbc.com/id/100727362/device/rss/rss.html"], False, None, ""),
    ],
    "politics_local": [
        ("Channels TV", WP("www.channelstv.com", "politics"), True, "channelstv.com", "politics OR Tinubu OR Senate OR governor"),
        ("TVC News", WP("www.tvcnews.tv", "politics"), True, "tvcnews.tv", "politics OR Tinubu OR Senate OR governor"),
        ("Vanguard", WP("www.vanguardngr.com", "politics"), True, "vanguardngr.com", "politics OR Tinubu OR Senate OR governor"),
        ("Leadership", WP("leadership.ng", "politics"), True, "leadership.ng", "politics OR Tinubu OR Senate OR governor"),
        ("Daily Trust", WP("dailytrust.com", "politics"), True, "dailytrust.com", "politics OR Tinubu OR Senate OR governor"),
        ("Blueprint", WP("blueprint.ng", "politics"), True, "blueprint.ng", "politics OR Tinubu OR Senate OR governor"),
        ("Premium Times", ["https://www.premiumtimesng.com/news/headlines/feed"], False, None, ""),
        ("Punch", ["https://punchng.com/topics/politics/feed/"], False, None, ""),
    ],
}

ECON = re.compile(
    r"econom|inflation|naira|dollar|\bfx\b|forex|exchange rate|cbn|central bank|interest rate|monetary|bank|"
    r"stock|shares|market|ngx|bond|treasury|t-bills?|eurobond|yield|investor|invest|ipo|listing|budget|revenue|"
    r"tax|vat|tariff|trade|export|import|oil|crude|brent|opec|gas|refiner|petrol|fuel|price|gdp|growth|recession|"
    r"debt|loan|imf|world bank|afdb|fund|profit|earnings|dividend|fintech|startup|capital|sec\b|pension|insurance|"
    r"manufactur|agric|power|electricity|telecom|real estate|housing|jobs|unemploy|wage|salary|fed\b|federal reserve|"
    r"ecb|china|wall street|gold|bitcoin|crypto",
    re.I,
)
POLITICS = re.compile(
    r"tinubu|president|vice president|shettima|senate|senator|house of reps|representatives|national assembly|"
    r"\bnass\b|governor|minister|inec|election|poll|primar(y|ies)|\bapc\b|\bpdp\b|labour party|\blp\b|\badc\b|"
    r"party|court|tribunal|judge|efcc|icpc|police|army|military|security|bandit|terror|boko|kidnap|attack|"
    r"assembly|lawmaker|impeach|bill|law|policy|federal government|\bfg\b|state government|protest|strike|nlc|"
    r"budget|appoint|sack|resign|defect|coalition|constitution",
    re.I,
)
# Stories that move the whole economy (or the country) are put first.
PRIORITY = {
    "business": re.compile(r"naira|inflation|\bcbn\b|central bank|interest rate|monetary policy|\bmpr\b|budget|\btax|crude|oil price|brent|\bgdp\b|reserves|exchange rate|\bsec\b|capital market|fuel price|petrol price|federal reserve|\bimf\b|world bank", re.I),
    "politics": re.compile(r"tinubu|president|senate|national assembly|\binec\b|election|governor|security|supreme court|minister|budget|strike|\bnlc\b", re.I),
}

SKIP = re.compile(r"buy, sell or hold|where to invest|sponsored|advertorial|promo|giveaway|photos?:|video:|watch:|"
                  r"live updates|horoscope|recipe|quiz|opinion|editorial|column|letter to|podcast|transcript", re.I)

# Plain-language explanations: the first time a term comes up in a bulletin, one short sentence follows.
GLOSSARY: list[tuple[str, str]] = [
    (r"monetary policy rate|\bmpr\b", "The monetary policy rate is the Central Bank's benchmark rate. When it rises, loans become more expensive for banks, businesses and families; when it falls, borrowing gets cheaper."),
    (r"\binflation", "Inflation is how fast prices are rising. When inflation is high, the same amount of naira buys less than before."),
    (r"depreciat|weaken(s|ed|ing)? (against|to)", "When the naira depreciates, each dollar costs more naira, so imported goods and anything priced in dollars become more expensive."),
    (r"apprecia|strengthen(s|ed|ing)? (against|to)", "When the naira appreciates, each dollar costs fewer naira, which eases the cost of imports."),
    (r"money supply|\bm3\b|\bm2\b", "Money supply is the total amount of money circulating in the economy. When it grows too fast, it can push prices up."),
    (r"external reserves|foreign reserves|fx reserves", "External reserves are the foreign currency the Central Bank keeps. They are the country's buffer for defending the naira and paying for imports."),
    (r"\bnfem\b|nigerian foreign exchange market", "The Nigerian Foreign Exchange Market is the official market where banks and big companies buy and sell dollars."),
    (r"market capitali[sz]ation", "Market capitalisation is the total value of all shares listed on the exchange. When it rises, investors' holdings are worth more."),
    (r"all[- ]share index|\basi\b", "The All-Share Index tracks the average movement of share prices on the Nigerian Exchange. It is the quickest measure of how the stock market did."),
    (r"\bipo\b|initial public offering", "An initial public offering is when a company sells its shares to the public for the first time and lists on the stock exchange."),
    (r"\bvat\b|value added tax", "Value Added Tax is the tax added to the price of most goods and services, paid by the final buyer."),
    (r"withholding tax", "Withholding tax is a portion of a payment that the payer deducts in advance and passes to the tax authority on the receiver's behalf."),
    (r"treasury bills?|t-bills?", "Treasury bills are short-term loans to the government, usually up to a year, that pay a fixed return."),
    (r"eurobond", "A Eurobond is a bond a government or company sells abroad in a foreign currency, usually dollars, to raise money from international investors."),
    (r"\byields?\b", "A yield is the return an investor earns on a bond. Higher yields mean the government or company pays more to borrow."),
    (r"\bbonds?\b", "A bond is a loan that investors give to a government or company, which pays them interest and returns the money at a set date."),
    (r"\bgdp\b|gross domestic product", "Gross Domestic Product is the total value of everything the economy produces. Its growth rate shows whether the economy is expanding or shrinking."),
    (r"recession", "A recession is when the economy shrinks for two quarters in a row, which usually means lost jobs and lower incomes."),
    (r"\bimf\b|international monetary fund", "The International Monetary Fund lends to countries in financial difficulty and advises them on economic policy."),
    (r"\bopec\b", "OPEC is the group of major oil-producing countries, including Nigeria, that coordinate how much crude oil they pump."),
    (r"\bbrent\b", "Brent is the global benchmark price for crude oil. Nigeria's budget and dollar earnings depend heavily on it."),
    (r"profit after tax", "Profit after tax is what a company actually keeps after paying all its costs and taxes."),
    (r"dividend", "A dividend is the share of profit a company pays out to its shareholders."),
    (r"\breit\b|real estate investment trust", "A real estate investment trust pools investors' money to own property and shares the rental income with them."),
    (r"\bafcfta\b|african continental free trade", "The African Continental Free Trade Area is the agreement to remove trade barriers between African countries, creating one large market."),
    (r"subsidy", "A subsidy is money the government spends to keep a price below its real cost."),
    (r"budget deficit|fiscal deficit", "A budget deficit is when the government spends more than it earns and has to borrow to cover the gap."),
    (r"federal reserve|\bthe fed\b", "The Federal Reserve is America's central bank. Its interest-rate decisions move the dollar and affect money flowing into countries like Nigeria."),
    (r"tariffs?", "A tariff is a tax on imported goods, which usually makes them more expensive for buyers."),
    (r"forwards?\b.*(fx|turnover)|fx forwards", "An FX forward is a contract to buy or sell dollars at a fixed rate on a future date, which protects businesses from sudden currency swings."),
    (r"\bfmdq\b", "FMDQ is the Nigerian exchange where bonds, treasury bills and currency trades are recorded."),
    (r"joint venture", "A joint venture is a business arrangement where two or more parties share ownership, costs and profits of a project."),
    (r"\bsukuk\b", "A sukuk is an Islamic bond: investors share in the income from a real asset instead of earning interest."),
    (r"mutual fund", "A mutual fund pools money from many investors and a professional manager invests it for them."),
    (r"interest rates?", "Interest rates are the price of borrowing money. Higher rates make loans dearer but savings more rewarding."),
    (r"liquidity", "Liquidity is how much ready cash is available in the banking system or to a business."),
    (r"capital gains?", "A capital gain is the profit made when you sell an asset for more than you paid for it."),
    (r"\bcbn\b|central bank of nigeria", "The Central Bank of Nigeria manages the naira, sets interest rates and supervises the banks."),
]
POLITICS_GLOSSARY: list[tuple[str, str]] = [
    (r"\binec\b", "INEC is the Independent National Electoral Commission, the body that organises elections in Nigeria."),
    (r"tribunal", "An election tribunal is a special court that hears disputes over election results."),
    (r"impeach", "Impeachment is the process by which lawmakers can remove a governor or president from office for serious misconduct."),
    (r"\befcc\b", "The EFCC is the Economic and Financial Crimes Commission, Nigeria's main anti-corruption agency."),
    (r"plenary", "Plenary is the full sitting of the Senate or House of Representatives where bills are debated and voted on."),
    (r"defect", "Defection is when a politician leaves one party to join another."),
]

ORD = ["", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth", "ninth", "tenth", "eleventh",
       "twelfth", "thirteenth", "fourteenth", "fifteenth", "sixteenth", "seventeenth", "eighteenth", "nineteenth",
       "twentieth", "twenty-first", "twenty-second", "twenty-third", "twenty-fourth", "twenty-fifth", "twenty-sixth",
       "twenty-seventh", "twenty-eighth", "twenty-ninth", "thirtieth", "thirty-first"]


def spoken_date(d) -> str:
    return f"{d.strftime('%A')}, the {ORD[d.day]} of {d.strftime('%B')}"


# ---------------------------------------------------------------- feeds

def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/rss+xml, application/xml, text/xml, */*"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read()


def clean_text(s: str) -> str:
    s = html.unescape(re.sub(r"<[^>]+>", " ", s or ""))
    s = re.sub(r"The post .*? appeared first on .*?\.?$", "", s, flags=re.S)
    s = re.sub(r"\[(…|\.\.\.)\]|\[&#8230;\]", "…", s)
    s = re.sub(r"\s+", " ", s).replace(" ", " ").strip()
    return s


def lead(desc: str, title: str) -> str:
    """The opening of the story: one sentence, or two if the first is very short. Never the whole article."""
    text = clean_text(desc)
    if not text or text.lower().startswith(title.lower()[:40]) and len(text) < len(title) + 20:
        return ""
    sentences = re.split(r"(?<=[.!?])\s+(?=[A-Z\"“‘'])", text)
    out = sentences[0]
    if len(out.split()) < 14 and len(sentences) > 1:
        out += " " + sentences[1]
    words = out.split()
    if len(words) > 60:
        out = " ".join(words[:55]).rstrip(",;:") + "…"
    if out.endswith("…") and len(words) < 12:
        return ""
    return out


def google_news(site: str, words: str, hours: int) -> str:
    from urllib.parse import quote

    days = max(1, round(hours / 24))
    q = f"site:{site} ({words}) when:{days}d" if words else f"site:{site} when:{days}d"
    return f"https://news.google.com/rss/search?q={quote(q)}&hl=en-NG&gl=NG&ceid=NG:en"


def parse_entries(raw: bytes, source: str, since: datetime, google: bool) -> list[dict]:
    import feedparser

    out = []
    for e in feedparser.parse(raw).entries[:80]:
        t = e.get("published_parsed") or e.get("updated_parsed")
        if not t:
            continue
        when = datetime(*t[:6], tzinfo=timezone.utc)
        if when < since:
            continue
        title = clean_text(e.get("title", ""))
        if google:
            title = re.sub(r"\s+[-–|]\s+[^-–|]{2,40}$", "", title)  # "Headline - Reuters"
        if not title or SKIP.search(title):
            continue
        summary = "" if google else lead(e.get("summary", "") or e.get("description", ""), title)
        link = e.get("link", "")
        if not link.startswith("https://"):
            continue
        out.append({"source": source, "title": title, "summary": summary, "link": link, "when": when.isoformat(),
                    "cats": " ".join(c.get("term", "") for c in e.get("tags", []) or [])})
    return out


def collect(group: str, since: datetime, status: list) -> list[dict]:
    hours = int((datetime.now(timezone.utc) - since).total_seconds() // 3600)
    items = []
    for source, urls, primary, site, words in FEEDS[group]:
        got: list[dict] = []
        for url in urls:
            try:
                got = parse_entries(fetch(url), source, since, False)
                status.append({"feed": url, "ok": True, "recent": len(got)})
                if got:
                    break
            except Exception as ex:  # a broken feed must never stop the bulletin
                status.append({"feed": url, "ok": False, "error": str(ex)[:160]})
        if not got and site:
            url = google_news(site, words, hours)
            try:
                got = parse_entries(fetch(url), source, since, True)
                status.append({"feed": f"google:{site}", "ok": True, "recent": len(got)})
            except Exception as ex:
                status.append({"feed": f"google:{site}", "ok": False, "error": str(ex)[:160]})
        for it in got:
            it["primary"] = primary
        items += got
    return items


def tokens(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 3}


def dedupe(items: list[dict]) -> list[dict]:
    out: list[dict] = []
    for it in items:
        tk = tokens(it["title"])
        if any(len(tk & tokens(o["title"])) / max(1, len(tk | tokens(o["title"]))) >= 0.4 for o in out):
            continue
        out.append(it)
    return out


def rank(items: list[dict], pattern: re.Pattern, now: datetime, must_match: bool, priority: re.Pattern | None = None) -> list[dict]:
    def score(it):
        text = f"{it['title']} {it['summary']} {it['cats']}"
        hits = len(pattern.findall(text)) + (4 if priority and priority.search(it["title"]) else 0)
        hits += 3 if it.get("primary") else 0
        age_h = (now - datetime.fromisoformat(it["when"])).total_seconds() / 3600
        return hits * 2 + (3 if it["summary"] else (0 if it.get("primary") else -4)) - age_h / 6

    pool = [it for it in items if not must_match or pattern.search(f"{it['title']} {it['summary']} {it['cats']}")]
    return dedupe(sorted(pool, key=score, reverse=True))


def pick_varied(ranked: list[dict], n: int, per_source: int = 2) -> list[dict]:
    out, count = [], {}
    for it in ranked:
        limit = per_source if it.get("primary") else 1  # backup outlets only fill gaps
        if count.get(it["source"], 0) >= limit:
            continue
        out.append(it)
        count[it["source"]] = count.get(it["source"], 0) + 1
        if len(out) == n:
            break
    return out


# ---------------------------------------------------------------- speech

def say(s: str) -> str:
    """Rewrite figures and symbols the way a newsreader would say them."""
    s = re.sub(r"\s*\((?:[A-Z][A-Za-z0-9&+\-]{1,9})\)", "", s)  # "(NGX)", "(IPO)": the full name is already said
    s = re.sub(r"\bOPEC\+", "OPEC plus", s)
    s = re.sub(r"\bFX\b", "foreign exchange", s)
    s = re.sub(r"\bUS\b", "U.S.", s)
    s = re.sub(r"\bUK\b", "U.K.", s)
    s = s.replace("’", "'").replace("‘", "'").replace("“", '"').replace("”", '"').replace("…", ".")
    s = re.sub(r"(?:₦|\bN)(\d[\d,]*(?:\.\d+)?)\s*/\s*\$", r"\1 naira to the dollar", s)
    s = re.sub(r"(?:₦|\bN)(\d[\d,]*(?:\.\d+)?)\s*(trillion|billion|million|thousand|tn|bn|m)\b",
               lambda m: f"{m.group(1)} {dict(tn='trillion', bn='billion', m='million').get(m.group(2), m.group(2))} naira", s)
    s = re.sub(r"(?:₦|\bN)(\d[\d,]*(?:\.\d+)?)", r"\1 naira", s)
    s = re.sub(r"\$(\d[\d,]*(?:\.\d+)?)\s*(trillion|billion|million|thousand|tn|bn|m)\b",
               lambda m: f"{m.group(1)} {dict(tn='trillion', bn='billion', m='million').get(m.group(2), m.group(2))} dollars", s)
    s = re.sub(r"\$(\d[\d,]*(?:\.\d+)?)", r"\1 dollars", s)
    s = re.sub(r"£(\d[\d,]*(?:\.\d+)?)\s*(trillion|billion|million)?", lambda m: f"{m.group(1)} {m.group(2) or ''} pounds".replace("  ", " "), s)
    s = re.sub(r"(\d)\s*%", r"\1 percent", s)
    s = re.sub(r"\b9M\b", "nine-month", s)
    s = re.sub(r"\bH1\b", "first-half", s)
    s = re.sub(r"\bQ([1-4])\b", lambda m: ["", "first", "second", "third", "fourth"][int(m.group(1))] + "-quarter", s)
    s = re.sub(r"\bFG\b", "the federal government", s)
    s = re.sub(r"\bNGX\b", "the Nigerian Exchange", s)
    s = re.sub(r"(\d),(\d{3})", r"\1\2", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:1].upper() + s[1:]


def explain(text: str, used: set[str], glossary) -> str | None:
    for pattern, sentence in glossary:
        if pattern in used:
            continue
        if re.search(pattern, text, re.I):
            used.add(pattern)
            return sentence
    return None


class Voice:
    def __init__(self):
        from kokoro_onnx import Kokoro

        self.k = Kokoro(str(MODEL_DIR / "kokoro-v1.0.onnx"), str(MODEL_DIR / "voices-v1.0.bin"))
        self.sr = 24000

    def speak(self, segments: list[tuple[str, float]]):
        import numpy as np

        parts = []
        for text, pause in segments:
            text = text.strip()
            if text:
                audio, sr = self.k.create(say(text), voice=VOICE, speed=1.0, lang="en-gb" if VOICE.startswith("b") else "en-us")
                self.sr = sr
                parts.append(audio.astype("float32"))
            if pause:
                parts.append(np.zeros(int(self.sr * pause), dtype="float32"))
        return np.concatenate(parts) if parts else np.zeros(1, dtype="float32")


def chime(sr: int):
    import numpy as np

    def tone(freq, dur):
        t = np.linspace(0, dur, int(sr * dur), False)
        env = np.minimum(1, t / 0.01) * np.exp(-t * 4)
        return (0.18 * np.sin(2 * np.pi * freq * t) * env).astype("float32")

    return np.concatenate([tone(659.25, 0.35), tone(880.0, 0.6), np.zeros(int(sr * 0.4), dtype="float32")])


def save_mp3(audio, sr: int, path: Path) -> float:
    import numpy as np
    import soundfile as sf

    peak = float(np.max(np.abs(audio))) or 1.0
    rms = float(np.sqrt(np.mean(audio ** 2))) or 1e-4
    gain = min(0.1 / rms, 0.95 / peak)  # steady loudness without clipping
    sf.write(str(path), (audio * gain).astype("float32"), sr, format="MP3")
    return round(len(audio) / sr, 1)


def publish(path: Path) -> str:
    """Attach the file to the "media" release (created once) and return its address."""
    env = {**os.environ}
    if subprocess.run(["gh", "release", "view", RELEASE, "-R", REPO], capture_output=True, env=env).returncode != 0:
        subprocess.run(["gh", "release", "create", RELEASE, "-R", REPO, "--title", "Planner audio",
                        "--notes", "Spoken news bulletins and SEC circulars for the planner. Replaced automatically.",
                        "--prerelease"], check=True, env=env)
    subprocess.run(["gh", "release", "upload", RELEASE, str(path), "--clobber", "-R", REPO], check=True, env=env)
    return AUDIO_BASE + path.name


def prune_release(keep_names: set[str]):
    try:
        out = subprocess.run(["gh", "api", f"repos/{REPO}/releases/tags/{RELEASE}"], capture_output=True, text=True, check=True).stdout
        for a in json.loads(out).get("assets", []):
            if a["name"] not in keep_names:
                subprocess.run(["gh", "api", "-X", "DELETE", f"repos/{REPO}/releases/assets/{a['id']}"], capture_output=True)
    except Exception as ex:
        print("prune skipped:", ex)


# ---------------------------------------------------------------- editions

def load_news() -> dict:
    if NEWS.exists():
        return json.loads(NEWS.read_text(encoding="utf-8"))
    return {"editions": []}


def build_edition(kind: str, now_local: datetime, status: list) -> dict | None:
    now = now_local.astimezone(timezone.utc)
    stories: list[tuple[str, dict]] = []
    for hours in (30, 48, 72):
        since = now - timedelta(hours=hours)
        if kind == "business":
            local = pick_varied(rank(collect("business_local", since, status), ECON, now, True, PRIORITY["business"]), 5)
            world = pick_varied(rank(collect("business_world", since, status), ECON, now, True, PRIORITY["business"]), 3, per_source=1)
            stories = [("local", it) for it in local] + [("world", it) for it in world]
        else:
            stories = [("local", it) for it in pick_varied(rank(collect("politics_local", since, status), POLITICS, now, True, PRIORITY["politics"]), 7)]
        if len(stories) >= 5:
            break
        status.append({"note": f"only {len(stories)} stories in {hours}h, widening"})
    if not stories:
        return None

    used: set[str] = set()
    glossary = GLOSSARY if kind == "business" else POLITICS_GLOSSARY + GLOSSARY[:4]
    items = []
    for section, it in stories:
        text = f"{it['title']} {it['summary']}"
        items.append({
            "id": hashlib.sha1(it["link"].encode()).hexdigest()[:12],
            "section": section,
            "source": it["source"],
            "title": it["title"],
            "summary": it["summary"],
            "explain": explain(text, used, glossary),
            "link": it["link"],
        })

    date_words = spoken_date(now_local)
    segs: list[tuple[str, float]] = []
    if kind == "business":
        title = "Business & Economy"
        segs.append((f"Good morning, Sadiq. It's {date_words}. This is your business and economy update.", 0.5))
        segs.append(("Here are the headlines.", 0.3))
        for it in items[:3]:
            segs.append((it["title"].rstrip(".") + ".", 0.35))
        segs.append(("", 0.6))
    else:
        title = "Politics & General News"
        segs.append((f"Good evening, Sadiq. It's {date_words}. Here is your news update from across Nigeria.", 0.5))
        segs.append(("The headlines.", 0.3))
        for it in items[:3]:
            segs.append((it["title"].rstrip(".") + ".", 0.35))
        segs.append(("", 0.6))

    openers = (["We begin at home.", "Also at home.", "Still in Nigeria.", "In other business news.", "Elsewhere at home."]
               if kind == "business" else ["We begin with this.", "In other news.", "Also today.", "Elsewhere.", "Meanwhile.", "In another development."])
    turned_world = False
    li = 0
    for idx, it in enumerate(items):
        last = idx == len(items) - 1 and len(items) > 2
        if it["section"] == "world" and not turned_world:
            segs.append(("Now, to the global economy.", 0.4))
            turned_world = True
            if last:
                segs.append(("And finally.", 0.2))
        elif last:
            segs.append(("And finally.", 0.2))
        elif it["section"] == "local":
            segs.append((openers[min(li, len(openers) - 1)], 0.2))
            li += 1
        body = it["summary"] or it["title"]
        segs.append((body if body.endswith((".", "!", "?")) else body + ".", 0.25))
        segs.append((f"That's from {it['source']}.", 0.45 if not it["explain"] else 0.3))
        if it["explain"]:
            segs.append(("In simple terms: " + it["explain"], 0.8))
        else:
            segs.append(("", 0.4))
    if kind == "business":
        segs.append(("That's your business and economy update. The full stories are in your planner. Have a productive day, Sadiq.", 0.6))
    else:
        segs.append(("And that's the news for this evening. The full stories are in your planner. Have a peaceful evening, Sadiq.", 0.6))

    publish_at = now_local.replace(hour=10 if kind == "business" else 17, minute=30 if kind == "business" else 45, second=0, microsecond=0)
    publish_at = max(publish_at, now_local.replace(microsecond=0))  # built late: out straight away
    ed_id = f"{kind}-{now_local.date().isoformat()}"
    return {
        "id": ed_id,
        "kind": kind,
        "title": title,
        "date": now_local.date().isoformat(),
        "publishAt": publish_at.isoformat(),
        "createdAt": now.isoformat(timespec="seconds"),
        "items": items,
        "script": [t for t, _ in segs if t],
        "_segments": segs,
    }


def run_edition(kind: str, force: bool) -> int:
    now_local = datetime.now(LAGOS)
    news = load_news()
    ed_id = f"{kind}-{now_local.date().isoformat()}"
    if not force and any(e["id"] == ed_id and e.get("audio") for e in news["editions"]):
        print(f"{ed_id} already published.")
        return 0
    status: list = []
    ed = build_edition(kind, now_local, status)
    write_status(kind, status)
    if not ed:
        print("No stories found.")
        return 1
    segs = ed.pop("_segments")
    try:
        v = Voice()
        audio = v.speak(segs)
        import numpy as np

        audio = np.concatenate([chime(v.sr), audio])
        out = ROOT / "build" / f"{ed_id}.mp3"
        out.parent.mkdir(exist_ok=True)
        secs = save_mp3(audio, v.sr, out)
        ed["audio"] = {"url": publish(out), "seconds": secs, "voice": VOICE}
    except Exception as ex:
        print("Audio failed, publishing text only:", ex)
        ed["audio"] = None
        status.append({"audio_error": str(ex)[:300]})
        write_status(kind, status)
    news["editions"] = [ed] + [e for e in news["editions"] if e["id"] != ed_id]
    news["editions"] = sorted(news["editions"], key=lambda e: e["publishAt"], reverse=True)[:KEEP_EDITIONS]
    news["updatedAt"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    NEWS.parent.mkdir(exist_ok=True)
    NEWS.write_text(json.dumps(news, ensure_ascii=False, indent=1), encoding="utf-8")
    keep_audio()
    print(f"Published {ed_id}: {len(ed['items'])} stories, audio {ed['audio'] and ed['audio']['seconds']}s")
    return 0


# ---------------------------------------------------------------- SEC newscast

SEC_MEANS = [
    (r"sanction|designat|nigsac|terroris|money laundering|\baml\b|\bcft\b|proliferation|fatf", "What this means for you: screen your clients and holdings against the names in this circular without delay, and keep a record of the screening."),
    (r"fraud|illegal operator|ponzi|unregistered|cease and desist|scam", "What this means for you: it is a warning about an unregistered or fraudulent operator. Check that none of your clients or counterparties deal with them."),
    (r"submission|returns|renewal|deadline|survey|reporting|filing", "What this means for you: there is a filing or deadline involved. Note the date and assign the return so it is not missed."),
    (r"\brules?\b|guideline|guidance|minimum capital|framework|clarification|exposure draft|regulation", "What this means for you: a rule or guidance has changed or been proposed. Read it, check how it affects One17, and plan any changes to your procedures."),
    (r"conference|clinic|training|examination|webinar|forum|summit", "What this means for you: it is an event or training. Decide whether you or your team should attend."),
]


def sec_meaning(c: dict) -> str:
    text = f"{c['title']} {c.get('summary', '')}"
    for pat, sentence in SEC_MEANS:
        if re.search(pat, text, re.I):
            return sentence
    return "What this means for you: it is for your awareness. Skim it and file it."


def run_sec(limit: int = 6) -> int:
    if not SEC.exists():
        print("No SEC data yet.")
        return 0
    data = json.loads(SEC.read_text(encoding="utf-8"))
    cutoff = (datetime.now(LAGOS) - timedelta(days=21)).date().isoformat()
    todo = [c for c in data["items"] if not c.get("audio") and c["date"] >= cutoff][:limit]
    if not todo:
        print("No new circulars to voice.")
        return 0
    v = Voice()
    for c in todo:
        d = datetime.fromisoformat(c["date"])
        segs = [
            (f"S.E.C. Nigeria update, published {d.strftime('%A')}, the {ORD[d.day]} of {d.strftime('%B')}.", 0.5),
            (c["title"].rstrip(".") + ".", 0.4),
            (c.get("summary", ""), 0.5),
            (sec_meaning(c), 0.3),
        ]
        name = f"sec-{hashlib.sha1(c['id'].encode()).hexdigest()[:12]}.mp3"
        out = ROOT / "build" / name
        out.parent.mkdir(exist_ok=True)
        secs = save_mp3(v.speak(segs), v.sr, out)
        c["audio"] = publish(out)
        c["seconds"] = secs
        c["meaning"] = sec_meaning(c)
        print("Voiced:", c["title"][:80])
    SEC.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    keep_audio()
    return 0


def keep_audio():
    names = set()
    for e in load_news()["editions"]:
        if e.get("audio"):
            names.add(e["audio"]["url"].rsplit("/", 1)[-1])
    if SEC.exists():
        for c in json.loads(SEC.read_text(encoding="utf-8"))["items"][:60]:
            if c.get("audio"):
                names.add(c["audio"].rsplit("/", 1)[-1])
    if names:
        prune_release(names)


def write_status(kind: str, status: list):
    old = json.loads(STATUS.read_text(encoding="utf-8")) if STATUS.exists() else {}
    old[kind] = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "log": status[-40:]}
    STATUS.write_text(json.dumps(old, indent=1), encoding="utf-8")


DUE_FROM = {"business": (8, 30), "politics": (15, 30)}  # Lagos time from which each bulletin may be built


def plan() -> list[str]:
    """Which bulletins are due and still missing today. Each run of the hourly job builds only those."""
    now = datetime.now(LAGOS)
    news = load_news()
    todo = []
    for kind, (h, m) in DUE_FROM.items():
        if (now.hour, now.minute) < (h, m):
            continue
        ed_id = f"{kind}-{now.date().isoformat()}"
        if not any(e["id"] == ed_id and e.get("audio") for e in news["editions"]):
            todo.append(kind)
    if SEC.exists():
        cutoff = (now - timedelta(days=21)).date().isoformat()
        if any(not c.get("audio") and c["date"] >= cutoff for c in json.loads(SEC.read_text(encoding="utf-8"))["items"]):
            todo.append("sec")
    return todo


if __name__ == "__main__":
    what = sys.argv[1] if len(sys.argv) > 1 else "business"
    force = "--force" in sys.argv
    if what == "sec":
        sys.exit(run_sec())
    if what == "plan":
        todo = plan()
        print(" ".join(todo))
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as f:
                f.write(f"todo={' '.join(todo)}\n")
        sys.exit(0)
    if what == "auto":
        code = 0
        for kind in plan():
            code |= run_sec() if kind == "sec" else run_edition(kind, False)
        sys.exit(code)
    sys.exit(run_edition(what, force))
