"""Cost per page for Print and Xerox: ink / toner / drum + printer electricity.

How it plugs in (nothing special at order time):
  * every enabled cost part (e.g. "MFC-J2340DW - Black ink") is an overhead material with no stock tracking, whose
    unit cost is the current cost per page;
  * every enabled product gets those materials in its recipe (the "managed" lines in cpp_recipe);
  * when an order goes into production the normal recipe deduction adds the cost to the order.
New machines (printers) and new Print/Xerox products are picked up automatically by sync(); each can be switched off,
and every value can be typed in by hand.
"""
import db

PRINTER_KINDS = {"Inkjet Printer": "inkjet", "Plotter": "inkjet", "Laser Printer": "laser"}
AUTO_CATEGORIES = ("Print", "Xerox")          # products here are added automatically (per-page products only)
COVERAGE = [("text", "Text / light"), ("graphics", "Graphics (normal)"), ("photo", "Photo / full page")]
PART_LABEL = {"ink_bw": "Black ink", "ink_color": "Colour ink", "toner": "Toner", "drum": "Drum", "elec": "Electricity"}
SUPPLY_KINDS = {"inkjet": ("ink_bw", "ink_color"), "laser": ("toner", "drum")}
INK_PARTS = ("ink_bw", "ink_color", "toner")

SEED_MACHINES = [   # name, type, model, watts printing/ready/sleep/off (or single), pages per minute, warm-up sec
    ("Brother MFC-J2340DW", "Inkjet Printer", "MFC-J2340DW", (35, 5.5, 0.9, 0.03), 8, 0),
    ("Brother DCP-L2550DW", "Laser Printer", "DCP-L2550DW", (260, 42, 6.2, 0.03), 20, 30),
    ("Brother DCP-T310", "Inkjet Printer", "DCP-T310", (14, 2.5, 0.8, 0.2), 5, 0),
    ("Epson L110", "Inkjet Printer", "L110", (12, 3.5, 1.2, 0.3), 5, 0),
    ("Quaff Laminator", "Other", "", ("~600 W while in use",), None, 0),
    ("Quaff Heat Press", "Heat Press", "", ("~1800 W while in use",), None, 0),
    ("Impulse Sealer Machine", "Other", "", ("~650 W while sealing",), None, 0),
]


# ------------------------------------------------------------------ settings and maths
def settings(conn):
    g = lambda k, d: float(db.get_setting(conn, k, d))
    return {"rate": g("cpp_rate", "16"), "jobp": max(g("cpp_job_pages", "10"), 1),
            "cov": {"text": g("cpp_cov_text", "0.5"), "graphics": g("cpp_cov_graphics", "1"), "photo": g("cpp_cov_photo", "2")}}


def elec_per_page(cm, st):
    """Electricity for one page. cm = cpp_machines row (dict)."""
    if cm["elec_override"] is not None:
        return cm["elec_override"]
    w, ppm = cm["watts_printing"] or 0, cm["ppm"] or 0
    if w <= 0 or ppm <= 0:
        return 0.0
    per_sec = w * st["rate"] / 3600000.0
    return per_sec * (60.0 / ppm) + per_sec * (cm["warmup_sec"] or 0) / st["jobp"]


def supply_per_page(s):
    if s["override"] is not None:
        return s["override"]
    return s["cost"] / s["pages"] if (s["pages"] or 0) > 0 else 0.0


def machine_rates(conn, machine_id, st=None):
    """{'elec': x, 'ink_bw': x, ...} per page for one machine (disabled parts count as 0)."""
    st = st or settings(conn)
    cm = conn.execute("SELECT * FROM cpp_machines WHERE machine_id=?", (machine_id,)).fetchone()
    if not cm:
        return {}
    out = {"elec": elec_per_page(dict(cm), st)}
    for s in conn.execute("SELECT * FROM cpp_supplies WHERE machine_id=? AND enabled=1", (machine_id,)):
        out[s["kind"]] = supply_per_page(dict(s))
    return out


