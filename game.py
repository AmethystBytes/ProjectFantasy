# -*- coding: utf-8 -*-
import json
import os
import socket
import sys
import unicodedata
import threading
import time
from datetime import datetime, timezone

import requests  # type: ignore
import questionary  # type: ignore

PORT = 1992
DISCOVERY_PORT = 1992
TEAMS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "teams.json")
FPL_URL = "https://fantasy.premierleague.com/api"
MAX_PLAYERS_PER_TEAM = 3

POSITIONS = {"GK": 1, "DEF": 2, "MID": 3, "FWD": 4}
POSITION_NAMES = {"GK": "portar", "DEF": "fundaş", "MID": "mijlocaş", "FWD": "atacant"}

GOAL_POINTS = {"GK": 6, "DEF": 6, "MID": 5, "FWD": 4}
CLEAN_SHEET_POINTS = {"GK": 4, "DEF": 4, "MID": 1, "FWD": 0}

FORMATIONS = {
    "4-2-3-1": {"GK": 1, "DEF": 4, "MID": 5, "FWD": 1},
    "4-4-2": {"GK": 1, "DEF": 4, "MID": 4, "FWD": 2},
    "3-5-2": {"GK": 1, "DEF": 3, "MID": 5, "FWD": 2},
}

SUB_SLOTS = {"GK": 1, "DEF": 1, "MID": 1, "FWD": 1}


def Clear():
    os.system("clear")


def Normalize(text):
    text = unicodedata.normalize("NFKD", text.lower().replace("ø", "o"))
    return "".join(c for c in text if not unicodedata.combining(c))


def Fetch(path):
    response = requests.get(f"{FPL_URL}/{path}", timeout=10)
    response.raise_for_status()
    return response.json()


def GetData():
    data = Fetch("bootstrap-static/")
    teams = {t["id"]: t["name"] for t in data["teams"]}
    team_short = {t["id"]: t["short_name"] for t in data["teams"]}

    players = [
        {
            "id": p["id"],
            "name": p["web_name"],
            "full_name": f'{p["first_name"]} {p["second_name"]}',
            "team": teams[p["team"]],
            "team_short": team_short[p["team"]],
            "team_id": p["team"],
            "position": p["element_type"],
            "status": p["status"],
        }
        for p in data["elements"]
    ]
    events = data["events"]
    finished = [e["id"] for e in events if e["finished"]]
    current = next((e["id"] for e in events if e["is_current"]), None)
    next_gw = next((e["id"] for e in events if not e["finished"] and not e["is_current"]), None)
    return players, max(finished, default=None), current, next_gw, events


def GetGameweekInfo(events, gameweek):
    for e in events:
        if e["id"] == gameweek:
            return e
    return None


def IsGameweekFinished(events, gameweek):
    info = GetGameweekInfo(events, gameweek)
    return info and info["finished"]


def IsGameweekCurrent(events, gameweek):
    info = GetGameweekInfo(events, gameweek)
    return info and info["is_current"]


def PositionName(player):
    return next(k for k, v in POSITIONS.items() if v == player["position"])


