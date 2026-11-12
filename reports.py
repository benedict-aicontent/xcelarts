"""Report queries, tithes logic, and Excel/CSV builders."""
import calendar
import csv
import datetime
import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

import db

VALID = db.VALID_SALE


# ---------------------------------------------------------------- periods
def period_range(period, value):
    """Return (start, end_exclusive, label) as ISO date strings."""
    if period == "day":
        d = datetime.date.fromisoformat(value)
        return d.isoformat(), (d + datetime.timedelta(days=1)).isoformat(), d.strftime("%B %d, %Y")
    if period == "year":
        y = int(value)
        return "%04d-01-01" % y, "%04d-01-01" % (y + 1), str(y)
    y, m = (int(x) for x in value.split("-"))
    ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
    return "%04d-%02d-01" % (y, m), "%04d-%02d-01" % (ny, nm), datetime.date(y, m, 1).strftime("%B %Y")


def default_value(period, today=None):
    today = today or datetime.date.today()
    return {"day": today.isoformat(), "month": today.strftime("%Y-%m"), "year": str(today.year)}[period]


def prev_month(today):
    first = today.replace(day=1)
    last_prev = first - datetime.timedelta(days=1)
    return last_prev.strftime("%Y-%m")


def first_saturday(year, month):
    d = datetime.date(year, month, 1)
    return d + datetime.timedelta(days=(5 - d.weekday()) % 7)


