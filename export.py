"""Export the data shown on the list pages as CSV or Excel (admin only).

Orders, Online orders, Inventory and Expenses are written with EXACTLY the same columns as their bulk-import templates,
so an exported file can be edited and uploaded again. The other lists (customers, products, ...) use their own columns.
"""
import csv
import io

import db
import bulk

TEMPLATE_KINDS = ("orders", "online_orders", "inventory", "expenses")
SIMPLE_KINDS = ("customers", "online_customers", "products", "online_products", "suppliers", "machines", "stock_out")
KINDS = TEMPLATE_KINDS + SIMPLE_KINDS


def _n(v):
    """Numbers as plain text without a trailing .0 (so 150.0 -> 150, 12.5 stays 12.5)."""
    if v is None or v == "":
        return ""
    v = round(float(v), 4)
    return str(int(v)) if v == int(v) else ("%.4f" % v).rstrip("0").rstrip(".")


def _ref(legacy, fallback):
    legacy = legacy or ""
    return legacy[5:] if legacy.startswith("BULK-") else (legacy or fallback)


def _blank(width):
    return [""] * width


def _used_rows(conn, where, arg):
    """Material usage of one order: (Material ID, qty, Purchase ID) lines, same batch+material merged.
    Cost per page helper items are left out: the app adds them by itself."""
    return conn.execute(
        "SELECT m.code mcode, SUM(s.qty) qty, COALESCE(b.legacy_code, b.code, '') pcode FROM stock_moves s "
        "JOIN materials m ON m.id=s.material_id LEFT JOIN stock_batches b ON b.id=s.batch_id "
        "WHERE s.material_id NOT IN (SELECT material_id FROM cpp_items) AND s.kind='used' AND " + where + "=? GROUP BY s.material_id, s.batch_id ORDER BY MIN(s.id)", (arg,)).fetchall()


# ---------------------------------------------------------------- orders (walk-in)
def orders_table(conn, where, args):
    cols = [c[0] for c in bulk.ORDER_COLUMNS]
    ix = {c: i for i, c in enumerate(cols)}
    out = []
    orders = conn.execute(
        "SELECT o.*, cu.name customer, cu.phone phone, cu.is_walkin walkin FROM orders o JOIN customers cu ON cu.id=o.customer_id "
        "WHERE " + where + " ORDER BY o.order_date, o.id", args).fetchall()
    for o in orders:
        pays = conn.execute("SELECT * FROM payments WHERE order_id=? AND voided=0 ORDER BY id", (o["id"],)).fetchall()
        items = conn.execute("SELECT i.*, p.name pname, p.description pdesc, c.name cat FROM order_items i "
                             "LEFT JOIN products p ON p.id=i.product_id LEFT JOIN categories c ON c.id=p.category_id "
                             "WHERE i.order_id=? ORDER BY i.id", (o["id"],)).fetchall()
        used = _used_rows(conn, "s.order_id", o["id"])
        ref = _ref(o["legacy_id"], o["order_no"])
        first = True
        n = max(len(items), 1)
        for k in range(n):
            r = _blank(len(cols))
            r[ix["Order Ref"]] = ref
            if first:
                r[ix["Order No"]] = o["order_no"]
                r[ix["Order Date"]] = o["order_date"]
                r[ix["Customer Name"]] = "" if o["walkin"] else o["customer"]
                r[ix["Phone"]] = "" if o["walkin"] else (o["phone"] or "")
                r[ix["Channel"]] = o["channel"]
                r[ix["External Ref"]] = o["external_ref"] or ""
                r[ix["Status"]] = o["status"]
                r[ix["Discount"]] = _n(o["discount"]) if o["discount"] else ""
                r[ix["Due Date"]] = o["due_date"] or ""
                if pays:
                    r[ix["Payment Amount"]] = _n(sum(p["amount"] for p in pays))
                    r[ix["Payment Method"]] = pays[0]["method"]
                    r[ix["Payment Date"]] = pays[0]["paid_at"][:10]
                r[ix["Tithe Set Aside"]] = "Yes" if o["tithe_set_aside"] else ""
                r[ix["Notes"]] = o["notes"] or ""
                first = False
            if items:
                it = items[k]
                if it["product_id"] and not (it["pname"] or "").endswith("(custom)"):
                    r[ix["Category"]], r[ix["Product"]] = it["cat"], it["pname"]
                    if (it["description"] or "") not in (it["pname"], it["pdesc"] or ""):
                        r[ix["Description"]] = it["description"] or ""
                else:
                    r[ix["Category"]] = it["cat"] or "Others"
                    r[ix["Description"]] = it["description"] or it["legacy_type"] or "Item"
                r[ix["Qty"]], r[ix["Unit Price"]] = _n(it["qty"]), _n(it["unit_price"])
                r[ix["Extra Cost"]] = _n(it["cost"]) if it["cost"] else ""
            out.append(r)
        for u in used:
            r = _blank(len(cols))
            r[ix["Order Ref"]] = ref
            r[ix["Material ID"]], r[ix["Material Qty"]], r[ix["Purchase ID"]] = u["mcode"], _n(u["qty"]), u["pcode"]
            out.append(r)
    return cols, out


