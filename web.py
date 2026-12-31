# -*- coding: utf-8 -*-
"""Fereastra jocului. Porneşte cu: python3 web.py"""
import json
import os
import socket
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import webview  # type: ignore

import game

PAGE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html")


class Job:
    """Un joc în desfăşurare (singur, gazdă sau client)."""

    def __init__(self):
        self.cancel = threading.Event()
        self.conn = None
        self.state = {"status": "working", "message": "Se porneşte...", "result": None}
        self.broadcast_stop = threading.Event()
        self.found_hosts = {}

    def say(self, message):
        self.state = {"status": "working", "message": message, "result": None}

    def stop(self):
        self.cancel.set()
        self.broadcast_stop.set()
        if self.conn:
            try:
                self.conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


current = None
lock = threading.Lock()
cache = {}


def Players():
    if "players" not in cache:
        cache["players"], cache["gameweek"], cache["current_gw"], cache["next_gw"], cache["events"] = game.GetData()
    return cache["players"]


def AllGameweeks():
    _, _, current, next_gw, events = game.GetData()
    finished = [e["id"] for e in events if e["finished"]]
    result = []
    for gw in sorted(finished, reverse=True):
        result.append({"id": gw, "label": f"Etapa {gw}", "type": "finished"})
    if current:
        result.append({"id": current, "label": f"Etapa {current} (curentă)", "type": "current"})
    if next_gw:
        result.append({"id": next_gw, "label": f"Etapa {next_gw} (următoarea)", "type": "next"})
    return result


def Round(gameweek):
    players = Players()
    if gameweek is None:
        raise ValueError("Nu există încă o etapă încheiată.")
    return players, gameweek


def SavedTeam(name, players):
    by_id = {p["id"]: p for p in players}
    saved = game.LoadTeams()[name]
    team = [by_id[i] for i in saved["players"] if i in by_id]
    subs = {pos: [by_id[i] for i in saved["subs"].get(pos, []) if i in by_id]
            for pos in game.SUB_SLOTS}
    if len(team) < 11 or any(len(subs[pos]) < 1 for pos in game.SUB_SLOTS):
        raise ValueError("Lipsesc jucători sau suplenți. Editează echipa.")
    return team, subs


def Result(name, team, subs, gameweek):
    players = Players()
    by_id = {p["id"]: p for p in players}
    return {"name": name, **game.ScoreTeam(team, subs, gameweek, by_id)}


def Solo(job, name, gameweek):
    job.say("Se calculează punctele...")
    players, gw = Round(gameweek)
    team, subs = SavedTeam(name, players)
    return {"mine": Result(name, team, subs, gw), "theirs": None}


def Host(job, name, gameweek):
    team, subs = SavedTeam(name, Players())
    with socket.socket() as server:
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(("0.0.0.0", game.PORT))
        server.listen()
        server.settimeout(0.5)
        local_ip = game.GetLocalIP()
        job.say(f"Codul: {local_ip}\nAşteptând adversarul... (căutare LAN activă)")
        job.broadcast_stop.clear()
        job.found_hosts.clear()
        broadcaster = threading.Thread(target=game.BroadcastPresence, args=(job.broadcast_stop, name), daemon=True)
        broadcaster.start()
        listener = threading.Thread(target=game.ListenForHosts, args=(job.broadcast_stop, job.found_hosts), daemon=True)
        listener.start()

        conn = None
        while True:
            if job.cancel.is_set():
                job.broadcast_stop.set()
                return None
            try:
                conn, _ = server.accept()
                break
            except socket.timeout:
                pass

    job.broadcast_stop.set()
    with conn, conn.makefile("r", encoding="utf-8") as reader:
        job.conn = conn
        job.say("Conectat! Aşteptând echipa adversarului...")
        players, gameweek = Round(gameweek)
        game.Send(conn, {"gameweek": gameweek})
        data = game.Receive(reader)
        by_id = {p["id"]: p for p in players}
        opponent_team = [by_id[i] for i in data["team"]]
        opponent_subs = {pos: [by_id[i] for i in data["subs"].get(pos, [])] for pos in game.SUB_SLOTS}
        mine = Result(name, team, subs, gameweek)
        theirs = Result(data["name"], opponent_team, opponent_subs, gameweek)
        game.Send(conn, {"host": mine, "client": theirs})
        return {"mine": mine, "theirs": theirs}


def Join(job, name, address, gameweek):
    team, subs = SavedTeam(name, Players())
    job.say("Conectarea...")
    job.broadcast_stop.clear()
    job.found_hosts.clear()
    listener = threading.Thread(target=game.ListenForHosts, args=(job.broadcast_stop, job.found_hosts), daemon=True)
    listener.start()
    time.sleep(1.5)
    job.broadcast_stop.set()

    with socket.socket() as conn:
        conn.settimeout(10)
        conn.connect((address, game.PORT))
        conn.settimeout(None)
        job.conn = conn
        with conn.makefile("r", encoding="utf-8") as reader:
            gw = game.Receive(reader)["gameweek"]
            game.Send(conn, {"name": name, "team": [p["id"] for p in team],
                             "subs": {pos: [p["id"] for p in subs[pos]] for pos in game.SUB_SLOTS}})
            job.say("Aşteptând rezultatul...")
            result = game.Receive(reader)
            return {"mine": result["client"], "theirs": result["host"]}


