from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import json
import os
import smtplib
import time
import urllib.error
import urllib.parse
import urllib.request

GMAIL_ADDRESS = os.environ["GMAIL_ADDRESS"]
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"]
SEEN_FILE = "seen.json"

# Include your email in User-Agent as MusicBrainz recommends
HEADERS = {
    "User-Agent": f"TrumpetReleaseTracker/1.0 ( {GMAIL_ADDRESS} )"
}

TARGET_INSTRUMENTS = ("trumpet", "flugelhorn", "cornet", "piccolo trumpet")

if os.path.exists(SEEN_FILE):
  with open(SEEN_FILE, "r") as f:
    seen = set(json.load(f))
else:
  seen = set()

cutoff_date = (datetime.now(timezone.utc) - timedelta(days=45)).strftime(
    "%Y-%m-%d"
)


def fetch_json(url, retries=5):
  req = urllib.request.Request(url, headers=HEADERS)
  for attempt in range(retries):
    try:
      with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
      if e.code in (429, 503) and attempt < retries - 1:
        wait = 5 * (attempt + 1)
        print(f"MusicBrainz busy (HTTP {e.code}), retrying in {wait}s...")
        time.sleep(wait)
      else:
        print(f"Request failed permanently (HTTP {e.code}) for {url}")
        return None
    except Exception as e:
      print(f"Network error ({e}) for {url}")
      return None
  return None


def send_email(subject, body):
  msg = EmailMessage()
  msg["Subject"] = subject
  msg["From"] = GMAIL_ADDRESS
  msg["To"] = GMAIL_ADDRESS
  msg.set_content(body)

  with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
    smtp.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
    smtp.send_message(msg)


# 1. Search MusicBrainz for recent releases
query = urllib.parse.quote(f"date:[{cutoff_date} TO *]")
search_url = (
    f"https://musicbrainz.org/ws/2/release/?query={query}&limit=50&fmt=json"
)
data = fetch_json(search_url)

if not data:
  print(
      "Could not reach MusicBrainz today (likely rate-limited on this IP)."
      " Will try again next scheduled run."
  )
  raise SystemExit(0)

releases = data.get("releases", [])
new_matches = []

for rel in releases:
  mbid = rel["id"]
  if mbid in seen:
    continue

  # Be extra polite to MusicBrainz servers
  time.sleep(2.0)

  # 2. Fetch full recording & musician credits for this release
  detail_url = f"https://musicbrainz.org/ws/2/release/{mbid}?inc=recordings+artist-rels&fmt=json"
  detail = fetch_json(detail_url)
  if not detail:
    continue

  # 3. Check release-level and track-level credits for target brass instruments
  found_credits = set()

  def check_relations(relations):
    for rel_item in relations:
      if rel_item.get("type") == "instrument":
        attrs = rel_item.get("attributes", [])
        if any(
            target in attr.lower()
            for attr in attrs
            for target in TARGET_INSTRUMENTS
        ):
          artist = rel_item.get("artist", {}).get("name")
          inst = ", ".join(attrs)
          if artist:
            found_credits.add(f"{artist} ({inst})")

  check_relations(detail.get("relations", []))
  for medium in detail.get("media", []):
    for track in medium.get("tracks", []):
      recording = track.get("recording", {})
      check_relations(recording.get("relations", []))

  if found_credits:
    title = rel.get("title", "Unknown Title")
    artist_credit = ", ".join(
        ac.get("name", "") for ac in rel.get("artist-credit", [])
    )
    release_date = rel.get("date", "Unknown date")
    players = ", ".join(sorted(found_credits))
    link = f"https://musicbrainz.org/release/{mbid}"

    new_matches.append(
        f"{artist_credit} — {title} ({release_date})\n"
        f"Credits: {players}\n"
        f"{link}"
    )

  seen.add(mbid)

# 4. Send one digest email if anything was found
if new_matches:
  subject = (
      f"Weekly Trumpet Release Digest ({len(new_matches)} new release(s))"
  )
  body = (
      "Here are the newly credited releases featuring trumpet, flugelhorn,"
      " cornet, or piccolo trumpet:\n\n"
      + "\n\n---\n\n".join(new_matches)
  )
  send_email(subject, body)
  print(f"Email sent with {len(new_matches)} new release(s).")
else:
  print("No new matches found this run; skipping email.")

with open(SEEN_FILE, "w") as f:
  json.dump(sorted(seen), f, indent=2)

print(f"Done. Checked {len(releases)} releases.")