# ---------------------------------------------------------------- sales report
def sales_report(conn, period, value):
    start, end, label = period_range(period, value)
    q = lambda sql, *a: [dict(r) for r in conn.execute(sql, a)]
    in_orders = "order_date >= ? AND order_date < ? AND " + VALID
    s = conn.execute(
        "SELECT COUNT(*) n, COALESCE(SUM(total),0) sales, COALESCE(SUM(cost),0) cost, "
        "COALESCE(SUM(discount),0) disc FROM orders WHERE " + in_orders, (start, end)).fetchone()
    collected = conn.execute(
        "SELECT COALESCE(SUM(amount),0) s FROM payments WHERE voided=0 AND date(paid_at)>=? AND date(paid_at)<?",
        (start, end)).fetchone()["s"]
    profit = conn.execute(
        "SELECT COALESCE(SUM(total-cost),0) s FROM orders WHERE paid_in_full_at>=? AND paid_in_full_at<? AND "
        + VALID, (start, end)).fetchone()["s"]
    data = {
        "period": period, "value": value, "label": label, "start": start, "end": end,
        "summary": {"orders": s["n"], "sales": s["sales"], "collected": collected,
                    "cost": s["cost"], "discounts": s["disc"], "profit_paid": profit},
        "by_category": q(
            "SELECT COALESCE(c.name,'(none)') category, SUM(oi.qty) qty, SUM(oi.line_total) sales, "
            "SUM(oi.cost) cost, SUM(oi.line_total-oi.cost) margin FROM order_items oi "
            "JOIN orders o ON o.id=oi.order_id LEFT JOIN products p ON p.id=oi.product_id "
            "LEFT JOIN categories c ON c.id=p.category_id WHERE o." + in_orders.replace("status", "o.status")
            + " GROUP BY c.name ORDER BY sales DESC", start, end),
        "by_method": q(
            "SELECT method, COUNT(*) n, SUM(amount) amount FROM payments WHERE voided=0 AND date(paid_at)>=? "
            "AND date(paid_at)<? GROUP BY method ORDER BY amount DESC", start, end),
        "by_staff": q(
            "SELECT COALESCE(u.name,'(none)') staff, COUNT(*) orders, SUM(o.total) sales FROM orders o "
            "LEFT JOIN users u ON u.id=o.staff_id WHERE o." + in_orders.replace("status", "o.status")
            + " GROUP BY u.name ORDER BY sales DESC", start, end),
        "by_channel": q(
            "SELECT channel, COUNT(*) orders, SUM(total) sales FROM orders WHERE " + in_orders +
            " GROUP BY channel ORDER BY sales DESC", start, end),
        "top_customers": q(
            "SELECT cu.name customer, COUNT(*) orders, SUM(o.total) sales FROM orders o "
            "JOIN customers cu ON cu.id=o.customer_id WHERE cu.is_walkin=0 AND o."
            + in_orders.replace("status", "o.status") + " GROUP BY cu.id ORDER BY sales DESC LIMIT 10",
            start, end),
        "unpaid": unpaid_orders(conn),
    }
    # Phase 2: expenses, stock used / bought, net profit
    data["expenses_by_cat"] = q("SELECT category, COUNT(*) n, SUM(amount) amount FROM expenses WHERE spent_at>=? AND spent_at<? "
                                "GROUP BY category ORDER BY amount DESC", start, end)
    data["expense_rows"] = q("SELECT e.spent_at, e.category, e.description, COALESCE(s.name,'') supplier, e.amount FROM expenses e "
                             "LEFT JOIN suppliers s ON s.id=e.supplier_id WHERE e.spent_at>=? AND e.spent_at<? ORDER BY e.spent_at, e.id",
                             start, end)
    data["inventory_used"] = q("SELECT m.code, m.name material, m.unit, SUM(sm.qty) qty, SUM(sm.amount) cost, COUNT(DISTINCT COALESCE(sm.order_id, -sm.online_order_id)) orders "
                               "FROM stock_moves sm JOIN materials m ON m.id=sm.material_id WHERE sm.kind='used' AND "
                               "date(sm.moved_at)>=? AND date(sm.moved_at)<? GROUP BY m.id ORDER BY cost DESC", start, end)
    data["stock_on_hand"] = q("SELECT m.code, m.name material, m.unit, SUM(b.qty_left) on_hand, m.reorder_level, "
                              "SUM(CASE WHEN b.qty_left>0 THEN b.qty_left*b.unit_cost ELSE 0 END) value FROM materials m "
                              "JOIN stock_batches b ON b.material_id=m.id WHERE m.active=1 AND m.track_stock=1 GROUP BY m.id "
                              "HAVING ABS(on_hand)>0.00005 ORDER BY value DESC")
    data["maintenance_rows"] = q("SELECT l.logged_at, m.code, m.name machine, l.kind, COALESCE(l.detail,'') detail, l.cost, l.counter_total "
                                 "FROM machine_logs l JOIN machines m ON m.id=l.machine_id WHERE l.logged_at>=? AND l.logged_at<? "
                                 "ORDER BY l.logged_at, l.id", start, end)
    exp_total = sum(r["amount"] for r in data["expenses_by_cat"])
    # ink and electricity already charged to orders (Cost per page) must not be deducted again as expenses
    import cpp
    charged = cpp.charged(conn, start, end)
    by_cat = {r["category"]: r["amount"] for r in data["expenses_by_cat"]}
    credit = round(min(charged["ink"] + charged["drum"], by_cat.get("Ink & Supplies", 0)) + min(charged["elec"], by_cat.get("Electricity", 0)), 2)
    exp_total = round(exp_total - credit, 2)
    bought = conn.execute("SELECT COALESCE(SUM(total_cost),0) s FROM stock_batches WHERE purchased_at>=? AND purchased_at<?",
                          (start, end)).fetchone()["s"]
    data["summary"].update({"expenses_credit": credit, "cpp_charged": round(sum(charged.values()), 2), "expenses": exp_total, "net_profit": profit - exp_total, "stock_bought": bought,
                            "stock_value": sum(r["value"] for r in data["stock_on_hand"]),
                            "maintenance_cost": round(sum(r["cost"] for r in data["maintenance_rows"]), 2)})
    # stock taken out for something other than a sale (gifts, samples, waste, damaged = business loss; personal = owner)
    data["stockouts"] = q("SELECT so.code, so.out_date, so.reason, COALESCE(m.name, p.name) item, COALESCE(m.unit,'pcs') unit, so.qty, so.cost, "
                          "COALESCE(so.note,'') note, COALESCE(u.name,'') staff FROM stock_outs so LEFT JOIN materials m ON m.id=so.material_id "
                          "LEFT JOIN products p ON p.id=so.product_id LEFT JOIN users u ON u.id=so.user_id "
                          "WHERE so.voided=0 AND so.out_date>=? AND so.out_date<? ORDER BY so.out_date, so.id", start, end)
    for r in data["stockouts"]:
        r["label"] = db.STOCKOUT_REASONS.get(r["reason"], (r["reason"],))[0]
    so_by = {}
    for r in data["stockouts"]:
        so_by[r["reason"]] = round(so_by.get(r["reason"], 0) + r["cost"], 2)
    data["stockout_by_reason"] = [{"reason": k, "label": db.STOCKOUT_REASONS[k][0], "cost": so_by.get(k, 0),
                                   "expense": db.STOCKOUT_REASONS[k][1]} for k in db.STOCKOUT_REASONS]
    so_loss = round(sum(v for k, v in so_by.items() if db.STOCKOUT_REASONS.get(k, ("", True))[1]), 2)
    count_net = conn.execute("SELECT COALESCE(SUM(amount),0) s FROM stock_moves WHERE kind='adjust' AND reason='count' AND "
                             "date(moved_at)>=? AND date(moved_at)<?", (start, end)).fetchone()["s"]
    data["summary"].update({"stockout_loss": so_loss, "stockout_personal": so_by.get("personal", 0), "count_net": round(count_net, 2)})
    data["online"] = online_report(conn, period, value)
    o = data["online"]["summary"]
    # whole business = walk-in shop + online shop (the tables above this point are walk-in shop only)
    data["summary"].update({"shop_profit_paid": profit, "online_sales": o["sales"], "online_orders": o["orders"],
                            "online_profit_paid": o["profit_paid"], "all_sales": s["sales"] + o["sales"],
                            "all_orders": s["n"] + o["orders"], "net_profit": profit + o["profit_paid"] - exp_total - so_loss})
    return data


