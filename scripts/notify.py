"""Send the planner's reminders as push notifications, so they pop up even when the app is closed.

Runs every ten minutes in GitHub Actions (.github/workflows/notify.yml). For every device that
switched notifications on, it sends:
  * prayer points at each prayer session the planner has notifications on for (skipped once marked done),
  * the business and politics bulletins once they are published (data/news.json),
  * new SEC circulars (data/sec-circulars.json),
respecting the on/off choices on the planner's Notifications screens.

The planner keeps its data in Firebase. Each device saves its push address there as a record
with id "push-<device>". This script reads those records and the settings with a Firebase
service account, and remembers what it has already sent in pushState/<user> (a document the
app never reads).

Secrets (GitHub > Settings > Secrets and variables > Actions):
  FIREBASE_SERVICE_ACCOUNT  the JSON key of a Firebase service account for the planner's project
  VAPID_PRIVATE_KEY         the private half of the push key whose public half is built into the app
Without them the script says so and stops without failing.
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
NEWS = ROOT / "data" / "news.json"
SEC = ROOT / "data" / "sec-circulars.json"
SUBJECT = "https://ssadeeqib-arch.github.io"  # contact for the push services (must be a bare https origin or mailto:)
DEFAULT_TZ = "Africa/Lagos"
DEFAULT_TIMES = ["09:00", "16:30"]

PRAYER_LATE = timedelta(hours=3)  # same window the app uses when it is open
NEWS_LATE = timedelta(hours=12)
LOOK_AHEAD = timedelta(minutes=12)  # wait for anything due before the next run is likely to start
FIRST_RUN_GRACE = timedelta(hours=2)
KEEP_SENT = 300


def log(*a):
    print(*a, flush=True)


# ---------------------------------------------------------------- Firebase (REST)

class Store:
    def __init__(self, sa_json: str):
        from google.oauth2 import service_account
        from google.auth.transport.requests import AuthorizedSession

        info = json.loads(sa_json)
        creds = service_account.Credentials.from_service_account_info(info, scopes=["https://www.googleapis.com/auth/datastore"])
        self.http = AuthorizedSession(creds)
        self.base = f"https://firestore.googleapis.com/v1/projects/{info['project_id']}/databases/(default)/documents"

    def user_ids(self) -> list[str]:
        ids, token = [], None
        while True:
            params = {"showMissing": "true", "pageSize": 100, "mask.fieldPaths": "__none__"}
            if token:
                params["pageToken"] = token
            r = self.http.get(f"{self.base}/users", params=params, timeout=30)
            r.raise_for_status()
            body = r.json()
            ids += [d["name"].rsplit("/", 1)[1] for d in body.get("documents", [])]
            token = body.get("nextPageToken")
            if not token:
                return ids

    def records(self, uid: str) -> list[tuple[str, dict]]:
        """Every live record of the user, as (id, record)."""
        q = {"structuredQuery": {"from": [{"collectionId": "items"}],
                                 "where": {"fieldFilter": {"field": {"fieldPath": "k"}, "op": "EQUAL", "value": {"stringValue": "rec"}}}}}
        r = self.http.post(f"{self.base}/users/{uid}:runQuery", json=q, timeout=60)
        r.raise_for_status()
        out = []
        for row in r.json():
            doc = row.get("document")
            if not doc:
                continue
            f = doc.get("fields", {})
            if f.get("d", {}).get("booleanValue"):
                continue
            try:
                rec = json.loads(f.get("j", {}).get("stringValue", ""))
            except ValueError:
                continue
            if isinstance(rec, dict):
                out.append((doc["name"].rsplit("/", 1)[1], rec))
        return out

    def get_state(self, uid: str) -> dict | None:
        r = self.http.get(f"{self.base}/pushState/{uid}", timeout=30)
        if r.status_code == 404:
            return None
        r.raise_for_status()
        try:
            return json.loads(r.json()["fields"]["j"]["stringValue"])
        except (KeyError, ValueError):
            return None

    def put_state(self, uid: str, state: dict):
        body = {"fields": {"j": {"stringValue": json.dumps(state, separators=(",", ":"))},
                           "u": {"integerValue": str(int(time.time() * 1000))}}}
        r = self.http.patch(f"{self.base}/pushState/{uid}", json=body, timeout=30)
        r.raise_for_status()


# ---------------------------------------------------------------- what is due

def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def prefs_of(records: list[tuple[str, dict]]) -> dict:
    """The planner's settings: the first 'prefs' record by id, as the app picks it."""
    found = sorted((rid, r) for rid, r in records if r.get("kind") == "prefs")
    return found[0][1] if found else {}


