"""Stock logic: batches with their own unit cost, oldest-first (FIFO) usage, recipes, adjustments.

Stock on hand for a material = sum of qty_left over its batches. A batch can go negative when more is used than was
bought (the Excel did this too); the next purchase simply brings the total back up.
"""
import db

EPS = 0.00005


def _q(x):
    return round(float(x), 4)


def get_supplier(conn, name):
    name = (name or "").strip()
    if not name:
        return None
    row = conn.execute("SELECT id FROM suppliers WHERE name=? COLLATE NOCASE", (name,)).fetchone()
    return row["id"] if row else conn.execute("INSERT INTO suppliers(name) VALUES(?)", (name,)).lastrowid


def on_hand(conn, material_id):
    return _q(conn.execute("SELECT COALESCE(SUM(qty_left),0) s FROM stock_batches WHERE material_id=?",
                           (material_id,)).fetchone()["s"])


def last_unit_cost(conn, material_id):
    r = conn.execute("SELECT unit_cost FROM stock_batches WHERE material_id=? AND unit_cost>0 "
                     "ORDER BY purchased_at DESC, id DESC LIMIT 1", (material_id,)).fetchone()
    return r["unit_cost"] if r else 0.0


def receive(conn, material_id, units, total_cost, date, supplier_id=None, brand=None, pack_desc=None,
            notes=None, user_id=None, legacy_code=None):
    """Add a purchase batch. units = number of base units (pcs, ml...) received; total_cost = what was paid."""
    units, total_cost = _q(units), round(float(total_cost), 2)
    unit_cost = round(total_cost / units, 6) if units else 0
    return conn.execute(
        "INSERT INTO stock_batches(material_id,supplier_id,legacy_code,purchased_at,brand,pack_desc,notes,qty_in,qty_left,"
        "unit_cost,total_cost,created_by) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (material_id, supplier_id, legacy_code, date, brand or None, pack_desc or None, notes or None,
         units, units, unit_cost, total_cost, user_id)).lastrowid


def _take(conn, material_id, qty):
    """Allocate qty oldest-first. Returns [(batch_id, qty, unit_cost)], overdrawing the newest batch if needed."""
    parts, need = [], _q(qty)
    for b in conn.execute("SELECT id, qty_left, unit_cost FROM stock_batches WHERE material_id=? AND qty_left>0 "
                          "ORDER BY purchased_at, id", (material_id,)).fetchall():
        if need <= EPS:
            break
        take = min(need, b["qty_left"])
        parts.append((b["id"], _q(take), b["unit_cost"]))
        need = _q(need - take)
    if need > EPS:  # not enough stock recorded: overdraw the newest batch (or a zero-cost placeholder batch)
        b = conn.execute("SELECT id, unit_cost FROM stock_batches WHERE material_id=? "
                         "ORDER BY purchased_at DESC, id DESC LIMIT 1", (material_id,)).fetchone()
        if b is None:
            bid = receive(conn, material_id, 0, 0, db.today(), notes="placeholder - no purchase recorded yet")
            b = {"id": bid, "unit_cost": 0.0}
        parts.append((b["id"], need, b["unit_cost"]))
    return parts, need > EPS


