"""Reset a user's password from the server PC - no login needed.

Run reset_password.bat (or:  python reset_password.py [username] [new_password]).
The user will be asked to choose their own password at the next login. Your data is not touched.
"""
import getpass
import sys

from werkzeug.security import generate_password_hash

import db


def main():
    conn = db.connect()
    db.init_db(conn)
    users = conn.execute("SELECT username, name, role, active FROM users ORDER BY role, username").fetchall()
    print("Users: " + ", ".join("%s (%s%s)" % (u["username"], u["role"], "" if u["active"] else ", disabled") for u in users))
    username = (sys.argv[1] if len(sys.argv) > 1 else input("Username to reset [admin]: ").strip() or "admin").lower()
    if not conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
        print("No user named '%s'." % username)
        return 1
    if len(sys.argv) > 2:
        pw = sys.argv[2]
    else:
        pw = getpass.getpass("New temporary password (6+ characters; typing is hidden): ")
        if pw != getpass.getpass("Type it again: "):
            print("The two passwords did not match. Nothing was changed.")
            return 1
    if len(pw) < 6:
        print("Password must be at least 6 characters. Nothing was changed.")
        return 1
    conn.execute("UPDATE users SET password_hash=?, must_change=1, active=1 WHERE username=?",
                 (generate_password_hash(pw), username))
    db.audit(conn, None, "password_reset_cli", username)
    conn.commit()
    print("Done. Log in as '%s' with the temporary password; you will be asked to choose a new one." % username)
    return 0


if __name__ == "__main__":
    sys.exit(main())
