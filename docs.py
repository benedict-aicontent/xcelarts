"""PDF Acknowledgement Receipt (one per payment). Pure Python: no compiled packages needed."""
import db
import pdfmini


def peso(v):
    return "PHP {:,.2f}".format(v or 0)


def receipt_context(conn, payment_id):
    p = conn.execute("SELECT * FROM payments WHERE id=?", (payment_id,)).fetchone()
    if not p:
        return None
    o = conn.execute("SELECT o.*, cu.name customer, cu.phone phone FROM orders o JOIN customers cu "
                     "ON cu.id=o.customer_id WHERE o.id=?", (p["order_id"],)).fetchone()
    items = conn.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (o["id"],)).fetchall()
    prior = conn.execute("SELECT COALESCE(SUM(amount),0) s FROM payments WHERE order_id=? AND voided=0 "
                         "AND id<?", (o["id"], p["id"])).fetchone()["s"]
    staff = conn.execute("SELECT name FROM users WHERE id=?", (p["received_by"],)).fetchone()
    return {
        "payment": p, "order": o, "items": items, "prior_paid": prior,
        "balance_after": round(o["total"] - prior - (0 if p["voided"] else p["amount"]), 2),
        "received_by": staff["name"] if staff else "",
        "biz": {k: db.get_setting(conn, k, "") for k in
                ("business_name", "business_address", "business_contact", "business_tin")},
        "method_label": db.PAY_METHODS.get(p["method"], p["method"]),
    }


def receipt_pdf(ctx, logo_path=None):
    """A6 (105 x 148 mm) Acknowledgement Receipt, always ONE page. Pure-Python writer, no compiled packages."""
    mm = 72 / 25.4
    W, H = 105 * mm, 148 * mm
    L, R = 7 * mm, W - 7 * mm
    p, o, biz = ctx["payment"], ctx["order"], ctx["biz"]
    navy, grey = (0.12, 0.23, 0.37), (0.45, 0.45, 0.45)
    pg = pdfmini.Page(W, H)
    y = 8 * mm
    tx = L
    logo = pdfmini.load_png_small(logo_path) if logo_path else None
    if logo:
        pg.image(L, y - 1 * mm, 14 * mm, 14 * mm, logo)
        tx = L + 17 * mm
    pg.text(tx, y + 3 * mm, biz["business_name"][:34], 11, True)
    yy = y + 7 * mm
    for line in (biz["business_address"], biz["business_contact"],
                 ("TIN: %s  |  NON-VAT" % biz["business_tin"]) if biz["business_tin"] else "NON-VAT"):
        if line:
            for ln in pdfmini.wrap(line, R - tx, 6.5)[:1]:
                pg.text(tx, yy, ln, 6.5, False, "left", grey)
                yy += 2.8 * mm
    y = max(yy, y + 14 * mm) + 3 * mm
    pg.text(W / 2, y, "ACKNOWLEDGEMENT RECEIPT" + (" (VOID)" if p["voided"] else ""), 9, True, "center")
    y += 5 * mm
    meta = [("AR No.", p["ar_no"] or "-", "Date", p["paid_at"][:10]),
            ("From", o["customer"], "Order #", o["order_no"]),
            ("Payment", ctx["method_label"] + ((" - " + p["reference_no"]) if p["reference_no"] else ""), "By", ctx["received_by"])]
    for a, b, c, d in meta:
        pg.text(L, y, a, 6.5, False, "left", grey)
        pg.text(L + 12 * mm, y, b[:24], 7)
        pg.text(L + 56 * mm, y, c, 6.5, False, "left", grey)
        pg.text(L + 66 * mm, y, d[:14], 7)
        y += 3.6 * mm
    y += 2 * mm
    cx = [L, R - 38 * mm, R - 20 * mm, R]
    pg.rect(L, y - 2.6 * mm, R - L, 4 * mm, navy)
    pg.text(L + 1 * mm, y, "Description", 7, True, "left", (1, 1, 1))
    for x, t in ((cx[1], "Qty"), (cx[2], "Price"), (cx[3] - 1 * mm, "Amount")):
        pg.text(x, y, t, 7, True, "right", (1, 1, 1))
    y += 4.4 * mm
    MAX = 8
    items = list(ctx["items"])
    shown, rest = items[:MAX], items[MAX:]
    for it in shown:
        lines = pdfmini.wrap(it["description"] or it["legacy_type"] or "Item", cx[1] - L - 9 * mm, 7)[:2]
        pg.text(cx[1], y, "%g" % it["qty"], 7, False, "right")
        pg.text(cx[2], y, "{:,.2f}".format(it["unit_price"]), 7, False, "right")
        pg.text(cx[3] - 1 * mm, y, "{:,.2f}".format(it["line_total"]), 7, False, "right")
        for ln in lines:
            pg.text(L + 1 * mm, y, ln, 7)
            y += 3.2 * mm
        pg.line(L, y - 2.2 * mm, R, y - 2.2 * mm, 0.25, (0.8, 0.8, 0.8))
    if rest:
        pg.text(L + 1 * mm, y, "+ %d more item%s (see the order)" % (len(rest), "" if len(rest) == 1 else "s"), 7, False, "left", grey)
        pg.text(cx[3] - 1 * mm, y, "{:,.2f}".format(sum(i["line_total"] for i in rest)), 7, False, "right")
        y += 3.6 * mm
    if o["discount"]:
        pg.text(L + 1 * mm, y, "Discount", 7)
        pg.text(cx[3] - 1 * mm, y, "-{:,.2f}".format(o["discount"]), 7, False, "right")
        y += 3.6 * mm
    pg.text(L + 1 * mm, y, "Order total", 7.5, True)
    pg.text(cx[3] - 1 * mm, y, "{:,.2f}".format(o["total"]), 7.5, True, "right")
    y += 5.5 * mm
    pg.text(L + 38 * mm, y, "Previously paid", 7)
    pg.text(R - 1 * mm, y, "{:,.2f}".format(ctx["prior_paid"]), 7, False, "right")
    y += 4.2 * mm
    pg.line(L + 38 * mm, y - 3 * mm, R, y - 3 * mm, 0.5)
    pg.text(L + 38 * mm, y, "AMOUNT RECEIVED", 7.5, True)
    pg.text(R - 1 * mm, y, "{:,.2f}".format(p["amount"]), 9, True, "right")
    y += 4.2 * mm
    pg.text(L + 38 * mm, y, "Balance remaining", 7)
    pg.text(R - 1 * mm, y, "{:,.2f}".format(ctx["balance_after"]), 7, False, "right")
    sy = max(y + 12 * mm, H - 22 * mm)
    sy = min(sy, H - 14 * mm)
    for x, label in ((L + 22 * mm, "Customer signature"), (R - 22 * mm, "Authorized signature")):
        pg.line(x - 20 * mm, sy, x + 20 * mm, sy, 0.5)
        pg.text(x, sy + 3 * mm, label, 6.5, False, "center")
    pg.text(W / 2, H - 6 * mm, "Acknowledgement of payment received. Not an official BIR invoice.", 6, False, "center", grey)
    return pdfmini.build([pg], title=p["ar_no"] or "Receipt")