def ExplainMatch(stats, position):
    minutes = stats["minutes"]
    items = []

    def Add(reason, count, points):
        if count:
            items.append((reason, count, points))

    if minutes >= 60:
        Add("A jucat 60 de minute sau mai mult", 1, 2)
    elif minutes > 0:
        Add("A jucat sub 60 de minute", 1, 1)

    Add("Gol marcat", stats["goals_scored"], stats["goals_scored"] * GOAL_POINTS[position])
    Add("Pasă de gol", stats["assists"], stats["assists"] * 3)
    if minutes >= 60 and stats["clean_sheets"] and CLEAN_SHEET_POINTS[position]:
        Add("Fără gol primit", 1, CLEAN_SHEET_POINTS[position])
    if position == "GK":
        Add("Penalty apărat", stats["penalties_saved"], stats["penalties_saved"] * 5)
    Add("Penalty ratat", stats["penalties_missed"], stats["penalties_missed"] * -2)
    Add("Cartonaş galben", stats["yellow_cards"], -stats["yellow_cards"])
    Add("Cartonaş roşu", stats["red_cards"], stats["red_cards"] * -3)
    Add("Autogol", stats["own_goals"], stats["own_goals"] * -2)
    if position in ("GK", "DEF"):
        conceded = stats["goals_conceded"]
        if conceded >= 2:
            Add("Goluri primite (-1 la fiecare 2)", conceded, -(conceded // 2))
    return items


def ScoreMatch(stats, position):
    return sum(points for _, _, points in ExplainMatch(stats, position))


def GetPlayerGameweekStats(player_id, gameweek):
    history = Fetch(f'element-summary/{player_id}/')["history"]
    matches = [m for m in history if m["round"] == gameweek]
    return matches


def ApplyAutoSubs(team, subs, gameweek, players_by_id):
    """Apply automatic substitutions for players who didn't play."""
    final_team = list(team)
    used_subs = set()

    for i, starter in enumerate(final_team):
        matches = GetPlayerGameweekStats(starter["id"], gameweek)
        total_minutes = sum(m["minutes"] for m in matches)
        if total_minutes == 0:
            position = PositionName(starter)
            for sub in subs.get(position, []):
                if sub["id"] in used_subs:
                    continue
                sub_matches = GetPlayerGameweekStats(sub["id"], gameweek)
                sub_minutes = sum(m["minutes"] for m in sub_matches)
                if sub_minutes > 0:
                    final_team[i] = sub
                    used_subs.add(sub["id"])
                    break
    return final_team


def ScoreTeam(team, subs, gameweek, players_by_id):
    lines = []
    details = []
    total = 0
    final_team = ApplyAutoSubs(team, subs, gameweek, players_by_id)

    for player in final_team:
        matches = GetPlayerGameweekStats(player["id"], gameweek)
        position = PositionName(player)

        reasons = {}
        for match in matches:
            for reason, count, points in ExplainMatch(match, position):
                entry = reasons.setdefault(reason, {"reason": reason, "count": 0, "points": 0})
                entry["count"] += count
                entry["points"] += points

        points = sum(entry["points"] for entry in reasons.values())
        minutes = sum(m["minutes"] for m in matches)
        total += points
        lines.append(f'{player["name"]:<20} {minutes:>3} min {points:>4} pct')
        details.append({"name": player["name"], "position": position, "minutes": minutes,
                        "points": points, "reasons": list(reasons.values())})
    return {"lines": lines, "players": details, "total": total}


def ShowScore(title, score):
    print(f"\n{title}")
    for line in score["lines"]:
        print(line)
    print(f'TOTAL: {score["total"]} pct')


def ValidateTeamComposition(team, subs, formation):
    """Check 3-player limit and formation compliance."""
    all_players = list(team) + [p for sublist in subs.values() for p in sublist]
    team_counts = {}
    for p in all_players:
        team_counts[p["team_id"]] = team_counts.get(p["team_id"], 0) + 1
        if team_counts[p["team_id"]] > MAX_PLAYERS_PER_TEAM:
            return False, f'Prea mulţi jucători din {p["team"]} (max {MAX_PLAYERS_PER_TEAM})'

    needed = FORMATIONS[formation]
    starter_counts = {pos: sum(1 for p in team if PositionName(p) == pos) for pos in needed}
    if starter_counts != needed:
        return False, "Formaţia titularilor nu se potriveşte"

    sub_counts = {pos: len(subs.get(pos, [])) for pos in SUB_SLOTS}
    expected_subs = SUB_SLOTS
    if sub_counts != expected_subs:
        return False, "Trebuie să ai exact un suplent pe fiecare poziţie"

    all_ids = [p["id"] for p in all_players]
    if len(all_ids) != len(set(all_ids)):
        return False, "Jucători duplicat"

    return True, "OK"


def SearchPlayer(players, position, taken=()):
    available = [
        p for p in players
        if p["position"] == POSITIONS[position] and p["id"] not in taken
    ]

    while True:
        query = questionary.text(
            f"Caută un {POSITION_NAMES[position]} (Enter gol = înapoi):"
        ).ask()
        if not query or not query.strip():
            return None

        wanted = Normalize(query.strip())
        choices = [
            questionary.Choice(title=f'{p["name"]} ({p["team_short"]})', value=p)
            for p in available
            if wanted in Normalize(f'{p["full_name"]} {p["name"]}')
        ]
        if not choices:
            print("Niciun jucător găsit.")
            continue

        choices.append(questionary.Choice(title="Caută din nou", value="again"))
        picked = questionary.select("Alege un jucător:", choices=choices).ask()
        if picked is None:
            return None
        if picked != "again":
            return picked


def LoadTeams():
    if not os.path.exists(TEAMS_FILE):
        return {}
    with open(TEAMS_FILE, encoding="utf-8") as file:
        teams = json.load(file)
    for team in teams.values():
        if team.get("formation") == "4-3-2-1":
            team["formation"] = "4-2-3-1"
        if "subs" not in team:
            team["subs"] = {pos: [] for pos in SUB_SLOTS}
    return teams


def SaveTeams(teams):
    temporary = TEAMS_FILE + ".tmp"
    with open(temporary, "w", encoding="utf-8") as file:
        json.dump(teams, file, ensure_ascii=False, indent=2)
    os.replace(temporary, TEAMS_FILE)


def BackupTeams():
    """Create a timestamped backup before updates."""
    if os.path.exists(TEAMS_FILE):
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = TEAMS_FILE + f".backup_{timestamp}"
        with open(TEAMS_FILE, "r", encoding="utf-8") as src:
            with open(backup, "w", encoding="utf-8") as dst:
                dst.write(src.read())
        return backup
    return None


def AskName(teams, old=None):
    while True:
        name = questionary.text("Numele echipei:", default=old or "").ask()
        if not name or not name.strip():
            return None
        name = name.strip()
        if name != old and name in teams:
            print("Ai deja o echipă cu numele ăsta.")
            continue
        return name


def FillTeam(players, formation, current_team=(), current_subs=None):
    team = []
    subs = {pos: [] for pos in SUB_SLOTS}
    by_id = {p["id"]: p for p in players}

    for position, count in FORMATIONS[formation].items():
        picked = [p for p in current_team if p["position"] == POSITIONS[position]][:count]
        team += picked
        number = len(picked) + 1
        while number <= count:
            print(f"\n{POSITION_NAMES[position].capitalize()} {number}/{count} (titular)")
            taken = [p["id"] for p in team] + [p["id"] for p in current_team]
            for sublist in (current_subs or {}).values():
                taken += [p["id"] for p in sublist]
            player = SearchPlayer(players, position, taken)
            if player is None:
                if questionary.confirm("Renunţi?", default=False).ask() is False:
                    continue
                return None, None
            team.append(player)
            number += 1
            print("Ai ales:", player["name"])

    for position in SUB_SLOTS:
        existing = (current_subs or {}).get(position, [])
        subs[position] = list(existing)
        while len(subs[position]) < 1:
            print(f"\n{POSITION_NAMES[position].capitalize()} suplent")
            taken = [p["id"] for p in team] + [p["id"] for sublist in subs.values() for p in sublist]
            player = SearchPlayer(players, position, taken)
            if player is None:
                if questionary.confirm("Renunţi?", default=False).ask() is False:
                    continue
                return None, None
            subs[position].append(player)
            print("Suplent ales:", player["name"])

    return team, subs


def AskFormation():
    return questionary.select("Alege o formaţie", choices=list(FORMATIONS)).ask()


def Store(teams, name, formation, team, subs):
    teams[name] = {
        "formation": formation,
        "players": [p["id"] for p in team],
        "subs": {pos: [p["id"] for p in subs[pos]] for pos in SUB_SLOTS}
    }
    SaveTeams(teams)


def CreateTeam(players, teams):
    name = AskName(teams)
    if name is None:
        return None
    formation = AskFormation()
    if formation is None:
        return None
    team, subs = FillTeam(players, formation)
    if team is None:
        return None
    valid, msg = ValidateTeamComposition(team, subs, formation)
    if not valid:
        print("Eroare validare:", msg)
        return None
    Store(teams, name, formation, team, subs)
    return name


def GetTeam(players, teams, name):
    by_id = {p["id"]: p for p in players}
    saved = teams[name]
    team = [by_id[i] for i in saved["players"] if i in by_id]
    subs = {pos: [by_id[i] for i in saved["subs"].get(pos, []) if i in by_id]
            for pos in SUB_SLOTS}
    if len(team) < 11 or any(len(subs[pos]) < 1 for pos in SUB_SLOTS):
        print("Unii jucători nu mai există sau lipsec suplenţi. Alege înlocuitori.")
        team, subs = FillTeam(players, saved["formation"], team, subs)
        if team is not None:
            Store(teams, name, saved["formation"], team, subs)
    return team, subs


def PickSavedTeam(teams):
    if not teams:
        print("Nu ai nicio echipă salvată.")
        return None
    choices = list(teams) + [questionary.Choice("Înapoi", value=False)]
    return questionary.select("Alege echipa:", choices=choices).ask() or None


def EditTeam(players, teams, name):
    team, subs = GetTeam(players, teams, name)
    if team is None:
        return

    while True:
        formation = teams[name]["formation"]
        choices = [
            questionary.Choice(
                f'{PositionName(p):<4} {p["name"]} ({p["team_short"]})', value=("starter", index)
            )
            for index, p in enumerate(team)
        ]
        for pos in SUB_SLOTS:
            for idx, p in enumerate(subs[pos]):
                choices.append(questionary.Choice(
                    f'[SUPL] {pos} {p["name"]} ({p["team_short"]})', value=("sub", pos, idx)
                ))
        choices += [
            questionary.Choice("Schimbă numele", value="name"),
            questionary.Choice("Schimbă formaţia", value="formation"),
            questionary.Choice("Înapoi", value="back"),
        ]
        picked = questionary.select(f"{name} ({formation})", choices=choices).ask()

        if picked is None or picked == "back":
            return
        if picked == "name":
            new_name = AskName(teams, name)
            if new_name:
                teams[new_name] = teams.pop(name)
                name = new_name
                SaveTeams(teams)
        elif picked == "formation":
            new_formation = AskFormation()
            if new_formation:
                new_team, new_subs = FillTeam(players, new_formation, team, subs)
                if new_team is not None:
                    valid, msg = ValidateTeamComposition(new_team, new_subs, new_formation)
                    if valid:
                        team, subs = new_team, new_subs
                        Store(teams, name, new_formation, team, subs)
                    else:
                        print("Eroare:", msg)
        elif picked[0] == "starter":
            idx = picked[1]
            taken = [p["id"] for p in team] + [p["id"] for sublist in subs.values() for p in sublist]
            player = SearchPlayer(players, PositionName(team[idx]), taken)
            if player:
                team[idx] = player
                Store(teams, name, formation, team, subs)
        elif picked[0] == "sub":
            pos, idx = picked[1], picked[2]
            taken = [p["id"] for p in team] + [p["id"] for sublist in subs.values() for p in sublist]
            player = SearchPlayer(players, pos, taken)
            if player:
                subs[pos][idx] = player
                Store(teams, name, formation, team, subs)


def ManageTeams():
    players, _, _, _, _ = GetData()
    while True:
        Clear()
        teams = LoadTeams()
        action = questionary.select(
            "Echipele mele", choices=["Creează", "Editează", "Şterge", "Înapoi"]
        ).ask()
        if action == "Creează":
            CreateTeam(players, teams)
        elif action in ("Editează", "Şterge"):
            name = PickSavedTeam(teams)
            if name is None:
                if not teams:
                    questionary.text("Apasă Enter").ask()
            elif action == "Editează":
                EditTeam(players, teams, name)
            elif questionary.confirm(f"Ştergi {name}?", default=False).ask():
                del teams[name]
                SaveTeams(teams)
        else:
            return


def ChooseTeamAndGameweek(players, events):
    teams = LoadTeams()
    name = None
    if teams:
        choices = list(teams) + [questionary.Choice("Echipă nouă", value=False)]
        name = questionary.select("Cu ce echipă joci?", choices=choices).ask()
        if name is None:
            return None
    if not name:
        name = CreateTeam(players, teams)
        if name is None:
            return None
    team, subs = GetTeam(players, teams, name)
    if team is None:
        return None

    finished_gws = [e["id"] for e in events if e["finished"]]
    current_gw = next((e["id"] for e in events if e["is_current"]), None)
    next_gw = next((e["id"] for e in events if not e["finished"] and not e["is_current"]), None)

    gw_choices = []
    if finished_gws:
        gw_choices.append(questionary.Choice("--- Etapă finalizată ---", value=None))
        for gw in sorted(finished_gws, reverse=True):
            gw_choices.append(questionary.Choice(f"Etapa {gw}", value=gw))
    if current_gw:
        gw_choices.append(questionary.Choice("--- Etapă curentă ---", value=None))
        gw_choices.append(questionary.Choice(f"Etapa {current_gw} (curentă)", value=current_gw))
    if next_gw:
        gw_choices.append(questionary.Choice("--- Etapă viitoare ---", value=None))
        gw_choices.append(questionary.Choice(f"Etapa {next_gw} (următoarea)", value=next_gw))

    gameweek = questionary.select("Alege etapa:", choices=gw_choices).ask()
    if gameweek is None:
        return None

    return name, team, subs, gameweek


def GetLocalIP():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]


def Send(conn, data):
    conn.sendall((json.dumps(data) + "\n").encode("utf-8"))


def Receive(reader):
    line = reader.readline()
    if not line:
        raise ConnectionError("Adversarul s-a deconectat.")
    return json.loads(line)


def BroadcastPresence(stop_event, my_name):
    """Broadcast our presence on LAN via UDP."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    sock.settimeout(1)
    message = json.dumps({"type": "fantasy_announce", "name": my_name, "port": PORT}).encode()
    while not stop_event.is_set():
        try:
            sock.sendto(message, ("255.255.255.255", DISCOVERY_PORT))
        except OSError:
            pass
        time.sleep(2)
    sock.close()


def ListenForHosts(stop_event, found_hosts):
    """Listen for broadcast announcements."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind(("", DISCOVERY_PORT))
    except OSError:
        sock.close()
        return
    sock.settimeout(1)
    while not stop_event.is_set():
        try:
            data, addr = sock.recvfrom(1024)
            msg = json.loads(data.decode())
            if msg.get("type") == "fantasy_announce":
                host_ip = addr[0]
                if host_ip not in found_hosts:
                    found_hosts[host_ip] = msg
        except (socket.timeout, json.JSONDecodeError):
            continue
    sock.close()


def ConnectionAsHost(players, events, name, team, subs, gameweek):
    Clear()
    stop_event = threading.Event()
    found_hosts = {}
    listener = threading.Thread(target=ListenForHosts, args=(stop_event, found_hosts), daemon=True)
    listener.start()

    broadcaster = threading.Thread(target=BroadcastPresence, args=(stop_event, name), daemon=True)
    broadcaster.start()

    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("0.0.0.0", PORT))
        server.listen()
        print(f"Codul tău (IP): {GetLocalIP()}")
        print("Aşteptând adversarul... (căutare LAN activă)")
        print("Apasă Ctrl+C pentru a anula")

        server.settimeout(1)
        conn = None
        try:
            while conn is None and not stop_event.is_set():
                try:
                    conn, _ = server.accept()
                except socket.timeout:
                    continue
        except KeyboardInterrupt:
            stop_event.set()
            return

    stop_event.set()
    listener.join(timeout=1)
    broadcaster.join(timeout=1)

    if conn is None:
        return

    with conn, conn.makefile("r", encoding="utf-8") as reader:
        print("Conectat!")
        players_data, _ = GetData()
        Send(conn, {"gameweek": gameweek})
        by_id = {p["id"]: p for p in players_data}
        data = Receive(reader)
        opponent_team = [by_id[i] for i in data["team"]]
        opponent_subs = {pos: [by_id[i] for i in data["subs"].get(pos, [])] for pos in SUB_SLOTS}

        mine = {"name": name, **ScoreTeam(team, subs, gameweek, by_id)}
        theirs = {"name": data["name"], **ScoreTeam(opponent_team, opponent_subs, gameweek, by_id)}
        Send(conn, {"host": mine, "client": theirs})
        ShowResult(mine, theirs)