# ---------------------------------------------------------------- online shop
ONLINE_VALID = "status<>'Cancelled'"


def _money_short(v):
    v = float(v)
    return "%.1fk" % (v / 1000) if abs(v) >= 10000 else "{:,.0f}".format(v)


def svg_columns(points, color="var(--online)", height=170):
    """Column chart as inline SVG. points = [(label, value)]. Tooltips on hover, labels thinned out."""
    n = len(points)
    if not n:
        return ""
    w, padl, padb, padt = 640, 44, 22, 10
    top = max((v for _, v in points), default=0) or 1
    ph, pw = height - padb - padt, w - padl - 6
    slot = pw / n
    bw = max(min(slot * 0.7, 36), 2)
    out = ['<svg viewBox="0 0 %d %d" width="100%%" role="img" aria-label="Online sales chart" style="max-width:%dpx">' % (w, height, w)]
    for frac in (0, .5, 1):
        y = padt + ph - ph * frac
        out.append('<line x1="%d" x2="%d" y1="%.1f" y2="%.1f" stroke="var(--line)"/>' % (padl, w - 6, y, y))
        out.append('<text x="%d" y="%.1f" text-anchor="end" font-size="10" fill="var(--mute)">%s</text>' % (padl - 5, y + 3, _money_short(top * frac)))
    step = max(1, -(-n // 8))
    for i, (label, v) in enumerate(points):
        x = padl + slot * i + (slot - bw) / 2
        h = ph * v / top
        out.append('<rect x="%.1f" y="%.1f" width="%.1f" height="%.1f" rx="2" fill="%s"><title>%s: ₱%s</title></rect>'
                   % (x, padt + ph - h, bw, max(h, 0.5 if v else 0), color, label, "{:,.2f}".format(v)))
        if i % step == 0:
            out.append('<text x="%.1f" y="%d" text-anchor="middle" font-size="10" fill="var(--mute)">%s</text>'
                       % (x + bw / 2, height - 6, label))
    out.append("</svg>")
    return "".join(out)


def svg_hbars(items, color="var(--online)"):
    """Horizontal bars. items = [(label, value, note)]."""
    if not items:
        return ""
    top = max(v for _, v, _ in items) or 1
    row, w, lab = 28, 640, 120
    out = ['<svg viewBox="0 0 %d %d" width="100%%" role="img" aria-label="Online sales by platform" style="max-width:%dpx">' % (w, row * len(items) + 4, w)]
    for i, (label, v, note) in enumerate(items):
        y = 2 + i * row
        bw = max((w - lab - 170) * v / top, 2 if v else 0)
        out.append('<text x="0" y="%d" font-size="13" fill="var(--ink)">%s</text>' % (y + 17, label))
        out.append('<rect x="%d" y="%d" width="%.1f" height="18" rx="3" fill="%s"><title>%s: ₱%s</title></rect>'
                   % (lab, y + 3, bw, color, label, "{:,.2f}".format(v)))
        out.append('<text x="%.1f" y="%d" font-size="12" fill="var(--mute)">₱%s%s</text>'
                   % (lab + bw + 6, y + 17, "{:,.0f}".format(v), (" · " + note) if note else ""))
    out.append("</svg>")
    return "".join(out)


def online_trend(conn, start, end, by="day"):
    """Sales per day (or per month) between start and end (end exclusive) -> [(label, value)]."""
    fmt, width = ("%Y-%m-%d", 10) if by == "day" else ("%Y-%m", 7)
    got = {r["k"]: r["s"] for r in conn.execute(
        "SELECT substr(order_date,1,?) k, SUM(total) s FROM online_orders WHERE order_date>=? AND order_date<? AND "
        + ONLINE_VALID + " GROUP BY k", (width, start, end))}
    d, last, out = datetime.date.fromisoformat(start), datetime.date.fromisoformat(end), []
    while d < last:
        key = d.strftime(fmt)
        out.append((d.strftime("%b %d") if by == "day" else d.strftime("%b"), got.get(key, 0)))
        d = d + datetime.timedelta(days=1) if by == "day" else (d.replace(day=1) + datetime.timedelta(days=32)).replace(day=1)
    return out


def online_report(conn, period, value):
    start, end, label = period_range(period, value)
    q = lambda sql, *a: [dict(r) for r in conn.execute(sql, a)]
    rng = "order_date >= ? AND order_date < ? AND " + ONLINE_VALID
    rngo = "o.order_date >= ? AND o.order_date < ? AND o.status<>'Cancelled'"
    s = conn.execute("SELECT COUNT(*) n, COALESCE(SUM(total),0) sales, COALESCE(SUM(cost),0) cost FROM online_orders WHERE " + rng,
                     (start, end)).fetchone()
    collected = conn.execute("SELECT COALESCE(SUM(amount),0) s FROM online_payments WHERE voided=0 AND date(paid_at)>=? AND date(paid_at)<?",
                             (start, end)).fetchone()["s"]
    profit = conn.execute("SELECT COALESCE(SUM(total-cost),0) s FROM online_orders WHERE paid_in_full_at>=? AND paid_in_full_at<? AND "
                          + ONLINE_VALID, (start, end)).fetchone()["s"]
    d = {"summary": {"orders": s["n"], "sales": s["sales"], "cost": s["cost"], "collected": collected, "profit_paid": profit,
                     "unpaid": conn.execute("SELECT COALESCE(SUM(total-amount_paid),0) s FROM online_orders WHERE total-amount_paid>0.009 AND "
                                            + ONLINE_VALID).fetchone()["s"],
                     "need_customer": conn.execute("SELECT COUNT(*) n FROM online_orders o JOIN online_customers c ON c.id=o.customer_id "
                                                   "WHERE c.is_placeholder=1 AND o." + ONLINE_VALID).fetchone()["n"],
                     "need_cost": conn.execute("SELECT COUNT(*) n FROM online_orders WHERE cost_pending=1 AND " + ONLINE_VALID).fetchone()["n"]}}
    d["by_platform"] = q("SELECT platform, COUNT(*) orders, SUM(total) sales, SUM(total-cost) margin FROM online_orders WHERE " + rng +
                         " GROUP BY platform ORDER BY sales DESC", start, end)
    d["by_product"] = q("SELECT COALESCE(p.category,'(custom)') category, COALESCE(p.name, i.description) product, SUM(i.qty) qty, "
                        "SUM(i.line_total) sales, SUM(i.cost) extra_cost FROM online_order_items i JOIN online_orders o ON o.id=i.order_id "
                        "LEFT JOIN online_products p ON p.id=i.product_id WHERE " + rngo +
                        " GROUP BY p.id, COALESCE(p.name, i.description) ORDER BY sales DESC LIMIT 15", start, end)
    d["by_category"] = q("SELECT COALESCE(p.category,'(custom)') category, SUM(i.qty) qty, SUM(i.line_total) sales FROM online_order_items i "
                         "JOIN online_orders o ON o.id=i.order_id LEFT JOIN online_products p ON p.id=i.product_id WHERE "
                         + rngo + " GROUP BY p.category ORDER BY sales DESC", start, end)
    d["top_customers"] = q("SELECT c.name customer, COUNT(*) orders, SUM(o.total) sales FROM online_orders o JOIN online_customers c "
                           "ON c.id=o.customer_id WHERE c.is_placeholder=0 AND " + rngo +
                           " GROUP BY c.id ORDER BY sales DESC LIMIT 10", start, end)
    d["order_rows"] = q("SELECT o.order_no, o.legacy_id, o.order_date, o.platform, o.platform_order_id, c.name customer, o.status, o.total, "
                        "o.amount_paid, o.cost FROM online_orders o JOIN online_customers c ON c.id=o.customer_id WHERE " +
                        rngo + " ORDER BY o.order_date, o.id", start, end)
    if period == "year":
        d["trend"], d["trend_label"] = online_trend(conn, start, end, "month"), "Online sales per month"
    elif period == "month":
        d["trend"], d["trend_label"] = online_trend(conn, start, end, "day"), "Online sales per day"
    else:
        a = (datetime.date.fromisoformat(start) - datetime.timedelta(days=6)).isoformat()
        d["trend"], d["trend_label"] = online_trend(conn, a, end, "day"), "Online sales, last 7 days"
    d["trend_svg"] = svg_columns(d["trend"])
    d["platform_svg"] = svg_hbars([(r["platform"], r["sales"], "%d orders" % r["orders"]) for r in d["by_platform"]])
    return d


def online_dashboard(conn, today=None):
    today = today or datetime.date.today()
    first = today.replace(day=1)
    nxt = (first + datetime.timedelta(days=32)).replace(day=1)
    one = lambda sql, *a: conn.execute(sql, a).fetchone()
    rng = "order_date>=? AND order_date<? AND " + ONLINE_VALID
    t = today.isoformat()
    d = {"today": one("SELECT COUNT(*) n, COALESCE(SUM(total),0) s FROM online_orders WHERE order_date=? AND " + ONLINE_VALID, t),
         "month": one("SELECT COUNT(*) n, COALESCE(SUM(total),0) s FROM online_orders WHERE " + rng, first.isoformat(), nxt.isoformat()),
         "need_customer": one("SELECT COUNT(*) n FROM online_orders o JOIN online_customers c ON c.id=o.customer_id WHERE c.is_placeholder=1 "
                              "AND o." + ONLINE_VALID)["n"],
         "need_cost": one("SELECT COUNT(*) n FROM online_orders WHERE cost_pending=1 AND " + ONLINE_VALID)["n"],
         "open": one("SELECT COUNT(*) n FROM online_orders WHERE status IN ('Confirmed','In Production','Ready')")["n"]}
    plat = [dict(r) for r in conn.execute("SELECT platform, COUNT(*) orders, SUM(total) sales FROM online_orders WHERE " + rng +
                                          " GROUP BY platform ORDER BY sales DESC", (first.isoformat(), nxt.isoformat()))]
    d["trend_svg"] = svg_columns(online_trend(conn, (today - datetime.timedelta(days=29)).isoformat(),
                                              (today + datetime.timedelta(days=1)).isoformat(), "day"))
    d["platform_svg"] = svg_hbars([(r["platform"], r["sales"], "%d orders" % r["orders"]) for r in plat])
    d["month_label"] = first.strftime("%B %Y")
    return d


def unpaid_orders(conn):
    rows = conn.execute(
        "SELECT o.order_no, o.order_date, cu.name customer, o.status, o.total, o.amount_paid, "
        "o.total-o.amount_paid balance, CAST(julianday('now','localtime')-julianday(o.order_date) AS INT) age_days "
        "FROM orders o JOIN customers cu ON cu.id=o.customer_id "
        "WHERE o.total-o.amount_paid > 0.009 AND o." + VALID.replace("status", "status") +
        " ORDER BY o.order_date").fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- tithes
def tithes_report(conn, month):
    """Tithes for orders fully paid during `month` (YYYY-MM). Mirrors the Excel: rate x (amount - cost)."""
    start, end, label = period_range("month", month)
    rate = float(db.get_setting(conn, "tithes_rate", "10")) / 100.0
    rows = []
    for r in conn.execute(
            "SELECT o.id, o.order_no, o.paid_in_full_at, cu.name customer, o.total, o.cost, o.cost_pending, "
            "o.tithe_set_aside, (SELECT GROUP_CONCAT(DISTINCT c.name) FROM order_items oi "
            "LEFT JOIN products p ON p.id=oi.product_id LEFT JOIN categories c ON c.id=p.category_id "
            "WHERE oi.order_id=o.id) category FROM orders o JOIN customers cu ON cu.id=o.customer_id "
            "WHERE o.paid_in_full_at>=? AND o.paid_in_full_at<? AND o." + VALID +
            " ORDER BY o.paid_in_full_at, o.order_no", (start, end)):
        profit = round(r["total"] - r["cost"], 2)
        d = dict(r)
        d["profit"], d["tithe"], d["src"], d["key"] = profit, round(profit * rate, 2), "shop", "s%d" % r["id"]
        rows.append(d)
    for r in conn.execute(
            "SELECT o.id, o.order_no, o.paid_in_full_at, cu.name customer, o.total, o.cost, o.cost_pending, o.tithe_set_aside, "
            "(SELECT GROUP_CONCAT(DISTINCT COALESCE(p.category,'(custom)')) FROM online_order_items i "
            "LEFT JOIN online_products p ON p.id=i.product_id WHERE i.order_id=o.id) category FROM online_orders o "
            "JOIN online_customers cu ON cu.id=o.customer_id WHERE o.paid_in_full_at>=? AND o.paid_in_full_at<? AND o.status<>'Cancelled' "
            "ORDER BY o.paid_in_full_at, o.order_no", (start, end)):
        profit = round(r["total"] - r["cost"], 2)
        d = dict(r)
        d["profit"], d["tithe"], d["src"], d["key"] = profit, round(profit * rate, 2), "online", "o%d" % r["id"]
        rows.append(d)
    rows.sort(key=lambda x: (x["paid_in_full_at"], x["order_no"]))
    total = round(sum(r["tithe"] for r in rows), 2)
    done = round(sum(r["tithe"] for r in rows if r["tithe_set_aside"]), 2)
    return {"month": month, "label": label, "rate": rate * 100, "rows": rows,
            "profit": round(sum(r["profit"] for r in rows), 2), "revenue": round(sum(r["total"] for r in rows), 2),
            "total": total, "set_aside": done, "pending": round(total - done, 2),
            "pending_cost": sum(1 for r in rows if r["cost_pending"]),
            "shop_total": round(sum(r["tithe"] for r in rows if r["src"] == "shop"), 2),
            "online_total": round(sum(r["tithe"] for r in rows if r["src"] == "online"), 2)}


def tithes_status(conn, today=None):
    """Drives the dashboard banner: due from the first Saturday until last month's tithes are set aside."""
    today = today or datetime.date.today()
    if db.get_setting(conn, "tithes_enabled", "1") != "1":
        return {"enabled": False}
    fs = first_saturday(today.year, today.month)
    rep = tithes_report(conn, prev_month(today))
    unmarked = [r for r in rep["rows"] if not r["tithe_set_aside"]]
    return {"enabled": True, "first_saturday": fs, "is_today": today == fs,
            "due": today >= fs and bool(unmarked), "report": rep}


# ---------------------------------------------------------------- Excel / CSV
HEAD_FILL = PatternFill("solid", fgColor="1F3A5F")
HEAD_FONT = Font(bold=True, color="FFFFFF")
MONEY = '#,##0.00'


def _sheet(wb, title, headers, rows, money_cols=(), first=False):
    ws = wb.active if first else wb.create_sheet()
    ws.title = title[:31]
    ws.append(headers)
    for c in ws[1]:
        c.fill, c.font = HEAD_FILL, HEAD_FONT
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for r in rows:
        ws.append(list(r))
    for col in money_cols:
        for cell in ws[get_column_letter(col)][1:]:
            cell.number_format = MONEY
    for i, h in enumerate(headers, start=1):
        width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows if i - 1 < len(r)] + [8])
        ws.column_dimensions[get_column_letter(i)].width = min(width + 2, 42)
    ws.freeze_panes = "A2"
    return ws