def product_breakdown(conn, cp, st=None):
    """Cost per product unit from a cpp_products row: dict(ink, drum, elec, total, qty lines)."""
    st = st or settings(conn)
    m = conn.execute("SELECT m.id, m.kind, cm.enabled FROM machines m JOIN cpp_machines cm ON cm.machine_id=m.id WHERE m.id=?",
                     (cp["machine_id"],)).fetchone() if cp["machine_id"] else None
    if not m or not m["enabled"]:
        return None
    rates, laser = machine_rates(conn, m["id"], st), PRINTER_KINDS.get(m["kind"]) == "laser"
    ppu, ink, drum = cp["pages_per_unit"] or 1, 0.0, 0.0
    if laser:
        ink, drum = rates.get("toner", 0) * ppu, rates.get("drum", 0) * ppu
    elif cp["mode"] == "color":
        ink = rates.get("ink_color", 0) * ppu * st["cov"].get(cp["coverage"], 1)
    else:
        ink = rates.get("ink_bw", 0) * ppu
    elec = rates.get("elec", 0) * ppu
    return {"ink": ink, "drum": drum, "elec": elec, "total": ink + drum + elec}


def suggest_pages(conn, machine_id, kind):
    """Average pages between the last refills in the Machine log (Ink Refill entries with a page counter)."""
    words = {"ink_bw": ("black", "bw", "b&w", "mono"), "ink_color": ("colo", "cyan", "magenta", "yellow", "cmy"),
             "toner": ("toner",), "drum": ("drum",)}[kind]
    rows = [r for r in conn.execute("SELECT detail, counter_total FROM machine_logs WHERE machine_id=? AND kind='Ink Refill' "
                                    "AND counter_total IS NOT NULL ORDER BY logged_at, id", (machine_id,))
            if any(w in (r["detail"] or "").lower() for w in words)]
    gaps = [rows[i]["counter_total"] - rows[i - 1]["counter_total"] for i in range(1, len(rows))
            if rows[i]["counter_total"] > rows[i - 1]["counter_total"]]
    return round(sum(gaps[-3:]) / len(gaps[-3:])) if gaps else None


# ------------------------------------------------------------------ keeping everything in step
def _guess(conn, p, machines):
    """Default machine / mode for a new product."""
    name = p["name"].lower()
    mode = "color" if ("color" in name or "colour" in name or "photo" in name) else "bw"
    cov = "photo" if "photo" in name else "text" if "text" in name else "graphics"
    lasers = [m for m in machines if PRINTER_KINDS[m["kind"]] == "laser"]
    inkjets = [m for m in machines if PRINTER_KINDS[m["kind"]] == "inkjet"]
    pick = (lasers if (p["cat"].lower() == "xerox" and mode == "bw") else inkjets) or lasers or inkjets
    return (pick[0]["id"] if pick else None), mode, cov


def sync(conn):
    """Add every printer to the machine list and every Print/Xerox per-page product to the product list (new ones only),
    then rebuild the cost parts and recipes. Safe to run any time."""
    machines = conn.execute("SELECT id, kind FROM machines WHERE active=1 AND kind IN ('Inkjet Printer','Laser Printer','Plotter') "
                            "ORDER BY id").fetchall()
    for m in machines:
        conn.execute("INSERT OR IGNORE INTO cpp_machines(machine_id) VALUES(?)", (m["id"],))
        for k in SUPPLY_KINDS[PRINTER_KINDS[m["kind"]]]:
            conn.execute("INSERT OR IGNORE INTO cpp_supplies(machine_id,kind) VALUES(?,?)", (m["id"], k))
    for p in conn.execute("SELECT p.id, p.name, c.name cat FROM products p JOIN categories c ON c.id=p.category_id "
                          "WHERE p.active=1 AND p.pricing_type='per_page' AND c.name IN (%s) AND p.id NOT IN "
                          "(SELECT product_id FROM cpp_products) AND p.id NOT IN (SELECT product_id FROM cpp_skip WHERE kind='w')"
                          % ",".join("?" * len(AUTO_CATEGORIES)), AUTO_CATEGORIES).fetchall():
        mid, mode, cov = _guess(conn, p, machines)
        conn.execute("INSERT INTO cpp_products(product_id,enabled,machine_id,mode,coverage) VALUES(?,1,?,?,?)", (p["id"], mid, mode, cov))
    for p in conn.execute("SELECT id, name, category cat FROM online_products WHERE active=1 AND pricing_type='per_page' AND "
                          "lower(category) IN (%s) AND id NOT IN (SELECT product_id FROM cpp_online_products) AND id NOT IN "
                          "(SELECT product_id FROM cpp_skip WHERE kind='o')" % ",".join("?" * len(AUTO_CATEGORIES)),
                          [c.lower() for c in AUTO_CATEGORIES]).fetchall():
        mid, mode, cov = _guess(conn, p, machines)
        conn.execute("INSERT INTO cpp_online_products(product_id,enabled,machine_id,mode,coverage) VALUES(?,1,?,?,?)", (p["id"], mid, mode, cov))
    apply(conn)


