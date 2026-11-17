"""Import the operational sheets of the legacy Excel workbook (XA_Pricelist.xlsx).

Imports: Project (main sales log), Online Shop (Shopee/Lazada), PrintShop (older walk-in log).
Safe to re-run: rows whose legacy id already exists are skipped.
Values come from Excel's cached formula results, so the file must have been saved by Excel.
"""
import re
import warnings

import xl

import db
import inventory
import maintenance as maintenance_mod

warnings.filterwarnings("ignore")

# Excel "Type" text -> clean category. Anything not listed keeps its own (stripped) name.
TYPE_MAP = {
    "Print Only": "Print", "Print": "Print",
    "Print & Laminate": "Print & Laminate", "Print and Laminate": "Print & Laminate",
    "Photo": "Photo", "Photopaper": "Photo",
    "Photo Top": "Photo Top", "Print and Photo Top": "Photo Top",
    "Sticker Matte": "Sticker", "Sticker Vinyl": "Sticker", "Sticker": "Sticker",
    "Sintra Board": "Sintra", "Sintra": "Sintra",
    "Glass Mug Sip Straw": "Mug", "Mug": "Mug",
    "Sketch Pad": "Notepad",
    "Buy": "Paper Sales",
    "Brochure (4PCS PHOTOPAPER)": "Brochure",
    "Name Tag": "Souvenir", "Head Dress": "Souvenir", "Party Hat": "Souvenir", "Gift Card": "Souvenir",
    "Eyelet": "Others", "Tape": "Others",
    "Tshirt Print": "T-Shirt Print", "Rush Id": "Rush Id",
}
GENERIC_CLIENTS = {"unknown", "assorted", ""}
INK_WORDS = ("ink", "toner", "cartridge", "drum", "cleaning", "glue", "coating", "spray", "solution")


def _num(v, default=0.0):
    try:
        f = float(v)
        return default if f != f else f  # NaN check
    except (TypeError, ValueError):
        return default


def _text(v):
    if v is None or (isinstance(v, float) and v != v):
        return ""
    return str(v).strip()


def _material_name(item, thickness, size):
    """Item + thickness + size, but never repeat a word already in the item name ("Bond Paper A4" + "A4")."""
    name = item
    for part in (thickness, size):
        if part and not re.search(r"(?<![\w#])" + re.escape(part.lower()) + r"(?!\w)", name.lower()):
            name += " " + part
    return name


def _load(path, sheet, header):
    wb = xl.Workbook(path)
    try:
        t = wb.table(sheet, header)
    finally:
        wb.close()      # always release the file (Windows cannot delete a file that is still open)
    rows = []
    for i, r in t.rows:
        if all(xl.isna(v) for v in r.values()):
            continue
        d = xl.to_dt(r.get("Date"))
        if d is None:
            continue
        r["Date"] = d
        rows.append((i, r))
    return xl.Table(t.columns, rows)


