from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import json
import os
import smtplib
import time
import urllib.parse
import urllib.request
import urllib.error

GMAIL_ADDRESS = os.environ["GMAIL_ADDRESS"]
GMAIL_APP_PASSWORD = os.environ["GMAIL_APP_PASSWORD"]
SEEN_FILE = "seen.json"

HEADERS = {
    "User-Agent": (
        "TrumpetReleaseTracker/1.0"
        " (https://github.com/bergerontom/trumpet-tracker)"
    )
}

TARGET_INSTRUMENTS = ("trumpet", "flugelhorn", "cornet", "piccolo trumpet")

# Load already-notified release IDs
if os.path.exists(SEEN_FILE):
  with open(SEEN_FILE, "r") as f:
    seen = set(json.load(f))
else:
  seen = set()

# Look back 45 days to catch credits entered days/weeks after release
cutoff_date = (datetime.now(timezone.utc) - timedelta(days=45)).strftime(
    "%Y-%m-%d"
)


def fetch_json(url, retries=5):
  req = urllib.request.Request(url, headers=HEADERS)
  for attempt in range(retries):
    try:
      with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
      if e.code in (429, 503) and attempt < retries - 1:
        wait = 3 * (attempt + 1)
        print(f"MusicBrainz busy (HTTP {e.code}), retrying in {wait}s...")
        time.sleep(wait)
      else:
        raise


def send_email(subject, body):
  msg = EmailMessage()
  msg["Subject"] = subject
  msg["From"] = GMAIL_ADDRESS
  msg["To"] = GMAIL_ADDRESS
  msg.set_content(body)

  with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
    smtp.login(GMAIL_ADDRESS, GMAIL_APP_PASSWORD)
    smtp.send_message(msg)


# 1. Search MusicBrainz for recent releases (grabbing up to 100 releases)
query = urllib.parse.quote(f"date:[{cutoff_date} TO *]")
search_url = (
    f"https://musicbrainz.org/ws/2/release/?query={query}&limit=100&fmt=json"
)
releases = fetch_json(search_url).get("releases", [])

new_matches = []
for rel in releases:
  mbid = rel["id"]
  if mbid in seen:
    continue

  # Respect MusicBrainz 1 request/second rate limit
  time.sleep(1.1)

  # 2. Fetch full recording & musician credits for this release
  detail_url = f"https://musicbrainz.org/ws/2/release/{mbid}?inc=recordings+artist-rels&fmt=json"
  try:
    detail = fetch_json(detail_url)
  except Exception as e:
    print(f"Skipping {mbid}: {e}")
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
else:
  print("No new matches found this week; skipping email.")

with open(SEEN_FILE, "w") as f:
  json.dump(sorted(seen), f, indent=2)

print(f"Done. Found {len(new_matches)} new release(s).")
