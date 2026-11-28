"""Calculator: cost out a custom job or a new product, work out the selling price, and keep quotations.

Nothing here touches orders or stock. A saved quotation is a snapshot (JSON) of what was on screen, so reopening it
later shows the same costs and prices even if Inventory prices or Cost per page rates changed in between.

Costing of one product unit:
    materials   Inventory items x quantity (unit cost = latest purchase cost, editable)
    printers    pages x (ink or toner + drum + electricity) from Cost per page
    presses     heat press, mug press, laminator ...: electricity from watts, press time and warm-up (see press_cost)
    other       anything typed by hand (labour, outsourcing, delivery, packaging)
"""
import datetime
import json

import cpp
import db

MAX_ITEMS = 200
MODES = ("margin", "markup", "price")
PLATFORMS = ("Walk-in", "Shopee", "Lazada", "TikTok")

# (words in the machine name or type, watts, % of time the heater is actually on, warm-up minutes)
PRESS_GUESS = (("mug", 600, 60, 8), ("heat", 1800, 60, 8), ("laminat", 600, 60, 5),
               ("seal", 650, 40, 1), ("binding", 800, 60, 8))


def num(v, default=0.0, lo=None, hi=None):
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if x != x or x in (float("inf"), float("-inf")):
        return default
    if lo is not None:
        x = max(x, lo)
    if hi is not None:
        x = min(x, hi)
    return x


# ------------------------------------------------------------------ costing maths (the page repeats these formulas)
def press_cost(watts, duty_pct, warmup_min, minutes, batch, rate):
    """Electricity for ONE unit pressed.
    hours = pressing minutes + this unit's share of the warm-up (warm-up minutes / units pressed per heat-up)
    kWh   = kW x share of time the heater is on x hours;  cost = kWh x pesos per kWh."""
    hours = max(minutes, 0) / 60.0 + (max(warmup_min, 0) / 60.0) / max(batch, 1.0)
    return (watts / 1000.0) * (duty_pct / 100.0) * hours * rate


def print_cost(r, mode, cov_factor, pages):
    """Ink/toner + drum + electricity for `pages` pages on one printer. r = a printer entry of machines_payload()."""
    if r["laser"]:
        return pages * (r["toner"] + r["drum"] + r["elec"])
    ink = r["ink_color"] * cov_factor if mode == "color" else r["ink_bw"]
    return pages * (ink + r["elec"])


def item_cost(item):
    c = sum(m["cost"] * m["qty"] for m in item["mats"])
    c += sum(l["cost"] for l in item["lines"])
    c += sum(o["amount"] for o in item["others"])
    return c


def item_price(item):
    """Selling price per unit from the chosen method. Margin and fee are % of the selling price, markup is % of cost.
    Returns the figures that appear on the page; price is None when margin + fee reach 100% (no price can work)."""
    cost, v, f = item_cost(item), item["val"], item["fee"] / 100.0
    if item["pm"] == "price":
        p = v
    elif item["pm"] == "markup":
        p = cost * (1 + v / 100.0) / (1 - f) if f < 0.9999 else None
    else:
        d = 1 - f - v / 100.0
        p = cost / d if d > 0.0001 else None
    ok = p is not None
    p = round(p, 2) if ok else 0.0
    fee = round(p * f, 2)
    profit = round(p - fee - cost, 2)
    return {"ok": ok, "cost": round(cost, 4), "price": p, "fee": fee, "profit": profit,
            "margin": (profit / p * 100) if p else 0.0, "markup": (profit / cost * 100) if cost else 0.0}


# ------------------------------------------------------------------ what the page needs from the database
def press_defaults(name, kind):
    t = ("%s %s" % (name, kind)).lower()
    for word, w, d, wu in PRESS_GUESS:
        if word in t:
            return w, d, wu
    return 0, 60, 5


