"""Machines, maintenance log and service reminders."""
import datetime

import db


def add_machine(conn, name, kind="Other", **extra):
    mid = conn.execute("INSERT INTO machines(name,kind) VALUES(?,?)", (name, kind)).lastrowid
    conn.execute("UPDATE machines SET code=? WHERE id=?", ("MC%02d" % mid, mid))
    for k, v in extra.items():
        conn.execute("UPDATE machines SET %s=? WHERE id=?" % k, (v, mid))
    return mid


def current_counter(conn, machine_id):
    r = conn.execute("SELECT MAX(counter_total) c FROM machine_logs WHERE machine_id=?", (machine_id,)).fetchone()
    return r["c"]


def _days_since(date):
    return (datetime.date.today() - datetime.date.fromisoformat(date)).days


def schedule_status(conn, s, counter=None):
    """Work out when a reminder is next due. state: overdue | soon | ok | never."""
    last = conn.execute("SELECT logged_at, counter_total FROM machine_logs WHERE machine_id=? AND kind=? "
                        "ORDER BY logged_at DESC, id DESC LIMIT 1", (s["machine_id"], s["log_kind"])).fetchone()
    counter = current_counter(conn, s["machine_id"]) if counter is None else counter
    out = {"last": last["logged_at"] if last else None, "days_left": None, "pages_left": None, "state": "never"}
    if not last:
        return out
    states = []
    if s["every_days"]:
        out["days_left"] = s["every_days"] - _days_since(last["logged_at"])
        states.append("overdue" if out["days_left"] < 0 else "soon" if out["days_left"] <= 7 else "ok")
    if s["every_pages"] and last["counter_total"] is not None and counter is not None:
        out["pages_left"] = round(s["every_pages"] - (counter - last["counter_total"]))
        states.append("overdue" if out["pages_left"] < 0 else "soon" if out["pages_left"] <= 0.1 * s["every_pages"] else "ok")
    out["state"] = "overdue" if "overdue" in states else "soon" if "soon" in states else "ok" if states else "never"
    return out


def due_list(conn, only_attention=True, limit=None):
    """Reminders for active machines, worst first."""
    rows = []
    for s in conn.execute("SELECT s.*, m.name machine, m.code FROM machine_schedules s JOIN machines m ON m.id=s.machine_id "
                          "WHERE s.active=1 AND m.active=1 AND m.status<>'Retired' ORDER BY m.name"):
        st = schedule_status(conn, s)
        rows.append(dict(s, **st))
    order = {"overdue": 0, "soon": 1, "never": 2, "ok": 3}
    rows.sort(key=lambda r: (order[r["state"]], r["days_left"] if r["days_left"] is not None else 9999))
    if only_attention:
        rows = [r for r in rows if r["state"] in ("overdue", "soon")]
    return rows[:limit] if limit else rows


def pages_between(logs):
    """For ink refills: pages printed since the previous refill of the same colour. logs: oldest-first dict rows."""
    last, out = {}, {}
    for l in logs:
        if l["kind"] != "Ink Refill" or l["counter_total"] is None:
            continue
        key = (l["detail"] or "").split(" ")[0].lower()
        if key in last and l["counter_total"] >= last[key]:
            out[l["id"]] = round(l["counter_total"] - last[key])
        last[key] = l["counter_total"]
    return out
