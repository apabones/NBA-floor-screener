"""
NBA game log fetcher for Termux, v4 (ESPN source, no pip installs).

NBA.com blocks requests from this phone, so this version pulls
every current player's game log from ESPN's public data instead.

Usage:
    python fetch_nba.py            # current season
    python fetch_nba.py 2025-26    # a specific season

On GitHub (or with --repo) it writes data/nba_gamelogs_<season>.csv and
data/latest.json for the hosted screener. On your phone it saves to Downloads.
"""

import csv
import re
import datetime
import json
import os
import sys
import time
import urllib.request

_args = [a for a in sys.argv[1:] if not a.startswith("--")]
_t = datetime.date.today()
_y = _t.year if _t.month >= 8 else _t.year - 1
SEASON = _args[0] if _args else f"{_y}-{str(_y + 1)[2:]}"
REPO_MODE = "--repo" in sys.argv or os.environ.get("GITHUB_ACTIONS") == "true"
ESPN_SEASON = int(SEASON[:4]) + 1          # ESPN labels 2025-26 as 2026
CHECK_PLAYER = "Buzelis"
PAUSE = 0.3
HEADERS = {"User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 "
                         "(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36"}

TEAMS_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams"
ROSTER_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/teams/{}/roster"
LOG_URL = ("https://site.web.api.espn.com/apis/common/v3/sports/basketball/nba/"
           "athletes/{}/gamelog?season={}")

FIELDS = ["PLAYER_ID", "PLAYER_NAME", "TEAM_ABBREVIATION", "POSITION", "GAME_ID", "GAME_DATE",
          "MATCHUP", "WL", "MIN", "FGM", "FGA", "FG3M", "FG3A", "FTM", "FTA",
          "REB", "AST", "STL", "BLK", "TOV", "PF", "PTS"]


def get(url, timeout=20):
    for attempt in (1, 2, 3):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode("utf-8"))
        except Exception as e:
            if attempt == 3:
                raise e
            time.sleep(2)


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return 0.0


def split_made(x):
    try:
        a, b = str(x).split("-")
        return int(a), int(b)
    except ValueError:
        return 0, 0


def downloads_folder():
    d = os.path.expanduser("~/storage/downloads")
    return d if os.path.isdir(d) else os.getcwd()


def get_players():
    data = get(TEAMS_URL)
    teams = [t["team"] for t in data["sports"][0]["leagues"][0]["teams"]]
    players = {}
    for t in teams:
        roster = get(ROSTER_URL.format(t["id"]))
        athletes = roster.get("athletes", [])
        if athletes and "items" in athletes[0]:            # grouped format
            athletes = [a for g in athletes for a in g["items"]]
        for a in athletes:
            players[a["id"]] = (a.get("fullName") or a.get("displayName", ""),
                                t.get("abbreviation", ""),
                                (a.get("position") or {}).get("abbreviation", ""))
        time.sleep(PAUSE)
    return players


def local_date(iso):
    """ESPN gives UTC times; a 10:30 PM Eastern tip is already the next day in UTC.
    Shifting back 6 hours gives the US calendar date for every NBA tip time."""
    try:
        t = datetime.datetime.strptime(iso[:16], "%Y-%m-%dT%H:%M")
        return (t - datetime.timedelta(hours=6)).date().isoformat()
    except Exception:
        return iso[:10]


PROP_MARKETS = {"player_points": "PTS", "player_rebounds": "REB", "player_assists": "AST", "player_threes": "FG3M",
                "player_threes_attempted": "FG3A", "player_points_rebounds_assists": "PRA", "player_points_rebounds": "PR",
                "player_points_assists": "PA", "player_rebounds_assists": "RA"}


def implied(a):
    a = float(a)
    return 100 / (a + 100) if a > 0 else -a / (-a + 100)