def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TZ)
    except Exception:
        return ZoneInfo(DEFAULT_TZ)


def prayer_events(prefs: dict, tz: ZoneInfo, now: datetime) -> list[dict]:
    if not prefs.get("prayerNotify"):
        return []
    times = list(prefs.get("prayerTimes") or [])[:2]
    times += DEFAULT_TIMES[len(times):]
    on = list(prefs.get("prayerSlotsOn") or [])[:2]
    on += [True] * (2 - len(on))
    done = set(prefs.get("prayerDone") or [])
    local_now = now.astimezone(tz)
    out = []
    for day in (local_now.date() - timedelta(days=1), local_now.date()):
        for slot in (0, 1):
            if on[slot] is False:
                continue
            try:
                hh, mm = (int(x) for x in times[slot].split(":"))
            except ValueError:
                continue
            due = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
            key = f"{day.isoformat()}#{slot}"
            if key in done or now - due > PRAYER_LATE:
                continue
            out.append({
                "key": f"prayer:{key}", "due": due, "ttl": 3 * 3600, "urgency": "high",
                "msg": {"title": "Prayer points", "body": f"Your {times[slot]} prayer points are ready: three to bring before Allah.",
                        "tag": f"prayer-{slot}", "url": "./#prayer"},
            })
    return out


def news_events(prefs: dict, news: dict, now: datetime) -> list[dict]:
    alerts = prefs.get("newsAlerts") or {}
    out = []
    for ed in news.get("editions", []):
        kind = ed.get("kind")
        if alerts.get(kind) is False:
            continue
        try:
            due = datetime.fromisoformat(ed["publishAt"])
        except (KeyError, ValueError):
            continue
        if now - due > NEWS_LATE:
            continue
        top = ((ed.get("items") or [{}])[0] or {}).get("title", "")
        out.append({
            "key": f"news:{ed['id']}", "due": due, "ttl": 12 * 3600, "urgency": "normal",
            "msg": {"title": f"{ed.get('title', 'News')} is ready", "body": f"Top story: {top}" if top else "Tap to read or listen.",
                    "tag": f"news-{kind}", "url": "./#news"},
        })
    return out


def sec_event(prefs: dict, sec: dict, seen: set[str], now: datetime) -> dict | None:
    if (prefs.get("newsAlerts") or {}).get("sec") is False:
        return None
    week_ago = (now.astimezone(zone(DEFAULT_TZ)).date() - timedelta(days=7)).isoformat()
    fresh = [c for c in sec.get("items", []) if c.get("id") and c["id"] not in seen and c.get("date", "") >= week_ago]
    if not fresh:
        return None
    one = len(fresh) == 1
    return {
        "key": "sec:" + ",".join(c["id"] for c in fresh), "ids": [c["id"] for c in fresh], "due": now, "ttl": 24 * 3600, "urgency": "normal",
        "msg": {"title": "New SEC circular" if one else f"{len(fresh)} new SEC circulars",
                "body": fresh[0]["title"] if one else f"{fresh[0]['title']} and {len(fresh) - 1} more",
                "tag": "sec-new", "url": "./#sec"},
    }


# ---------------------------------------------------------------- sending

class Gone(Exception):
    """The browser no longer accepts pushes at this address."""


def send(sub: dict, msg: dict, ttl: int, urgency: str, vapid_key: str):
    from pywebpush import WebPushException, webpush

    info = {"endpoint": sub["endpoint"], "keys": {"p256dh": sub["p256dh"], "auth": sub["auth"]}}
    try:
        webpush(info, data=json.dumps(msg), vapid_private_key=vapid_key, vapid_claims={"sub": SUBJECT},
                ttl=ttl, headers={"Urgency": urgency}, timeout=20)
    except WebPushException as e:
        code = getattr(e.response, "status_code", None)
        if code in (404, 410):
            raise Gone() from e
        raise