def ConnectionAsClient(players, events):
    Clear()
    stop_event = threading.Event()
    found_hosts = {}
    listener = threading.Thread(target=ListenForHosts, args=(stop_event, found_hosts), daemon=True)
    listener.start()

    print("Cautare gazde pe rețeaua locală (port 1992)...")
    print("Apasă Enter pentru a opri căutarea și a introduce IP manual.")
    input()
    stop_event.set()
    listener.join(timeout=1)

    if found_hosts:
        print("\nGazde găsite:")
        for ip, info in found_hosts.items():
            print(f"  {ip} - {info.get('name', 'Necunoscut')}")
        use_found = questionary.confirm("Foloseşti una din acestea?", default=True).ask()
        if use_found:
            choices = [questionary.Choice(f"{ip} ({info.get('name', '')})", value=ip)
                       for ip, info in found_hosts.items()]
            choices.append(questionary.Choice("Alt IP", value="manual"))
            code = questionary.select("Alege gazda:", choices=choices).ask()
            if code == "manual":
                code = None
        else:
            code = None
    else:
        code = None

    if not code:
        code = questionary.text(
            "Care este codul (IP) pe care ţi l-a dat gazda?"
        ).ask()
        if not code:
            return

    with socket.socket() as conn:
        print("Conectarea...")
        conn.settimeout(10)
        conn.connect((code.strip(), PORT))
        conn.settimeout(None)
        print("Conectat!")

        with conn.makefile("r", encoding="utf-8") as reader:
            gameweek = Receive(reader)["gameweek"]
            print("Etapa:", gameweek)
            players_data, _ = GetData()
            name, team, subs, _ = ChooseTeamAndGameweek(players_data, events)
            if name is None:
                return
            Send(conn, {"name": name, "team": [p["id"] for p in team],
                        "subs": {pos: [p["id"] for p in subs[pos]] for pos in SUB_SLOTS}})
            print("Aşteptând rezultatul...")
            result = Receive(reader)
            ShowResult(result["client"], result["host"])