def fetch_props(out_dir):
    """Tonight's player prop prices from PropLine (Novig, DraftKings, FanDuel). Needs the PROPLINE_KEY secret."""
    key = os.environ.get("PROPLINE_KEY")
    if not key:
        return 0
    from propline import PropLine
    client = PropLine(key)
    now = datetime.datetime.now(datetime.timezone.utc)
    evs = client.get_events("basketball_nba")
    evs = evs.get("data", evs) if isinstance(evs, dict) else evs
    rows = []
    for e in evs or []:
        try:
            t = datetime.datetime.fromisoformat(str(e.get("commence_time")).replace("Z", "+00:00"))
        except Exception:
            continue
        if not (now - datetime.timedelta(hours=2) <= t <= now + datetime.timedelta(hours=30)):
            continue
        odds = client.get_odds("basketball_nba", event_id=e["id"], markets=list(PROP_MARKETS), bookmakers=["novig", "draftkings", "fanduel"])
        games = odds.get("data", odds) if isinstance(odds, dict) else odds
        for g in (games if isinstance(games, list) else [games]):
            for b in g.get("bookmakers", []):
                for m in b.get("markets", []):
                    stat = PROP_MARKETS.get(m.get("key"))
                    if not stat:
                        continue
                    outs = m.get("outcomes", [])
                    for o in outs:
                        price, player, name = o.get("price"), o.get("description") or "", str(o.get("name", ""))
                        if price is None or not player:
                            continue
                        if name in ("Over", "Under"):
                            if o.get("point") is None:
                                continue
                            at_least = int(float(o["point"]) + 0.5)          # over 2.5 = 3 or more
                            if name == "Under":
                                continue
                            under = next((u for u in outs if u.get("name") == "Under" and u.get("description") == player
                                          and u.get("point") == o.get("point")), None)
                            p = implied(price)
                            fair = p / (p + implied(under["price"])) if under and under.get("price") is not None else None
                        else:
                            mt = re.match(r"\s*(\d+)\+", name)             # DraftKings ladders like '25+ Points'
                            if not mt:
                                continue
                            at_least, p, fair = int(mt.group(1)), implied(price), None
                        rows.append({"player": player, "stat": stat, "at_least": at_least, "book": b.get("key"),
                                     "price": price, "prob": round(p, 3), "fair": None if fair is None else round(fair, 3),
                                     "liquidity": o.get("liquidity"), "game": f"{g.get('away_team', '')} at {g.get('home_team', '')}"})
    with open(os.path.join(out_dir, "props.json"), "w") as f:
        json.dump({"updated": now.isoformat(timespec="seconds"), "props": rows}, f, separators=(",", ":"))
    return len(rows)


TEAM_ABBR = {"Hawks": "ATL", "Celtics": "BOS", "Nets": "BKN", "Hornets": "CHA", "Bulls": "CHI", "Cavaliers": "CLE",
             "Mavericks": "DAL", "Nuggets": "DEN", "Pistons": "DET", "Warriors": "GS", "Rockets": "HOU", "Pacers": "IND",
             "Clippers": "LAC", "Lakers": "LAL", "Grizzlies": "MEM", "Heat": "MIA", "Bucks": "MIL", "Timberwolves": "MIN",
             "Pelicans": "NO", "Knicks": "NY", "Thunder": "OKC", "Magic": "ORL", "76ers": "PHI", "Suns": "PHX",
             "Blazers": "POR", "Kings": "SAC", "Spurs": "SA", "Raptors": "TOR", "Jazz": "UTAH", "Wizards": "WSH"}


def fetch_spreads(out_dir):
    """Tonight's point spreads from PropLine, one bulk request. Saved per team in ESPN abbreviations:
    {"SA": -11.5, "NO": 11.5} means San Antonio is an 11.5-point favorite."""
    key = os.environ.get("PROPLINE_KEY")
    if not key:
        return 0
    from propline import PropLine
    now = datetime.datetime.now(datetime.timezone.utc)
    evs = PropLine(key).get_odds("basketball_nba", markets=["spreads"], bookmakers=["novig", "draftkings", "fanduel"])
    evs = evs.get("data", evs) if isinstance(evs, dict) else evs
    spreads = {}
    for e in evs or []:
        try:
            t = datetime.datetime.fromisoformat(str(e.get("commence_time")).replace("Z", "+00:00"))
        except Exception:
            continue
        if not (now - datetime.timedelta(hours=2) <= t <= now + datetime.timedelta(hours=30)):
            continue
        books = {b.get("key"): b for b in e.get("bookmakers", [])}
        for bk in ("novig", "draftkings", "fanduel"):   # first book that has a spread wins
            m = next((m for m in books.get(bk, {}).get("markets", []) if m.get("key") == "spreads"), None)
            outs = [o for o in (m or {}).get("outcomes", []) if o.get("point") is not None]
            if len(outs) == 2:
                for o in outs:
                    ab = TEAM_ABBR.get(str(o.get("name", "")).split()[-1])
                    if ab:
                        spreads[ab] = float(o["point"])
                break
    with open(os.path.join(out_dir, "spreads.json"), "w") as f:
        json.dump({"updated": now.isoformat(timespec="seconds"), "spreads": spreads}, f, separators=(",", ":"))
    return len(spreads) // 2