def materials_catalog(conn):
    """Active Inventory materials (the Cost per page 'overhead' items are left out: machines cover those)."""
    return [dict(r) for r in conn.execute(
        "SELECT m.id, m.code, m.name, m.unit, COALESCE((SELECT unit_cost FROM stock_batches x WHERE x.material_id=m.id AND x.unit_cost>0 "
        "ORDER BY x.purchased_at DESC, x.id DESC LIMIT 1),0) cost FROM materials m WHERE m.active=1 "
        "AND m.id NOT IN (SELECT material_id FROM cpp_items) ORDER BY m.name COLLATE NOCASE")]


def machines_payload(conn):
    """Printers that are set up in Cost per page (per-page rates) and every other active machine (presses)."""
    st = cpp.settings(conn)
    printers, presses = [], []
    prof = {r["machine_id"]: dict(r) for r in conn.execute("SELECT * FROM calc_presses")}
    for m in conn.execute("SELECT m.*, cm.enabled cpe FROM machines m LEFT JOIN cpp_machines cm ON cm.machine_id=m.id "
                          "WHERE m.active=1 ORDER BY m.name COLLATE NOCASE"):
        if m["kind"] in cpp.PRINTER_KINDS:
            if not m["cpe"]:
                continue
            rt = cpp.machine_rates(conn, m["id"], st)
            printers.append({"id": m["id"], "name": m["name"], "type": "print", "laser": cpp.PRINTER_KINDS[m["kind"]] == "laser",
                             "ink_bw": rt.get("ink_bw", 0.0), "ink_color": rt.get("ink_color", 0.0), "toner": rt.get("toner", 0.0),
                             "drum": rt.get("drum", 0.0), "elec": rt.get("elec", 0.0)})
        else:
            p = prof.get(m["id"])
            w, d, wu = (p["watts"], p["duty_pct"], p["warmup_min"]) if p else press_defaults(m["name"], m["kind"])
            presses.append({"id": m["id"], "name": m["name"], "kind": m["kind"], "type": "press", "watts": w, "duty": d, "warm": wu,
                            "saved": bool(p)})
    return {"rate": st["rate"], "cov": st["cov"], "printers": printers, "presses": presses}


def save_press(conn, machine_id, watts, duty, warm):
    if not conn.execute("SELECT 1 FROM machines WHERE id=?", (machine_id,)).fetchone():
        return False
    conn.execute("INSERT INTO calc_presses(machine_id,watts,duty_pct,warmup_min) VALUES(?,?,?,?) "
                 "ON CONFLICT(machine_id) DO UPDATE SET watts=excluded.watts, duty_pct=excluded.duty_pct, warmup_min=excluded.warmup_min",
                 (machine_id, num(watts, 0, 0, 20000), num(duty, 60, 1, 100), num(warm, 0, 0, 240)))
    return True


# ------------------------------------------------------------------ quotations
def clean_item(raw):
    """Keep only known fields, with sane numbers. Prices are recomputed here, never trusted from the browser."""
    raw = raw if isinstance(raw, dict) else {}
    it = {"name": str(raw.get("name") or "Item")[:120], "qty": num(raw.get("qty"), 1, 0, 1000000),
          "pm": raw.get("pm") if raw.get("pm") in MODES else "margin", "val": num(raw.get("val"), 0, 0, 1000000),
          "fee": num(raw.get("fee"), 0, 0, 99), "platform": raw.get("platform") if raw.get("platform") in PLATFORMS else "Walk-in",
          "mats": [], "lines": [], "others": []}
    for m in (raw.get("mats") or [])[:200]:
        if isinstance(m, dict):
            it["mats"].append({"id": int(num(m.get("id"), 0)), "name": str(m.get("name") or "")[:120], "unit": str(m.get("unit") or "")[:20],
                               "cost": num(m.get("cost"), 0, 0, 10000000), "qty": num(m.get("qty"), 0, 0, 10000000)})
    for l in (raw.get("lines") or [])[:30]:
        if isinstance(l, dict):
            it["lines"].append({"machine_id": int(num(l.get("machine_id"), 0)), "type": "press" if l.get("type") == "press" else "print",
                                "mode": "bw" if l.get("mode") == "bw" else "color",
                                "cov": l.get("cov") if l.get("cov") in ("text", "graphics", "photo") else "graphics",
                                "pages": num(l.get("pages"), 1, 0, 1000000), "minutes": num(l.get("minutes"), 1, 0, 100000),
                                "batch": num(l.get("batch"), 1, 1, 1000000), "cost": num(l.get("cost"), 0, 0, 10000000)})
    for o in (raw.get("others") or [])[:50]:
        if isinstance(o, dict):
            it["others"].append({"label": str(o.get("label") or "")[:80], "amount": num(o.get("amount"), 0, 0, 10000000)})
    return it