# ---------------------------------------------------------------- online orders
def online_orders_table(conn, where, args):
    cols = [c[0] for c in bulk.ONLINE_COLUMNS]
    ix = {c: i for i, c in enumerate(cols)}
    out = []
    orders = conn.execute(
        "SELECT o.*, cu.name customer, cu.phone phone, cu.is_placeholder ph FROM online_orders o "
        "JOIN online_customers cu ON cu.id=o.customer_id WHERE " + where + " ORDER BY o.order_date, o.id", args).fetchall()
    for o in orders:
        pays = conn.execute("SELECT * FROM online_payments WHERE order_id=? AND voided=0 ORDER BY id", (o["id"],)).fetchall()
        items = conn.execute("SELECT i.*, p.name pname, p.category pcat, p.description pdesc FROM online_order_items i LEFT JOIN online_products p ON p.id=i.product_id "
                             "WHERE i.order_id=? ORDER BY i.id", (o["id"],)).fetchall()
        used = _used_rows(conn, "s.online_order_id", o["id"])
        ref = _ref(o["legacy_id"], o["order_no"] or "OL-%d" % o["id"])
        first = True
        for k in range(max(len(items), 1)):
            r = _blank(len(cols))
            r[ix["Order Ref"]] = ref
            if first:
                r[ix["Order Date"]] = o["order_date"]
                r[ix["Customer Name"]] = "" if o["ph"] else o["customer"]
                r[ix["Phone"]] = "" if o["ph"] else (o["phone"] or "")
                r[ix["Platform"]] = o["platform"]
                r[ix["Platform Order ID"]] = o["platform_order_id"] or ""
                r[ix["Invoice No"]] = o["invoice_no"] or ""
                r[ix["Status"]] = o["status"]
                r[ix["Discount"]] = _n(o["discount"]) if o["discount"] else ""
                if pays:
                    r[ix["Payment Amount"]] = _n(sum(p["amount"] for p in pays))
                    r[ix["Payment Method"]] = pays[0]["method"]
                    r[ix["Payment Date"]] = pays[0]["paid_at"][:10]
                r[ix["Tithe Set Aside"]] = "Yes" if o["tithe_set_aside"] else ""
                r[ix["Notes"]] = o["notes"] or ""
                first = False
            if items:
                it = items[k]
                if it["product_id"] and it["pname"]:
                    r[ix["Category"]], r[ix["Product"]] = it["pcat"], it["pname"]
                    if (it["description"] or "") not in (it["pname"], it["pdesc"] or ""):
                        r[ix["Description"]] = it["description"] or ""
                else:
                    r[ix["Description"]] = it["description"] or "Item"
                r[ix["Qty"]], r[ix["Unit Price"]] = _n(it["qty"]), _n(it["unit_price"])
                r[ix["Extra Cost"]] = _n(it["cost"]) if it["cost"] else ""
            out.append(r)
        for u in used:
            r = _blank(len(cols))
            r[ix["Order Ref"]] = ref
            r[ix["Material ID"]], r[ix["Material Qty"]], r[ix["Purchase ID"]] = u["mcode"], _n(u["qty"]), u["pcode"]
            out.append(r)
    return cols, out