def _item(conn, machine, part):
    """The overhead material for one cost part of one machine (created on first use)."""
    r = conn.execute("SELECT i.material_id FROM cpp_items i WHERE i.machine_id=? AND i.part=?", (machine["id"], part)).fetchone()
    name = "Cost/page - %s - %s" % (machine["name"], PART_LABEL[part])
    if r:
        conn.execute("UPDATE materials SET name=? WHERE id=?", (name, r["material_id"]))
        return r["material_id"]
    mid = db.add_material(conn, name, "page", 0, 0)
    conn.execute("UPDATE materials SET notes=? WHERE id=?", ("Managed by Cost per page. Not stock: it only adds cost to orders.", mid))
    conn.execute("INSERT INTO cpp_items(material_id,machine_id,part) VALUES(?,?,?)", (mid, machine["id"], part))
    return mid


def _set_rate(conn, material_id, rate):
    """Record the current cost per page as the latest 'batch' so new orders use it and old orders keep theirs."""
    rate = round(rate, 6)
    b = conn.execute("SELECT id, unit_cost, purchased_at FROM stock_batches WHERE material_id=? ORDER BY purchased_at DESC, id DESC LIMIT 1",
                     (material_id,)).fetchone()
    if b and abs(b["unit_cost"] - rate) < 1e-9:
        return
    if b and b["purchased_at"] == db.today():
        conn.execute("UPDATE stock_batches SET unit_cost=? WHERE id=?", (rate, b["id"]))
    else:
        conn.execute("INSERT INTO stock_batches(material_id,purchased_at,qty_in,qty_left,unit_cost,total_cost,notes) VALUES(?,?,0,0,?,0,?)",
                     (material_id, db.today(), rate, "cost per page rate"))


def apply(conn):
    """Update the rate of every cost part and rewrite the managed recipe lines of every product."""
    st = settings(conn)
    machines = {m["id"]: m for m in conn.execute("SELECT * FROM machines")}
    items = {}                                   # (machine_id, part) -> material_id, for enabled parts
    for cm in conn.execute("SELECT * FROM cpp_machines WHERE enabled=1"):
        m = machines.get(cm["machine_id"])
        if not m or not m["active"]:
            continue
        rates = machine_rates(conn, m["id"], st)
        for part, rate in rates.items():
            items[(m["id"], part)] = _item(conn, m, part)
            _set_rate(conn, items[(m["id"], part)], rate)
    # managed recipe lines: remove, then add again for enabled products (walk-in products, then online products)
    for prod, cpt, pm, rec in (("products", "cpp_products", "product_materials", "cpp_recipe"),
                               ("online_products", "cpp_online_products", "online_product_materials", "cpp_online_recipe")):
        conn.execute("DELETE FROM %s WHERE (product_id, material_id) IN (SELECT product_id, material_id FROM %s)" % (pm, rec))
        conn.execute("DELETE FROM " + rec)
        for cp in conn.execute("SELECT cp.*, p.active FROM %s cp JOIN %s p ON p.id=cp.product_id WHERE cp.enabled=1 AND p.active=1" % (cpt, prod)):
            m = machines.get(cp["machine_id"])
            if not m or m["kind"] not in PRINTER_KINDS:
                continue
            laser, ppu = PRINTER_KINDS[m["kind"]] == "laser", cp["pages_per_unit"] or 1
            want = []
            if laser:
                want += [("toner", ppu), ("drum", ppu)]
            elif cp["mode"] == "color":
                want.append(("ink_color", ppu * st["cov"].get(cp["coverage"], 1)))
            else:
                want.append(("ink_bw", ppu))
            want.append(("elec", ppu))
            for part, qty in want:
                mat = items.get((m["id"], part))
                if mat and qty > 0 and not conn.execute("SELECT 1 FROM %s WHERE product_id=? AND material_id=?" % pm,
                                                        (cp["product_id"], mat)).fetchone():
                    conn.execute("INSERT INTO %s(product_id,material_id,qty_per_unit) VALUES(?,?,?)" % pm, (cp["product_id"], mat, qty))
                    conn.execute("INSERT INTO %s(product_id,material_id) VALUES(?,?)" % rec, (cp["product_id"], mat))


