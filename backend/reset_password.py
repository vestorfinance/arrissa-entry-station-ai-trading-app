"""Set a new password for an account on this installation, from the computer it runs on.

A self-hosted installation sends no "forgot password" email, so someone who lost
theirs was locked out of their own app. Whoever can run commands on that computer
already holds its database and its keys, so this opens no new way in.

The password is asked for twice and hidden as it is typed: it never appears on
screen, in the terminal's history or as an argument another process could read.

    docker compose exec app python backend/reset_password.py
    docker compose exec app python backend/reset_password.py you@example.com
"""
from __future__ import annotations

import getpass
import sys

import auth
import db

MIN_LENGTH = 8          # the same rule as signing up and changing it in Settings


def _choose(users, asked: str):
    if asked:
        return next((u for u in users if u["email"].lower() == asked.strip().lower()), None)
    if len(users) == 1:
        print(f"Account: {users[0]['email']}")
        return users[0]
    print("Accounts on this installation:")
    for u in users:
        print(f"  {u['email']}")
    typed = input("Which email? ").strip().lower()
    return next((u for u in users if u["email"].lower() == typed), None)


def _new_password():
    for _ in range(3):
        pw = getpass.getpass(f"New password (at least {MIN_LENGTH} characters, hidden as you type): ")
        if len(pw) < MIN_LENGTH:
            print(f"That is shorter than {MIN_LENGTH} characters. Try again.")
            continue
        if getpass.getpass("Type it again: ") != pw:
            print("Those two did not match. Try again.")
            continue
        return pw
    return None


def main(argv) -> int:
    with db.connect() as conn:
        users = conn.execute("SELECT id, email FROM users ORDER BY created_at").fetchall()
    if not users:
        print("There is no account on this installation yet. Open the app in your browser to create one.")
        return 1
    user = _choose(users, argv[1] if len(argv) > 1 else "")
    if not user:
        print("There is no account with that email here. Nothing was changed.")
        return 1
    pw = _new_password()
    if pw is None:
        print("Nothing was changed.")
        return 1
    with db.connect() as conn:
        conn.execute("UPDATE users SET password_hash = %s WHERE id = %s",
                     (auth.hash_password(pw), user["id"]))
        conn.commit()
    print(f"Done. Sign in as {user['email']} with the new password.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Nothing was changed.")
        sys.exit(1)
