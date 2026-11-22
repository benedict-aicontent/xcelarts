"""Dashboard data: KPI cards, channel order-volume series, Action Center alerts and recent orders.
Everything is read from the database; nothing is hard-coded."""
import datetime

import db
import inventory
import maintenance

WALKIN_VALID = db.VALID                       # status NOT IN ('Quotation','Cancelled')
ONLINE_VALID = "status<>'Cancelled'"
SEV_RANK = {"high": 0, "med": 1, "low": 2, "info": 3}


def _one(conn, sql, *a):
    return conn.execute(sql, a).fetchone()


def kpis(conn, today):
    w = _one(conn, "SELECT COUNT(*) n, COALESCE(SUM(total),0) s FROM orders WHERE order_date=? AND " + WALKIN_VALID, today)
    o = _one(conn, "SELECT COUNT(*) n, COALESCE(SUM(total),0) s FROM online_orders WHERE order_date=? AND " + ONLINE_VALID, today)
    cw = _one(conn, "SELECT COALESCE(SUM(amount),0) s, COUNT(*) n FROM payments WHERE voided=0 AND date(paid_at)=?", today)
    co = _one(conn, "SELECT COALESCE(SUM(amount),0) s, COUNT(*) n FROM online_payments WHERE voided=0 AND date(paid_at)=?", today)
    uw = _one(conn, "SELECT COUNT(*) n, COALESCE(SUM(total-amount_paid),0) s FROM orders WHERE total-amount_paid>0.009 AND " + WALKIN_VALID)
    uo = _one(conn, "SELECT COUNT(*) n, COALESCE(SUM(total-amount_paid),0) s FROM online_orders WHERE total-amount_paid>0.009 AND " + ONLINE_VALID)
    cnt = lambda table, st: _one(conn, "SELECT COUNT(*) n FROM %s WHERE status=?" % table, st)["n"]
    return {
        "sales": {"n": w["n"] + o["n"], "amount": w["s"] + o["s"], "walkin": w["s"], "online": o["s"]},
        "collected": {"amount": cw["s"] + co["s"], "n": cw["n"] + co["n"], "walkin": cw["s"], "online": co["s"]},
        "outstanding": {"n": uw["n"] + uo["n"], "amount": uw["s"] + uo["s"]},
        # each order has exactly one status, so the three counts never overlap
        "production": {"active": cnt("orders", "In Production") + cnt("online_orders", "In Production"),
                       "confirmed": cnt("orders", "Confirmed") + cnt("online_orders", "Confirmed"),
                       "ready": cnt("orders", "Ready") + cnt("online_orders", "Ready")},
    }


# ---------------------------------------------------------------- channel charts
RANGES = [("today", "Today"), ("7", "Last 7 days"), ("30", "Last 30 days"), ("month", "This month"), ("custom", "Custom")]


def resolve_range(args, today):
    """-> (key, start_date, end_date) from query args; falls back to the last 30 days."""
    t = datetime.date.fromisoformat(today)
    key = args.get("range") or "30"
    if key == "today":
        return key, t, t
    if key == "7":
        return key, t - datetime.timedelta(days=6), t
    if key == "month":
        return key, t.replace(day=1), t
    if key == "custom":
        try:
            a = datetime.date.fromisoformat(args.get("from", ""))
            b = datetime.date.fromisoformat(args.get("to", "")) if args.get("to") else t
            if b < a:
                a, b = b, a
            if (b - a).days > 365:
                a = b - datetime.timedelta(days=365)
            return key, a, b
        except ValueError:
            pass
    return "30", t - datetime.timedelta(days=29), t


def _nice_max(v):
    if v <= 4:
        return 4
    for step in (6, 8, 10, 20, 30, 40, 50, 60, 80, 100, 200, 400, 500, 1000, 2000, 5000):
        if v <= step:
            return step
    return int(v) + 1