def build_report_workbook(d):
    wb = Workbook()
    s = d["summary"]
    rows = [("Period", d["label"]), ("Orders (walk-in shop)", s["orders"]), ("Total sales (walk-in shop)", s["sales"]),
            ("Online orders", s["online_orders"]), ("Online sales", s["online_sales"]),
            ("WHOLE BUSINESS SALES (shop + online)", s["all_sales"]),
            ("Collected (payments received)", s["collected"]), ("Material & extra cost of orders", s["cost"]),
            ("Discounts given", s["discounts"]), ("Gross profit, walk-in shop (orders fully paid in period)", s["profit_paid"]),
            ("Gross profit, online shop (orders fully paid in period)", s["online_profit_paid"]),
            ("Expenses", s["expenses"]),
            ("Stock given away / wasted (gifts, samples, waste, damaged) - deducted", s["stockout_loss"]),
            ("NET PROFIT (shop + online gross profit - expenses - stock given away/wasted)", s["net_profit"]),
            ("Owner personal use of stock (owner withdrawal, NOT deducted from profit)", s["stockout_personal"]),
            ("Count corrections, net (information only, not deducted)", s["count_net"]),
            ("Stock bought in period (not an expense: it becomes material cost when used)", s["stock_bought"]),
            ("Stock value on hand today", s["stock_value"])]
    ws = _sheet(wb, "Summary", ["Metric", "Value"], rows, first=True)
    for r in range(2, ws.max_row + 1):
        if r not in (2, 3, 5):  # not the period label or the order counts
            ws.cell(row=r, column=2).number_format = MONEY
    ws.column_dimensions["A"].width = 70
    _sheet(wb, "By Product-Service", ["Category", "Qty", "Sales", "Cost", "Margin"],
           [(r["category"], r["qty"], r["sales"], r["cost"], r["margin"]) for r in d["by_category"]], (3, 4, 5))
    _sheet(wb, "By Payment Type", ["Method", "Payments", "Amount"],
           [(db.PAY_METHODS.get(r["method"], r["method"]), r["n"], r["amount"]) for r in d["by_method"]], (3,))
    _sheet(wb, "By Staff", ["Staff", "Orders", "Sales"],
           [(r["staff"], r["orders"], r["sales"]) for r in d["by_staff"]], (3,))
    _sheet(wb, "By Channel", ["Channel", "Orders", "Sales"],
           [(r["channel"], r["orders"], r["sales"]) for r in d["by_channel"]], (3,))
    _sheet(wb, "Top Customers", ["Customer", "Orders", "Sales"],
           [(r["customer"], r["orders"], r["sales"]) for r in d["top_customers"]], (3,))
    _sheet(wb, "Unpaid Balances", ["Order #", "Date", "Customer", "Status", "Total", "Paid", "Balance", "Age (days)"],
           [(r["order_no"], r["order_date"], r["customer"], r["status"], r["total"], r["amount_paid"],
             r["balance"], r["age_days"]) for r in d["unpaid"]], (5, 6, 7))
    _sheet(wb, "Expenses", ["Date", "Category", "Description", "Supplier", "Amount"],
           [(r["spent_at"], r["category"], r["description"], r["supplier"], r["amount"]) for r in d["expense_rows"]], (5,))
    _sheet(wb, "Inventory Used", ["Material ID", "Material", "Unit", "Qty used", "Cost", "Orders"],
           [(r["code"], r["material"], r["unit"], r["qty"], r["cost"], r["orders"]) for r in d["inventory_used"]], (5,))
    _sheet(wb, "Stock On Hand", ["Material ID", "Material", "Unit", "On hand", "Reorder level", "Value"],
           [(r["code"], r["material"], r["unit"], r["on_hand"], r["reorder_level"], r["value"]) for r in d["stock_on_hand"]], (6,))
    o = d["online"]
    _sheet(wb, "Online By Platform", ["Platform", "Orders", "Sales", "Margin"],
           [(r["platform"], r["orders"], r["sales"], r["margin"]) for r in o["by_platform"]], (3, 4))
    _sheet(wb, "Online By Product", ["Category", "Product", "Qty", "Sales", "Extra cost"],
           [(r["category"], r["product"], r["qty"], r["sales"], r["extra_cost"]) for r in o["by_product"]], (4, 5))
    _sheet(wb, "Online Orders", ["Order #", "Old ID", "Date", "Platform", "Platform order ID", "Customer", "Status", "Total", "Paid", "Cost"],
           [(r["order_no"], r["legacy_id"], r["order_date"], r["platform"], r["platform_order_id"], r["customer"], r["status"],
             r["total"], r["amount_paid"], r["cost"]) for r in o["order_rows"]], (8, 9, 10))
    _sheet(wb, "Stock Out", ["ID", "Date", "Reason", "Item", "Unit", "Qty", "Cost", "Note", "By"],
           [(r["code"], r["out_date"], r["label"], r["item"], r["unit"], r["qty"], r["cost"], r["note"], r["staff"]) for r in d["stockouts"]], (7,))
    _sheet(wb, "Maintenance", ["Date", "Machine ID", "Machine", "What", "Detail", "Cost", "Page counter"],
           [(r["logged_at"], r["code"], r["machine"], r["kind"], r["detail"], r["cost"], r["counter_total"]) for r in d["maintenance_rows"]], (6,))
    return wb