# ---------------------------------------------------------------- inventory
def inventory_table(conn):
    cols = [c[0] for c in bulk.INV_COLUMNS]
    out = []
    for m in conn.execute("SELECT * FROM materials WHERE active=1 AND id NOT IN (SELECT material_id FROM cpp_items) ORDER BY name COLLATE NOCASE, id"):
        batches = conn.execute("SELECT b.*, COALESCE(s.name,'') supplier FROM stock_batches b LEFT JOIN suppliers s ON s.id=b.supplier_id "
                               "WHERE b.material_id=? AND b.qty_in>0 ORDER BY b.purchased_at, b.id", (m["id"],)).fetchall()
        for k in range(max(len(batches), 1)):
            r = _blank(len(cols))
            r[0] = m["code"] or ""
            if k == 0:
                r[1], r[2], r[3] = m["name"], m["unit"], _n(m["reorder_level"]) if m["reorder_level"] else ""
                r[4] = "Yes" if m["track_stock"] else "No"
            if batches:
                b = batches[k]
                r[5] = b["legacy_code"] or b["code"] or ""
                r[6], r[7], r[8], r[9] = b["purchased_at"][:10], b["supplier"], b["brand"] or "", b["pack_desc"] or ""
                r[10], r[11] = _n(b["qty_in"]), _n(b["total_cost"])
            out.append(r)
    return cols, out


# ---------------------------------------------------------------- expenses
def expenses_table(conn, start=None, end=None):
    cols = [c[0] for c in bulk.EXP_COLUMNS]
    sql = ("SELECT e.*, COALESCE(s.name,'') supplier FROM expenses e LEFT JOIN suppliers s ON s.id=e.supplier_id")
    args = []
    if start and end:
        sql += " WHERE e.spent_at>=? AND e.spent_at<?"
        args = [start, end]
    out = [[e["legacy_ref"] or e["code"] or "", e["spent_at"], e["category"], e["description"] or "", _n(e["amount"]), e["supplier"]]
           for e in conn.execute(sql + " ORDER BY e.spent_at, e.id", args)]
    return cols, out


