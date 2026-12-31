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
DISCOGS_TOKEN = os.environ.get("DISCOGS_TOKEN", "")
SEEN_FILE = "seen.json"

TARGET_INSTRUMENTS = ("trumpet", "flugelhorn", "cornet", "piccolo trumpet")

MB_HEADERS = {
    "User-Agent": f"TrumpetReleaseTracker/1.0 ( {GMAIL_ADDRESS} )"
}

DISCOGS_HEADERS = {
    "User-Agent": f"TrumpetReleaseTracker/1.0 ({GMAIL_ADDRESS})",
    "Authorization": f"Discogs token={DISCOGS_TOKEN}",
}

# Discogs (genre, style) buckets — empty string "" means any style inside that genre
DISCOGS_TARGETS = [
    ("Jazz", "Post Bop"),
    ("Jazz", "Hard Bop"),
    ("Jazz", "Big Band"),
    ("Jazz", "Latin Jazz"),
    ("Jazz", "Free Improvisation"),
    ("Jazz", "Contemporary Jazz"),
    ("Latin", "Salsa"),
    ("Latin", "Bossa Nova"),
    ("Classical", "Contemporary"),
    ("Classical", "Modern"),
    ("Classical", "Chamber Music"),
    ("Brass & Military", "Brass Band"),
    ("Stage & Screen", "Soundtrack"),
    ("Stage & Screen", "Score"),
    ("Funk / Soul", "Funk"),
    # Optional: uncomment the line below if you want Mariachi/Banda
    # ("Latin", "Mariachi"),
]

if os.path.exists(SEEN_FILE):
  with open(SEEN_FILE, "r") as f:
    seen = set(json.load(f))
else:
  seen = set()

cutoff_dt = datetime.now(timezone.utc) - timedelta(days=60)
cutoff_date = cutoff_dt.strftime("%Y-%m-%d")
current_year = datetime.now(timezone.utc).year


def fetch_json(url, headers, retries=5):
  req = urllib.request.Request(url, headers=headers)
  for attempt in range(retries):
    try:
      with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
      if e.code in (429, 503) and attempt < retries - 1:
        wait = 5 * (attempt + 1)
        print(f"API busy (HTTP {e.code}), retrying in {wait}s...")
        time.sleep(wait)
      else:
        print(f"Request failed (HTTP {e.code}) for {url}")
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


new_matches = []

# ==========================================
# 1. CHECK DISCOGS (BY TARGET GENRE/STYLE)
# ==========================================
if DISCOGS_TOKEN:
  print("Checking Discogs across target genres...")
  checked_dg = 0

  for genre, style in DISCOGS_TARGETS:
    params = {
        "type": "release",
        "year": str(current_year),
        "genre": genre,
        "sort": "date_added",
        "sort_order": "desc",
        "per_page": "20",  # Up to 20 newest per bucket (~300 max per run)
    }
    if style:
      params["style"] = style

    search_url = (
        "https://api.discogs.com/database/search?"
        + urllib.parse.urlencode(params)
    )
    dg_data = fetch_json(search_url, DISCOGS_HEADERS)
    if not dg_data:
      continue

    label = f"{genre} / {style}" if style else genre
    print(f"  Scanning Discogs: {label}")

    for item in dg_data.get("results", []):
      dg_id = item.get("id")
      if not dg_id:
        continue
      seen_key = f"dg:{dg_id}"
      if seen_key in seen:
        continue

      # Discogs allows ~60 requests/min with a token (~1.1s spacing)
      time.sleep(1.1)
      detail_url = f"https://api.discogs.com/releases/{dg_id}"
      detail = fetch_json(detail_url, DISCOGS_HEADERS)
      if not detail:
        continue

      checked_dg += 1
      found_credits = set()

      def check_discogs_artists(artists_list):
        for person in artists_list:
          role = person.get("role", "").lower()
          if any(target in role for target in TARGET_INSTRUMENTS):
            name = person.get("name", "Unknown Artist")
            found_credits.add(f"{name} ({person.get('role', '')})")

      check_discogs_artists(detail.get("extraartists", []))
      for track in detail.get("tracklist", []):
        check_discogs_artists(track.get("extraartists", []))

      if found_credits:
        title = detail.get("title", "Unknown Title")
        artists = ", ".join(
            a.get("name", "") for a in detail.get("artists", [])
        )
        release_date = detail.get("released", str(current_year))
        players = ", ".join(sorted(found_credits))
        link = detail.get("uri", f"https://www.discogs.com/release/{dg_id}")
        new_matches.append(
            f"[Discogs — {label}] {artists} — {title} ({release_date})\n"
            f"Credits: {players}\n"
            f"{link}"
        )

      seen.add(seen_key)

  print(f"Checked {checked_dg} new Discogs releases.")
else:
  print("DISCOGS_TOKEN not set; skipping Discogs.")

# ==========================================
# 2. CHECK MUSICBRAINZ (TAGGED RELEASES)
# ==========================================
print("Checking MusicBrainz...")
mb_raw_query = (
    f"date:[{cutoff_date} TO *] AND "
    "(tag:jazz OR tag:classical OR tag:funk OR tag:brass OR tag:soundtrack)"
)
mb_query = urllib.parse.quote(mb_raw_query)
mb_search_url = (
    f"https://musicbrainz.org/ws/2/release/?query={mb_query}&limit=50&fmt=json"
)
mb_data = fetch_json(mb_search_url, MB_HEADERS)

if mb_data:
  checked_mb = 0
  for rel in mb_data.get("releases", []):
    seen_key = f"mb:{rel['id']}"
    if seen_key in seen:
      continue

    time.sleep(2.0)
    detail_url = f"https://musicbrainz.org/ws/2/release/{rel['id']}?inc=recordings+artist-rels&fmt=json"
    detail = fetch_json(detail_url, MB_HEADERS)
    if not detail:
      continue

    checked_mb += 1
    found_credits = set()

    def check_mb_relations(relations):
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

    check_mb_relations(detail.get("relations", []))
    for medium in detail.get("media", []):
      for track in medium.get("tracks", []):
        check_mb_relations(track.get("recording", {}).get("relations", []))

    if found_credits:
      title = rel.get("title", "Unknown Title")
      artist_credit = ", ".join(
          ac.get("name", "") for ac in rel.get("artist-credit", [])
      )
      release_date = rel.get("date", "Unknown date")
      players = ", ".join(sorted(found_credits))
      link = f"https://musicbrainz.org/release/{rel['id']}"
      new_matches.append(
          f"[MusicBrainz] {artist_credit} — {title} ({release_date})\n"
          f"Credits: {players}\n"
          f"{link}"
      )

    seen.add(seen_key)
  print(f"Checked {checked_mb} new MusicBrainz releases.")
else:
  print("Skipping MusicBrainz this run (unavailable/rate-limited).")

# ==========================================
# 3. SEND DIGEST EMAIL
# ==========================================
if new_matches:
  subject = f"Trumpet Release Digest ({len(new_matches)} new release(s))"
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

print("Done.")