def build_tithes_workbook(t):
    wb = Workbook()
    rows = [(r["paid_in_full_at"], r["order_no"], "Online" if r["src"] == "online" else "Shop", r["customer"], r["category"] or "",
             r["total"], r["cost"], r["profit"], r["tithe"], "Yes" if r["tithe_set_aside"] else "No") for r in t["rows"]]
    ws = _sheet(wb, "Tithes " + t["month"],
                ["Date paid", "Order #", "Source", "Customer", "Category", "Amount", "Cost", "Profit",
                 "Tithes (%g%%)" % t["rate"], "Set aside"], rows, (6, 7, 8, 9), first=True)
    ws.append([])
    ws.append(["", "", "", "", "TOTAL", t["revenue"], "", t["profit"], t["total"]])
    ws.append(["", "", "", "", "Already set aside", "", "", "", t["set_aside"]])
    ws.append(["", "", "", "", "Still to set aside", "", "", "", t["pending"]])
    for row in ws.iter_rows(min_row=ws.max_row - 2, max_row=ws.max_row):
        for c in row:
            c.font = Font(bold=True)
            if isinstance(c.value, (int, float)):
                c.number_format = MONEY
    return wb


def workbook_bytes(wb):
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def orders_csv(conn, period, value):
    start, end, _ = period_range(period, value)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Order #", "Date", "Customer", "Channel", "Status", "Staff", "Total", "Paid", "Balance", "Cost"])
    for r in conn.execute(
            "SELECT o.order_no, o.order_date, cu.name customer, o.channel, o.status, u.name staff, o.total, "
            "o.amount_paid, o.total-o.amount_paid bal, o.cost FROM orders o JOIN customers cu ON cu.id=o.customer_id "
            "LEFT JOIN users u ON u.id=o.staff_id WHERE o.order_date>=? AND o.order_date<? ORDER BY o.order_date, o.order_no",
            (start, end)):
        w.writerow(list(r))
    return out.getvalue().encode("utf-8-sig")


def online_orders_csv(conn, period, value):
    d = online_report(conn, period, value)
    out = io.StringIO()
    w = csv.writer(out)
    w.writerow(["Order #", "Old ID", "Date", "Platform", "Platform order ID", "Customer", "Status", "Total", "Paid", "Cost"])
    for r in d["order_rows"]:
        w.writerow([r["order_no"], r["legacy_id"], r["order_date"], r["platform"], r["platform_order_id"], r["customer"],
                    r["status"], r["total"], r["amount_paid"], r["cost"]])
    return out.getvalue().encode("utf-8-sig")