SHOOT_DIRS = ["very_tight", "tight", "open", "wide_open"]          # closest defender 0-2, 2-4, 4-6, 6+ feet
NBA_ABBR = {"GSW": "GS", "NYK": "NY", "NOP": "NO", "SAS": "SA", "UTA": "UTAH", "WAS": "WSH"}


def get_text(url, timeout=30):
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8")


MIRROR = "https://github.com/gabriel1200/site_Data.git"


def parse_mirror(read):
    """Season totals from the mirror's files. read(path) returns a file's text.
    Players: [very tight, tight, open, wide open, games, catch-and-shoot 3PA, pull-up 3PA,
              passes received, tracked minutes, tracked games]. Defenses: [very tight, tight, open, wide open, games]."""
    players, teams = {}, {}
    for i, d in enumerate(SHOOT_DIRS):
        for kind, store, key in (("player_shooting", players, "PLAYER"), ("opp_shooting", teams, "TEAM")):
            for r in csv.DictReader(read(f"{kind}/{d}.csv").splitlines()):
                k = r[key] if kind == "player_shooting" else NBA_ABBR.get(r[key], r[key])
                v = store.setdefault(k, [0.0] * (10 if kind == "player_shooting" else 5))
                v[i] += num(r.get("3PA"))
                v[4] = max(v[4], num(r.get("GP")))
    for col, f in ((5, "cs.csv"), (6, "pullup.csv")):   # how he gets his threes: off a pass or off the dribble
        for r in csv.DictReader(read("player_tracking/" + f).splitlines()):
            players.setdefault(r["PLAYER"], [0.0] * 10)[col] += num(r.get("3PA"))
    for r in csv.DictReader(read("player_tracking/passing.csv").splitlines()):   # how often teammates find him
        v = players.setdefault(r["PLAYER"], [0.0] * 10)
        v[7] += num(r.get("PassesReceived"))
        v[8] += num(r.get("MIN"))
        v[9] += num(r.get("GP"))
    return players, teams


def fetch_open_shooting(out_dir, window_days=14):
    """Tracking numbers (closest defender, catch-and-shoot, passes received) for players and defenses.
    NBA.com blocks cloud servers, so this reads github.com/gabriel1200/site_Data, a hobby project that
    pulls NBA.com's tracking pages once a day. Its git history also gives the season totals from about
    two weeks ago, so the page can show the last two weeks and spot players whose role is fading."""
    import subprocess, tempfile
    now = datetime.datetime.now(datetime.timezone.utc)
    recent, source_updated, window_from = {}, None, None
    try:
        tmp = tempfile.mkdtemp()
        since = (now - datetime.timedelta(days=window_days + 10)).date().isoformat()
        subprocess.run(["git", "clone", "-q", "--filter=blob:none", "--no-checkout", f"--shallow-since={since}", MIRROR, tmp],
                       check=True, timeout=240)
        log = subprocess.run(["git", "-C", tmp, "log", "--format=%H %cI"], capture_output=True, text=True, check=True).stdout.split("\n")
        commits = [(l.split()[0], datetime.datetime.fromisoformat(l.split()[1])) for l in log if l.strip()]
        head_sha, source_updated = commits[0][0], commits[0][1]

        def reader(sha):
            return lambda path: subprocess.run(["git", "-C", tmp, "show", f"{sha}:{ESPN_SEASON}/{path}"],
                                               capture_output=True, text=True, check=True).stdout
        players, teams = parse_mirror(reader(head_sha))
        old = next(((sha, t) for sha, t in commits if t <= source_updated - datetime.timedelta(days=window_days)), None)
        if old:
            old_players, _ = parse_mirror(reader(old[0]))
            window_from = old[1].isoformat()
            for n, v in players.items():   # last two weeks = today's season totals minus the totals back then
                o = old_players.get(n, [0.0] * 10)
                recent[n] = [round(a - b, 1) for a, b in zip(v, o)]
    except Exception as e:
        print(f"  Mirror history unavailable ({e}); using today's files only")
        base = f"https://raw.githubusercontent.com/gabriel1200/site_Data/master/{ESPN_SEASON}/"
        players, teams = parse_mirror(lambda path: get_text(base + path))
    if len(teams) < 25 or len(players) < 200:
        raise ValueError(f"only {len(teams)} teams and {len(players)} players, keeping yesterday's file")
    with open(os.path.join(out_dir, "shooting.json"), "w") as f:
        json.dump({"updated": now.isoformat(timespec="seconds"),
                   "source": "NBA.com tracking via github.com/gabriel1200/site_Data",
                   "source_updated": source_updated.isoformat() if source_updated else None,
                   "window_from": window_from, "players": players, "teams": teams, "recent": recent},
                  f, separators=(",", ":"))
    return len(players)


