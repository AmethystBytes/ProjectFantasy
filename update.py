# -*- coding: utf-8 -*-
#!/usr/bin/env python3
"""
ProjectFantasy Update Script
Usage: python3 update.py [--check | --apply | --backup]
"""
import json
import os
import sys
import shutil
import urllib.request
from datetime import datetime

REPO_URL = "https://raw.githubusercontent.com/yourusername/ProjectFantasy/main"  # UPDATE THIS
FILES = ["game.py", "web.py", "index.html", "update.py"]
TEAMS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "teams.json")
BACKUP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "backups")


def backup_teams():
    os.makedirs(BACKUP_DIR, exist_ok=True)
    if os.path.exists(TEAMS_FILE):
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup = os.path.join(BACKUP_DIR, f"teams_backup_{timestamp}.json")
        shutil.copy2(TEAMS_FILE, backup)
        print(f"Backup salvat: {backup}")
        return backup
    print("Niciun fișier teams.json de salvat.")
    return None


def restore_latest_backup():
    if not os.path.exists(BACKUP_DIR):
        print("Niciun backup găsit.")
        return False
    backups = sorted([f for f in os.listdir(BACKUP_DIR) if f.startswith("teams_backup_")])
    if not backups:
        print("Niciun backup găsit.")
        return False
    latest = os.path.join(BACKUP_DIR, backups[-1])
    shutil.copy2(latest, TEAMS_FILE)
    print(f"Restaurat din: {latest}")
    return True


def check_updates():
    print("Verificare actualizări...")
    try:
        for f in FILES:
            url = f"{REPO_URL}/{f}"
            with urllib.request.urlopen(url, timeout=10) as response:
                remote = response.read().decode()
            local_path = os.path.join(os.path.dirname(__file__), f)
            if os.path.exists(local_path):
                with open(local_path, "r") as lf:
                    local = lf.read()
                if local != remote:
                    print(f"  [UPDATE] {f} - disponibilă versiune nouă")
                else:
                    print(f"  [OK]     {f} - actualizat")
            else:
                print(f"  [NEW]    {f} - fișier nou")
    except Exception as e:
        print(f"Eroare la verificare: {e}")
        return False
    return True


def apply_updates():
    print("Aplicare actualizări...")
    backup_teams()
    try:
        for f in FILES:
            url = f"{REPO_URL}/{f}"
            with urllib.request.urlopen(url, timeout=10) as response:
                remote = response.read()
            local_path = os.path.join(os.path.dirname(__file__), f)
            with open(local_path, "wb") as lf:
                lf.write(remote)
            print(f"  Actualizat: {f}")
        print("Actualizare completă!")
        return True
    except Exception as e:
        print(f"Eroare la actualizare: {e}")
        return False


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return

    cmd = sys.argv[1]
    if cmd == "--check":
        check_updates()
    elif cmd == "--apply":
        apply_updates()
    elif cmd == "--backup":
        backup_teams()
    elif cmd == "--restore":
        restore_latest_backup()
    else:
        print(f"Comandă necunoscută: {cmd}")
        print(__doc__)


if __name__ == "__main__":
    main()