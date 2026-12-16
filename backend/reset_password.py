"""Set a new password for this installation's account, from the computer it runs on.

A self-hosted installation sends no "forgot password" email, so someone who lost
theirs was locked out of their own app. Whoever can run commands on that computer
already holds its database and its keys, so this opens no new way in.

A self-hosted installation has ONE account, its owner's, so there is nothing to
choose: this resets that one. Anything else is refused and nothing is changed.

The password is asked for twice and hidden as it is typed: it never appears on
screen, in the terminal's history or as an argument another process could read.

    docker compose exec app python backend/reset_password.py
"""
from __future__ import annotations

import getpass
import sys

import auth
import db

MIN_LENGTH = 8          # the same rule as signing up and changing it in Settings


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


def main() -> int:
    import edition
    if edition.multi_tenant():
        print("This is for a self-hosted installation, which has one account. Nothing was changed.")
        return 1
    with db.connect() as conn:
        users = conn.execute("SELECT id, email FROM users LIMIT 2").fetchall()
    if not users:
        print("There is no account on this installation yet. Open the app in your browser to create one.")
        return 1
    if len(users) > 1:
        print("This installation holds more than one account, and a self-hosted installation has "
              "only one. Nothing was changed.")
        return 1
    user = users[0]
    print(f"Account: {user['email']}")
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
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nStopped. Nothing was changed.")
        sys.exit(1)