def channel_series(conn, start, end):
    """Daily order COUNTS (not revenue) split by channel. Walk-in = orders.channel 'Walk-in';
    online = every online-shop order plus any counter order whose channel is not 'Walk-in'."""
    s, e = start.isoformat(), end.isoformat()
    days = [(start + datetime.timedelta(days=i)) for i in range((end - start).days + 1)]
    walk = {r["d"]: r["n"] for r in conn.execute(
        "SELECT order_date d, COUNT(*) n FROM orders WHERE order_date BETWEEN ? AND ? AND channel='Walk-in' AND " + WALKIN_VALID +
        " GROUP BY order_date", (s, e))}
    onl = {r["d"]: r["n"] for r in conn.execute(
        "SELECT d, SUM(n) n FROM (SELECT order_date d, COUNT(*) n FROM online_orders WHERE order_date BETWEEN ? AND ? AND " + ONLINE_VALID +
        " GROUP BY order_date UNION ALL SELECT order_date d, COUNT(*) n FROM orders WHERE order_date BETWEEN ? AND ? AND channel<>'Walk-in' AND " +
        WALKIN_VALID + " GROUP BY order_date) GROUP BY d", (s, e, s, e))}
    ndays = len(days)
    # long ranges are bucketed so every bar stays visible: <=62 days daily, <=200 days weekly, otherwise monthly
    unit = "day" if ndays <= 62 else "week" if ndays <= 200 else "month"
    buckets, cur = [], start
    while cur <= end:
        if unit == "day":
            nxt = cur + datetime.timedelta(days=1)
        elif unit == "week":
            nxt = cur + datetime.timedelta(days=7)
        else:
            nxt = (cur.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
        last = min(nxt - datetime.timedelta(days=1), end)
        buckets.append((cur, last))
        cur = nxt
    fmt = lambda d, y=False: d.strftime("%b %d, %Y" if y else "%b %d").replace(" 0", " ")

    def sums(m):
        return [sum(n for dd, n in m.items() if a.isoformat() <= dd <= b.isoformat()) for a, b in buckets]
    wv, ov = sums(walk), sums(onl)
    ymax = _nice_max(max(wv + ov + [0]))
    step = max(1, -(-len(buckets) // 8))      # about 8 date labels on the axis

    def build(vals):
        out = []
        for i, ((a, b), n) in enumerate(zip(buckets, vals)):
            if unit == "day":
                when, label = a.strftime("%a, %b %d, %Y").replace(" 0", " "), fmt(a)
            elif unit == "week":
                when, label = "%s \u2013 %s" % (fmt(a), fmt(b, True)), fmt(a)
            else:
                full = a.day == 1 and (b + datetime.timedelta(days=1)).day == 1
                when, label = (a.strftime("%B %Y") if full else "%s \u2013 %s" % (fmt(a), fmt(b, True))), a.strftime("%b %Y")
            out.append({"date": a.isoformat(), "label": label, "n": n, "h": round(100.0 * n / ymax, 2),
                        "show": i % step == 0, "tip": "%s: %d order%s" % (when, n, "" if n == 1 else "s")})
        return out
    return {"walkin": {"bars": build(wv), "total": sum(wv)}, "online": {"bars": build(ov), "total": sum(ov)},
            "ymax": ymax, "ticks": [ymax, ymax // 2, 0], "ndays": ndays, "unit": unit}


# ---------------------------------------------------------------- Action Center
def action_center(conn, today, pct, is_admin):
    from flask import url_for
    alerts = []

    def add(cat, title, n, desc, sev, url):
        if n:
            alerts.append({"cat": cat, "title": title, "n": n, "desc": desc, "sev": sev, "url": url})

    open_st = "('Confirmed','In Production','Ready')"
    sql = "SELECT COUNT(*) n, COALESCE(SUM(total-amount_paid),0) s FROM orders WHERE total-amount_paid>0.009 AND status IN " + open_st
    od = _one(conn, sql + " AND due_date IS NOT NULL AND due_date<?", today)
    add("Payments", "Overdue payments", od["n"], "Past their due date with a balance of ₱{:,.2f}.".format(od["s"]), "high",
        url_for("orders", unpaid=1))
    soon = _one(conn, sql + " AND due_date>=? AND due_date<=date(?, '+3 day')", today, today)
    add("Payments", "Payments due within 3 days", soon["n"], "Balances of ₱{:,.2f} due in the next 3 days.".format(soon["s"]), "med",
        url_for("orders", unpaid=1))
    dp_ids = [r["id"] for r in conn.execute("SELECT o.id, o.amount_paid FROM orders o WHERE o.status='Confirmed'")
              if db.dp_needed(conn, r["id"], pct) > 0 and r["amount_paid"] < db.dp_needed(conn, r["id"], pct) - 0.004]
    add("Payments", "Waiting for %g%% down payment" % pct, len(dp_ids), "Confirmed orders that have not paid the required down payment.", "med",
        url_for("orders", status="Confirmed"))
    fu = _one(conn, "SELECT COUNT(*) n, COALESCE(SUM(total-amount_paid),0) s FROM orders WHERE status='Released' AND total-amount_paid>0.009")
    fo = _one(conn, "SELECT COUNT(*) n, COALESCE(SUM(total-amount_paid),0) s FROM online_orders WHERE status='Released' AND total-amount_paid>0.009")
    add("Payments", "Unpaid orders to follow up", fu["n"], "Released but not fully paid: ₱{:,.2f}.".format(fu["s"]), "med", url_for("orders", unpaid=1, status="Released"))
    add("Payments", "Unpaid online orders", fo["n"], "Released online orders with ₱{:,.2f} still unpaid.".format(fo["s"]), "med",
        url_for("online_orders", show="unpaid"))
    # production & pickup (Confirmed minus those still waiting for a down payment, so nothing is counted twice)
    conf = _one(conn, "SELECT COUNT(*) n FROM orders WHERE status='Confirmed'")["n"] - len(dp_ids)
    add("Production", "Awaiting production", max(conf, 0), "Confirmed and ready to start.", "low", url_for("orders", status="Confirmed"))
    add("Production", "In production", _one(conn, "SELECT COUNT(*) n FROM orders WHERE status='In Production'")["n"], "Orders currently being made.", "info",
        url_for("orders", status="In Production"))
    rd = _one(conn, "SELECT COUNT(*) n, COALESCE(SUM(MAX(total-amount_paid,0)),0) s FROM orders WHERE status='Ready'")
    add("Production", "Ready for pickup", rd["n"], "Completed orders waiting for the customer" + (
        "; ₱{:,.2f} still to collect.".format(rd["s"]) if rd["s"] > 0.009 else "."), "med", url_for("orders", status="Ready"))
    on = {st: _one(conn, "SELECT COUNT(*) n FROM online_orders WHERE status=?", st)["n"] for st in ("Confirmed", "In Production", "Ready")}
    add("Production", "Online orders in progress", sum(on.values()), "%d confirmed · %d in production · %d ready." % (
        on["Confirmed"], on["In Production"], on["Ready"]), "info", url_for("online_orders"))
    # inventory
    neg = inventory.negative_count(conn)
    add("Inventory", "Negative stock", neg, "Materials recorded below zero; check counts or missing purchases.", "high", url_for("inventory_page", view="negative"))
    low, low_total = inventory.low_stock(conn)
    names = ", ".join(m["name"] for m in low[:3]) + ("…" if low_total > 3 else "")
    add("Inventory", "Low-stock materials", low_total, "Time to replenish: " + names, "med", url_for("inventory_page", view="low"))
    # machines
    due = maintenance.due_list(conn)
    over = [r for r in due if r["state"] == "overdue"]
    soon_m = [r for r in due if r["state"] == "soon"]
    machines = len({r["machine_id"] for r in due})
    what = lambda rows: "; ".join("%s: %s" % (r["machine"], r["task"]) for r in rows[:2]) + ("…" if len(rows) > 2 else "")
    add("Machines", "Overdue maintenance", len(over), what(over), "high", url_for("machines_page"))
    add("Machines", "Upcoming maintenance", len(soon_m), what(soon_m), "med", url_for("machines_page"))
    # data hygiene
    nc = _one(conn, "SELECT COUNT(*) n FROM online_orders o JOIN online_customers c ON c.id=o.customer_id WHERE c.is_placeholder=1")["n"]
    add("Data", "Online orders without a customer name", nc, "Shown as “Online” until a name is added.", "low", url_for("online_orders", show="customer"))
    if is_admin:
        cp = _one(conn, "SELECT COUNT(*) n FROM orders WHERE cost_pending=1 AND " + WALKIN_VALID)["n"]
        add("Data", "Orders needing a cost", cp, "Add materials or cost so profit and tithes are correct.", "low", url_for("orders", costpending=1))
        co = _one(conn, "SELECT COUNT(*) n FROM online_orders WHERE cost_pending=1 AND " + ONLINE_VALID)["n"]
        add("Data", "Online orders needing a cost", co, "Add materials or cost so profit is correct.", "low", url_for("online_orders", show="cost"))
    alerts.sort(key=lambda a: SEV_RANK[a["sev"]])      # stable: keeps the order above inside each severity
    return {"alerts": alerts, "urgent": sum(1 for a in alerts if a["sev"] == "high")}


def recent_orders(conn, limit=8):
    return conn.execute(
        "SELECT * FROM (SELECT 'w' k, o.id, o.order_no, o.order_date, o.status, o.total, cu.name customer, o.channel, o.created_at "
        "FROM orders o JOIN customers cu ON cu.id=o.customer_id "
        "UNION ALL SELECT 'o' k, o.id, o.order_no, o.order_date, o.status, o.total, cu.name customer, o.platform channel, o.created_at "
        "FROM online_orders o JOIN online_customers cu ON cu.id=o.customer_id) "
        "ORDER BY order_date DESC, created_at DESC, id DESC LIMIT ?", (limit,)).fetchall()