class Importer:
    def __init__(self, conn, path, admin_id):
        self.conn, self.path, self.admin_id = conn, path, admin_id
        self.customers = {}
        self.stats = {"orders": 0, "skipped_existing": 0, "payments": 0, "customers": 0,
                      "cost_pending": 0, "materials": 0, "batches": 0, "expenses": 0, "moves": 0,
                      "stock_mismatch": 0, "machines": 0, "machine_logs": 0, "warnings": []}
        self.excel_cost = {}
        self.generic_product = {}
        existing = conn.execute("SELECT legacy_id FROM orders WHERE legacy_id IS NOT NULL").fetchall()
        self.existing = {r["legacy_id"] for r in existing}
        for r in conn.execute("SELECT id, name, is_walkin FROM customers"):
            self.customers[(r["name"].lower(), r["is_walkin"])] = r["id"]

    # -- helpers ---------------------------------------------------------
    def customer(self, name, walkin_label="Walk-in"):
        name = _text(name)
        walkin = name.lower() in GENERIC_CLIENTS
        if walkin:
            name = walkin_label
        key = (name.lower(), 1 if walkin else 0)
        if key not in self.customers:
            cid = self.conn.execute("INSERT INTO customers(name,is_walkin) VALUES(?,?)",
                                    (name, 1 if walkin else 0)).lastrowid
            self.customers[key] = cid
            self.stats["customers"] += 1
        return self.customers[key]

    def product_for(self, legacy_type):
        cat = TYPE_MAP.get(legacy_type, legacy_type) or "Others"
        if cat not in self.generic_product:
            cid = db.get_category(self.conn, cat)
            row = self.conn.execute("SELECT id FROM products WHERE category_id=? AND name=?",
                                    (cid, "%s (custom)" % cat)).fetchone()
            if row:
                pid = row["id"]
            else:
                pid = db.add_product(self.conn, cid, "%s (custom)" % cat, "custom", 0)
            self.generic_product[cat] = pid
        return self.generic_product[cat]

    def add_order(self, legacy_id, order_no, date, customer_id, channel, ext_ref, ltype, desc,
                  qty, price, amount, cost, paid, tithe_ok, notes=None):
        self.excel_cost[legacy_id] = round(cost, 2)
        if legacy_id in self.existing:
            self.stats["skipped_existing"] += 1
            return
        amount = round(amount, 2)
        cost = round(cost, 2)
        cost_pending = 1 if (cost == 0 and amount > 0) else 0
        self.stats["cost_pending"] += cost_pending
        d = date.strftime("%Y-%m-%d")
        oid = self.conn.execute(
            "INSERT INTO orders(order_no,legacy_id,customer_id,channel,external_ref,status,order_date,"
            "staff_id,subtotal,total,amount_paid,cost,cost_pending,notes,paid_in_full_at,tithe_set_aside) "
            "VALUES(?,?,?,?,?,'Released',?,?,?,?,?,?,?,?,?,?)",
            (order_no, legacy_id, customer_id, channel, ext_ref or None, d, self.admin_id, amount, amount,
             amount if (paid and amount > 0) else 0, cost, cost_pending, notes,
             d if paid else None, 1 if tithe_ok else 0)).lastrowid
        self.conn.execute(
            "INSERT INTO order_items(order_id,product_id,description,legacy_type,qty,unit_price,line_total,cost) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (oid, self.product_for(ltype), desc, ltype, qty, price, amount, cost))
        self.conn.execute("UPDATE orders SET materials_deducted=1 WHERE id=?", (oid,))  # history: never auto-deduct
        if paid and amount > 0:
            self.conn.execute(
                "INSERT INTO payments(order_id,method,amount,received_by,paid_at) "
                "VALUES(?, 'unspecified', ?, ?, ?)", (oid, amount, self.admin_id, d + " 00:00:00"))
            self.stats["payments"] += 1
        self.existing.add(legacy_id)
        self.stats["orders"] += 1

    # -- sheets ----------------------------------------------------------
    def project(self):
        df = _load(self.path, "Project", 5)
        for _, r in df.iterrows():
            pid = str(int(r["Project ID"])) if _num(r["Project ID"], None) is not None else _text(r["Project ID"])
            qty, price = _num(r["Quantity"], 1), _num(r["Price"])
            amount = _num(r["Amount"], qty * price)
            ltype = _text(r["Type"])
            self.add_order(pid, pid, r["Date"], self.customer(r["Client"]), "Walk-in", None, ltype,
                           _text(r["Description"]), qty, price, amount, _num(r["Cost"]),
                           _num(r["IsPaid?"]) == 1, _num(r["IsTithesOK?"]) == 1)

    def online(self):
        df = _load(self.path, "Online Shop", 5)
        for _, r in df.iterrows():
            shop = _text(r["Shop"]) or "Other"
            user = _text(r["Username"])
            cust = self.customer(user, walkin_label="%s customer" % shop) if user else \
                self.customer("", walkin_label="%s customer" % shop)
            pid = _text(r["Project ID"])
            qty, price = _num(r["Quantity"], 1), _num(r["Price"])
            amount = _num(r["Amount"], qty * price)
            self.add_order(pid, pid, r["Date"], cust, shop, _text(r["Order Id."]), _text(r["Type"]),
                           _text(r["Description"]), qty, price, amount, _num(r["Cost"]),
                           _num(r["IsPaid?"]) == 1, _num(r["IsTithesOK?"]) == 1)

    def printshop(self):
        df = _load(self.path, "PrintShop", 5)
        for i, (_, r) in enumerate(df.iterrows(), start=1):
            qty, price = _num(r["Quantity"], 1), _num(r["Price"])
            amount = _num(r["Amount"], qty * price)
            lid = "PS-%04d" % i
            self.add_order(lid, lid, r["Date"], self.customer("Walk-in"), "Walk-in", None,
                           _text(r["Type"]), _text(r["Description"]), qty, price, amount,
                           _num(r["Total Cost"]), _num(r["IsPaid?"]) == 1, _num(r["IsTithesOK?"]) == 1)


    # -- inventory sheets ---------------------------------------------------
    def _sheets(self):
        if not hasattr(self, "_sheet_names"):
            wb = xl.Workbook(self.path)
            try:
                self._sheet_names = wb.sheet_names
            finally:
                wb.close()
        return self._sheet_names

    def _table(self, sheet):
        """A sheet as a Table with its Date column converted to datetimes (None when blank or not a date)."""
        wb = xl.Workbook(self.path)
        try:
            t = wb.table(sheet, 0)
        finally:
            wb.close()
        if "Date" in t.columns:
            for _, r in t.rows:
                r["Date"] = xl.to_dt(r["Date"])
        return t

    def purchases(self):
        """Purchases sheet: rows with a unit price are stock batches; the rest (machines, tools, shipping, ink bottles)
        are one-off expenses, because they are not used up per order."""
        if "Purchases" not in self._sheets():
            self.stats["warnings"].append("No 'Purchases' sheet found - inventory not imported.")
            return
        df = self._table("Purchases")
        df = df.where(lambda r: r["Date"] is not None and not xl.isna(r["Item Code"]))
        have_batch = {r[0] for r in self.conn.execute("SELECT legacy_code FROM stock_batches WHERE legacy_code IS NOT NULL")}
        have_exp = {r[0] for r in self.conn.execute("SELECT legacy_ref FROM expenses WHERE legacy_ref IS NOT NULL")}
        materials = {}
        for r in self.conn.execute("SELECT id, name FROM materials ORDER BY id"):
            materials.setdefault(r["name"], r["id"])
        for _, r in df.iterrows():
            code = "P%d" % int(r["Item Code"])
            item, store = _text(r["Item"]), _text(r["Store"])
            date = r["Date"].strftime("%Y-%m-%d")
            qty, price = _num(r["Quantity"], 1), _num(r["Price"])
            total = round(_num(r["Amount"], qty * price), 2)
            sup = inventory.get_supplier(self.conn, store)
            if xl.isna(r["Unit Price"]):  # not tracked per piece -> expense
                if code in have_exp:
                    continue
                low = item.lower()
                cat = "Shipping" if "shipping" in low else \
                    "Ink & Supplies" if (_text(r["UOM"]) == "ml" or any(w in low for w in INK_WORDS)) else "Equipment & Tools"
                self.conn.execute("INSERT INTO expenses(spent_at,category,description,amount,supplier_id,legacy_ref) VALUES(?,?,?,?,?,?)",
                                  (date, cat, " ".join(x for x in (item, _text(r["Brand"])) if x), total, sup, code))
                self.stats["expenses"] += 1
                continue
            if code in have_batch:
                continue
            name = _material_name(item, _text(r["Thickness"]), _text(r["Size"]))
            if name not in materials:
                materials[name] = db.add_material(self.conn, name, _text(r["UOM"]) or "pcs", 0,
                                                  0 if name.startswith("Others (") else 1)
                self.stats["materials"] += 1
            unit = _num(r["Unit"], 1)
            inventory.receive(self.conn, materials[name], unit * qty, total, date, sup, _text(r["Brand"]),
                              "%g x %g %s" % (qty, unit, _text(r["UOM"]) or "pcs"), legacy_code=code)
            self.stats["batches"] += 1
        self._excel_inventory = {"P%d" % int(r["Item Code"]): _num(r["Inventory"], None)
                                 for _, r in df.iterrows() if not xl.isna(r["Unit Price"]) and not xl.isna(r["Inventory"])}

    def costs(self):
        """Cost sheet: what each order used. Becomes usage lines taken from the matching purchase batch."""
        if "Cost" not in self._sheets():
            self.stats["warnings"].append("No 'Cost' sheet found - material usage not imported.")
            return
        df = self._table("Cost")
        df = df.where(lambda r: not xl.isna(r["Item_Code"]) and not xl.isna(r["Project ID"]))  # Excel counts dateless lines too
        batches = {r["legacy_code"]: dict(r) for r in self.conn.execute(
            "SELECT id, material_id, unit_cost, legacy_code FROM stock_batches WHERE legacy_code IS NOT NULL")}
        odate = {}
        orders = {}
        for r in self.conn.execute("SELECT id, legacy_id, order_date FROM orders WHERE legacy_id IS NOT NULL"):
            orders[r["legacy_id"]] = r["id"]
            odate[r["legacy_id"]] = r["order_date"]
        done = {r[0] for r in self.conn.execute("SELECT legacy_ref FROM stock_moves WHERE legacy_ref IS NOT NULL")}
        touched, skipped = set(), 0
        for idx, r in df.iterrows():
            ref = "C%d" % (idx + 2)
            if ref in done:
                continue
            code = "P%d" % int(r["Item_Code"]) if not xl.isna(r["Item_Code"]) else None
            b = batches.get(code)
            qty = _num(r["Quantity"])
            pid = r["Project ID"]
            pid = str(int(pid)) if isinstance(pid, (int, float)) and pid == pid and float(pid).is_integer() else _text(pid)
            if b is None or qty <= 0:
                skipped += 1
                continue
            price = _num(r["Price"], b["unit_cost"])
            amount = round(_num(r["Amount"], qty * price), 2)
            oid = orders.get(pid)
            self.conn.execute(
                "INSERT INTO stock_moves(material_id,batch_id,order_id,kind,qty,unit_cost,amount,moved_at,note,legacy_ref) "
                "VALUES(?,?,?,'used',?,?,?,?,?,?)",
                (b["material_id"], b["id"], oid, qty, price, amount,
                 (r["Date"].strftime("%Y-%m-%d") if r["Date"] is not None else odate.get(pid) or db.today()) + " 00:00:00",
                 None if oid else "project %s (not in sales log)" % pid, ref))
            self.conn.execute("UPDATE stock_batches SET qty_left=qty_left-? WHERE id=?", (qty, b["id"]))
            self.stats["moves"] += 1
            if oid:
                touched.add(oid)
        if skipped:
            self.stats["warnings"].append("%d usage lines skipped (no matching purchase or zero quantity)." % skipped)
        # Usage lines now carry the material cost, so keep each order's total cost identical to the Excel:
        # extra cost = Excel cost - materials.
        by_id = {v: k for k, v in orders.items()}
        for oid in touched:
            x = self.excel_cost.get(by_id[oid])
            if x is None:
                continue
            s = self.conn.execute("SELECT COALESCE(SUM(amount),0) s FROM stock_moves WHERE order_id=? AND kind='used'", (oid,)).fetchone()["s"]
            extra = round(x - s, 2)
            extra = 0 if abs(extra) < 0.005 else extra
            self.conn.execute("UPDATE order_items SET cost=? WHERE order_id=?", (extra, oid))
            self.conn.execute("UPDATE orders SET cost=? WHERE id=?", (round(extra + s, 2), oid))
        # compare with the stock the Excel shows
        for code, excel_left in getattr(self, "_excel_inventory", {}).items():
            row = self.conn.execute("SELECT qty_left FROM stock_batches WHERE legacy_code=?", (code,)).fetchone()
            if row and abs(row["qty_left"] - excel_left) > 0.01:
                self.stats["stock_mismatch"] += 1

    def maintenance(self):
        """Maintenance sheet: printer ink refills with the page counter at the time. The Remarks column is the cost."""
        if "Maintenance" not in self._sheets():
            return
        df = self._table("Maintenance")
        have = {r[0] for r in self.conn.execute("SELECT legacy_ref FROM machine_logs WHERE legacy_ref IS NOT NULL")}
        machines = {r["model"]: r["id"] for r in self.conn.execute("SELECT id, model FROM machines WHERE model IS NOT NULL")}
        colours = {"m": "Magenta", "y": "Yellow", "c": "Cyan", "bk": "Black", "k": "Black"}
        last_date = None
        for i, r in df.iterrows():
            action = _text(r["Action"])
            if not action:
                continue
            ref = "X%d" % (i + 2)  # Excel row number
            date = xl.to_dt(r["Date"])
            note = None
            if date is None:  # a few refills have no date: keep them, dated like the entry above
                if last_date is None:
                    continue
                date, note = last_date, "Date was blank in the Excel file; shown with the previous entry's date."
            last_date = date
            if ref in have:
                continue
            parts = action.split()
            model, rest = parts[0], parts[1:]
            if model not in machines:
                machines[model] = maintenance_mod.add_machine(self.conn, model, "Inkjet Printer", model=model)
                self.stats["machines"] += 1
            colour = colours.get(rest[-1].lower()) if rest else None
            variant = [w for w in rest[:-1] if w.lower() not in ("ink", "refill")] if colour else []
            detail = (colour or " ".join(rest)) + (" (%s)" % " ".join(variant) if variant else "")
            vals = [None if xl.isna(r[c]) else _num(r[c], None) for c in ("Total", "Colour Copy", "Mono Copy", "Print", "List")]
            cost = _num(r["Remarks"])
            self.conn.execute(
                "INSERT INTO machine_logs(machine_id,logged_at,kind,detail,cost,counter_total,colour_copy,mono_copy,print_count,"
                "list_count,notes,legacy_ref,user_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (machines[model], date.strftime("%Y-%m-%d"), "Ink Refill", detail, round(cost, 2), *vals, note, ref, self.admin_id))
            self.stats["machine_logs"] += 1

    def run(self):
        self.project()
        self.online()
        self.printshop()
        self.purchases()
        self.costs()
        self.maintenance()
        self.conn.commit()
        return self.stats


def import_workbook(conn, path, admin_id):
    return Importer(conn, path, admin_id).run()


if __name__ == "__main__":
    import sys
    c = db.connect()
    db.init_db(c)
    admin = c.execute("SELECT id FROM users WHERE role='admin' ORDER BY id LIMIT 1").fetchone()["id"]
    print(import_workbook(c, sys.argv[1], admin))