def DiscoverHosts(job):
    job.say("Căutare gazde pe LAN (port 1992)...")
    job.broadcast_stop.clear()
    job.found_hosts.clear()
    listener = threading.Thread(target=game.ListenForHosts, args=(job.broadcast_stop, job.found_hosts), daemon=True)
    listener.start()
    time.sleep(2)
    job.broadcast_stop.set()
    listener.join(timeout=1)
    hosts = [{"ip": ip, "name": info.get("name", "Necunoscut")}
             for ip, info in job.found_hosts.items()]
    job.state = {"status": "discovered", "message": "", "result": {"hosts": hosts}}


def Start(mode, name, address, gameweek):
    global current
    with lock:
        if current:
            current.stop()
        job = current = Job()

    def Work():
        try:
            if mode == "host":
                result = Host(job, name, gameweek)
            elif mode == "join":
                result = Join(job, name, address, gameweek)
            else:
                result = Solo(job, name, gameweek)
            job.state = {"status": "done", "message": "", "result": result}
        except Exception as error:
            job.state = {"status": "error", "message": str(error), "result": None}

    threading.Thread(target=Work, daemon=True).start()


def Save(body):
    teams = game.LoadTeams()
    name, old = body["name"].strip(), body.get("old")
    by_id = {p["id"]: p for p in Players()}
    team = [by_id[i] for i in body["players"] if i in by_id]
    subs = {pos: [by_id[i] for i in body["subs"].get(pos, []) if i in by_id]
            for pos in game.SUB_SLOTS}
    formation = body["formation"]

    needed = game.FORMATIONS[formation]
    starter_counts = {pos: sum(1 for p in team if game.PositionName(p) == pos) for pos in needed}
    if not name:
        raise ValueError("Scrie un nume pentru echipă.")
    if name != old and name in teams:
        raise ValueError("Ai deja o echipă cu numele ăsta.")
    if starter_counts != needed or len({p["id"] for p in team}) != 11:
        raise ValueError("Echipa titularilor nu e completă.")
    for pos in game.SUB_SLOTS:
        if len(subs.get(pos, [])) != 1:
            raise ValueError(f"Trebuie să ai exact un suplent {pos}.")

    all_players = list(team) + [p for sublist in subs.values() for p in sublist]
    team_counts = {}
    for p in all_players:
        team_counts[p["team_id"]] = team_counts.get(p["team_id"], 0) + 1
        if team_counts[p["team_id"]] > game.MAX_PLAYERS_PER_TEAM:
            raise ValueError(f'Prea mulţi jucători din {p["team"]} (max {game.MAX_PLAYERS_PER_TEAM})')

    teams.pop(old, None)
    game.Store(teams, name, formation, team, subs)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def Reply(self, data, code=200, kind="application/json"):
        body = data if isinstance(data, bytes) else json.dumps(data).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def Local(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if not self.Local():
            return self.Reply({"error": "Interzis"}, 403)
        try:
            if self.path == "/":
                with open(PAGE, "rb") as file:
                    self.Reply(file.read(), kind="text/html")
            elif self.path == "/api/data":
                self.Reply({"players": Players(), "formations": game.FORMATIONS,
                            "teams": game.LoadTeams(), "gameweeks": AllGameweeks()})
            elif self.path == "/api/status":
                self.Reply(current.state if current else {"status": "idle"})
            else:
                self.Reply({"error": "Nu există"}, 404)
        except Exception as error:
            self.Reply({"error": str(error)}, 500)

    def do_POST(self):
        global current
        if not self.Local() or self.headers.get("X-Fantasy") != "1":
            return self.Reply({"error": "Interzis"}, 403)
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/api/save":
                Save(body)
            elif self.path == "/api/delete":
                teams = game.LoadTeams()
                teams.pop(body["name"], None)
                game.SaveTeams(teams)
            elif self.path == "/api/play":
                Start(body["mode"], body["name"], body.get("address", "").strip(), body.get("gameweek"))
            elif self.path == "/api/cancel":
                with lock:
                    if current:
                        current.stop()
                    current = None
            elif self.path == "/api/discover":
                with lock:
                    if not current:
                        current = Job()
                    job = current
                threading.Thread(target=DiscoverHosts, args=(job,), daemon=True).start()
            elif self.path == "/api/backup":
                backup = game.BackupTeams()
                self.Reply({"ok": True, "backup": backup})
                return
            else:
                return self.Reply({"error": "Nu există"}, 404)
            self.Reply({"ok": True})
        except Exception as error:
            self.Reply({"error": str(error)}, 400)


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    webview.create_window("ProjectFantasy", f"http://127.0.0.1:{server.server_port}/",
                          width=1180, height=900, min_size=(700, 600))
    webview.start()
    if current:
        current.stop()
    server.shutdown()