def probe_nba_stats():
    """One quick request to NBA.com's stats API, only to log whether GitHub's servers can reach it."""
    url = ("https://stats.nba.com/stats/leaguedashptstats?LeagueID=00&PerMode=Totals&PlayerOrTeam=Player"
           f"&PtMeasureType=Possessions&Season={SEASON}&SeasonType=Regular%20Season&LastNGames=0&Month=0"
           "&OpponentTeamID=0&PORound=0&TeamID=0")
    h = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:72.0) Gecko/20100101 Firefox/72.0",
         "Accept": "application/json, text/plain, */*", "Referer": "https://stats.nba.com/", "Origin": "https://www.nba.com"}
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=15) as r:
        return r.status


def fetch_injuries(out_dir):
    """NBA injury report from PropLine (ESPN plus the NBA's official designations). One request."""
    key = os.environ.get("PROPLINE_KEY")
    if not key:
        return 0
    from propline import PropLine
    r = PropLine(key).get_injuries("basketball_nba")
    keep = ("player_name", "team_abbr", "status", "status_code", "official_status", "official_game_at",
            "expected_return", "status_since", "injury_type", "detail")
    rows = [{k: p.get(k) for k in keep} for p in (r or {}).get("players", [])]
    with open(os.path.join(out_dir, "injuries.json"), "w") as f:
        json.dump({"updated": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"), "players": rows},
                  f, separators=(",", ":"))
    return len(rows)


def parse_log(pid, name, data, roster_team="", pos=""):
    labels = data.get("labels", [])
    meta = data.get("events", {})
    rows = []
    for st in data.get("seasonTypes", []):
        if "regular" not in st.get("displayName", "").lower():
            continue
        for cat in st.get("categories", []):
            for ev in cat.get("events", []):
                stats = dict(zip(labels, ev.get("stats", [])))
                if not num(stats.get("MIN")):
                    continue  # did not play
                m = meta.get(str(ev.get("eventId")), {})
                fgm, fga = split_made(stats.get("FG"))
                tpm, tpa = split_made(stats.get("3PT"))
                ftm, fta = split_made(stats.get("FT"))
                opp = (m.get("opponent") or {}).get("abbreviation", "")
                team = (m.get("team") or {}).get("abbreviation", "") or roster_team
                rows.append({
                    "PLAYER_ID": pid, "PLAYER_NAME": name,
                    "TEAM_ABBREVIATION": team, "POSITION": pos, "GAME_ID": ev.get("eventId"),
                    "GAME_DATE": local_date(m.get("gameDate") or ""),
                    "MATCHUP": f"{team} {m.get('atVs', '')} {opp}".strip(),
                    "WL": m.get("gameResult", ""),
                    "MIN": num(stats.get("MIN")), "FGM": fgm, "FGA": fga,
                    "FG3M": tpm, "FG3A": tpa, "FTM": ftm, "FTA": fta,
                    "REB": num(stats.get("REB")), "AST": num(stats.get("AST")),
                    "STL": num(stats.get("STL")), "BLK": num(stats.get("BLK")),
                    "TOV": num(stats.get("TO")), "PF": num(stats.get("PF")),
                    "PTS": num(stats.get("PTS")),
                })
    return rows


def main():
    if "--injuries-only" in sys.argv:   # light pre-tip run: just the injury report, one PropLine request
        out_dir = "data" if REPO_MODE else downloads_folder()
        os.makedirs(out_dir, exist_ok=True)
        try:
            print(f"Injury report: {fetch_injuries(out_dir)} players")
        except Exception as e:
            print(f"Injury report failed: {e}")
        return
    print("Testing ESPN connection...")
    try:
        players = get_players()
    except Exception as e:
        sys.exit(f"  Failed: {e}\nESPN didn't respond either. Send Claude this message.")
    print(f"  Connected. Found {len(players)} players on current rosters.")
    print(f"Pulling {SEASON} game logs (takes a few minutes)...")

    all_rows, debug_saved = [], False
    for i, (pid, (name, rteam, pos)) in enumerate(players.items(), 1):
        try:
            data = get(LOG_URL.format(pid, ESPN_SEASON))
            rows = parse_log(pid, name, data, rteam, pos)
            all_rows.extend(rows)
            if not debug_saved and not rows and data.get("seasonTypes"):
                # Save one raw sample in case ESPN's format differs from expected
                with open(os.path.join(downloads_folder(), "espn_debug.json"), "w") as f:
                    json.dump(data, f)
                debug_saved = True
        except Exception:
            pass  # rookies or players with no games
        if i % 50 == 0:
            print(f"  {i}/{len(players)} players done, {len(all_rows)} games so far")
        time.sleep(PAUSE)

    if not all_rows:
        sys.exit("No game rows parsed. If espn_debug.json is in Downloads, "
                 "tell Claude and it can fix the parser.")

    out_dir = "data" if REPO_MODE else downloads_folder()
    os.makedirs(out_dir, exist_ok=True)
    fname = f"nba_gamelogs_{SEASON}.csv"
    path = os.path.join(out_dir, fname)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(all_rows)

    print(f"\nSaved {len(all_rows)} game rows for "
          f"{len({r['PLAYER_ID'] for r in all_rows})} players")
    print(f"File: {path}")
    if REPO_MODE:
        try:   # tonight's matchups, so the screener can show each player's opponent defense
            day = (datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None) - datetime.timedelta(hours=8)).strftime("%Y%m%d")
            sb = get(f"https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard?dates={day}")
            games = []
            for ev in (sb or {}).get("events", []):
                tm = {c["homeAway"]: c["team"].get("abbreviation", "") for c in ev["competitions"][0]["competitors"]}
                games.append({"home": tm.get("home", ""), "away": tm.get("away", ""), "start": ev.get("date")})
            with open(os.path.join(out_dir, "today.json"), "w") as f:
                json.dump({"date": day, "games": games}, f)
            print(f"Tonight: {len(games)} games")
        except Exception as e:
            print(f"Couldn't load tonight's games: {e}")
        try:
            n = fetch_props(out_dir)
            print(f"Props: {n} prices saved")
        except Exception as e:
            print(f"Couldn't load prop prices: {e}")
        try:   # a failure here never stops the daily data
            n = fetch_open_shooting(out_dir)
            print(f"Open-shot data: {n} players")
        except Exception as e:
            print(f"Couldn't load open-shot data: {e}")
        try:
            print(f"NBA.com stats API reachable from here: status {probe_nba_stats()}")
        except Exception as e:
            print(f"NBA.com stats API not reachable from here: {e}")
        try:   # a failure here never stops the daily data
            n = fetch_spreads(out_dir)
            print(f"Spreads: {n} games")
        except Exception as e:
            print(f"Couldn't load spreads: {e}")
        try:   # a failure here never stops the daily data
            n = fetch_injuries(out_dir)
            print(f"Injuries: {n} players listed")
        except Exception as e:
            print(f"Couldn't load injuries: {e}")
        with open(os.path.join(out_dir, "latest.json"), "w") as f:
            json.dump({"file": fname, "season": SEASON, "rows": len(all_rows),
                       "updated": datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None).isoformat() + "Z"}, f)

    pts = [r["PTS"] for r in all_rows if CHECK_PLAYER.lower() in r["PLAYER_NAME"].lower()]
    if pts:
        g = len(pts)
        for line in (10, 15, 20):
            hits = sum(1 for p in pts if p >= line)
            print(f"{CHECK_PLAYER}: {line}+ pts in {hits}/{g} games ({hits / g:.0%})")
        print(f"{CHECK_PLAYER}: under 8 pts in {sum(1 for p in pts if p < 8)} games")


if __name__ == "__main__":
    main()
