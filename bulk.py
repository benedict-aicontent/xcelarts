"""Bulk import of orders and inventory from a CSV or Excel file (admin only).

Everything is validated first. If any row has a problem nothing is imported, so a file can be fixed and uploaded again.
"""
import csv
import io

import datetime

from openpyxl import load_workbook

import db
import inventory
import xl

ORDER_COLUMNS = [
    ("Order Ref", "Required. Your own unique label, e.g. 10001 or E-10001. All rows with the same Order Ref belong to ONE order. A ref already imported is skipped.", "10001"),
    ("Order No", "Optional. The order number shown in the app (and on receipts). Blank = next number automatically. Must not already exist.", "10001"),
    ("Order Date", "Required on the first row of each order. YYYY-MM-DD.", "2026-11-03"),
    ("Customer Name", "Blank = Walk-in. A name that does not exist yet is created.", "Maria Santos"),
    ("Phone", "Optional. Saved when the customer is created.", "09171234567"),
    ("Channel", "Walk-in, Facebook, Shopee, Lazada, TikTok or Other. Blank = Walk-in.", "Facebook"),
    ("External Ref", "Optional. Shopee/Lazada order number or invoice number.", "2507037ANM1DDB"),
    ("Status", "Quotation, Confirmed, In Production, Ready, Released or Cancelled. Blank = Released.", "Released"),
    ("Category", "The product's category (Print, Xerox, Notebook...). With Product it must match that product's category. Product blank = a one-off item in this category (created if new).", "Customize"),
    ("Product", "Exact product name from your Products page (any capitalisation). Blank = use Category.", "Customize Mug"),
    ("Description", "What was sold. Blank = the product's default description. Required if Product is blank.", "Wedding giveaway"),
    ("Qty", "Item line: quantity above 0. Leave blank on rows that only list a material used.", "20"),
    ("Unit Price", "Item line: price for one unit, 0 or more.", "150"),
    ("Extra Cost", "Optional. Your cost for this item line that is NOT a tracked material (labour, outside work). Blank = 0.", "0"),
    ("Discount", "Optional. Whole-order discount, first row of the order only.", "100"),
    ("Due Date", "Optional. YYYY-MM-DD, first row of the order only.", "2026-11-05"),
    ("Payment Amount", "Optional. Amount paid, first row of the order only. Not allowed for Quotation.", "2900"),
    ("Payment Method", "cash, gcash, maya, bank or unspecified. Blank = cash.", "gcash"),
    ("Payment Date", "Optional. YYYY-MM-DD. Blank = Order Date.", "2026-11-03"),
    ("Tithe Set Aside", "Optional. Yes if this order's tithe was already set aside (history). Blank = No.", "Yes"),
    ("Notes", "Optional, first row of the order only.", ""),
    ("Material ID", "Optional. A material this order used (M0042...). Put it on its own row, or on the item row. The material must already exist (import Inventory first).", "M0042"),
    ("Material Qty", "Quantity of that material used, in its own unit (pcs, ml...).", "20"),
    ("Purchase ID", "Optional. Take the material from this specific purchase (its Purchase ID from the Inventory file), so the cost is that purchase's price. Blank = oldest stock first.", "P1003"),
]
ORDER_EXAMPLES = [
    ["10001", "10001", "2026-11-03", "Maria Santos", "09171234567", "Facebook", "", "Released", "Customize", "Customize Mug", "Wedding giveaway", "20", "150", "", "100", "", "2900", "gcash", "2026-11-03", "Yes", "", "M0003", "20", "P1003"],
    ["10001", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "M0010", "20", ""],
    ["E-10001", "E-10001", "2026-11-04", "", "", "Shopee", "2507037ANM1DDB", "Released", "Notebook", "", "Notebook 3D Paw Patrol", "1", "184", "54", "", "", "184", "unspecified", "", "", "", "", "", ""],
]