def seed_machines(conn):
    """One-time: add the machines the owner listed (printers get their power figures; the rest just notes)."""
    if db.get_setting(conn, "cpp_seeded", "") == "1":
        return
    import maintenance
    for name, kind, model, watts, ppm, warm in SEED_MACHINES:
        row = conn.execute("SELECT id FROM machines WHERE name=? COLLATE NOCASE OR (model<>'' AND model=? COLLATE NOCASE)", (name, model)).fetchone()
        if len(watts) == 4:
            note = "Power: printing ~%g W, ready ~%g W, sleep ~%g W, off ~%g W." % watts
        else:
            note = "Power: %s." % watts[0]
        if row:
            mid = row["id"]
        else:
            mid = maintenance.add_machine(conn, name, kind, model=model or None, notes=note)
        if len(watts) == 4 and kind in PRINTER_KINDS and not conn.execute("SELECT 1 FROM cpp_machines WHERE machine_id=?", (mid,)).fetchone():
            conn.execute("INSERT INTO cpp_machines(machine_id,watts_printing,watts_ready,watts_sleep,ppm,warmup_sec) VALUES(?,?,?,?,?,?)",
                         (mid, watts[0], watts[1], watts[2], ppm, warm))
    db.set_setting(conn, "cpp_seeded", "1")
    sync(conn)


# ------------------------------------------------------------------ reports
def charged(conn, start, end):
    """Cost-per-page charges on orders between two dates (end exclusive): ink/toner, drum, electricity (pesos)."""
    out = {"ink": 0.0, "drum": 0.0, "elec": 0.0}
    for r in conn.execute("SELECT i.part, SUM(sm.amount) a FROM stock_moves sm JOIN cpp_items i ON i.material_id=sm.material_id "
                          "WHERE sm.kind='used' AND sm.moved_at>=? AND sm.moved_at<? GROUP BY i.part", (start, end)):
        out["ink" if r["part"] in INK_PARTS else r["part"]] += r["a"] or 0
    return {k: round(v, 2) for k, v in out.items()}


def monthly(conn, month):
    """Per machine for 'YYYY-MM': pages printed, ink/toner, drum, electricity charged to orders."""
    rows = {}
    for r in conn.execute("SELECT i.machine_id, i.part, SUM(sm.qty) qty, SUM(sm.amount) amt FROM stock_moves sm "
                          "JOIN cpp_items i ON i.material_id=sm.material_id WHERE sm.kind='used' AND substr(sm.moved_at,1,7)=? "
                          "GROUP BY i.machine_id, i.part", (month,)):
        d = rows.setdefault(r["machine_id"], {"pages": 0, "ink": 0.0, "drum": 0.0, "elec": 0.0, "ink_bw": 0.0, "ink_color": 0.0})
        if r["part"] == "elec":
            d["pages"] += r["qty"]
        if r["part"] in INK_PARTS:
            d["ink"] += r["amt"]
            if r["part"] in d:
                d[r["part"]] += r["amt"]
        elif r["part"] in d:
            d[r["part"]] += r["amt"]
    out = []
    for mid, d in rows.items():
        m = conn.execute("SELECT name FROM machines WHERE id=?", (mid,)).fetchone()
        d.update(machine=m["name"] if m else "(removed machine)", total=d["ink"] + d["drum"] + d["elec"])
        out.append({k: (round(v, 2) if isinstance(v, float) else v) for k, v in d.items()})
    out.sort(key=lambda x: -x["total"])
    return out
