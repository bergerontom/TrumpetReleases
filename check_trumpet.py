from datetime import datetime, timedelta, timezone
import json
import os
import time
import urllib.parse
import urllib.request

WEBHOOK_URL = os.environ["DISCORD_WEBHOOK_URL"]
SEEN_FILE = "seen.json"
HEADERS = {
    "User-Agent": "TrumpetReleaseTracker/1.0 (https://github.com/your-username/trumpet-tracker)"
}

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


def fetch_json(url):
  req = urllib.request.Request(url, headers=HEADERS)
  with urllib.request.urlopen(req, timeout=20) as resp:
    return json.loads(resp.read().decode("utf-8"))


def send_discord(msg):
  data = json.dumps({"content": msg}).encode("utf-8")
  req = urllib.request.Request(
      WEBHOOK_URL,
      data=data,
      headers={"Content-Type": "application/json"},
  )
  urllib.request.urlopen(req, timeout=10)


# 1. Search MusicBrainz for recent releases (default limit 25 per query)
query = urllib.parse.quote(f"date:[{cutoff_date} TO *]")
search_url = f"https://musicbrainz.org/ws/2/release/?query={query}&fmt=json"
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

  # 3. Check if any track has a credited trumpet player
  trumpet_players = set()
  for rel_item in detail.get("relations", []):
    if rel_item.get("type") == "instrument" and any(
        "trumpet" in attr.lower() for attr in rel_item.get("attributes", [])
    ):
      artist = rel_item.get("artist", {}).get("name")
      if artist:
        trumpet_players.add(artist)

  if trumpet_players:
    title = rel.get("title", "Unknown Title")
    artist_credit = ", ".join(
        ac.get("name", "") for ac in rel.get("artist-credit", [])
    )
    release_date = rel.get("date", "Unknown date")
    players = ", ".join(sorted(trumpet_players))
    link = f"https://musicbrainz.org/release/{mbid}"

    new_matches.append(
        f"🎺 **{artist_credit} — {title}** ({release_date})\n"
        f"Trumpet: {players}\n{link}"
    )

  seen.add(mbid)

# 4. Send Discord alerts and save updated seen.json
for alert in new_matches:
  send_discord(alert)
  time.sleep(0.5)

with open(SEEN_FILE, "w") as f:
  json.dump(sorted(seen), f, indent=2)

print(f"Done. Found {len(new_matches)} new release(s) with trumpet credits.")