ONLINE_COLUMNS = [
    ("Order Ref", "Required. Your own unique label, e.g. E-10001. All rows with the same Order Ref belong to ONE online order. A ref already imported is skipped.", "E-10001"),
    ("Order Date", "Required on the first row of each order. YYYY-MM-DD.", "2026-11-04"),
    ("Customer Name", "Blank = the shared \"Online\" customer (fill the real name later). A name that does not exist yet is created.", "juan_dc"),
    ("Phone", "Optional. Saved when the customer is created.", ""),
    ("Platform", "Shopee, Lazada, TikTok, Facebook or Other. Blank = Other.", "Shopee"),
    ("Platform Order ID", "Optional. The platform's own order number.", "2507037ANM1DDB"),
    ("Invoice No", "Optional. Your invoice number for this order.", ""),
    ("Status", "Confirmed, In Production, Ready, Released or Cancelled. Blank = Released.", "Released"),
    ("Category", "The online product's category (Notebook, Slip, Bundle...). Needed when the same product name exists in two categories; if filled it must match the product.", "Customize"),
    ("Product", "Exact name from the Online products page (any capitalisation). Blank = use Description.", "Customize Cake Toppers"),
    ("Description", "What was sold. Blank = the product's default description. Required if Product is blank.", "Paw Patrol"),
    ("Qty", "Item line: quantity above 0. Leave blank on rows that only list a material used.", "1"),
    ("Unit Price", "Item line: price for one unit, 0 or more.", "184"),
    ("Extra Cost", "Optional. Your cost for this item line that is NOT a tracked material. Blank = 0.", "54"),
    ("Discount", "Optional. Whole-order discount, first row of the order only.", ""),
    ("Payment Amount", "Optional. Amount received, first row of the order only. Blank = nothing recorded yet.", "184"),
    ("Payment Method", "platform, gcash, maya, bank, cash or unspecified. Blank = platform.", "platform"),
    ("Payment Date", "Optional. YYYY-MM-DD. Blank = Order Date.", ""),
    ("Tithe Set Aside", "Optional. Yes if this order's tithe was already set aside (history). Blank = No.", ""),
    ("Notes", "Optional, first row of the order only.", ""),
    ("Material ID", "Optional. A material this order used (M0042...). Put it on its own row, or on the item row. The material must already exist.", "M0042"),
    ("Material Qty", "Quantity of that material used, in its own unit.", "1"),
    ("Purchase ID", "Optional. Take the material from this specific purchase (its Purchase ID from the Inventory file). Blank = oldest stock first.", ""),
]
ONLINE_EXAMPLES = [
    ["E-10001", "2026-11-04", "juan_dc", "", "Shopee", "2507037ANM1DDB", "", "Released", "Customize", "Customize Cake Toppers", "Paw Patrol", "1", "184", "54", "", "184", "platform", "", "", "", "", "", ""],
    ["E-10001", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "", "M0010", "1", ""],
    ["E-10002", "2026-11-05", "", "", "Lazada", "", "", "Confirmed", "", "", "Custom print job", "2", "75", "", "", "", "", "", "", "", "", "", ""],
]

INV_COLUMNS = [
    ("Material ID", "Your ID for the material, e.g. M0042. Existing ID = add stock to it. New ID = creates the material with that ID (Material Name required). Blank = the app picks the next free ID.", "M0042"),
    ("Material Name", "Required for a new material. If there is no Material ID, an existing name (only one match) gets the stock.", "Sticker Paper A4"),
    ("Unit", "New materials only: pcs, sheet, ml, roll... Blank = pcs.", "pcs"),
    ("Reorder Level", "New materials only. Warn when stock is at or below this. Blank = 0.", "50"),
    ("Track Stock", "New materials only. Yes or No. No = overhead allowance (cost only, no stock count). Blank = Yes.", "Yes"),
    ("Purchase ID", "Optional but recommended. Your unique ID for this purchase (e.g. P1003, the old Item Code). Orders can use it to take stock from exactly this purchase. A Purchase ID already imported is skipped.", "P1003"),
    ("Date Bought", "Required when Units Bought is filled. YYYY-MM-DD.", "2026-11-02"),
    ("Supplier", "Optional. Created if new.", "Paper World"),
    ("Brand", "Optional.", "Hammermill"),
    ("Pack", "Optional, e.g. 1 x 500 pcs.", "1 x 500 pcs"),
    ("Units Bought", "Number of base units received (sheets, pieces, ml): packs x units per pack. Leave blank to only create the material.", "500"),
    ("Total Paid", "Total price for all Units Bought, in pesos. 0 if unknown.", "850"),
]
INV_EXAMPLES = [
    ["M0003", "Sticker Paper A4", "pcs", "50", "Yes", "P1003", "2026-11-02", "Paper World", "Hammermill", "1 x 500 pcs", "500", "850"],
    ["M0003", "", "", "", "", "P1090", "2026-11-20", "Paper World", "Hammermill", "1 x 500 pcs", "500", "900"],
    ["", "Packing Tape", "roll", "", "", "", "", "", "", "", "", ""],
]

EXP_COLUMNS = [
    ("Expense Ref", "Optional. Your unique ID for this expense (e.g. P1001, the old Item Code). An Expense Ref already imported is skipped.", "P1001"),
    ("Date", "Required. YYYY-MM-DD.", "2024-11-04"),
    ("Category", "Required: " + ", ".join(db.EXPENSE_CATEGORIES) + ".", "Equipment & Tools"),
    ("Description", "What it was for.", "Laminator"),
    ("Amount", "Required. Pesos. Negative = a refund/discount.", "2150"),
    ("Supplier", "Optional. Created if new.", "Quaff Phil. (Shopee)"),
]
EXP_EXAMPLES = [
    ["P1001", "2024-11-04", "Equipment & Tools", "Laminator", "2150", "Quaff Phil. (Shopee)"],
    ["P1004", "2024-11-04", "Shipping", "Shipping Fee", "40", "Quaff Phil. (Shopee)"],
]

