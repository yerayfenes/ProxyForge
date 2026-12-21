"""Local accounts and expiring opaque sessions for a single server instance."""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import time
from pathlib import Path
from http.cookies import SimpleCookie, CookieError

USERNAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
ITERATIONS = 600_000
SESSION_SECONDS = 12 * 60 * 60


def username_key(value):
    if not isinstance(value, str) or not USERNAME.fullmatch(value.lower()):
        raise ValueError("Usuario no válido (letras ASCII, números, guion).")
    return value.lower()


def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, ITERATIONS)


class Accounts:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS users (
                    name TEXT PRIMARY KEY, salt BLOB NOT NULL, password BLOB NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions (
                    digest TEXT PRIMARY KEY, name TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
                    expires INTEGER NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts (
                    address TEXT PRIMARY KEY, count INTEGER NOT NULL, until INTEGER NOT NULL);
            """)

    def connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def set_password(self, name, password):
        name = username_key(name)
        if not isinstance(password, str) or not 12 <= len(password) <= 256:
            raise ValueError("La contraseña debe tener entre 12 y 256 caracteres.")
        salt = secrets.token_bytes(32)
        digest = password_hash(password, salt)
        with self.connect() as db:
            db.execute("INSERT INTO users VALUES (?, ?, ?) ON CONFLICT(name) DO UPDATE SET salt=excluded.salt,password=excluded.password",
                       (name, salt, digest))
            db.execute("DELETE FROM sessions WHERE name=?", (name,))
        return name

    def exists(self, name):
        with self.connect() as db:
            return db.execute("SELECT 1 FROM users WHERE name=?", (name,)).fetchone() is not None

    def names(self):
        with self.connect() as db:
            return [row[0] for row in db.execute("SELECT name FROM users ORDER BY name")]

    def count(self):
        with self.connect() as db:
            return db.execute("SELECT count(*) FROM users").fetchone()[0]

    def login(self, name, password, address):
        now = int(time.time())
        with self.connect() as db:
            db.execute("DELETE FROM attempts WHERE until <= ?", (now,))
            row = db.execute("SELECT count FROM attempts WHERE address=?", (address,)).fetchone()
            if row and row[0] >= 10:
                raise ValueError("Demasiados intentos. Reintenta en unos minutos.")
            db.execute("INSERT INTO attempts VALUES (?,1,?) ON CONFLICT(address) DO UPDATE SET count=count+1",
                       (address, now+300))
            try:
                name = username_key(name)
            except ValueError:
                name = ""
            user = db.execute("SELECT salt,password FROM users WHERE name=?", (name,)).fetchone()
        if not isinstance(password, str) or len(password) > 256:
            password = ""
        salt, expected = user or (bytes(32), bytes(32))
        if not hmac.compare_digest(password_hash(password, salt), expected) or not user:
            return None
        token = secrets.token_urlsafe(32)
        with self.connect() as db:
            db.execute("DELETE FROM attempts WHERE address=?", (address,))
            db.execute("DELETE FROM sessions WHERE expires <= ?", (now,))
            db.execute("INSERT INTO sessions VALUES (?,?,?)", (self.digest(token), name, now+SESSION_SECONDS))
        return token

    @staticmethod
    def digest(token):
        return hashlib.sha256(token.encode()).hexdigest()

    @staticmethod
    def cookie_token(header):
        try:
            cookies = SimpleCookie(header or "")
            value = cookies["proxyforge_session"].value
            return value if re.fullmatch(r"[A-Za-z0-9_-]{43}", value) else None
        except (KeyError, ValueError, CookieError):
            return None

    def user(self, token):
        if not token:
            return None
        with self.connect() as db:
            row = db.execute("SELECT name FROM sessions WHERE digest=? AND expires>?",
                             (self.digest(token), int(time.time()))).fetchone()
        return row[0] if row else None

    def logout(self, token):
        if token:
            with self.connect() as db:
                db.execute("DELETE FROM sessions WHERE digest=?", (self.digest(token),))

    def remove(self, name):
        with self.connect() as db:
            db.execute("DELETE FROM users WHERE name=?", (username_key(name),))


def main():
    parser = argparse.ArgumentParser(description="Provision ProxyForge users (no public signup)")
    parser.add_argument("--root", type=Path, default=Path("."))
    sub = parser.add_subparsers(dest="action", required=True)
    sub.add_parser("list")
    for action in ("add", "ensure", "remove", "migrate", "migrate-if-needed"):
        p = sub.add_parser(action)
        p.add_argument("username")
    args = parser.parse_args()
    root = args.root.resolve()
    accounts = Accounts(root / "output" / "accounts.sqlite3")
    if args.action == "list":
        for name in accounts.names():
            print(name)
    elif args.action in ("add", "ensure"):
        name = username_key(args.username)
        if args.action == "ensure" and accounts.exists(name):
            print("Account already exists:", name)
            return
        password = getpass.getpass("Password (min 12 characters): ")
        if password != getpass.getpass("Repeat password: "):
            parser.error("Passwords do not match.")
        print("Account ready:", accounts.set_password(args.username, password))
    elif args.action == "remove":
        accounts.remove(args.username)
        print("Account disabled; project files retained.")
    else:
        from .multiuser import UserLibrary
        name = username_key(args.username)
        if not accounts.exists(name):
            parser.error("Create the destination account first.")
        library = UserLibrary(root)
        if args.action == "migrate-if-needed":
            result = library.migrate_if_needed(name)
            print(result)
        else:
            library.migrate_legacy(name)
            print("Legacy library copied to", name)


if __name__ == "__main__":
    main()