def consume(conn, material_id, qty, order_id=None, user_id=None, auto=0, note=None, when=None, kind="used", online_order_id=None):
    """Use stock (for an order). Returns (total_cost, overdrawn?)."""
    qty = _q(qty)
    if qty <= 0:
        return 0.0, False
    parts, over = _take(conn, material_id, qty)
    tracked = conn.execute("SELECT track_stock FROM materials WHERE id=?", (material_id,)).fetchone()
    over = over and bool(tracked and tracked["track_stock"])  # overhead allowances never "run out"
    total = 0.0
    for bid, q, cost in parts:
        amount = round(q * cost, 2)
        total += amount
        conn.execute("UPDATE stock_batches SET qty_left=qty_left-? WHERE id=?", (q, bid))
        conn.execute("INSERT INTO stock_moves(material_id,batch_id,order_id,online_order_id,kind,qty,unit_cost,amount,moved_at,auto,note,user_id) "
                     "VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (material_id, bid, order_id, online_order_id, kind, q, cost, amount, when or db.now(), auto, note, user_id))
    if order_id:
        db.recalc_order(conn, order_id)
    if online_order_id:
        db.recalc_online(conn, online_order_id)
    return round(total, 2), over


def remove_usage(conn, move_id):
    """Take a usage line back out of an order and return the quantity to its batch."""
    m = conn.execute("SELECT * FROM stock_moves WHERE id=? AND kind='used'", (move_id,)).fetchone()
    if not m:
        return None
    if m["batch_id"]:
        conn.execute("UPDATE stock_batches SET qty_left=qty_left+? WHERE id=?", (m["qty"], m["batch_id"]))
    conn.execute("DELETE FROM stock_moves WHERE id=?", (move_id,))
    if m["order_id"]:
        db.recalc_order(conn, m["order_id"])
    if m["online_order_id"]:
        db.recalc_online(conn, m["online_order_id"])
    return m


def _delta_cost(conn, material_id, delta):
    """Peso value of a stock change (negative delta = what the shortfall cost, oldest-first; positive = at newest cost)."""
    if abs(delta) <= EPS:
        return 0.0
    if delta < 0:
        parts, _ = _take(conn, material_id, -delta)
        return round(-sum(q * c for _, q, c in parts), 2)
    b = conn.execute("SELECT unit_cost FROM stock_batches WHERE material_id=? ORDER BY purchased_at DESC, id DESC LIMIT 1",
                     (material_id,)).fetchone()
    return round(delta * (b["unit_cost"] if b else 0), 2)


def _apply_delta(conn, material_id, delta, reason, user_id=None, note=None, stockout_id=None, when=None):
    """Record a signed stock change. Shortfalls are taken oldest-first; surpluses go on the newest batch."""
    when = when or db.now()
    if delta < 0:
        parts, _ = _take(conn, material_id, -delta)
        for bid, q, cost in parts:
            conn.execute("UPDATE stock_batches SET qty_left=qty_left-? WHERE id=?", (q, bid))
            conn.execute("INSERT INTO stock_moves(material_id,batch_id,kind,qty,unit_cost,amount,moved_at,note,user_id,reason,stockout_id) "
                         "VALUES(?,?,'adjust',?,?,?,?,?,?,?,?)",
                         (material_id, bid, -q, cost, round(-q * cost, 2), when, note, user_id, reason, stockout_id))
    else:
        b = conn.execute("SELECT id, unit_cost FROM stock_batches WHERE material_id=? ORDER BY purchased_at DESC, id DESC LIMIT 1",
                         (material_id,)).fetchone()
        if b is None:
            bid, cost = receive(conn, material_id, 0, 0, db.today(), notes="placeholder - found stock"), 0.0
        else:
            bid, cost = b["id"], b["unit_cost"]
        conn.execute("UPDATE stock_batches SET qty_left=qty_left+? WHERE id=?", (delta, bid))
        conn.execute("INSERT INTO stock_moves(material_id,batch_id,kind,qty,unit_cost,amount,moved_at,note,user_id,reason,stockout_id) "
                     "VALUES(?,?,'adjust',?,?,?,?,?,?,?,?)",
                     (material_id, bid, delta, cost, round(delta * cost, 2), when, note, user_id, reason, stockout_id))


def adjust_to_count(conn, material_id, counted, user_id=None, note=None):
    """Set stock to a counted quantity (reason 'count'); also stamps the last-counted date."""
    counted = _q(counted)
    delta = _q(counted - on_hand(conn, material_id))
    if abs(delta) > EPS:
        _apply_delta(conn, material_id, delta, "count", user_id, note)
    else:
        delta = 0.0
    conn.execute("UPDATE materials SET last_counted_at=? WHERE id=?", (db.now(), material_id))
    return delta


def count_preview(conn, counts):
    """counts = [(material_id, counted or None)] -> rows with system qty, variance and its peso value."""
    out = []
    for mid, counted in counts:
        m = conn.execute("SELECT id, code, name, unit, last_counted_at FROM materials WHERE id=?", (mid,)).fetchone()
        sysq = on_hand(conn, mid)
        if counted is None:
            out.append({"id": mid, "code": m["code"], "name": m["name"], "unit": m["unit"], "system": sysq, "counted": None,
                        "delta": 0.0, "peso": 0.0, "last": m["last_counted_at"]})
            continue
        delta = _q(counted - sysq)
        out.append({"id": mid, "code": m["code"], "name": m["name"], "unit": m["unit"], "system": sysq, "counted": _q(counted),
                    "delta": 0.0 if abs(delta) <= EPS else delta, "peso": _delta_cost(conn, mid, delta), "last": m["last_counted_at"]})
    return out


def apply_count(conn, counts, user_id, is_admin, limit, note="Count correction"):
    """Apply a count sheet. Staff may only apply a variance worth up to `limit` pesos per material; bigger ones are
    skipped and returned for admin approval. Returns (applied_rows, skipped_rows)."""
    applied, skipped = [], []
    for r in count_preview(conn, counts):
        if r["counted"] is None:
            continue
        if not is_admin and abs(r["peso"]) > limit:
            skipped.append(r)
            continue
        adjust_to_count(conn, r["id"], r["counted"], user_id, note)
        applied.append(r)
    return applied, skipped


def stock_out(conn, reason, qty, material_id=None, product_id=None, note=None, user_id=None, out_date=None):
    """Take stock out for something that is not a sale. A material is taken directly; a product is taken through its
    recipe (its materials x qty). Returns (stockout_id, cost, no_recipe)."""
    qty = _q(qty)
    out_date = out_date or db.today()
    when = out_date + " " + db.now()[11:]
    sid = conn.execute("INSERT INTO stock_outs(out_date,reason,material_id,product_id,qty,note,user_id) VALUES(?,?,?,?,?,?,?)",
                       (out_date, reason, material_id, product_id, qty, note or None, user_id)).lastrowid
    lines, no_recipe = [], False
    if material_id:
        lines = [(material_id, qty)]
    else:
        rows = conn.execute("SELECT pm.material_id, pm.qty_per_unit q FROM product_materials pm WHERE pm.product_id=? "
                            "AND pm.material_id NOT IN (SELECT material_id FROM cpp_items)", (product_id,)).fetchall()
        lines = [(r["material_id"], r["q"] * qty) for r in rows]
        no_recipe = not lines
    total = 0.0
    for mid, q in lines:
        if q <= EPS:
            continue
        if not conn.execute("SELECT track_stock FROM materials WHERE id=?", (mid,)).fetchone()["track_stock"]:
            continue  # overhead allowances have no stock to take
        before = conn.execute("SELECT COALESCE(SUM(amount),0) s FROM stock_moves WHERE stockout_id=?", (sid,)).fetchone()["s"]
        _apply_delta(conn, mid, -q, reason, user_id, note, sid, when)
        total += -(conn.execute("SELECT COALESCE(SUM(amount),0) s FROM stock_moves WHERE stockout_id=?", (sid,)).fetchone()["s"] - before)
    conn.execute("UPDATE stock_outs SET cost=? WHERE id=?", (round(total, 2), sid))
    return sid, round(total, 2), no_recipe


def void_stock_out(conn, sid):
    """Undo a stock out: the quantities go back into their batches."""
    so = conn.execute("SELECT * FROM stock_outs WHERE id=? AND voided=0", (sid,)).fetchone()
    if not so:
        return None
    for m in conn.execute("SELECT * FROM stock_moves WHERE stockout_id=?", (sid,)).fetchall():
        if m["batch_id"]:
            conn.execute("UPDATE stock_batches SET qty_left=qty_left-? WHERE id=?", (m["qty"], m["batch_id"]))  # qty is negative
    conn.execute("DELETE FROM stock_moves WHERE stockout_id=?", (sid,))
    conn.execute("UPDATE stock_outs SET voided=1 WHERE id=?", (sid,))
    return so


def deduct_for_order(conn, order_id, user_id=None):
    """When production starts: take each product's recipe x quantity out of stock, once per order.
    Returns (lines_used, shortages) where each is a list of readable strings."""
    o = conn.execute("SELECT materials_deducted FROM orders WHERE id=?", (order_id,)).fetchone()
    if not o or o["materials_deducted"]:
        return [], []
    import cpp
    cpp.sync(conn)      # pick up any new Print/Xerox product or printer before costing the order
    used, short = [], []
    rows = conn.execute(
        "SELECT pm.material_id, m.code, m.name, m.unit, SUM(oi.qty*pm.qty_per_unit) need FROM order_items oi "
        "JOIN product_materials pm ON pm.product_id=oi.product_id JOIN materials m ON m.id=pm.material_id "
        "WHERE oi.order_id=? GROUP BY pm.material_id", (order_id,)).fetchall()
    for r in rows:
        cost, over = consume(conn, r["material_id"], r["need"], order_id, user_id, auto=1, note="auto: recipe")
        used.append("%g %s %s" % (_q(r["need"]), r["unit"], r["name"]))
        if over:
            short.append(r["name"])
    conn.execute("UPDATE orders SET materials_deducted=1 WHERE id=?", (order_id,))
    return used, short


def deduct_for_online_order(conn, oid, user_id=None):
    """Same as deduct_for_order for an online order: recipe x quantity of each online product, once per order.
    Materials already added by hand are not added twice; the rest of the recipe still is.
    Returns (lines_used, shortages, names_skipped_because_hand_added)."""
    o = conn.execute("SELECT materials_deducted FROM online_orders WHERE id=?", (oid,)).fetchone()
    if not o or o["materials_deducted"]:
        return [], [], []
    conn.execute("UPDATE online_orders SET materials_deducted=1 WHERE id=?", (oid,))
    import cpp
    cpp.sync(conn)
    # a material you already added by hand is not added again; everything else in the recipe (ink, electricity ...) still is
    by_hand = {r["material_id"] for r in conn.execute(
        "SELECT DISTINCT material_id FROM stock_moves WHERE online_order_id=? AND kind='used' AND auto=0", (oid,))}
    used, short, skipped = [], [], []
    rows = conn.execute(
        "SELECT pm.material_id, m.name, m.unit, SUM(oi.qty*pm.qty_per_unit) need FROM online_order_items oi "
        "JOIN online_product_materials pm ON pm.product_id=oi.product_id JOIN materials m ON m.id=pm.material_id "
        "WHERE oi.order_id=? GROUP BY pm.material_id", (oid,)).fetchall()
    for r in rows:
        if r["material_id"] in by_hand:
            skipped.append(r["name"])
            continue
        cost, over = consume(conn, r["material_id"], r["need"], None, user_id, auto=1, note="auto: recipe", online_order_id=oid)
        used.append("%g %s %s" % (_q(r["need"]), r["unit"], r["name"]))
        if over:
            short.append(r["name"])
    db.recalc_online(conn, oid)
    return used, short, skipped


# ------------------------------------------------------------------ queries
def overview(conn, view="instock", q=""):
    """Materials with stock, latest cost and a low-stock flag. view: instock | low | negative | all."""
    sql = ("SELECT m.id, m.code, m.name, m.unit, m.reorder_level, m.active, m.track_stock, m.last_counted_at last_counted, "
           "COALESCE(SUM(b.qty_left),0) on_hand, "
           "COALESCE(SUM(CASE WHEN b.qty_left>0 THEN b.qty_left*b.unit_cost ELSE 0 END),0) value, "
           "(SELECT unit_cost FROM stock_batches x WHERE x.material_id=m.id AND x.unit_cost>0 "
           " ORDER BY x.purchased_at DESC, x.id DESC LIMIT 1) last_cost, "
           "(SELECT MAX(moved_at) FROM stock_moves s WHERE s.material_id=m.id AND s.kind='used') last_used "
           "FROM materials m LEFT JOIN stock_batches b ON b.material_id=m.id WHERE m.active=1")
    args = []
    if q:
        sql += " AND (m.name LIKE ? OR m.code LIKE ?)"
        args += ["%" + q + "%"] * 2
    if view != "all":  # overhead allowances (track_stock=0) only appear under "All"
        sql += " AND m.track_stock=1"
    sql += " GROUP BY m.id"
    having = {"instock": " HAVING on_hand > 0.00005 OR (m.reorder_level>0 AND on_hand <= m.reorder_level)",
              "low": " HAVING m.reorder_level>0 AND on_hand <= m.reorder_level",
              "negative": " HAVING on_hand < -0.00005", "all": ""}.get(view, "")
    rows = [dict(r) for r in conn.execute(sql + having + " ORDER BY m.name COLLATE NOCASE", args)]
    for r in rows:
        r["low"] = bool(r["track_stock"]) and r["reorder_level"] > 0 and r["on_hand"] <= r["reorder_level"]
        r["on_hand"] = _q(r["on_hand"])
    return rows


def low_stock(conn, limit=12):
    rows = [r for r in overview(conn, "low")]
    rows.sort(key=lambda r: (r["on_hand"] / r["reorder_level"]) if r["reorder_level"] else 0)
    return rows[:limit], len(rows)


def negative_count(conn):
    return len(overview(conn, "negative"))
