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
REISSUE_TERMS = (
    "reissue",
    "repress",
    "remastered",
    "remaster",
    "compilation",
    "anthology",
    "greatest hits",
    "box set",
    "deluxe edition",
    "anniversary edition",
)

MB_HEADERS = {
    "User-Agent": f"TrumpetReleaseTracker/1.0 ( {GMAIL_ADDRESS} )"
}

DISCOGS_HEADERS = {
    "User-Agent": f"TrumpetReleaseTracker/1.0 ({GMAIL_ADDRESS})",
    "Authorization": f"Discogs token={DISCOGS_TOKEN}",
}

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
]

if os.path.exists(SEEN_FILE):
  with open(SEEN_FILE, "r") as f:
    seen = set(json.load(f))
else:
  seen = set()

now_utc = datetime.now(timezone.utc)
cutoff_dt = now_utc - timedelta(days=90)
cutoff_date = cutoff_dt.strftime("%Y-%m-%d")
current_year = now_utc.year
# Allow albums from current year or previous year if still within early window
min_original_year = cutoff_dt.year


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


def is_discogs_reissue(detail):
  # 1. Check format descriptions (e.g., Reissue, Repress, Remastered, Compilation)
  for fmt in detail.get("formats", []):
    for desc in fmt.get("descriptions", []):
      if any(term in desc.lower() for term in REISSUE_TERMS):
        return True

  # 2. Check release notes or title for obvious reissue/remaster phrasing
  title = detail.get("title", "").lower()
  if any(term in title for term in REISSUE_TERMS):
    return True

  # 3. Check Master Release original year (catches old albums reissued without tags)
  master_url = detail.get("master_url")
  if master_url:
    time.sleep(1.1)
    master = fetch_json(master_url, DISCOGS_HEADERS)
    if master:
      orig_year = master.get("year")
      if orig_year and int(orig_year) < min_original_year:
        return True

  return False


new_matches = []

# ==========================================
# 1. CHECK DISCOGS (ALL FORMATS, NO REISSUES)
# ==========================================
if DISCOGS_TOKEN:
  print("Checking Discogs (new music only, skipping reissues)...")
  checked_dg = 0
  skipped_reissues = 0

  for genre, style in DISCOGS_TARGETS:
    params = {
        "type": "release",
        "year": str(current_year),
        "genre": genre,
        "sort": "date_added",
        "sort_order": "desc",
        "per_page": "20",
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

      # Quick pre-filter on search result format list before fetching full details
      search_formats = " ".join(item.get("format", [])).lower()
      if any(term in search_formats for term in REISSUE_TERMS):
        seen.add(seen_key)
        skipped_reissues += 1
        continue

      time.sleep(1.1)
      detail_url = f"https://api.discogs.com/releases/{dg_id}"
      detail = fetch_json(detail_url, DISCOGS_HEADERS)
      if not detail:
        continue

      checked_dg += 1

      if is_discogs_reissue(detail):
        seen.add(seen_key)
        skipped_reissues += 1
        continue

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

  print(
      f"Checked {checked_dg} Discogs releases (skipped {skipped_reissues}"
      " reissues/compilations)."
  )
else:
  print("DISCOGS_TOKEN not set; skipping Discogs.")

# ==========================================
# 2. CHECK MUSICBRAINZ (ORIGINAL RELEASES ONLY)
# ==========================================
print("Checking MusicBrainz (original releases only)...")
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
  skipped_mb_reissues = 0
  for rel in mb_data.get("releases", []):
    seen_key = f"mb:{rel['id']}"
    if seen_key in seen:
      continue

    # Skip if the album's original release group date is older than our window
    rg = rel.get("release-group", {})
    sec_types = [t.lower() for t in rg.get("secondary-types", [])]
    if "compilation" in sec_types:
      seen.add(seen_key)
      skipped_mb_reissues += 1
      continue

    first_date = rg.get("first-release-date", "")
    if first_date and len(first_date) >= 4:
      try:
        if int(first_date[:4]) < min_original_year:
          seen.add(seen_key)
          skipped_mb_reissues += 1
          continue
      except ValueError:
        pass

    time.sleep(2.0)
    detail_url = (
        f"https://musicbrainz.org/ws/2/release/{rel['id']}"
        "?inc=recordings+artist-rels+release-groups&fmt=json"
    )
    detail = fetch_json(detail_url, MB_HEADERS)
    if not detail:
      continue

    # Double-check first-release-date from full detail payload
    detail_rg = detail.get("release-group", {})
    detail_first = detail_rg.get("first-release-date", "")
    if detail_first and len(detail_first) >= 4:
      try:
        if int(detail_first[:4]) < min_original_year:
          seen.add(seen_key)
          skipped_mb_reissues += 1
          continue
      except ValueError:
        pass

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
  print(
      f"Checked {checked_mb} MusicBrainz releases (skipped"
      f" {skipped_mb_reissues} reissues/compilations)."
  )
else:
  print("Skipping MusicBrainz this run (unavailable/rate-limited).")

# ==========================================
# 3. SEND DIGEST EMAIL
# ==========================================
if new_matches:
  subject = f"Trumpet Release Digest ({len(new_matches)} new release(s))"
  body = (
      "Here are the newly released albums (reissues filtered out) featuring"
      " trumpet, flugelhorn, cornet, or piccolo trumpet:\n\n"
      + "\n\n---\n\n".join(new_matches)
  )
  send_email(subject, body)
  print(f"Email sent with {len(new_matches)} new release(s).")
else:
  print("No new matches found this run; skipping email.")

with open(SEEN_FILE, "w") as f:
  json.dump(sorted(seen), f, indent=2)

print("Done.")