def main() -> int:
    sa, vapid_key = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "").strip(), os.environ.get("VAPID_PRIVATE_KEY", "").strip()
    if not sa or not vapid_key:
        log("::notice::Push notifications are not set up yet: add the FIREBASE_SERVICE_ACCOUNT and VAPID_PRIVATE_KEY secrets.")
        return 0

    store = Store(sa)
    news = load_json(NEWS, {"editions": []})
    sec = load_json(SEC, {"items": []})
    start = datetime.now(timezone.utc)
    failures = 0

    for uid in store.user_ids():
        records = store.records(uid)
        prefs = prefs_of(records)
        subs = [r for _, r in records if r.get("kind") == "pushsub" and r.get("endpoint") and r.get("p256dh") and r.get("auth")]
        if not subs:
            continue
        state = store.get_state(uid) or {}
        devices = state.setdefault("devices", {})
        dirty = False

        def run_due(now: datetime) -> datetime | None:
            """Send everything due by now; return when the next thing within the look-ahead is due."""
            nonlocal dirty, failures
            upcoming = None
            for sub in subs:
                dev_id = sub.get("device") or sub["endpoint"][-24:]
                dev = devices.get(dev_id)
                if dev is None or dev.get("endpoint") != sub["endpoint"]:
                    # New device (or a new push address): don't replay what is already old.
                    dev = devices[dev_id] = {"endpoint": sub["endpoint"], "sent": [], "secSeen": [c.get("id") for c in sec.get("items", [])], "welcomed": False}
                    for ev in news_events(prefs, news, now):
                        if now - ev["due"] > FIRST_RUN_GRACE:
                            dev["sent"].append(ev["key"])
                    dirty = True
                if dev.get("gone"):
                    continue
                tz = zone(sub.get("tz"))
                sent = set(dev.get("sent", []))
                todo = []
                if not dev.get("welcomed"):
                    todo.append({"key": "welcome", "ttl": 24 * 3600, "urgency": "normal",
                                 "msg": {"title": "Notifications are on", "body": "Prayer points, news bulletins and SEC circulars will now reach you even when the planner is closed.",
                                         "tag": "push-welcome", "url": "./#home"}})
                for ev in prayer_events(prefs, tz, now) + news_events(prefs, news, now):
                    if ev["key"] in sent:
                        continue
                    if ev["due"] <= now:
                        todo.append(ev)
                    elif ev["due"] - now <= LOOK_AHEAD:
                        upcoming = ev["due"] if upcoming is None else min(upcoming, ev["due"])
                sev = sec_event(prefs, sec, set(dev.get("secSeen", [])), now)
                if sev:
                    todo.append(sev)
                for ev in todo:
                    try:
                        send(sub, ev["msg"], ev["ttl"], ev["urgency"], vapid_key)
                    except Gone:
                        log(f"{dev_id}: this device no longer accepts notifications; skipping it until it registers again.")
                        dev["gone"] = True
                        dirty = True
                        break
                    except Exception as e:  # keep going for the other devices; retried on the next run
                        failures += 1
                        log(f"{dev_id}: could not send {ev['key']}: {e}")
                        continue
                    log(f"{dev_id}: sent {ev['key']}")
                    if ev["key"] == "welcome":
                        dev["welcomed"] = True
                    elif ev["key"].startswith("sec:"):
                        dev["secSeen"] = (dev.get("secSeen", []) + ev["ids"])[-400:]
                    else:
                        dev["sent"] = (dev.get("sent", []) + [ev["key"]])[-KEEP_SENT:]
                    dirty = True
            return upcoming

        now = datetime.now(timezone.utc)
        nxt = run_due(now)
        while nxt is not None:
            wait = (nxt - datetime.now(timezone.utc)).total_seconds()
            if wait > 0:
                log(f"Waiting {int(wait)}s for the next reminder at {nxt.isoformat()}")
                time.sleep(wait + 1)
            nxt = run_due(datetime.now(timezone.utc))

        # Forget devices that no longer have a push record.
        live = {s.get("device") or s["endpoint"][-24:] for s in subs}
        for dev_id in list(devices):
            if dev_id not in live:
                del devices[dev_id]
                dirty = True
        if dirty:
            store.put_state(uid, state)

    log(f"Done in {int((datetime.now(timezone.utc) - start).total_seconds())}s.")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
