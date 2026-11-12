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


def receipt_pdf(ctx):
    """A5 Acknowledgement Receipt as a PDF, drawn with the built-in pure-Python writer (no compiled packages needed)."""
    mm = 72 / 25.4
    W, H = 148 * mm, 210 * mm
    L, R = 12 * mm, W - 12 * mm
    p, o, biz = ctx["payment"], ctx["order"], ctx["biz"]
    navy, grey = (0.12, 0.23, 0.37), (0.45, 0.45, 0.45)
    pages = []
    pg = pdfmini.Page(W, H)
    y = 14 * mm
    pg.text(W / 2, y, biz["business_name"], 15, True, "center")
    y += 5 * mm
    for line in (biz["business_address"], biz["business_contact"],
                 ("TIN: %s  |  NON-VAT" % biz["business_tin"]) if biz["business_tin"] else "NON-VAT"):
        if line:
            for ln in pdfmini.wrap(line, R - L, 8):
                pg.text(W / 2, y, ln, 8, False, "center", grey)
                y += 3.6 * mm
    y += 4 * mm
    pg.text(W / 2, y, "ACKNOWLEDGEMENT RECEIPT" + (" (VOID)" if p["voided"] else ""), 11, True, "center")
    y += 7 * mm
    meta = [("AR No.", p["ar_no"] or "-", "Date", p["paid_at"][:10]),
            ("Received from", o["customer"], "Order #", o["order_no"]),
            ("Payment", ctx["method_label"] + ((" - " + p["reference_no"]) if p["reference_no"] else ""), "Received by", ctx["received_by"])]
    for a, b, c, d in meta:
        pg.text(L, y, a, 8, False, "left", grey)
        pg.text(L + 24 * mm, y, b[:34], 8)
        pg.text(L + 72 * mm, y, c, 8, False, "left", grey)
        pg.text(L + 92 * mm, y, d[:18], 8)
        y += 4.5 * mm
    y += 3 * mm
    cx = [L, R - 62 * mm, R - 38 * mm, R]            # description, qty (right edge), price (right edge), amount (right edge)
    pg.rect(L, y - 3.2 * mm, R - L, 5 * mm, navy)
    pg.text(L + 1.5 * mm, y, "Description", 8.5, True, "left", (1, 1, 1))
    for x, t in ((cx[1], "Qty"), (cx[2], "Price"), (cx[3] - 1.5 * mm, "Amount")):
        pg.text(x, y, t, 8.5, True, "right", (1, 1, 1))
    y += 5.5 * mm
    for it in ctx["items"]:
        lines = pdfmini.wrap(it["description"] or it["legacy_type"] or "Item", cx[1] - L - 14 * mm, 8.5)
        pg.text(cx[1], y, "%g" % it["qty"], 8.5, False, "right")
        pg.text(cx[2], y, "{:,.2f}".format(it["unit_price"]), 8.5, False, "right")
        pg.text(cx[3] - 1.5 * mm, y, "{:,.2f}".format(it["line_total"]), 8.5, False, "right")
        for ln in lines:
            pg.text(L + 1.5 * mm, y, ln, 8.5)
            y += 4 * mm
        pg.line(L, y - 2.6 * mm, R, y - 2.6 * mm, 0.25, (0.8, 0.8, 0.8))
        if y > H - 70 * mm:  # very long order: continue on a new page
            pages.append(pg)
            pg = pdfmini.Page(W, H)
            y = 16 * mm
    if o["discount"]:
        pg.text(L + 1.5 * mm, y, "Discount", 8.5)
        pg.text(cx[3] - 1.5 * mm, y, "-{:,.2f}".format(o["discount"]), 8.5, False, "right")
        y += 4.5 * mm
    pg.text(L + 1.5 * mm, y, "Order total", 8.5, True)
    pg.text(cx[3] - 1.5 * mm, y, "{:,.2f}".format(o["total"]), 8.5, True, "right")
    y += 9 * mm
    pg.text(L + 62 * mm, y, "Previously paid", 9)
    pg.text(R - 1.5 * mm, y, "{:,.2f}".format(ctx["prior_paid"]), 9, False, "right")
    y += 5 * mm
    pg.line(L + 62 * mm, y - 3.8 * mm, R, y - 3.8 * mm, 0.5)
    pg.text(L + 62 * mm, y, "AMOUNT RECEIVED NOW", 9.5, True)
    pg.text(R - 1.5 * mm, y, "{:,.2f}".format(p["amount"]), 11, True, "right")
    y += 5.5 * mm
    pg.text(L + 62 * mm, y, "Balance remaining", 9)
    pg.text(R - 1.5 * mm, y, "{:,.2f}".format(ctx["balance_after"]), 9, False, "right")
    y += 20 * mm
    for x, label in ((L + 30 * mm, "Customer signature"), (R - 30 * mm, "Authorized signature")):
        pg.line(x - 28 * mm, y, x + 28 * mm, y, 0.5)
        pg.text(x, y + 4 * mm, label, 8, False, "center")
    y += 12 * mm
    pg.text(W / 2, y, "This is an acknowledgement of payment received. It is not an official BIR invoice.", 7.5, False, "center", grey)
    pages.append(pg)
    return pdfmini.build(pages, title=p["ar_no"] or "Receipt")