def save_quote(conn, payload, user_id, qid=None):
    """Create or update a quotation. Returns (id, quote_no) or None if qid does not exist."""
    payload = payload if isinstance(payload, dict) else {}
    items = [clean_item(i) for i in (payload.get("items") or [])[:MAX_ITEMS]]
    for it in items:
        it["calc"] = item_price(it)
    disc = num(payload.get("discount"), 0, 0, 100000000)
    sub = round(sum(it["qty"] * it["calc"]["price"] for it in items), 2)
    disc = min(disc, sub)
    total = round(sub - disc, 2)
    data = json.dumps({"items": items, "subtotal": sub}, separators=(",", ":"))
    fields = (str(payload.get("customer") or "").strip()[:120], str(payload.get("valid_until") or "")[:10],
              str(payload.get("notes") or "")[:2000], disc, total, len(items), data)
    now = db.now()
    if qid:
        if not conn.execute("SELECT 1 FROM calc_quotes WHERE id=?", (qid,)).fetchone():
            return None
        conn.execute("UPDATE calc_quotes SET customer=?, valid_until=?, notes=?, discount=?, total=?, n_items=?, data=?, updated_at=? "
                     "WHERE id=?", fields + (now, qid))
    else:
        row = conn.execute("SELECT MAX(CAST(substr(quote_no,4) AS INTEGER)) m FROM calc_quotes WHERE quote_no GLOB 'QT-[0-9]*'").fetchone()
        no = "QT-%06d" % ((row["m"] or 0) + 1)
        qid = conn.execute("INSERT INTO calc_quotes(quote_no,customer,valid_until,notes,discount,total,n_items,data,created_by,created_at,updated_at) "
                           "VALUES(?,?,?,?,?,?,?,?,?,?,?)", (no,) + fields[:6] + (fields[6], user_id, now, now)).lastrowid
    return qid, conn.execute("SELECT quote_no FROM calc_quotes WHERE id=?", (qid,)).fetchone()["quote_no"]


def load_quote(conn, qid):
    r = conn.execute("SELECT * FROM calc_quotes WHERE id=?", (qid,)).fetchone()
    if not r:
        return None
    d = json.loads(r["data"] or "{}")
    return {"id": r["id"], "no": r["quote_no"], "customer": r["customer"] or "", "valid_until": r["valid_until"] or "",
            "notes": r["notes"] or "", "discount": r["discount"] or 0, "total": r["total"], "created_at": r["created_at"],
            "updated_at": r["updated_at"], "items": d.get("items", []), "subtotal": d.get("subtotal", 0)}


def delete_quote(conn, qid):
    r = conn.execute("SELECT quote_no FROM calc_quotes WHERE id=?", (qid,)).fetchone()
    if r:
        conn.execute("DELETE FROM calc_quotes WHERE id=?", (qid,))
    return r["quote_no"] if r else None


def list_quotes(conn, q=""):
    sql = ("SELECT q.id, q.quote_no, q.customer, q.valid_until, q.total, q.n_items, q.created_at, q.updated_at, u.name by_name "
           "FROM calc_quotes q LEFT JOIN users u ON u.id=q.created_by")
    args = []
    if q:
        sql += " WHERE q.quote_no LIKE ? OR q.customer LIKE ? OR q.data LIKE ?"
        args = ["%" + q + "%"] * 3
    return [dict(r) for r in conn.execute(sql + " ORDER BY q.id DESC LIMIT 500", args)]


def default_valid_until(days=14):
    return (datetime.date.today() + datetime.timedelta(days=days)).isoformat()