# ---------------------------------------------------------------- the other lists
def simple_table(conn, kind, q=""):
    like = "%" + q + "%"
    if kind == "customers":
        rows = conn.execute("SELECT cu.name, cu.phone, cu.address, cu.notes, COUNT(o.id) orders, "
                            "COALESCE(SUM(CASE WHEN o.status NOT IN ('Quotation','Cancelled') THEN o.total-o.amount_paid END),0) balance "
                            "FROM customers cu LEFT JOIN orders o ON o.customer_id=cu.id WHERE cu.is_walkin=0 "
                            + ("AND (cu.name LIKE ? OR cu.phone LIKE ?) " if q else "") + "GROUP BY cu.id ORDER BY cu.name COLLATE NOCASE",
                            [like, like] if q else []).fetchall()
        return ["Name", "Phone", "Address", "Notes", "Orders", "Balance"], [[r[0], r[1] or "", r[2] or "", r[3] or "", r[4], _n(r[5])] for r in rows]
    if kind == "online_customers":
        rows = conn.execute("SELECT cu.code, cu.name, cu.platform, cu.phone, cu.address, cu.notes, COUNT(o.id) orders, "
                            "COALESCE(SUM(CASE WHEN o.status<>'Cancelled' THEN o.total END),0) sales, "
                            "COALESCE(SUM(CASE WHEN o.status<>'Cancelled' THEN o.total-o.amount_paid END),0) balance "
                            "FROM online_customers cu LEFT JOIN online_orders o ON o.customer_id=cu.id WHERE 1=1 "
                            + ("AND (cu.name LIKE ? OR cu.phone LIKE ? OR cu.code LIKE ?) " if q else "")
                            + "GROUP BY cu.id ORDER BY cu.is_placeholder DESC, cu.name COLLATE NOCASE", [like] * 3 if q else []).fetchall()
        return (["Customer ID", "Username / Name", "Platform", "Phone", "Address", "Notes", "Orders", "Sales", "Balance"],
                [[r[0] or "", r[1], r[2] or "", r[3] or "", r[4] or "", r[5] or "", r[6], _n(r[7]), _n(r[8])] for r in rows])
    if kind == "products":
        rows = conn.execute("SELECT c.name cat, p.name, p.description, p.pricing_type, p.unit_price, p.min_qty, p.needs_down_payment dp, p.active, p.notes "
                            "FROM products p JOIN categories c ON c.id=p.category_id ORDER BY c.name, p.sort_order, p.id").fetchall()
        return (["Category", "Product", "Description", "Pricing Type", "Unit Price", "Min Qty", "Needs Down Payment", "Active", "Notes"],
                [[r["cat"], r["name"], r["description"] or "", r["pricing_type"], _n(r["unit_price"]), r["min_qty"], "Yes" if r["dp"] else "No",
                  "Yes" if r["active"] else "No", r["notes"] or ""] for r in rows])
    if kind == "online_products":
        rows = conn.execute("SELECT code, category, name, description, pricing_type, unit_price, min_qty, active, notes FROM online_products "
                            "ORDER BY sort_order, id").fetchall()
        return (["Product ID", "Category", "Product", "Description", "Pricing Type", "Unit Price", "Min Qty", "Active", "Notes"],
                [[r["code"] or "", r["category"], r["name"], r["description"] or "", r["pricing_type"], _n(r["unit_price"]), r["min_qty"],
                  "Yes" if r["active"] else "No", r["notes"] or ""] for r in rows])
    if kind == "suppliers":
        rows = conn.execute("SELECT name, contact, notes, active FROM suppliers ORDER BY name COLLATE NOCASE").fetchall()
        return ["Supplier", "Contact", "Notes", "Active"], [[r[0], r[1] or "", r[2] or "", "Yes" if r[3] else "No"] for r in rows]
    if kind == "machines":
        rows = conn.execute("SELECT code, name, kind, model, serial_no, location, purchased_at, purchase_cost, status, notes FROM machines "
                            "WHERE active=1 ORDER BY (status='Retired'), name COLLATE NOCASE").fetchall()
        return (["Machine ID", "Name", "Type", "Model", "Serial No", "Location", "Date Purchased", "Purchase Cost", "Status", "Notes"],
                [[r["code"] or "", r["name"], r["kind"], r["model"] or "", r["serial_no"] or "", r["location"] or "",
                  r["purchased_at"] or "", _n(r["purchase_cost"]), r["status"], r["notes"] or ""] for r in rows])
    if kind == "stock_out":
        rows = conn.execute("SELECT so.code, so.out_date, so.reason, COALESCE(m.name, p.name) item, COALESCE(m.unit,'pcs') unit, so.qty, "
                            "so.cost, so.note, u.name staff, so.voided FROM stock_outs so LEFT JOIN materials m ON m.id=so.material_id "
                            "LEFT JOIN products p ON p.id=so.product_id LEFT JOIN users u ON u.id=so.user_id ORDER BY so.out_date, so.id").fetchall()
        return (["Stock Out ID", "Date", "Reason", "Item", "Unit", "Qty", "Cost", "Note", "Recorded By", "Cancelled"],
                [[r["code"], r["out_date"], db.STOCKOUT_REASONS.get(r["reason"], (r["reason"],))[0], r["item"] or "", r["unit"], _n(r["qty"]),
                  _n(r["cost"]), r["note"] or "", r["staff"] or "", "Yes" if r["voided"] else ""] for r in rows])
    raise KeyError(kind)


# ---------------------------------------------------------------- file writers
def to_csv(cols, rows):
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(cols)
    w.writerows(rows)
    return ("﻿" + out.getvalue()).encode("utf-8")


def to_xlsx(cols, rows, title="Export"):
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = title[:30]
    ws.append(cols)
    for r in rows:
        ws.append(r)
    for cell in ws[1]:
        cell.font, cell.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="0E8FB8")
    for i, c in enumerate(cols, start=1):
        ws.column_dimensions[ws.cell(1, i).column_letter].width = max(14, len(c) + 4)
    for row in ws.iter_rows(min_row=2):  # text, like the upload template, so IDs and dates are not reformatted
        for cell in row:
            cell.number_format = "@"
    ws.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