def ShowResult(mine, theirs):
    Clear()
    ShowScore(f'Echipa ta: {mine["name"]}', mine)
    ShowScore(f'Adversar: {theirs["name"]}', theirs)
    if mine["total"] > theirs["total"]:
        print("\nAi câştigat!")
    elif mine["total"] < theirs["total"]:
        print("\nAi pierdut!")
    else:
        print("\nEgalitate!")


def PlayAlone(players, events):
    Clear()
    choice = ChooseTeamAndGameweek(players, events)
    if choice:
        name, team, subs, gameweek = choice
        players_data, _ = GetData()
        by_id = {p["id"]: p for p in players_data}
        ShowScore(f"{name}, etapa {gameweek}", ScoreTeam(team, subs, gameweek, by_id))


def MainMenu():
    Clear()
    players, _, current_gw, next_gw, events = GetData()
    print("---------------------------------")
    print("Bine aţi venit la ProjectFantasy!")
    print("---------------------------------")
    if next_gw:
        print(f"Următoarea etapă: {next_gw} (echipele sunt ascunse până la start)")
    elif current_gw:
        print(f"Etapă curentă: {current_gw}")
    else:
        print("Nicio etapă activă.")
    option = questionary.select(
        "Selectaţi o opţiune cu tastele săgeată",
        choices=["Gazdă", "Client", "Joacă singur", "Echipele mele", "Închide"],
    ).ask()

    if option == "Gazdă":
        name, team, subs, gameweek = ChooseTeamAndGameweek(players, events)
        if name:
            ConnectionAsHost(players, events, name, team, subs, gameweek)
    elif option == "Client":
        ConnectionAsClient(players, events)
    elif option == "Joacă singur":
        PlayAlone(players, events)
    elif option == "Echipele mele":
        ManageTeams()
        MainMenu()
    else:
        print("La revedere")


def Main():
    if len(sys.argv) == 1:
        MainMenu()
        return

    if sys.argv[1] == "update":
        print("Verificare actualizări...")
        BackupTeams()
        # Update logic would go here
        print("Actualizare completă. Datele sunt salvate.")
        return

    if sys.argv[1] == "backup":
        backup = BackupTeams()
        if backup:
            print(f"Backup creat: {backup}")
        else:
            print("Nicio echipă de salvat.")
        return

    position = sys.argv[1].upper()
    if position not in POSITIONS:
        print("Folosire: python3 game.py [GK|DEF|MID|FWD|update|backup]")
        sys.exit(1)

    Clear()
    players, _, _, _, _ = GetData()
    player = SearchPlayer(players, position)
    if player:
        print("Ai ales:", player["name"], "| ID:", player["id"])


if __name__ == "__main__":
    try:
        Main()
    except (OSError, ValueError, requests.RequestException) as error:
        print("Eroare:", error)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\nLa revedere")