# ------------------------------------------------------------------ routes
def register(app, get_db, fnum, money):
    import os
    from flask import Response, abort, flash, g, jsonify, redirect, render_template, request, url_for

    import docs

    def biz(conn):
        return {k: db.get_setting(conn, k, "") for k in ("business_name", "business_address", "business_contact", "business_tin")}

    @app.route("/calculator")
    def calc_page():
        conn = get_db()
        quote = None
        qid = request.args.get("quote", "")
        if qid.isdigit():
            quote = load_quote(conn, int(qid))
            if not quote:
                flash("That quotation no longer exists.", "warn")
                return redirect(url_for("calc_page"))
        boot = {"materials": materials_catalog(conn), "machines": machines_payload(conn), "quote": quote,
                "down_pct": fnum(db.get_setting(conn, "down_payment_pct", "50"), 50),
                "valid_default": default_valid_until(), "platforms": list(PLATFORMS),
                "customers": [r["name"] for r in conn.execute("SELECT name FROM customers WHERE name<>'' ORDER BY name COLLATE NOCASE LIMIT 800")]}
        n = conn.execute("SELECT COUNT(*) c FROM calc_quotes").fetchone()["c"]
        return render_template("calculator.html", boot=boot, n_quotes=n)

    @app.route("/calculator/save", methods=["POST"])
    def calc_save():
        conn = get_db()
        body = request.get_json(silent=True) or {}
        qid = body.get("id")
        res = save_quote(conn, body, g.user["id"], int(qid) if str(qid or "").isdigit() else None)
        if not res:
            return jsonify(error="That quotation no longer exists. Use Save quote again to keep it as a new one."), 404
        db.audit(conn, g.user["id"], "calc_quote_saved", res[1])
        conn.commit()
        return jsonify(id=res[0], no=res[1])

    @app.route("/calculator/press/<int:mid>", methods=["POST"])
    def calc_press(mid):
        conn = get_db()
        b = request.get_json(silent=True) or {}
        if not save_press(conn, mid, b.get("watts"), b.get("duty"), b.get("warm")):
            return jsonify(error="Machine not found."), 404
        conn.commit()
        p = [x for x in machines_payload(conn)["presses"] if x["id"] == mid]
        return jsonify(press=p[0] if p else None)

    @app.route("/calculator/quotes")
    def calc_quotes():
        q = request.args.get("q", "").strip()
        return render_template("calc_quotes.html", rows=list_quotes(get_db(), q), q=q)

    @app.route("/calculator/quotes/<int:qid>/delete", methods=["POST"])
    def calc_quote_delete(qid):
        conn = get_db()
        no = delete_quote(conn, qid)
        if no:
            db.audit(conn, g.user["id"], "calc_quote_deleted", no)
            conn.commit()
            flash("Quotation %s deleted." % no, "ok")
        return redirect(url_for("calc_quotes", q=request.form.get("q") or None))

    def printable(qid):
        conn = get_db()
        quote = load_quote(conn, qid) or abort(404)
        rows = []
        for it in quote["items"]:
            p = it.get("calc") or item_price(clean_item(it))
            rows.append({"name": it["name"], "qty": it["qty"], "price": p["price"], "amount": round(it["qty"] * p["price"], 2)})
        sub = round(sum(r["amount"] for r in rows), 2)
        pct = fnum(db.get_setting(conn, "down_payment_pct", "50"), 50)
        return {"q": quote, "rows": rows, "sub": sub, "total": quote["total"], "dp_pct": pct,
                "dp": round(quote["total"] * pct / 100.0, 2), "biz": biz(conn)}

    @app.route("/calculator/quotes/<int:qid>/print")
    def calc_quote_print(qid):
        return render_template("calc_print.html", **printable(qid))

    @app.route("/calculator/quotes/<int:qid>/pdf")
    def calc_quote_pdf(qid):
        ctx = printable(qid)
        return Response(docs.quote_pdf(ctx, os.path.join(app.static_folder, "logo.png")), mimetype="application/pdf",
                        headers={"Content-Disposition": "inline; filename=%s.pdf" % ctx["q"]["no"]})