SPECS = {"orders": (ORDER_COLUMNS, ORDER_EXAMPLES), "online_orders": (ONLINE_COLUMNS, ONLINE_EXAMPLES), "inventory": (INV_COLUMNS, INV_EXAMPLES), "expenses": (EXP_COLUMNS, EXP_EXAMPLES)}


def template_csv(kind):
    cols, ex = SPECS[kind]
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow([c[0] for c in cols])
    w.writerows(ex)
    return ("﻿" + out.getvalue()).encode("utf-8")  # BOM so Excel opens it with the right encoding


def template_xlsx(kind):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    cols, ex = SPECS[kind]
    wb = Workbook()
    ws = wb.active
    ws.title = "Upload"
    ws.append([c[0] for c in cols])
    for r in ex:
        ws.append(r)
    for cell in ws[1]:
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0E8FB8")
    for i, c in enumerate(cols, start=1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = max(14, len(c[0]) + 4)
    for row in ws.iter_rows(min_row=2):  # keep dates/IDs as text so Excel does not reformat them
        for cell in row:
            cell.number_format = "@"
    g = wb.create_sheet("Guide")
    g.append(["Column", "What to put in it", "Example"])
    for cell in g[1]:
        cell.font = Font(bold=True)
    for c in cols:
        g.append(list(c))
    g.column_dimensions["A"].width, g.column_dimensions["B"].width, g.column_dimensions["C"].width = 18, 100, 22
    for row in g.iter_rows(min_row=2):
        row[1].alignment = Alignment(wrap_text=True, vertical="top")
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ reading
def _cell_text(v):
    if v is None:
        return ""
    if isinstance(v, datetime.datetime):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, datetime.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def read_table(file_storage, kind):
    """Return (rows, error). rows = list of (excel_row_number, {header: text})."""
    cols = [c[0] for c in SPECS[kind][0]]
    name = (file_storage.filename or "").lower()
    try:
        if name.endswith(".csv"):
            text = file_storage.read().decode("utf-8-sig", errors="replace")
            grid = [list(r) for r in csv.reader(io.StringIO(text))]
        elif name.endswith((".xlsx", ".xlsm")):
            wb = load_workbook(file_storage, data_only=True, read_only=True)
            grid = [[_cell_text(v) for v in row] for row in wb.worksheets[0].iter_rows(values_only=True)]
            wb.close()
        else:
            return None, "Upload a .csv or .xlsx file."
    except Exception as e:  # unreadable / wrong format
        return None, "Could not read that file (%s)." % str(e)[:120]
    if not grid:
        return None, "The file is empty."
    head = [str(h).strip() for h in grid[0]]
    lower = {h.lower(): j for j, h in enumerate(head) if h}
    need = {"orders": ["Order Ref"], "online_orders": ["Order Ref"], "inventory": [], "expenses": ["Date", "Category", "Amount"]}[kind]
    missing = [c for c in need if c.lower() not in lower]
    if missing:
        return None, "Missing column(s): %s. Download the template and keep its header row exactly." % ", ".join(missing)
    if kind == "inventory" and "material id" not in lower and "material name" not in lower:
        return None, "Missing column: Material Name (or Material ID). Download the template and keep its header row exactly."
    idx = {c: lower[c.lower()] for c in cols if c.lower() in lower}
    rows = []
    for n, raw in enumerate(grid[1:], start=2):
        rec = {c: (_cell_text(raw[j]) if j < len(raw) else "") for c, j in idx.items()}
        if any(rec.get(c) for c in cols):
            rows.append((n, rec))
    if not rows:
        return None, "The file has no data rows."
    return rows, None


def _num(s):
    s = (s or "").replace(",", "").replace("₱", "").strip()
    if s == "":
        return None
    try:
        return float(s)
    except ValueError:
        raise ValueError("%r is not a number" % s)


def _date(s):
    s = (s or "").strip()
    if not s:
        return None
    d = xl.to_dt(s)
    if d is None:
        raise ValueError("%r is not a date (use YYYY-MM-DD)" % s)
    return d.strftime("%Y-%m-%d")


# ------------------------------------------------------------------ orders
def _nm(v):
    """Compare names ignoring capitalisation and stray/double spaces."""
    return " ".join(str(v or "").split()).lower()


def _find_product(by_name, by_pair, pname, cat, kind_label):
    """Resolve a Product (+ optional Category) to a product id. Returns (id, error)."""
    if cat:
        pid = by_pair.get((_nm(cat), _nm(pname)))
        if pid is None:
            return None, "Product %r was not found in category %r on the %s page." % (pname, cat, kind_label)
        return pid, None
    ids = by_name.get(_nm(pname), [])
    if not ids:
        return None, "Product %r was not found on the %s page." % (pname, kind_label)
    if len(ids) > 1:
        return None, "Product %r exists in more than one category; fill the Category column too." % pname
    return ids[0], None


def _generic_product(conn, category, cache):
    if category not in cache:
        cid = db.get_category(conn, category)
        row = conn.execute("SELECT id FROM products WHERE category_id=? AND name=?", (cid, "%s (custom)" % category)).fetchone()
        cache[category] = row["id"] if row else db.add_product(conn, cid, "%s (custom)" % category, "custom", 0)
    return cache[category]


def import_orders(conn, rows, user_id):
    errors, created, skipped, usage_lines = [], 0, 0, 0
    products, generic = {}, {}
    pairs, pdesc = {}, {}
    for p in conn.execute("SELECT p.id, p.name, p.description, c.name cat FROM products p JOIN categories c ON c.id=p.category_id"):
        products.setdefault(_nm(p["name"]), []).append(p["id"])
        pairs[(_nm(p["cat"]), _nm(p["name"]))] = p["id"]
        pdesc[p["id"]] = p["description"] or ""
    groups = {}
    for n, r in rows:
        ref = r.get("Order Ref", "")
        if not ref:
            errors.append((n, "Order Ref is empty."))
            continue
        groups.setdefault(ref, []).append((n, r))
    existing = {r["legacy_id"] for r in conn.execute("SELECT legacy_id FROM orders WHERE legacy_id LIKE 'BULK-%'")}
    used_nos = {r["order_no"] for r in conn.execute("SELECT order_no FROM orders")}
    walkin = conn.execute("SELECT id FROM customers WHERE is_walkin=1 AND name='Walk-in'").fetchone()
    customers = {}
    for ref, lines in groups.items():
        if "BULK-" + ref in existing:
            skipped += 1
            continue
        n0, first = lines[0]
        line_errs = []

        def bad(n, msg):
            line_errs.append((n, "%s: %s" % (ref, msg)))
        try:
            odate = _date(first.get("Order Date"))
            due = _date(first.get("Due Date"))
            pdate = _date(first.get("Payment Date"))
            discount = _num(first.get("Discount")) or 0
            pay = _num(first.get("Payment Amount")) or 0
        except ValueError as e:
            bad(n0, str(e))
            odate = due = pdate = None
            discount = pay = 0
        if not odate and not line_errs:
            bad(n0, "Order Date is required on the first row of the order.")
        status = first.get("Status") or "Released"
        match = [s for s in db.STATUSES if s.lower() == status.lower()]
        if not match:
            bad(n0, "Status %r is not one of %s." % (status, ", ".join(db.STATUSES)))
        else:
            status = match[0]
        channel = first.get("Channel") or "Walk-in"
        cm = [c for c in db.CHANNELS if c.lower() == channel.lower()]
        if not cm:
            bad(n0, "Channel %r is not one of %s." % (channel, ", ".join(db.CHANNELS)))
        else:
            channel = cm[0]
        method = (first.get("Payment Method") or "cash").lower()
        if method != "unspecified" and method not in db.INPUT_METHODS:
            bad(n0, "Payment Method %r must be one of %s, unspecified." % (method, ", ".join(db.INPUT_METHODS)))
        tithe = (first.get("Tithe Set Aside") or "no").lower() in ("yes", "y", "1", "true")
        order_no = first.get("Order No") or None
        if order_no:
            if order_no in used_nos:
                bad(n0, "Order No %r is already used by another order." % order_no)
            else:
                used_nos.add(order_no)
        items, usage = [], []
        for n, r in lines:
            has_item = any(r.get(c) for c in ("Qty", "Unit Price", "Product", "Description", "Category"))
            if has_item:
                try:
                    qty, price, cost = _num(r.get("Qty")), _num(r.get("Unit Price")), _num(r.get("Extra Cost")) or 0
                except ValueError as e:
                    bad(n, str(e))
                    continue
                if qty is None or qty <= 0:
                    bad(n, "Qty must be above 0 on an item row.")
                elif price is None or price < 0:
                    bad(n, "Unit Price is required (0 or more) on an item row.")
                else:
                    pname, desc, cat, pid = r.get("Product", ""), r.get("Description", ""), r.get("Category", ""), None
                    if pname:
                        pid, err = _find_product(products, pairs, pname, cat, "Products")
                        if err:
                            bad(n, err)
                            continue
                    elif cat:
                        pid = _generic_product(conn, cat, generic)
                    if not pname and not desc:
                        bad(n, "Enter a Product or a Description.")
                        continue
                    items.append((pid, desc or pdesc.get(pid) or pname, qty, price, cost))
            if r.get("Material ID"):
                try:
                    mq = _num(r.get("Material Qty"))
                except ValueError as e:
                    bad(n, str(e))
                    continue
                if mq is None or mq <= 0:
                    bad(n, "Material Qty must be above 0 when a Material ID is given.")
                    continue
                m, err = db.find_material(conn, r["Material ID"], active_only=False)
                if not m:
                    bad(n, err or "Material %r not found." % r["Material ID"])
                    continue
                if conn.execute("SELECT 1 FROM cpp_items WHERE material_id=?", (m["id"],)).fetchone():
                    bad(n, "Material ID %s is a Cost per page item (added automatically), not stock." % r["Material ID"])
                    continue
                batch = None
                if r.get("Purchase ID"):
                    batch = conn.execute("SELECT id, material_id, unit_cost FROM stock_batches WHERE legacy_code=? OR code=?",
                                         (r["Purchase ID"], r["Purchase ID"])).fetchone()
                    if not batch:
                        bad(n, "Purchase ID %r was not found (import the Inventory file first)." % r["Purchase ID"])
                        continue
                    if batch["material_id"] != m["id"]:
                        bad(n, "Purchase ID %s belongs to a different material than %s." % (r["Purchase ID"], r["Material ID"]))
                        continue
                usage.append((m["id"], mq, batch))
            if not has_item and not r.get("Material ID"):
                bad(n, "Row has neither an item (Qty, Unit Price...) nor a Material ID.")
        sub = round(sum(round(i[2] * i[3], 2) for i in items), 2)
        if not items:
            bad(n0, "The order has no item row.")
        if items and discount > sub:
            bad(n0, "Discount is more than the order subtotal.")
        if pay < 0 or (items and pay > sub - discount + 0.004):
            bad(n0, "Payment Amount is more than the order total (%.2f)." % (sub - discount))
        if pay > 0 and status == "Quotation":
            bad(n0, "A Quotation cannot have a payment.")
        errors += line_errs
        if line_errs:
            continue
        cname = first.get("Customer Name", "")
        if not cname or cname.lower() in ("walk-in", "walkin", "walk in"):
            cid = walkin["id"] if walkin else None
            if cid is None:
                cid = conn.execute("INSERT INTO customers(name,is_walkin) VALUES('Walk-in',1)").lastrowid
                walkin = {"id": cid}
        else:
            key = cname.lower()
            if key not in customers:
                row = conn.execute("SELECT id FROM customers WHERE name=? COLLATE NOCASE AND is_walkin=0", (cname,)).fetchone()
                customers[key] = row["id"] if row else conn.execute("INSERT INTO customers(name,phone) VALUES(?,?)",
                                                                    (cname, first.get("Phone") or None)).lastrowid
            cid = customers[key]
        oid = conn.execute(
            "INSERT INTO orders(order_no,legacy_id,customer_id,channel,external_ref,status,order_date,due_date,discount,notes,staff_id,"
            "tithe_set_aside,materials_deducted) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1)",
            (order_no or db.next_order_no(conn), "BULK-" + ref, cid, channel, first.get("External Ref") or None, status, odate, due,
             discount, first.get("Notes") or None, user_id, 1 if tithe else 0)).lastrowid
        if not order_no:
            used_nos.add(conn.execute("SELECT order_no FROM orders WHERE id=?", (oid,)).fetchone()["order_no"])
        for pid, desc, qty, price, cost in items:
            conn.execute("INSERT INTO order_items(order_id,product_id,description,qty,unit_price,line_total,cost) VALUES(?,?,?,?,?,?,?)",
                         (oid, pid, desc, qty, price, round(qty * price, 2), cost))
        for mid, mq, batch in usage:
            if batch is None:
                inventory.consume(conn, mid, mq, oid, user_id, when=odate + " 00:00:00")
            else:  # take it from exactly that purchase, at that purchase's price (stock may go below zero, as in the Excel)
                amount = round(mq * batch["unit_cost"], 2)
                conn.execute("INSERT INTO stock_moves(material_id,batch_id,order_id,kind,qty,unit_cost,amount,moved_at,auto,user_id) "
                             "VALUES(?,?,?,'used',?,?,?,?,0,?)", (mid, batch["id"], oid, mq, batch["unit_cost"], amount,
                                                                  odate + " 00:00:00", user_id))
                conn.execute("UPDATE stock_batches SET qty_left=qty_left-? WHERE id=?", (mq, batch["id"]))
            usage_lines += 1
        db.recalc_order(conn, oid)
        conn.execute("UPDATE orders SET cost_pending=1 WHERE id=? AND cost<=0 AND total>0 AND status NOT IN ('Quotation','Cancelled')", (oid,))
        if pay > 0:
            conn.execute("INSERT INTO payments(order_id,method,amount,ar_no,received_by,paid_at) VALUES(?,?,?,?,?,?)",
                         (oid, method, round(pay, 2), db.next_ar_no(conn), user_id, (pdate or odate) + " 12:00:00"))
            db.recalc_order(conn, oid)
        created += 1
    return {"created": created, "skipped": skipped, "material_lines": usage_lines, "errors": sorted(errors)}


def import_online_orders(conn, rows, user_id):
    """Same rules as import_orders, for the online tables. Nothing is auto-deducted (these are finished/history orders)."""
    errors, created, skipped, usage_lines = [], 0, 0, 0
    products = {}
    pairs, pdesc = {}, {}
    for p in conn.execute("SELECT id, name, category, description FROM online_products"):
        products.setdefault(_nm(p["name"]), []).append(p["id"])
        pairs[(_nm(p["category"]), _nm(p["name"]))] = p["id"]
        pdesc[p["id"]] = p["description"] or ""
    groups = {}
    for n, r in rows:
        ref = r.get("Order Ref", "")
        if not ref:
            errors.append((n, "Order Ref is empty."))
            continue
        groups.setdefault(ref, []).append((n, r))
    existing = {r["legacy_id"] for r in conn.execute("SELECT legacy_id FROM online_orders WHERE legacy_id LIKE 'BULK-%'")}
    customers = {}
    methods = list(db.ONLINE_INPUT_METHODS) + ["unspecified"]
    for ref, lines in groups.items():
        if "BULK-" + ref in existing:
            skipped += 1
            continue
        n0, first = lines[0]
        line_errs = []

        def bad(n, msg):
            line_errs.append((n, "%s: %s" % (ref, msg)))
        try:
            odate, pdate = _date(first.get("Order Date")), _date(first.get("Payment Date"))
            discount, pay = _num(first.get("Discount")) or 0, _num(first.get("Payment Amount")) or 0
        except ValueError as e:
            bad(n0, str(e))
            odate = pdate = None
            discount = pay = 0
        if not odate and not line_errs:
            bad(n0, "Order Date is required on the first row of the order.")
        status = first.get("Status") or "Released"
        match = [x for x in db.ONLINE_STATUSES if x.lower() == status.lower()]
        if not match:
            bad(n0, "Status %r is not one of %s." % (status, ", ".join(db.ONLINE_STATUSES)))
        else:
            status = match[0]
        platform = first.get("Platform") or "Other"
        pm = [x for x in db.ONLINE_PLATFORMS if x.lower() == platform.lower()]
        if not pm:
            bad(n0, "Platform %r is not one of %s." % (platform, ", ".join(db.ONLINE_PLATFORMS)))
        else:
            platform = pm[0]
        method = (first.get("Payment Method") or "platform").lower()
        if method not in methods:
            bad(n0, "Payment Method %r must be one of %s." % (method, ", ".join(methods)))
        tithe = (first.get("Tithe Set Aside") or "no").lower() in ("yes", "y", "1", "true")
        items, usage = [], []
        for n, r in lines:
            has_item = any(r.get(c) for c in ("Qty", "Unit Price", "Product", "Description", "Category"))
            if has_item:
                try:
                    qty, price, cost = _num(r.get("Qty")), _num(r.get("Unit Price")), _num(r.get("Extra Cost")) or 0
                except ValueError as e:
                    bad(n, str(e))
                    continue
                if qty is None or qty <= 0:
                    bad(n, "Qty must be above 0 on an item row.")
                elif price is None or price < 0:
                    bad(n, "Unit Price is required (0 or more) on an item row.")
                else:
                    pname, desc, pid = r.get("Product", ""), r.get("Description", ""), None
                    if pname:
                        pid, err = _find_product(products, pairs, pname, r.get("Category", ""), "Online products")
                        if err:
                            bad(n, err)
                            continue
                    if not pname and not desc:
                        bad(n, "Enter a Product or a Description.")
                        continue
                    items.append((pid, desc or pdesc.get(pid) or pname, qty, price, cost))
            if r.get("Material ID"):
                try:
                    mq = _num(r.get("Material Qty"))
                except ValueError as e:
                    bad(n, str(e))
                    continue
                if mq is None or mq <= 0:
                    bad(n, "Material Qty must be above 0 when a Material ID is given.")
                    continue
                m, err = db.find_material(conn, r["Material ID"], active_only=False)
                if not m:
                    bad(n, err or "Material %r not found." % r["Material ID"])
                    continue
                if conn.execute("SELECT 1 FROM cpp_items WHERE material_id=?", (m["id"],)).fetchone():
                    bad(n, "Material ID %s is a Cost per page item (added automatically), not stock." % r["Material ID"])
                    continue
                batch = None
                if r.get("Purchase ID"):
                    batch = conn.execute("SELECT id, material_id, unit_cost FROM stock_batches WHERE legacy_code=? OR code=?",
                                         (r["Purchase ID"], r["Purchase ID"])).fetchone()
                    if not batch:
                        bad(n, "Purchase ID %r was not found (import the Inventory file first)." % r["Purchase ID"])
                        continue
                    if batch["material_id"] != m["id"]:
                        bad(n, "Purchase ID %s belongs to a different material than %s." % (r["Purchase ID"], r["Material ID"]))
                        continue
                usage.append((m["id"], mq, batch))
            if not has_item and not r.get("Material ID"):
                bad(n, "Row has neither an item (Qty, Unit Price...) nor a Material ID.")
        sub = round(sum(round(i[2] * i[3], 2) for i in items), 2)
        if not items:
            bad(n0, "The order has no item row.")
        if items and discount > sub:
            bad(n0, "Discount is more than the order subtotal.")
        if pay < 0 or (items and pay > sub - discount + 0.004):
            bad(n0, "Payment Amount is more than the order total (%.2f)." % (sub - discount))
        if pay > 0 and status == "Cancelled":
            bad(n0, "A cancelled order cannot have a payment.")
        errors += line_errs
        if line_errs:
            continue
        cname = first.get("Customer Name", "")
        if not cname or cname.lower() == "online":
            cid = db.online_placeholder(conn)
        else:
            key = cname.lower()
            if key not in customers:
                row = conn.execute("SELECT id FROM online_customers WHERE name=? COLLATE NOCASE AND is_placeholder=0", (cname,)).fetchone()
                customers[key] = row["id"] if row else conn.execute(
                    "INSERT INTO online_customers(name,platform,phone) VALUES(?,?,?)", (cname, platform, first.get("Phone") or None)).lastrowid
            cid = customers[key]
        oid = conn.execute(
            "INSERT INTO online_orders(legacy_id,customer_id,platform,platform_order_id,invoice_no,status,order_date,discount,notes,"
            "staff_id,tithe_set_aside,materials_deducted) VALUES(?,?,?,?,?,?,?,?,?,?,?,1)",
            ("BULK-" + ref, cid, platform, first.get("Platform Order ID") or None, first.get("Invoice No") or None, status, odate,
             discount, first.get("Notes") or None, user_id, 1 if tithe else 0)).lastrowid
        for pid, desc, qty, price, cost in items:
            conn.execute("INSERT INTO online_order_items(order_id,product_id,description,qty,unit_price,line_total,cost) VALUES(?,?,?,?,?,?,?)",
                         (oid, pid, desc, qty, price, round(qty * price, 2), cost))
        for mid, mq, batch in usage:
            if batch is None:
                inventory.consume(conn, mid, mq, None, user_id, when=odate + " 00:00:00", online_order_id=oid)
            else:
                amount = round(mq * batch["unit_cost"], 2)
                conn.execute("INSERT INTO stock_moves(material_id,batch_id,online_order_id,kind,qty,unit_cost,amount,moved_at,auto,user_id) "
                             "VALUES(?,?,?,'used',?,?,?,?,0,?)", (mid, batch["id"], oid, mq, batch["unit_cost"], amount, odate + " 00:00:00", user_id))
                conn.execute("UPDATE stock_batches SET qty_left=qty_left-? WHERE id=?", (mq, batch["id"]))
            usage_lines += 1
        db.recalc_online(conn, oid)
        conn.execute("UPDATE online_orders SET cost_pending=1 WHERE id=? AND cost<=0 AND total>0 AND status<>'Cancelled'", (oid,))
        if pay > 0:
            conn.execute("INSERT INTO online_payments(order_id,method,amount,received_by,paid_at) VALUES(?,?,?,?,?)",
                         (oid, method, round(pay, 2), user_id, (pdate or odate) + " 12:00:00"))
            db.recalc_online(conn, oid)
        created += 1
    return {"created": created, "skipped": skipped, "material_lines": usage_lines, "errors": sorted(errors)}


# ------------------------------------------------------------------ inventory
_CODE = __import__("re").compile(r"^M\d+$")


def import_inventory(conn, rows, user_id):
    errors, new_mats, batches, skipped, mats_seen = [], 0, 0, 0, set()
    seen_purchase = set()
    for n, r in rows:
        try:
            units, total = _num(r.get("Units Bought")), _num(r.get("Total Paid"))
            bdate = _date(r.get("Date Bought"))
            reorder = _num(r.get("Reorder Level"))
        except ValueError as e:
            errors.append((n, str(e)))
            continue
        code, name, pid = r.get("Material ID", "").upper(), r.get("Material Name", ""), r.get("Purchase ID", "")
        if not code and not name:
            errors.append((n, "Enter a Material ID or a Material Name."))
            continue
        if code and not _CODE.match(code):
            errors.append((n, "Material ID %r must look like M0042 (letter M and digits)." % code))
            continue
        if units is not None and units <= 0:
            errors.append((n, "Units Bought must be above 0 (or leave it blank to only create the material)."))
            continue
        if units is not None and not bdate:
            errors.append((n, "Date Bought is required when Units Bought is filled."))
            continue
        if units is not None and (total is None or total < 0):
            errors.append((n, "Total Paid is required with Units Bought (0 if unknown)."))
            continue
        if pid and units is None:
            errors.append((n, "Purchase ID given but Units Bought is empty."))
            continue
        if reorder is not None and reorder < 0:
            errors.append((n, "Reorder Level cannot be negative."))
            continue
        track = (r.get("Track Stock") or "yes").lower()
        if track not in ("yes", "no", "y", "n", "1", "0", "true", "false"):
            errors.append((n, "Track Stock must be Yes or No."))
            continue
        if pid and (pid in seen_purchase or conn.execute("SELECT 1 FROM stock_batches WHERE legacy_code=? OR code=?", (pid, pid)).fetchone()):
            skipped += 1  # this purchase was already imported
            continue
        if code:
            row = conn.execute("SELECT id FROM materials WHERE code=?", (code,)).fetchone()
            if row and conn.execute("SELECT 1 FROM cpp_items WHERE material_id=?", (row["id"],)).fetchone():
                errors.append((n, "Material ID %s is already used by a Cost per page item. Use a different Material ID for this stock." % code))
                continue
            if row:
                mid = row["id"]
            elif name:
                mid = db.add_material(conn, name, r.get("Unit") or "pcs", reorder or 0,
                                      0 if track in ("no", "n", "0", "false") else 1, code=code)
                new_mats += 1
            else:
                errors.append((n, "Material ID %s does not exist yet; give its Material Name to create it." % code))
                continue
        else:
            rows_ = conn.execute("SELECT id FROM materials WHERE name=? COLLATE NOCASE", (name,)).fetchall()
            if len(rows_) > 1:
                errors.append((n, "Several materials are named %r. Use the Material ID column." % name))
                continue
            if rows_:
                mid = rows_[0]["id"]
            else:
                mid = db.add_material(conn, name, r.get("Unit") or "pcs", reorder or 0,
                                      0 if track in ("no", "n", "0", "false") else 1)
                new_mats += 1
        if units is not None:
            inventory.receive(conn, mid, units, total, bdate, inventory.get_supplier(conn, r.get("Supplier")),
                              r.get("Brand"), r.get("Pack"), "bulk import", user_id, legacy_code=pid or None)
            batches += 1
            if pid:
                seen_purchase.add(pid)
        mats_seen.add(mid)
    return {"new_materials": new_mats, "batches": batches, "skipped": skipped, "materials_touched": len(mats_seen),
            "errors": sorted(errors)}


# ------------------------------------------------------------------ expenses
def import_expenses(conn, rows, user_id):
    errors, created, skipped = [], 0, 0
    cats = {c.lower(): c for c in db.EXPENSE_CATEGORIES}
    have = {r[0] for r in conn.execute("SELECT legacy_ref FROM expenses WHERE legacy_ref IS NOT NULL")}
    for n, r in rows:
        try:
            date, amount = _date(r.get("Date")), _num(r.get("Amount"))
        except ValueError as e:
            errors.append((n, str(e)))
            continue
        cat = cats.get((r.get("Category") or "").lower())
        if not date or amount is None or amount == 0:
            errors.append((n, "Date and a non-zero Amount are required."))
            continue
        if not cat:
            errors.append((n, "Category %r must be one of: %s." % (r.get("Category"), ", ".join(db.EXPENSE_CATEGORIES))))
            continue
        ref = r.get("Expense Ref") or None
        if ref and ref in have:
            skipped += 1
            continue
        conn.execute("INSERT INTO expenses(spent_at,category,description,amount,supplier_id,legacy_ref,created_by) VALUES(?,?,?,?,?,?,?)",
                     (date, cat, r.get("Description") or None, round(amount, 2), inventory.get_supplier(conn, r.get("Supplier")), ref, user_id))
        if ref:
            have.add(ref)
        created += 1
    return {"created": created, "skipped": skipped, "errors": sorted(errors)}
