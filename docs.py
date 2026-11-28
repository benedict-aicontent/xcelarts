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


def quote_pdf(ctx, logo_path=None):
    """A4 quotation. Shows items, quantity, price and total only: never cost or profit. Several pages if there are many items."""
    mm = 72 / 25.4
    W, H = 210 * mm, 297 * mm
    L, R = 16 * mm, W - 16 * mm
    q, biz, rows = ctx["q"], ctx["biz"], ctx["rows"]
    navy, grey = (0.12, 0.23, 0.37), (0.45, 0.45, 0.45)
    pages = []

    def head(first):
        pg = pdfmini.Page(W, H)
        pages.append(pg)
        y = 16 * mm
        if not first:
            pg.text(L, y, "%s (continued)" % q["no"], 9, True)
            return pg, y + 8 * mm
        tx = L
        logo = pdfmini.load_png_small(logo_path) if logo_path else None
        if logo:
            pg.image(L, y - 3 * mm, 18 * mm, 18 * mm, logo)
            tx = L + 22 * mm
        pg.text(tx, y + 3 * mm, biz["business_name"][:50], 15, True)
        yy = y + 8 * mm
        for line in (biz["business_address"], biz["business_contact"],
                     ("TIN: %s  |  NON-VAT" % biz["business_tin"]) if biz["business_tin"] else "NON-VAT"):
            if line:
                pg.text(tx, yy, pdfmini.wrap(line, R - tx, 8)[0], 8, False, "left", grey)
                yy += 3.6 * mm
        y = max(yy, y + 18 * mm) + 5 * mm
        pg.text(R, 19 * mm, "QUOTATION", 16, True, "right", navy)
        pg.text(R, 25 * mm, q["no"], 10, True, "right")
        pg.line(L, y, R, y, 0.8, navy)
        y += 6 * mm
        for a, b, c, d in (("Prepared for", q["customer"] or "-", "Date", (q["created_at"] or "")[:10]),
                           ("Valid until", q["valid_until"] or "-", "Quote no.", q["no"])):
            pg.text(L, y, a, 8, False, "left", grey)
            pg.text(L + 26 * mm, y, b[:40], 9, True)
            pg.text(R - 52 * mm, y, c, 8, False, "left", grey)
            pg.text(R - 34 * mm, y, d, 9)
            y += 5 * mm
        return pg, y + 3 * mm

    def th(pg, y):
        pg.rect(L, y - 3.4 * mm, R - L, 6 * mm, navy)
        pg.text(L + 2 * mm, y, "Item", 8.5, True, "left", (1, 1, 1))
        for x, t in ((R - 72 * mm, "Qty"), (R - 40 * mm, "Unit price"), (R - 2 * mm, "Amount")):
            pg.text(x, y, t, 8.5, True, "right", (1, 1, 1))
        return y + 6.2 * mm

    pg, y = head(True)
    y = th(pg, y)
    for r in rows:
        lines = pdfmini.wrap(r["name"], R - L - 90 * mm, 9)[:3]
        need = len(lines) * 4.2 * mm + 2 * mm
        if y + need > H - 62 * mm:
            pg, y = head(False)
            y = th(pg, y)
        pg.text(R - 72 * mm, y, "%g" % r["qty"], 9, False, "right")
        pg.text(R - 40 * mm, y, "{:,.2f}".format(r["price"]), 9, False, "right")
        pg.text(R - 2 * mm, y, "{:,.2f}".format(r["amount"]), 9, False, "right")
        for ln in lines:
            pg.text(L + 2 * mm, y, ln, 9)
            y += 4.2 * mm
        pg.line(L, y - 2.6 * mm, R, y - 2.6 * mm, 0.25, (0.82, 0.82, 0.82))
        y += 1.2 * mm
    if y > H - 62 * mm:
        pg, y = head(False)
    y += 2 * mm
    tx = R - 70 * mm

    def trow(label, val, bold=False, size=9):
        nonlocal y
        pg.text(tx, y, label, size, bold)
        pg.text(R - 2 * mm, y, val, size, bold, "right")
        y += 5.4 * mm
    trow("Subtotal", "PHP {:,.2f}".format(ctx["sub"]))
    if q["discount"]:
        trow("Discount", "-PHP {:,.2f}".format(q["discount"]))
    pg.line(tx, y - 3.8 * mm, R, y - 3.8 * mm, 0.6)
    trow("TOTAL", "PHP {:,.2f}".format(ctx["total"]), True, 11)
    if ctx["dp_pct"]:
        trow("Down payment (%g%%)" % ctx["dp_pct"], "PHP {:,.2f}".format(ctx["dp"]), False, 8.5)
    if q["notes"]:
        y += 3 * mm
        pg.text(L, y, "Notes / terms", 8.5, True)
        y += 4.4 * mm
        for para in q["notes"].splitlines():
            for ln in pdfmini.wrap(para, R - L, 8.5) if para.strip() else [""]:
                if y > H - 14 * mm:
                    pg, y = head(False)
                pg.text(L, y, ln, 8.5)
                y += 4 * mm
    pages[-1].text(W / 2, H - 9 * mm, "This quotation is not an official BIR invoice. Prices in Philippine pesos.", 7, False, "center", grey)
    return pdfmini.build(pages, title=q["no"])
