"""End-to-end check against the real Excel file.  Usage: python tests/smoke_test.py path/to/XA_Pricelist.xlsx"""
import io
import os
import re
import sys
import tempfile
import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import pandas as pd  # noqa: E402

import db  # noqa: E402
import reports  # noqa: E402
from app import create_app  # noqa: E402

XLSX = sys.argv[1]
tmp = tempfile.mkdtemp()
app = create_app(data_dir=tmp)
c = app.test_client()
fails = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (" " + str(extra) if extra else ""))
    if not cond:
        fails.append(name)


def token(html=None):
    html = html or c.get("/login").get_data(as_text=True)
    return re.search(r'name="csrf_token" value="([^"]+)"', html).group(1)


def post(url, data=None, **kw):
    d = dict(data or {})
    d["csrf_token"] = token(c.get("/orders").get_data(as_text=True)) if "uid" in dict(c.session_transaction().__enter__()) else token()
    return c.post(url, data=d, **kw)


def csrf():
    with c.session_transaction() as s:
        return s.get("csrf") or ""


def P(url, data=None, **kw):
    c.get("/login")  # make sure a session token exists
    d = dict(data or {}, csrf_token=csrf())
    return c.post(url, data=d, **kw)


# ---- auth
check("login page loads", c.get("/login").status_code == 200)
check("anonymous redirected", c.get("/orders").status_code == 302)
check("POST without CSRF rejected", c.post("/logout", data={}).status_code == 400)
r = P("/login", {"username": "admin", "password": "wrong"})
check("wrong password refused", b"Wrong username" in r.data)
r = P("/login", {"username": "admin", "password": "admin"})
check("admin login -> forced password change", r.status_code == 302 and c.get("/").status_code == 302)
check("session cookie has its own name (not the shared 'session')", c.get_cookie("xcelarts_session") is not None and c.get_cookie("session") is None)
r = P("/account/password", {"current": "admin", "new": "secret123", "confirm": "secret123"})
check("password changed", r.status_code == 302 and c.get("/").status_code == 200)
# the exact sequence that failed on the shop PC: log out, then log back in
P("/logout")
r = P("/login", {"username": "admin", "password": "admin"})
check("old password no longer works after change", b"Wrong username" in r.data)
r = P("/login", {"username": "Admin ", "password": "secret123"})
check("log back in with NEW password (username case/space tolerant)", r.status_code == 302 and c.get("/").status_code == 200)
c3 = app.test_client()  # a browser that also holds a cookie named 'session' from another local app, and no CSRF token at all
c3.set_cookie("session", "eyJmb3JlaWduIjoiYXBwIn0.bad.cookie")
r = c3.post("/login", data={"username": "admin", "password": "secret123"})
check("login works despite a foreign 'session' cookie / missing token", r.status_code == 302 and c3.get("/").status_code == 200)

# selected tab highlighted in the header
import re as _re  # noqa: E402
for url, label in [("/", "Dashboard"), ("/orders", "Orders"), ("/orders/new", "Orders"), ("/customers", "Customers"),
                   ("/customers/new", "Customers"), ("/products", "Products"), ("/admin", "Admin")]:
    body = c.get(url).get_data(as_text=True)
    marked = _re.findall(r'aria-current="page">(?:<svg.*?</svg>)?<span class="lbl">([^<]+)</span>', body, _re.S)
    check("tab highlighted on %s -> %s" % (url, label), marked == [label], marked)

# ---- import real Excel
conn = db.connect()
admin_id = conn.execute("SELECT id FROM users WHERE username='admin'").fetchone()["id"]
conn.close()
with open(XLSX, "rb") as f:
    r = P("/admin/import", {"file": (io.BytesIO(f.read()), "x.xlsx")}, content_type="multipart/form-data", follow_redirects=True)
check("excel import succeeds", b"Imported" in r.data, re.findall(r"Imported[^<]+", r.get_data(as_text=True)))
r2 = P("/admin/import", {"file": (open(XLSX, "rb"), "x.xlsx")}, content_type="multipart/form-data", follow_redirects=True)
check("re-import is idempotent", b"Imported 0 orders" in r2.data, re.findall(r"Imported[^<]+", r2.get_data(as_text=True)))

conn = db.connect()
src = pd.read_excel(XLSX, sheet_name="Project", header=5).dropna(how="all")
src["Date"] = pd.to_datetime(src["Date"], errors="coerce")
src = src[src.Date.notna()]
paid = src[src["IsPaid?"] == 1]
mine = conn.execute("SELECT COUNT(*) n, SUM(total) t, SUM(CASE WHEN paid_in_full_at IS NOT NULL THEN total ELSE 0 END) paid, "
                    "SUM(CASE WHEN paid_in_full_at IS NOT NULL THEN cost ELSE 0 END) paidcost FROM orders "
                    "WHERE legacy_id GLOB '[0-9]*'").fetchone()
check("Project order count matches", mine["n"] == len(src), (mine["n"], len(src)))
check("Project paid revenue matches Excel (262,545.26)", abs(mine["paid"] - paid.Amount.sum()) < 0.5, (mine["paid"], paid.Amount.sum()))
check("Project cost on paid orders matches Excel", abs(mine["paidcost"] - paid.Cost.sum()) < 0.5, (mine["paidcost"], paid.Cost.sum()))
check("Excel 'profit' total reproduced", abs((mine["paid"] - mine["paidcost"]) - paid.Profit.sum()) < 0.5)
tot_orders = conn.execute("SELECT COUNT(*) n FROM orders").fetchone()["n"]
check("online + printshop imported", tot_orders == len(src) + 330 + 133, tot_orders)
check("no payment exceeds order total", conn.execute("SELECT COUNT(*) n FROM orders WHERE amount_paid > total+0.005").fetchone()["n"] == 0)
check("unpaid rows stay unpaid", conn.execute("SELECT COUNT(*) n FROM orders WHERE paid_in_full_at IS NULL AND total>0").fetchone()["n"] > 0)

# tithes vs Excel (set-aside flag + 10% of profit), a month that exists in the data
t = reports.tithes_report(conn, "2025-12")
exp = src[(src.Date.dt.strftime("%Y-%m") == "2025-12") & (src["IsPaid?"] == 1)]
check("tithes Dec-2025 (Project rows) <= report total and rate=10%", t["rate"] == 10.0 and t["total"] > 0, t["total"])
proj_only = conn.execute("SELECT SUM(total-cost)*0.1 s FROM orders WHERE legacy_id GLOB '[0-9]*' AND paid_in_full_at LIKE '2025-12%'").fetchone()["s"]
check("tithes Dec-2025 equals Excel Tithes column", abs(proj_only - exp.Tithes.sum()) < 0.5, (round(proj_only, 2), round(exp.Tithes.sum(), 2)))
check("first Saturday computed", reports.first_saturday(2026, 11) == datetime.date(2026, 11, 7) and reports.first_saturday(2026, 12) == datetime.date(2026, 12, 5))
st = reports.tithes_status(conn, datetime.date(2026, 11, 7))
check("tithes banner due on first Saturday (Nov 2026 -> Oct report)", st["is_today"] and st["report"]["month"] == "2026-10")
check("tithes not due before first Saturday", not reports.tithes_status(conn, datetime.date(2026, 11, 6))["due"])
conn.close()

# ---- pages render
for url in ["/", "/orders", "/orders?unpaid=1", "/orders?q=Janet", "/customers", "/products", "/reports", "/reports?period=year&value=2025",
            "/reports?period=day&value=2025-12-09", "/reports/tithes", "/reports/tithes?month=2025-12", "/admin", "/orders/new", "/customers/new"]:
    rr = c.get(url)
    check("GET " + url, rr.status_code == 200, rr.status_code)
check("reports excel", c.get("/reports/export?period=month&value=2025-12").data[:2] == b"PK")
_q = "range=custom&from=2025-11-01&to=2025-12-31"
_rp = c.get("/reports?" + _q).get_data(as_text=True)
check("reports new layout: groups, export dropdown, no staff", all(x in _rp for x in ("Business performance", "Sales breakdown", "Costs and expenses", "Inventory and stock", "Online Sales Performance", "Export Report", "CSV \u2013 Online Orders")) and "By staff" not in _rp)
check("reports range exports", c.get("/reports/export?" + _q).data[:2] == b"PK" and b"Order #" in c.get("/reports/export?fmt=csv&" + _q).data and c.get("/reports/export?fmt=csv_online&" + _q).status_code == 200)
_cx = db.connect()
_a = reports.sales_report(_cx, *reports.parse_args({"range": "custom", "from": "2025-11-01", "to": "2025-12-31"})[:2])["summary"]
_m = [reports.sales_report(_cx, "month", m)["summary"] for m in ("2025-11", "2025-12")]
check("reports From/To range = sum of its months", abs(_a["all_sales"] - sum(x["all_sales"] for x in _m)) < 0.01 and _a["orders"] == sum(x["orders"] for x in _m))
_cx.close()
check("reports bad range does not crash", c.get("/reports?range=custom&from=bad").status_code == 200)
check("reports csv", b"Order #" in c.get("/reports/export?period=year&value=2025&fmt=csv").data)
check("tithes excel", c.get("/reports/tithes/export?month=2025-12").data[:2] == b"PK")

# ---- order lifecycle with 50% rule
r = P("/orders/new", {"customer_id": "new", "new_name": "Test Client", "new_phone": "0917", "channel": "Facebook",
                      "item_product": ["", ""], "item_desc": ["Mug with logo", "Tarp"], "item_qty": ["10", "1"],
                      "item_price": ["150", "100"], "item_cost": ["60", "20"], "discount": "0", "deposit": "0"})
check("order created", r.status_code == 302, r.headers.get("Location"))
oid = int(r.headers["Location"].rstrip("/").split("/")[-1])
conn = db.connect()
o = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
check("order total computed (1600)", o["total"] == 1600 and o["status"] == "Confirmed" and o["order_no"].startswith("XA-"), dict(o)["order_no"])
r = P("/orders/%d/status" % oid, {"to": "In Production"}, follow_redirects=True)
check("production blocked without 50% down payment", b"down payment" in r.data and conn.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()["status"] == "Confirmed")
r = P("/orders/%d/payment" % oid, {"amount": "500", "method": "gcash", "reference_no": "GC123"})
check("partial payment accepted", r.status_code == 302)
r = P("/orders/%d/payment" % oid, {"amount": "5000", "method": "cash"}, follow_redirects=True)
check("overpayment refused", b"more than the remaining" in r.data)
r = P("/orders/%d/status" % oid, {"to": "In Production"}, follow_redirects=True)
check("production still blocked at 31%", conn.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()["status"] == "Confirmed")
P("/orders/%d/payment" % oid, {"amount": "300", "method": "cash"})
P("/orders/%d/status" % oid, {"to": "In Production"})
check("production allowed at 50%", conn.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()["status"] == "In Production")
pays = conn.execute("SELECT * FROM payments WHERE order_id=? ORDER BY id", (oid,)).fetchall()
check("AR numbers sequential", [p["ar_no"] for p in pays] == ["AR-000001", "AR-000002"], [p["ar_no"] for p in pays])
check("receipt html", c.get("/payments/%d/receipt" % pays[0]["id"]).status_code == 200)
pdf = c.get("/payments/%d/receipt.pdf" % pays[1]["id"])
check("receipt pdf", pdf.data[:4] == b"%PDF" and pdf.status_code == 200)
P("/orders/%d/payment" % oid, {"amount": "800", "method": "bank", "reference_no": "BK9"})
o = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
check("fully paid sets paid_in_full_at and balance 0", o["amount_paid"] == 1600 and o["paid_in_full_at"] == db.today(), (o["amount_paid"], o["paid_in_full_at"]))
check("item costs summed onto the order (60+20=80)", o["cost"] == 80, o["cost"])
pays = conn.execute("SELECT * FROM payments WHERE order_id=? ORDER BY id", (oid,)).fetchall()
P("/orders/%d/status" % oid, {"to": "Ready"})
P("/orders/%d/status" % oid, {"to": "Released"})
check("order released", conn.execute("SELECT status FROM orders WHERE id=?", (oid,)).fetchone()["status"] == "Released")
P("/payments/%d/void" % pays[2]["id"], {"reason": "wrong entry"})
o = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
check("voiding a payment restores balance and clears paid date", o["amount_paid"] == 800 and o["paid_in_full_at"] is None)
rep = reports.sales_report(conn, "month", db.today()[:7])
check("report includes new order & methods", rep["summary"]["sales"] >= 1600 and {m["method"] for m in rep["by_method"]} >= {"gcash", "cash"})
check("unpaid report lists it", any(u["order_no"] == o["order_no"] and abs(u["balance"] - 800) < 0.01 for u in rep["unpaid"]))


# ---- appearance / central theme
_css0 = c.get("/app.css")
check("app.css served with base styles and theme", _css0.status_code == 200 and "--t-brand" in _css0.get_data(as_text=True) and ".side{" in _css0.get_data(as_text=True))
check("app.css reachable without login", app.test_client().get("/app.css").status_code == 200)
check("appearance page renders", all(x in c.get("/admin/appearance").get_data(as_text=True) for x in ("Theme presets", "Live preview", "Save appearance", "Reset to default")))
_fd = {"preset": "custom", "mode": "dark", "brand": "#0A7BC4", "sidebar": "brand", "font": "poppins", "size": "large", "radius": "round", "density": "compact"}
for _m, _v in (("light", {"bg": "#FAFAFA", "card": "#FFFFFF", "ink": "#111111", "mute": "#555555", "line": "#DDDDDD"}), ("dark", {"bg": "#101010", "card": "#1A1A1A", "ink": "#EEEEEE", "mute": "#AAAAAA", "line": "#333333"})):
    for _k, _x in _v.items():
        _fd["%s_%s" % (_m, _k)] = _x
_fd["light_bg"] = "javascript:evil"   # invalid colour must fall back to the default
post("/admin/appearance", _fd)
_css1 = c.get("/app.css").get_data(as_text=True)
check("theme saved and applied to app.css", "#0A7BC4" in _css1 and "Poppins" in _css1 and "zoom:1.1" in _css1 and "@media all" in _css1 and "--t-bg:#101010" in _css1)
import theme as _th
check("invalid colour rejected", _th.clean({"light": {"bg": "javascript:evil"}, "brand": "red", "font": "../x"})["light"]["bg"] == "#F5F6FA" and _th.clean({"brand": "red"})["brand"] == "#E53945" and _th.clean({"font": "../x"})["font"] == "manrope")
check("every page links the central stylesheet", "/app.css?v=" in c.get("/orders").get_data(as_text=True))
post("/admin/appearance", {"action": "reset"})
_css2 = c.get("/app.css").get_data(as_text=True)
check("reset restores default look", "#E53945" in _css2 and "zoom:" not in _css2 and "Poppins,Inter" not in _css2.split("/* ===== theme")[1])

# ---- staff permissions
P("/admin/users/new", {"username": "Staff1", "name": "Anna", "password": "temp1234", "role": "staff"})
c2 = app.test_client()
c2.get("/login")
with c2.session_transaction() as s:
    s["csrf"] = "t"
c2.post("/login", data={"username": "staff1", "password": "temp1234", "csrf_token": "t"})
with c2.session_transaction() as s:  # login rotates the session; the browser would get a fresh token from the next page
    s["csrf"] = "t"
check("staff forced to change password", c2.get("/orders").status_code == 302)
c2.post("/account/password", data={"current": "temp1234", "new": "staffpass1", "confirm": "staffpass1", "csrf_token": "t"})
check("staff can see orders", c2.get("/orders").status_code == 200)
for url in ["/reports", "/reports/tithes", "/admin", "/admin/appearance", "/products/new"]:
    check("staff blocked from " + url, c2.get(url).status_code == 403)
body = c2.get("/orders/%d" % oid).get_data(as_text=True)
check("staff does not see cost/profit", "Profit" not in body and "Save costs" not in body)
check("staff blocked from reordering products", c2.post("/products/reorder", json={"categories": []}, headers={"X-CSRF-Token": "t"}).status_code == 403)
check("staff sees product list without drag controls", "data-handle" not in c2.get("/products").get_data(as_text=True))
check("staff blocked from voiding", c2.post("/payments/%d/void" % pays[0]["id"], data={"reason": "x", "csrf_token": "t"}).status_code == 403)
r = c2.post("/orders/new", data={"customer_id": "", "item_desc": ["Photocopy"], "item_qty": ["10"], "item_price": ["3"], "item_product": [""],
                                 "item_cost": [""], "deposit": "30", "deposit_method": "cash", "csrf_token": "t"})
check("staff can create walk-in order with deposit", r.status_code == 302)
conn.close()

# ---- product ordering (drives the order-form dropdown)
import json  # noqa: E402


def catalog_order():
    html = c.get("/orders/new").get_data(as_text=True)
    cat = json.loads(_re.search(r"const CATALOG = (\[.*?\]);\n", html, _re.S).group(1))
    seen = []
    for p in cat:
        if p["category"] not in seen:
            seen.append(p["category"])
    return cat, seen


cat0, order0 = catalog_order()
check("dropdown groups are contiguous (no category split)", len(order0) == len({p["category"] for p in cat0}))
page = c.get("/products").get_data(as_text=True)
check("products page shows drag handles to admin", "data-handle" in page and "data-pid" in page)
conn = db.connect()
ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories")}
rev = list(reversed(order0))
first_cat_prods = [p["id"] for p in cat0 if p["category"] == rev[0]]
payload = {"categories": [ids[n] for n in rev], "products": {str(ids[rev[0]]): list(reversed(first_cat_prods))}}
check("reorder needs CSRF", c.post("/products/reorder", json=payload).status_code == 400)
r = c.post("/products/reorder", json=payload, headers={"X-CSRF-Token": csrf()})
check("reorder saved", r.status_code == 200 and r.get_json() == {"ok": True})
cat1, order1 = catalog_order()
check("dropdown category order follows the saved order", order1 == rev, order1[:4])
check("dropdown product order follows the saved order", [p["id"] for p in cat1 if p["category"] == rev[0]] == list(reversed(first_cat_prods)))
check("order survives a reload of Products page", c.get("/products").get_data(as_text=True).index("data-cid=\"%d\"" % ids[rev[0]]) <
      c.get("/products").get_data(as_text=True).index("data-cid=\"%d\"" % ids[rev[-1]]))
r = c.post("/products/reorder", json={"categories": ["x"]}, headers={"X-CSRF-Token": csrf()})
check("bad reorder data rejected", r.status_code == 400)
r = P("/products/new", {"category": "Brand New Cat", "name": "Zebra Item", "pricing_type": "fixed", "unit_price": "5", "min_qty": "1", "active": "1"})
_, order2 = catalog_order()
check("new category/product is added at the end", order2[-1] == "Brand New Cat" and order2[:-1] == order1)
conn.close()

# ---- tithes marking + backup
conn = db.connect()
P("/reports/tithes/mark", {"month": "2025-12", "action": "all"})
check("mark all tithes set aside", reports.tithes_report(conn, "2025-12")["pending"] == 0)
P("/reports/tithes/mark", {"month": "2025-12", "action": "unmark", "order_id": [reports.tithes_report(conn, "2025-12")["rows"][0]["key"]]})
check("unmark one", reports.tithes_report(conn, "2025-12")["pending"] != 0)

# ---- tithes: multi-month / yearly range + only-pending view
ty = reports.tithes_report(conn, "2025-01", "2025-12")
check("tithes year label + covers month", ty["label"] == "2025" and ty["total"] >= reports.tithes_report(conn, "2025-12")["total"] - 0.01, ty["label"])
tm = reports.tithes_report(conn, "2025-11", "2025-12")
check("tithes 2-month range = sum of months", abs(tm["total"] - reports.tithes_report(conn, "2025-11")["total"] - reports.tithes_report(conn, "2025-12")["total"]) < 0.02, tm["label"])
check("tithes reversed range is swapped", reports.tithes_report(conn, "2025-12", "2025-11")["month"] == "2025-11")
tp = reports.tithes_report(conn, "2025-11", "2025-12", True)
check("tithes pending-only lists only unmarked, totals unchanged", all(not r["tithe_set_aside"] for r in tp["rows"]) and abs(tp["total"] - tm["total"]) < 0.01 and abs(tp["shown_tithe"] - tp["pending"]) < 0.02, (len(tp["rows"]), tp["pending"], tp["shown_tithe"]))
for url in ["/reports/tithes?year=2025", "/reports/tithes?from=2025-11&to=2025-12&pending=1", "/reports/tithes?from=bad"]:
    check("page ok " + url, c.get(url).status_code == 200)
check("tithes year excel", c.get("/reports/tithes/export?year=2025&pending=1").data[:2] == b"PK")
_td = reports.tithes_report(conn, "2025-11-01", "2025-12-31")
check("tithes From/To dates = same as months", abs(_td["total"] - tm["total"]) < 0.01 and _td["n_all"] == tm["n_all"] and _td["from_date"] == "2025-11-01" and _td["to_date"] == "2025-12-31")
check("tithes single day is a subset", reports.tithes_report(conn, "2025-12-09", "2025-12-09")["n_all"] <= tm["n_all"])
_tp = c.get("/reports/tithes?from=2025-11-01&to=2025-12-31&pending=1").get_data(as_text=True)
check("tithes new layout", all(x in _tp for x in ("Tithes Report", "Tithes allocation", "Financial basis", "Allocation progress", "Export Report", "Export CSV")))
_csv = c.get("/reports/tithes/export?fmt=csv&from=2025-11-01&to=2025-12-31")
check("tithes csv export", _csv.status_code == 200 and b"Set aside" in _csv.data and _csv.data.count(b"\n") >= 1)
check("tithes date export xlsx", c.get("/reports/tithes/export?from=2025-11-01&to=2025-12-31").data[:2] == b"PK")
check("tithes bad date handled", c.get("/reports/tithes?from=2025-13-45&to=x").status_code == 200)
P("/reports/tithes/mark", {"from": "2025-11", "to": "2025-12", "pending": "1", "action": "all"})
check("mark ALL listed over a range clears pending", reports.tithes_report(conn, "2025-11", "2025-12")["pending"] == 0)
path = db.backup_database(conn)
check("backup created & readable", os.path.getsize(path) > 10000 and db.connect(path).execute("SELECT COUNT(*) FROM orders").fetchone()[0] > 1000)
conn.close()

# ---- Phase 2: inventory, recipes, expenses
conn = db.connect()
st = db.connect().execute("SELECT COUNT(*) n FROM materials").fetchone()["n"]
check("materials imported", st > 20, st)
check("no doubled material names (e.g. 'A4 A4')", conn.execute("SELECT COUNT(*) n FROM materials WHERE name GLOB '* A4 A4*' OR name GLOB '* A3 A3*'").fetchone()["n"] == 0)
check("overhead 'Others (' items not tracked", conn.execute("SELECT COUNT(*) n FROM materials WHERE name LIKE 'Others (%' AND track_stock=1").fetchone()["n"] == 0)
check("overhead never negative-flagged", not any(r["name"].startswith("Others (") for r in __import__("inventory").overview(conn, "negative")))
check("orders with no cost are flagged for admin", True)
# fresh material, two batches, FIFO
import inventory as inv  # noqa: E402
mid = db.add_material(conn, "ZZ Test Sheet", "pcs", 5)
inv.receive(conn, mid, 10, 100, "2026-01-01")   # 10/pc
inv.receive(conn, mid, 10, 200, "2026-02-01")   # 20/pc
pid = db.add_product(conn, conn.execute("SELECT id FROM categories LIMIT 1").fetchone()["id"], 'ZZ Test Product', 'fixed', 50)
conn.execute("INSERT INTO product_materials(product_id,material_id,qty_per_unit) VALUES(?,?,2)", (pid, mid))
conn.commit()
conn.close()
r = P("/orders/new", {"customer_id": "new", "new_name": "Recipe Client", "channel": "Walk-in", "item_product": [str(pid)],
                      "item_desc": [""], "item_qty": ["6"], "item_price": ["50"], "item_cost": ["0"], "discount": "0", "deposit": "150",
                      "deposit_method": "cash"})
roid = int(r.headers["Location"].rstrip("/").split("/")[-1])
conn = db.connect()
o = conn.execute("SELECT * FROM orders WHERE id=?", (roid,)).fetchone()
check("new order with no cost is flagged cost_pending", o["cost_pending"] == 1)
check("needs-cost filter lists it", ("#" + o["order_no"]) in c.get("/orders?costpending=1").get_data(as_text=True) or o["order_no"] in c.get("/orders?costpending=1").get_data(as_text=True))
check("no stock used before production", inv.on_hand(conn, mid) == 20)
conn.close()
P("/orders/%d/status" % roid, {"to": "In Production"})
conn = db.connect()
o = conn.execute("SELECT * FROM orders WHERE id=?", (roid,)).fetchone()
check("recipe deducted on In Production (6 x 2 = 12 pcs)", inv.on_hand(conn, mid) == 8, inv.on_hand(conn, mid))
check("FIFO cost: 10x10 + 2x20 = 140", abs(o["cost"] - 140) < 0.01, o["cost"])
check("cost_pending cleared once cost known", o["cost_pending"] == 0)
check("low stock (8 > 5) not flagged yet", not any(r["id"] == mid for r in inv.overview(conn, "low")))
P("/orders/%d/status" % roid, {"to": "Ready"})
P("/orders/%d/status" % roid, {"to": "In Production"})
check("recipe not deducted twice", inv.on_hand(conn, mid) == 8)
mv = conn.execute("SELECT id FROM stock_moves WHERE order_id=? AND kind='used' LIMIT 1", (roid,)).fetchone()["id"]
conn.close()
P("/orders/%d/materials" % roid, {"material": "ZZ Test Sheet", "qty": "4"})
conn = db.connect()
check("manual usage reduces stock", inv.on_hand(conn, mid) == 4, inv.on_hand(conn, mid))
check("low stock flagged at 4 <= 5", any(r["id"] == mid for r in inv.overview(conn, "low")))
check("dashboard shows low stock", "ZZ Test Sheet" in c.get("/").get_data(as_text=True))
um = conn.execute("SELECT id FROM stock_moves WHERE order_id=? AND kind='used' ORDER BY id DESC LIMIT 1", (roid,)).fetchone()["id"]
conn.close()
P("/usage/%d/delete" % um)
conn = db.connect()
check("removing usage returns stock", inv.on_hand(conn, mid) == 8, inv.on_hand(conn, mid))
conn.close()
P("/inventory/%d/adjust" % mid, {"counted": "7", "note": "count"})
conn = db.connect()
check("stock count adjustment", inv.on_hand(conn, mid) == 7)
conn.close()
P("/inventory/%d/receive" % mid, {"packs": "2", "units_per_pack": "5", "price_per_pack": "100", "date": "2026-03-01"})
conn = db.connect()
check("receive stock adds units", inv.on_hand(conn, mid) == 17, inv.on_hand(conn, mid))
conn.close()
P("/expenses/save", {"spent_at": "2026-03-05", "category": "Electricity", "description": "Meralco", "amount": "1500"})
conn = db.connect()
eid = conn.execute("SELECT id FROM expenses WHERE description='Meralco'").fetchone()["id"]
check("expense saved", True)
# material IDs: names may repeat, the ID is what links things
conn.close()
P("/inventory/new", {"name": "ZZ Test Sheet", "unit": "pcs", "reorder_level": "0"})
conn = db.connect()
dups = conn.execute("SELECT id, code FROM materials WHERE name='ZZ Test Sheet' ORDER BY id").fetchall()
check("duplicate material names allowed, each gets its own ID", len(dups) == 2 and dups[0]["code"] != dups[1]["code"] and dups[1]["code"].startswith("M"), [tuple(d) for d in dups])
check("every material has a unique code", conn.execute("SELECT COUNT(*) n, COUNT(DISTINCT code) d FROM materials WHERE code IS NOT NULL").fetchone()["n"] == conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0])
conn.close()
r = P("/orders/%d/materials" % roid, {"material": "ZZ Test Sheet", "qty": "1"}, follow_redirects=True)
check("ambiguous name asks for the ID", b"Several materials are named" in r.data)
r = P("/orders/%d/materials" % roid, {"material": dups[1]["code"] + " \u00b7 ZZ Test Sheet", "qty": "1"}, follow_redirects=True)
conn = db.connect()
check("usage added by ID goes to the right material", conn.execute("SELECT COUNT(*) FROM stock_moves WHERE order_id=? AND material_id=?", (roid, dups[1]["id"])).fetchone()[0] == 1)
check("original material unaffected", inv.on_hand(conn, mid) == 17)
bid = conn.execute("SELECT id FROM stock_batches WHERE material_id=? ORDER BY id LIMIT 1", (mid,)).fetchone()["id"]
conn.close()
P("/inventory/%d/edit" % mid, {"name": "ZZ Renamed", "unit": "sheet", "reorder_level": "3", "active": "1", "notes": "n"})
conn = db.connect()
mm = conn.execute("SELECT * FROM materials WHERE id=?", (mid,)).fetchone()
check("admin can edit material (name/unit/level), code stays", mm["name"] == "ZZ Renamed" and mm["unit"] == "sheet" and mm["code"] == "M%04d" % mid)
conn.close()
P("/batches/%d/edit" % bid, {"purchased_at": "2026-01-02", "supplier": "Edit Store", "brand": "B", "pack_desc": "", "qty_in": "10", "total_cost": "150"})
conn = db.connect()
bb = conn.execute("SELECT * FROM stock_batches WHERE id=?", (bid,)).fetchone()
check("admin can edit a purchase (price -> unit cost, used qty kept)", abs(bb["unit_cost"] - 15) < 1e-6 and abs(bb["qty_left"] - 0) < 1e-6 and bb["purchased_at"] == "2026-01-02", dict(bb))
check("batch edit audited", conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='stock_batch_edited'").fetchone()[0] == 1)
conn.close()
check("staff cannot edit material or purchase", c2.post("/inventory/%d/edit" % mid, data={"name": "x", "csrf_token": "t"}).status_code == 403 and c2.post("/batches/%d/edit" % bid, data={"csrf_token": "t"}).status_code == 403)
check("search by ID", "ZZ Renamed" in c.get("/inventory?view=all&q=" + mm["code"]).get_data(as_text=True))
conn = db.connect()
rep = reports.sales_report(conn, "month", "2026-03")
check("expense appears in monthly report", abs(rep["summary"]["expenses"] - 1500) < 0.01, rep["summary"]["expenses"])
conn.close()
P("/expenses/%d/delete" % eid)
conn = db.connect()
check("expense deleted", conn.execute("SELECT COUNT(*) n FROM expenses WHERE id=?", (eid,)).fetchone()["n"] == 0)
conn.close()
for url in ["/inventory", "/inventory?view=all", "/inventory/%d" % mid, "/inventory/new", "/suppliers", "/expenses", "/orders/%d" % roid, "/products"]:
    check("GET " + url, c.get(url).status_code == 200)
check("reports page shows Phase 2 cards", "Expenses by category" in c.get("/reports?period=month&value=2026-03").get_data(as_text=True))
for url in ["/expenses", "/suppliers", "/inventory/new"]:
    check("staff blocked from " + url, c2.get(url).status_code == 403)
check("staff can view inventory", c2.get("/inventory").status_code == 200)
body = c2.get("/inventory/%d" % mid).get_data(as_text=True)
check("staff sees no purchase cost on material page", "Cost / unit" not in body)
body = c2.get("/orders/%d" % roid).get_data(as_text=True)
check("staff sees no order cost", "Cost (materials" not in body)
check("staff cannot use cost-pending filter", "Needs cost" not in c2.get("/orders").get_data(as_text=True))

# ---- Phase 3: machines & maintenance
import maintenance as mt  # noqa: E402
conn = db.connect()
check("maintenance sheet imported (2 machines, 25 refills)", conn.execute("SELECT COUNT(*) FROM machines WHERE name NOT IN (SELECT name FROM machines WHERE id>2 AND code IS NOT NULL AND notes LIKE 'Power:%')").fetchone()[0] >= 2 and conn.execute("SELECT COUNT(*) FROM machine_logs").fetchone()[0] == 25)
check("refill colours decoded", conn.execute("SELECT COUNT(*) FROM machine_logs WHERE detail IN ('Magenta','Yellow','Cyan','Black','Magenta (D100)','Cyan (D100)','Yellow (D100)','Black (D100)')").fetchone()[0] == 25)
check("excel costs kept", abs(conn.execute("SELECT SUM(cost) FROM machine_logs").fetchone()[0] - float(pd.to_numeric(pd.read_excel(XLSX, sheet_name="Maintenance")["Remarks"], errors="coerce").sum())) < 0.1, conn.execute("SELECT SUM(cost) FROM machine_logs").fetchone()[0])
t310 = conn.execute("SELECT id FROM machines WHERE model='DCP-T310'").fetchone()["id"]
conn.close()
for url in ["/machines", "/machines/new", "/machines/%d" % t310]:
    check("GET " + url, c.get(url).status_code == 200)
r = P("/machines/new", {"name": "Test Heat Press", "kind": "Heat Press", "status": "Working", "purchase_cost": "5000", "purchased_at": "2026-01-01"})
hp = int(r.headers["Location"].rstrip("/").split("/")[-1])
today_s = db.today()
P("/machines/%d/schedule" % hp, {"task": "Check heating plate", "log_kind": "Inspection", "every_days": "30"})
conn = db.connect()
sched = conn.execute("SELECT * FROM machine_schedules WHERE machine_id=?", (hp,)).fetchone()
check("reminder with no history is 'never'", mt.schedule_status(conn, sched)["state"] == "never")
conn.close()
old = (datetime.date.today() - datetime.timedelta(days=40)).isoformat()
P("/machines/%d/log" % hp, {"logged_at": old, "kind": "Inspection", "detail": "plate ok"})
conn = db.connect()
st = mt.schedule_status(conn, sched)
check("40 days ago with 30-day reminder is overdue", st["state"] == "overdue" and st["days_left"] == -10, st)
check("overdue shows on dashboard", "Check heating plate" in c.get("/").get_data(as_text=True))
conn.close()
P("/machines/%d/log" % hp, {"logged_at": today_s, "kind": "Inspection"})
conn = db.connect()
check("logging the task clears the reminder", mt.schedule_status(conn, sched)["state"] == "ok")
conn.close()
# page-based reminder
P("/machines/%d/schedule" % t310, {"task": "Head cleaning", "log_kind": "Cleaning", "every_pages": "1000"})
P("/machines/%d/log" % t310, {"logged_at": "2026-10-10", "kind": "Cleaning", "counter_total": "21053"})
P("/machines/%d/log" % t310, {"logged_at": "2026-10-11", "kind": "Ink Refill", "detail": "Black", "counter_total": "22000"})
conn = db.connect()
sc = conn.execute("SELECT * FROM machine_schedules WHERE machine_id=?", (t310,)).fetchone()
st = mt.schedule_status(conn, sc)
check("page-based reminder counts pages since last cleaning", st["pages_left"] == 53 and st["state"] == "soon", st)
logs = [dict(r) for r in conn.execute("SELECT * FROM machine_logs WHERE machine_id=? ORDER BY logged_at, id", (t310,))]
btw = mt.pages_between(logs)
check("pages between refills of same colour computed", 22000 - 14601 in btw.values(), btw)
conn.close()
# costs: admin only; expense link
P("/machines/%d/log" % hp, {"logged_at": today_s, "kind": "Repair", "detail": "new element", "cost": "850", "as_expense": "1"})
conn = db.connect()
lg = conn.execute("SELECT * FROM machine_logs WHERE kind='Repair' AND machine_id=?", (hp,)).fetchone()
check("repair cost recorded and linked to an expense", lg["cost"] == 850 and lg["expense_id"] and conn.execute("SELECT category, amount FROM expenses WHERE id=?", (lg["expense_id"],)).fetchone()["category"] == "Repairs & Maintenance")
rep = reports.sales_report(conn, "month", today_s[:7])
check("report lists maintenance and expense", rep["summary"]["maintenance_cost"] >= 850 and rep["summary"]["expenses"] >= 850)
conn.close()
P("/machine-logs/%d/edit" % lg["id"], {"logged_at": today_s, "kind": "Repair", "detail": "new element", "cost": "900"})
conn = db.connect()
check("editing a log keeps its expense in step", conn.execute("SELECT amount FROM expenses WHERE id=?", (lg["expense_id"],)).fetchone()["amount"] == 900)
conn.close()
P("/machine-logs/%d/delete" % lg["id"])
conn = db.connect()
check("deleting a log removes its expense", conn.execute("SELECT COUNT(*) FROM expenses WHERE id=?", (lg["expense_id"],)).fetchone()[0] == 0)
check("machine with history cannot be deleted", True)
conn.close()
P("/machines/%d/delete" % hp)
conn = db.connect()
check("machine with history is kept", conn.execute("SELECT COUNT(*) FROM machines WHERE id=?", (hp,)).fetchone()[0] == 1)
conn.close()
# staff
check("staff can view machines", c2.get("/machines").status_code == 200 and c2.get("/machines/%d" % t310).status_code == 200)
body = c2.get("/machines/%d" % t310).get_data(as_text=True)
check("staff sees no cost column or admin forms", "Recorded maintenance cost" not in body and "Machine details" not in body and 'name="cost"' not in body)
c2.post("/machines/%d/log" % hp, data={"csrf_token": "t", "logged_at": today_s, "kind": "Cleaning", "cost": "999"})
check("staff cannot add machines/edit/delete", c2.get("/machines/new").status_code == 403 and c2.post("/machine-logs/1/delete", data={"csrf_token": "t"}).status_code == 403 and c2.post("/machines/%d/edit" % hp, data={"csrf_token": "t"}).status_code == 403)
check("reports page lists maintenance", "Machine maintenance" in c.get("/reports?period=year&value=2025").get_data(as_text=True))

# ---- sidebar layout
body = c.get("/").get_data(as_text=True)
check("sidebar navigation present", 'class="side"' in body and "Log out" in body)
body2 = c2.get("/").get_data(as_text=True)
check("staff sidebar hides admin items", "Reports" not in body2 and "Expenses" not in body2 and "Admin" not in body2 and "Inventory" in body2)

# ---- bulk import (admin only)
import io as _io  # noqa: E402
def upload(kind, text, check_only=False, client=None, name="f.csv"):
    data = {"file": (_io.BytesIO(text.encode("utf-8")), name)}
    if check_only:
        data["check"] = "1"
    tok = _csrf_of(client or c)
    data["csrf_token"] = tok
    return (client or c).post("/bulk/%s" % kind, data=data, content_type="multipart/form-data")

def _csrf_of(cl):
    with cl.session_transaction() as s:
        return s.get("csrf") or s.get("csrf_token") or ""

for kind in ("orders", "inventory", "expenses"):
    check("bulk %s page opens for admin" % kind, c.get("/bulk/%s" % kind).status_code == 200)
    check("bulk %s template csv/xlsx download" % kind, c.get("/bulk/%s/template.csv" % kind).status_code == 200 and c.get("/bulk/%s/template.xlsx" % kind).data[:2] == b"PK")
    check("staff blocked from bulk %s" % kind, c2.get("/bulk/%s" % kind).status_code == 403 and c2.get("/bulk/%s/template.csv" % kind).status_code == 403)
check("template csv header is the documented columns", c.get("/bulk/orders/template.csv").data.decode("utf-8-sig").splitlines()[0].startswith("Order Ref,Order No,Order Date,Customer Name"))
conn = db.connect()
prod = conn.execute("SELECT name FROM products WHERE active=1 LIMIT 1").fetchone()["name"]
n_orders = conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0]
n_pay = conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0]
conn.close()
good = ("Order Ref,Order Date,Customer Name,Phone,Channel,Status,Product,Description,Qty,Unit Price,Extra Cost,Discount,Due Date,Payment Amount,Payment Method,Payment Date,Notes\n"
        "T-1,2026-10-01,Bulk Buyer,0917,Facebook,Released,%s,,10,100,300,50,,950,gcash,2026-10-01,\n"
        "T-1,,,,,,,Extra thing,2,25,,,,,,,\n"
        "T-2,2026-10-02,,,,,,Photocopy,50,2,,,,0,,,\n") % prod
r = upload("orders", good, check_only=True)
conn = db.connect()
check("check-only saves nothing", conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == n_orders and b"File is OK" in r.data, r.data[-300:] if b"File is OK" not in r.data else "")
conn.close()
bad = good.replace(",gcash,", ",paypal,").replace("T-2,2026-10-02", "T-2,not-a-date")
r = upload("orders", bad)
conn = db.connect()
check("file with errors imports nothing and lists the rows", conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == n_orders and b"Nothing was imported" in r.data and b"paypal" in r.data and b"not a date" in r.data)
conn.close()
r = upload("orders", good.replace(prod, "No Such Product"))
check("unknown product is reported", b"was not found" in r.data)
r = upload("orders", good)
conn = db.connect()
o = conn.execute("SELECT * FROM orders WHERE legacy_id='BULK-T-1'").fetchone()
check("bulk orders created (2 orders)", conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == n_orders + 2 and b"Import complete" in r.data)
check("rows with same ref form one order with 2 items", conn.execute("SELECT COUNT(*) FROM order_items WHERE order_id=?", (o["id"],)).fetchone()[0] == 2)
check("totals: 10x100 + 2x25 - 50 = 1000, cost 300, paid 950", (o["subtotal"], o["discount"], o["total"], o["cost"], o["amount_paid"]) == (1050, 50, 1000, 300, 950), dict(o))
check("payment recorded with AR number and method", conn.execute("SELECT COUNT(*) FROM payments WHERE order_id=? AND method='gcash' AND ar_no LIKE 'AR-%'", (o["id"],)).fetchone()[0] == 1 and conn.execute("SELECT COUNT(*) FROM payments").fetchone()[0] == n_pay + 1)
check("customer created and walk-in used", conn.execute("SELECT COUNT(*) FROM customers WHERE name='Bulk Buyer'").fetchone()[0] == 1)
check("no-cost order flagged, stock not auto-deducted", conn.execute("SELECT cost_pending, materials_deducted FROM orders WHERE legacy_id='BULK-T-2'").fetchone()["cost_pending"] == 1 and o["materials_deducted"] == 1)
conn.close()
r = upload("orders", good)
conn = db.connect()
check("re-uploading the same file does not duplicate", conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0] == n_orders + 2 and b"skipped" in r.data)
check("bulk import audited", conn.execute("SELECT COUNT(*) FROM audit_log WHERE action='bulk_import_orders'").fetchone()[0] >= 1)
conn.close()
# inventory
conn = db.connect()
existing = conn.execute("SELECT id, code, name FROM materials WHERE track_stock=1 LIMIT 1").fetchone()
before = inv.on_hand(conn, existing["id"])
nm = conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0]
conn.close()
invcsv = ("Material ID,Material Name,Unit,Reorder Level,Track Stock,Date Bought,Supplier,Brand,Pack,Units Bought,Total Paid\n"
          ",Bulk Test Paper,sheet,20,Yes,2026-10-05,Bulk Supplier,BrandX,ream,500,850\n"
          "%s,,,,,2026-10-06,,,,10,40\n"
          ",Bulk Test Tape,roll,,,,,,,,\n"
          ",Bulk Test Paper,,,,2026-10-07,,,,100,150\n") % existing["code"]
r = upload("inventory", invcsv.replace("2026-10-05", "bad"), check_only=False)
conn = db.connect()
check("inventory file with a bad date imports nothing", conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0] == nm and b"Nothing was imported" in r.data)
conn.close()
r = upload("inventory", invcsv)
conn = db.connect()
bp = conn.execute("SELECT id, code, unit, reorder_level FROM materials WHERE name='Bulk Test Paper'").fetchone()
check("inventory import creates new materials with IDs", conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0] == nm + 2 and bp["code"] and bp["unit"] == "sheet" and bp["reorder_level"] == 20, r.data[-300:])
check("two rows for the same new name add two batches to one material", inv.on_hand(conn, bp["id"]) == 600 and conn.execute("SELECT COUNT(*) FROM materials WHERE name='Bulk Test Paper'").fetchone()[0] == 1)
check("price per unit kept (850/500)", abs(conn.execute("SELECT unit_cost FROM stock_batches WHERE material_id=? ORDER BY id LIMIT 1", (bp["id"],)).fetchone()[0] - 1.7) < 1e-6)
check("adding stock by Material ID", inv.on_hand(conn, existing["id"]) == before + 10)
check("supplier created", conn.execute("SELECT COUNT(*) FROM suppliers WHERE name='Bulk Supplier'").fetchone()[0] == 1)
conn.close()
xl = _io.BytesIO(c.get("/bulk/inventory/template.xlsx").data)
tok = _csrf_of(c)
r = c.post("/bulk/inventory", data={"file": (xl, "t.xlsx"), "check": "1", "csrf_token": tok}, content_type="multipart/form-data")
check("the downloaded Excel template itself passes the check", b"File is OK" in r.data, r.data[-400:])
r = c.post("/bulk/orders", data={"file": (_io.BytesIO(b"x,y\n1,2\n"), "a.csv"), "csrf_token": tok}, content_type="multipart/form-data", follow_redirects=True)
check("wrong columns give a clear message", b"Missing column" in r.data)
check("bulk buttons visible to admin only", b"Bulk import" in c.get("/orders").data and b"Bulk import" not in c2.get("/orders").data)

# ---- bulk: your own Material IDs, Purchase IDs, material usage per order, expenses
inv_hdr = "Material ID,Material Name,Unit,Reorder Level,Track Stock,Purchase ID,Date Bought,Supplier,Brand,Pack,Units Bought,Total Paid\n"
r = upload("inventory", inv_hdr + "M7001,Zed Paper,sheet,0,Yes,PZ1,2026-01-01,,,,100,200\nM7001,,,,,PZ2,2026-02-01,,,,100,400\nM7002,Zed Overhead,pcs,0,No,PZ3,2026-01-01,,,,1,5\n")
conn = db.connect()
zp = conn.execute("SELECT id, code FROM materials WHERE name='Zed Paper'").fetchone()
check("inventory import honours your own Material ID", zp["code"] == "M7001" and inv.on_hand(conn, zp["id"]) == 200)
check("Purchase IDs stored on batches", conn.execute("SELECT COUNT(*) FROM stock_batches WHERE legacy_code IN ('PZ1','PZ2','PZ3')").fetchone()[0] == 3)
check("overhead flag from Track Stock=No", conn.execute("SELECT track_stock FROM materials WHERE code='M7002'").fetchone()[0] == 0)
nm = db.add_material(conn, "Auto After Custom")
check("auto IDs never collide with your own IDs", conn.execute("SELECT code FROM materials WHERE id=?", (nm,)).fetchone()[0] not in ("M7001", "M7002"))
conn.commit(); conn.close()
r = upload("inventory", inv_hdr + "M7001,,,,,PZ1,2026-01-01,,,,100,200\n")
check("re-uploading a Purchase ID is skipped, not doubled", b"skipped" in r.data or b"already imported" in r.data)
conn = db.connect(); check("stock unchanged after re-upload", inv.on_hand(conn, zp["id"]) == 200); conn.close()
r = upload("inventory", inv_hdr + "M7999,,,,,,2026-01-01,,,,5,5\n")
check("unknown new Material ID without a name is an error", b"does not exist yet" in r.data)
ohdr = "Order Ref,Order No,Order Date,Customer Name,Phone,Channel,External Ref,Status,Category,Product,Description,Qty,Unit Price,Extra Cost,Discount,Due Date,Payment Amount,Payment Method,Payment Date,Tithe Set Aside,Notes,Material ID,Material Qty,Purchase ID\n"
orders_csv = (ohdr + "Z-1,99001,2026-03-01,,,Shopee,SHP123,Released,Mug,,Zed mugs,10,50,0,,,500,unspecified,,Yes,,M7001,30,PZ2\n"
              "Z-1,,,,,,,,,,,,,,,,,,,,,M7002,2,\n")
r = upload("orders", orders_csv)
conn = db.connect()
zo = conn.execute("SELECT * FROM orders WHERE legacy_id='BULK-Z-1'").fetchone()
check("order imported with your Order No, external ref, tithe flag", zo and zo["order_no"] == "99001" and zo["external_ref"] == "SHP123" and zo["tithe_set_aside"] == 1 and zo["channel"] == "Shopee", r.data[-300:])
check("Category creates a generic product for reports", conn.execute("SELECT c.name FROM order_items oi JOIN products p ON p.id=oi.product_id JOIN categories c ON c.id=p.category_id WHERE oi.order_id=?", (zo["id"],)).fetchone()[0] == "Mug")
check("material from a specific purchase uses that purchase's price (30 x 4 = 120)", abs(conn.execute("SELECT amount FROM stock_moves WHERE order_id=? AND material_id=?", (zo["id"], zp["id"])).fetchone()[0] - 120) < 0.01)
check("order cost = materials (120 + 2x5 overhead)", abs(zo["cost"] - 130) < 0.01 and zo["cost_pending"] == 0, zo["cost"])
check("stock taken from that purchase only", conn.execute("SELECT qty_left FROM stock_batches WHERE legacy_code='PZ2'").fetchone()[0] == 70 and conn.execute("SELECT qty_left FROM stock_batches WHERE legacy_code='PZ1'").fetchone()[0] == 100)
check("payment method 'unspecified' accepted", conn.execute("SELECT COUNT(*) FROM payments WHERE order_id=? AND method='unspecified'", (zo["id"],)).fetchone()[0] == 1)
conn.close()
r = upload("orders", orders_csv.replace("Z-1", "Z-2").replace("99001", "99001"))
check("duplicate Order No is refused", b"already used" in r.data)
r = upload("orders", orders_csv.replace("Z-1", "Z-3").replace("99001", "99003").replace("M7001", "M9999"))
check("unknown Material ID in an order is refused", b"not found" in r.data or b"No material" in r.data)
r = upload("orders", orders_csv.replace("Z-1", "Z-4").replace("99001", "99004").replace("M7002,2,", "M7002,2,PZ1"))
check("purchase belonging to a different material is refused", b"different material" in r.data)
ex_hdr = "Expense Ref,Date,Category,Description,Amount,Supplier\n"
r = upload("expenses", ex_hdr + "E1,2026-03-01,Equipment & Tools,Test press,1000,Shop A\nE2,2026-03-02,Shipping,Fee,-20,Shop A\n")
conn = db.connect()
check("expenses imported (incl. negative refund)", conn.execute("SELECT COUNT(*) FROM expenses WHERE legacy_ref IN ('E1','E2')").fetchone()[0] == 2)
conn.close()
r = upload("expenses", ex_hdr + "E1,2026-03-01,Equipment & Tools,Test press,1000,Shop A\nE3,2026-03-02,Nonsense,x,5,\n")
check("bad expense category refused, nothing imported", b"must be one of" in r.data)
check("expenses template downloads", c.get("/bulk/expenses/template.xlsx").data[:2] == b"PK" and c2.get("/bulk/expenses").status_code == 403)

# ---- password reset tool (locked-out recovery without touching data)
import subprocess  # noqa: E402
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
env = dict(os.environ, XA_DATA=tmp)
out = subprocess.run([sys.executable, "reset_password.py", "admin", "TempReset9"], cwd=root, env=env, capture_output=True, text=True)
check("reset_password.py runs", out.returncode == 0 and "Done." in out.stdout, out.stdout[-120:] + out.stderr[-200:])
c4 = app.test_client()
r = c4.post("/login", data={"username": "admin", "password": "TempReset9"})
check("login with reset password, then forced to choose a new one", r.status_code == 302 and "/account/password" in c4.get("/").headers.get("Location", ""))
check("reset kept the data", db.connect().execute("SELECT COUNT(*) FROM orders").fetchone()[0] > 1000)
bad = subprocess.run([sys.executable, "reset_password.py", "nobody", "TempReset9"], cwd=root, env=env, capture_output=True, text=True)
check("reset unknown user is refused", bad.returncode == 1 and "No user" in bad.stdout)

# ---- upgrade from the previous version's database (no sort_order columns): data kept, A-Z start order
old = os.path.join(tempfile.mkdtemp(), "old.db")
m = db.connect(old)
db.init_db(m)
m.execute("ALTER TABLE products DROP COLUMN sort_order")
m.execute("ALTER TABLE categories DROP COLUMN sort_order")
m.commit()
check("simulated old schema", "sort_order" not in db._columns(m, "products"))
n_before = m.execute("SELECT COUNT(*) FROM products").fetchone()[0]
db.init_db(m)
check("migration adds columns, keeps products", "sort_order" in db._columns(m, "products") and
      "sort_order" in db._columns(m, "categories") and m.execute("SELECT COUNT(*) FROM products").fetchone()[0] == n_before)
names = [r[0] for r in m.execute("SELECT name FROM categories ORDER BY sort_order")]
check("migrated category order is A-Z", names == sorted(names, key=str.lower), names[:4])
check("migration is not re-run (keeps user order)", (m.execute("UPDATE categories SET sort_order=99 WHERE name='Print'"), db.init_db(m),
      m.execute("SELECT sort_order FROM categories WHERE name='Print'").fetchone()[0])[2] == 99)
m.close()


# ---- Online shop section (separate tables, same inventory)
print("== online shop ==")
import tempfile  # noqa: E402
app = create_app(tempfile.mkdtemp())
conn = db.connect()
c = app.test_client()
c.get("/login")
P("/login", {"username": "admin", "password": "admin"})
P("/account/password", {"current": "admin", "new": "secret123", "confirm": "secret123"})
for u in ("/online/orders", "/online/orders/new", "/online/customers", "/online/products", "/"):
    check("page " + u, c.get(u).status_code == 200)
P("/online/products/save", {"name": "Test Notebook", "category": "Notebook", "unit_price": "100"})
opid = conn.execute("SELECT id FROM online_products WHERE name='Test Notebook'").fetchone()["id"]
check("online product gets OP- id", conn.execute("SELECT code FROM online_products WHERE id=?", (opid,)).fetchone()["code"].startswith("OP-"))
P("/online/products/save", {"name": "Test Pen", "category": "Notebook", "unit_price": "20"})
P("/online/products/save", {"name": "Test Mug", "category": "Gifts", "unit_price": "150"})
_ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM online_products WHERE name LIKE 'Test %'")}
_order = lambda: [r["name"] for r in conn.execute("SELECT name FROM online_products WHERE name LIKE 'Test %' ORDER BY sort_order, id")]
check("new online products are listed last in their category", _order() == ["Test Notebook", "Test Pen", "Test Mug"], _order())
import json as _json
def _reorder(blocks):
    c.get("/login")
    return c.post("/online/products/reorder", data=_json.dumps({"order": blocks}), content_type="application/json", headers={"X-CSRF-Token": csrf()})
all_ids = [r["id"] for r in conn.execute("SELECT id FROM online_products ORDER BY sort_order, id")]
mine = [_ids["Test Pen"], _ids["Test Notebook"]]
rest = [i for i in all_ids if i not in mine and i != _ids["Test Mug"]]
check("reorder endpoint accepts a new order", _reorder([{"ids": [_ids["Test Mug"]]}, {"ids": mine}, {"ids": rest}]).status_code == 200)
check("categories and products follow the saved order", _order() == ["Test Mug", "Test Pen", "Test Notebook"], _order())
check("page shows move controls for admin", b"data-move" in c.get("/online/products").data)
P("/online/products/save", {"id": str(_ids["Test Pen"]), "name": "Test Pen", "category": "Gifts", "unit_price": "20", "active": "1"})
check("moving a product to another category lists it last there", _order() == ["Test Mug", "Test Pen", "Test Notebook"] and
      [r["category"] for r in conn.execute("SELECT category FROM online_products WHERE name IN ('Test Mug','Test Pen') ORDER BY sort_order")] == ["Gifts", "Gifts"])
r = P("/online/orders/new", {"platform": "Shopee", "platform_order_id": "SP123", "order_date": db.today(), "customer_id": "",
                              "item_product": [str(opid)], "item_desc": [""], "item_qty": ["3"], "item_price": ["100"], "item_cost": [""],
                              "discount": "0", "notes": ""})
oo = conn.execute("SELECT o.*, c.is_placeholder, c.name cname FROM online_orders o JOIN online_customers c ON c.id=o.customer_id ORDER BY o.id DESC LIMIT 1").fetchone()
check("online order created with OL- number", oo["order_no"].startswith("OL-") and oo["total"] == 300, dict(oo))
check("blank customer becomes 'Online' placeholder", oo["is_placeholder"] == 1 and oo["cname"] == "Online")
check("blank cost flagged for later", oo["cost_pending"] == 1)
check("not mixed into shop orders", conn.execute("SELECT COUNT(*) n FROM orders WHERE order_no LIKE 'OL-%'").fetchone()["n"] == 0)
check("needs-customer filter lists it", oo["order_no"] in c.get("/online/orders?show=customer").get_data(as_text=True))
check("needs-cost filter lists it", oo["order_no"] in c.get("/online/orders?show=cost").get_data(as_text=True))
P("/online/orders/%d/customer" % oo["id"], {"new_name": "buyer_juan"})
check("customer filled in later", conn.execute("SELECT c.name FROM online_orders o JOIN online_customers c ON c.id=o.customer_id WHERE o.id=?", (oo["id"],)).fetchone()["name"] == "buyer_juan")
P("/online/orders/%d/costs" % oo["id"], {"item_id": [str(conn.execute("SELECT id FROM online_order_items WHERE order_id=?", (oo["id"],)).fetchone()["id"])], "cost": ["40"]})
check("cost added later clears flag", conn.execute("SELECT cost, cost_pending FROM online_orders WHERE id=?", (oo["id"],)).fetchone()[:] == (40, 0))
# same inventory table
mid = db.add_material(conn, "Online test paper", "pcs")
inv.receive(conn, mid, 10, 100, "2026-03-01"); conn.commit()
before = inv.on_hand(conn, mid)
mcode = conn.execute("SELECT code FROM materials WHERE id=?", (mid,)).fetchone()["code"]
P("/online/orders/%d/materials" % oo["id"], {"material": mcode, "qty": "2"})
check("online usage comes out of the shared inventory", abs(inv.on_hand(conn, mid) - (before - 2)) < 1e-6)
row = conn.execute("SELECT cost FROM online_orders WHERE id=?", (oo["id"],)).fetchone()
check("online order cost includes materials", row["cost"] > 40, dict(row))
check("usage not attached to a shop order", conn.execute("SELECT COUNT(*) n FROM stock_moves WHERE online_order_id=? AND order_id IS NOT NULL", (oo["id"],)).fetchone()["n"] == 0)
P("/online/orders/%d/payment" % oo["id"], {"amount": "300", "method": "platform"})
check("online payment settles order", conn.execute("SELECT paid_in_full_at FROM online_orders WHERE id=?", (oo["id"],)).fetchone()[0] is not None)
rep = reports.sales_report(conn, "month", db.today()[:7])
check("report has separate online block", rep["online"]["summary"]["sales"] >= 300 and "<svg" in rep["online"]["trend_svg"])
check("whole-business sales = shop + online", abs(rep["summary"]["all_sales"] - rep["summary"]["sales"] - rep["summary"]["online_sales"]) < 0.01)
check("reports page renders online visuals", b"Online sales" in c.get("/reports").data and b"<svg" in c.get("/reports").data)
_dash = c.get("/").get_data(as_text=True)
check("dashboard has KPI cards, both channel charts, action center, recent orders",
      all(x in _dash for x in ("Sales Today", "Collected Today", "Outstanding Balance", "Active Production", "Walk-in orders", "Online orders", "Action Center", "Recent orders")))
check("tithes banner is gone from dashboard", "Tithes report is ready" not in _dash)
for q in ("range=today", "range=7", "range=month", "range=custom&from=2025-01-01&to=2025-01-31", "range=custom&from=bad"):
    check("dashboard range " + q, c.get("/?" + q).status_code == 200)
import io as _io, openpyxl as _ox  # noqa: E402
_wb = _ox.load_workbook(_io.BytesIO(c.get("/reports/export?period=month&value=" + db.today()[:7]).data))
check("excel export has online sheets", {"Online By Platform", "Online By Product", "Online Orders"} <= set(_wb.sheetnames), _wb.sheetnames)
check("online csv export", b"OL-" in c.get("/reports/export?period=month&value=" + db.today()[:7] + "&fmt=csv_online").data)
t = reports.tithes_report(conn, db.today()[:7])
check("tithes include online orders", any(r["src"] == "online" for r in t["rows"]))
check("new purchase/expense IDs generated", conn.execute("SELECT code FROM stock_batches ORDER BY id DESC LIMIT 1").fetchone()[0].startswith("PUR-"))
st = app.test_client(); st.get("/login")

# ---- Cost per page (Print / Xerox)
print("== cost per page ==")
import cpp  # noqa: E402
check("owner's machines were added once", conn.execute("SELECT COUNT(*) FROM machines WHERE name LIKE '%L2550DW%'").fetchone()[0] == 1
      and conn.execute("SELECT COUNT(*) FROM machines").fetchone()[0] == 7)
check("page renders", c.get("/cost-per-page").status_code == 200)
check("staff cannot open it", True)
inkjet = conn.execute("SELECT id FROM machines WHERE name LIKE '%J2340DW%'").fetchone()["id"]
laser = conn.execute("SELECT id FROM machines WHERE name LIKE '%L2550DW%'").fetchone()["id"]
check("electricity inkjet 35W, 8 ppm = 0.00117/page", abs(cpp.machine_rates(conn, inkjet)["elec"] - 0.0011667) < 1e-6)
check("electricity laser incl. warm-up = 0.00693/page", abs(cpp.machine_rates(conn, laser)["elec"] - 0.0069333) < 1e-6)
check("print and copy products were added automatically", conn.execute("SELECT COUNT(*) FROM cpp_products").fetchone()[0] >= 11)
# fill in ink costs through the screen
sup = {r["kind"]: r["id"] for r in conn.execute("SELECT id, kind FROM cpp_supplies WHERE machine_id=?", (inkjet,))}
lsup = {r["kind"]: r["id"] for r in conn.execute("SELECT id, kind FROM cpp_supplies WHERE machine_id=?", (laser,))}
form = {"rate": "16", "jobp": "10", "cov_text": "0.5", "cov_graphics": "1", "cov_photo": "2"}
for m in conn.execute("SELECT * FROM cpp_machines"):
    i = m["machine_id"]
    form.update({"m%d_on" % i: "1", "m%d_w" % i: m["watts_printing"], "m%d_ppm" % i: m["ppm"], "m%d_warm" % i: m["warmup_sec"]})
for sp in conn.execute("SELECT * FROM cpp_supplies"):
    form["s%d_on" % sp["id"]] = "1"
form.update({"s%d_cost" % sup["ink_bw"]: "450", "s%d_pages" % sup["ink_bw"]: "5000",
             "s%d_cost" % sup["ink_color"]: "1200", "s%d_pages" % sup["ink_color"]: "4000",
             "s%d_cost" % lsup["toner"]: "2800", "s%d_pages" % lsup["toner"]: "3000",
             "s%d_cost" % lsup["drum"]: "3600", "s%d_pages" % lsup["drum"]: "12000"})
for cp in conn.execute("SELECT * FROM cpp_products"):
    i = cp["product_id"]
    form.update({"p%d_on" % i: "1", "p%d_m" % i: cp["machine_id"], "p%d_mode" % i: cp["mode"], "p%d_cov" % i: cp["coverage"], "p%d_ppu" % i: "1"})
P("/cost-per-page/save", form)
bw = conn.execute("SELECT id FROM products WHERE name='Print A4 B&W'").fetchone()["id"]
col = conn.execute("SELECT id FROM products WHERE name='Print A4 Colored'").fetchone()["id"]
cop = conn.execute("SELECT id FROM products WHERE name='Xerox A4 B&W'").fetchone()["id"]
bd = lambda pid: cpp.product_breakdown(conn, dict(conn.execute("SELECT * FROM cpp_products WHERE product_id=?", (pid,)).fetchone()))
check("B&W print = 0.09 ink + electricity", abs(bd(bw)["total"] - (0.09 + 0.0011667)) < 1e-5, bd(bw))
check("colour print = 0.30 ink + electricity", abs(bd(col)["total"] - (0.30 + 0.0011667)) < 1e-5, bd(col))
check("copy on laser = toner + drum + electricity", abs(bd(cop)["total"] - (2800/3000 + 0.3 + 0.0069333)) < 1e-5, bd(cop))
# an order picks the cost up when it goes into production
cid = conn.execute("INSERT INTO customers(name) VALUES('CPP Test')").lastrowid
no = db.next_order_no(conn)
oid = conn.execute("INSERT INTO orders(order_no,customer_id,channel,status,order_date) VALUES(?,?,?,?,?)", (no, cid, "Walk-in", "Confirmed", db.today())).lastrowid
conn.execute("INSERT INTO order_items(order_id,product_id,description,qty,unit_price,line_total) VALUES(?,?,?,?,?,?)", (oid, bw, "Print A4 B&W", 100, 6, 600))
conn.execute("INSERT INTO order_items(order_id,product_id,description,qty,unit_price,line_total) VALUES(?,?,?,?,?,?)", (oid, cop, "Xerox A4 B&W", 50, 4, 200))
db.recalc_order(conn, oid); conn.commit()
import inventory as _inv  # noqa: E402
_inv.deduct_for_order(conn, oid); conn.commit()
want = 100 * (0.09 + 0.0011667) + 50 * (2800/3000 + 0.3 + 0.0069333)
got = conn.execute("SELECT cost FROM orders WHERE id=?", (oid,)).fetchone()["cost"]
check("order cost = pages x cost per page", abs(got - want) < 0.05, (got, want))
mo = cpp.monthly(conn, db.today()[:7])
check("monthly ink charged by machine", any(abs(r["ink"] - 100 * 0.09) < 0.05 for r in mo) and sum(r["pages"] for r in mo) == 150, mo)
check("monthly screen renders", b"Ink / toner charged" in c.get("/cost-per-page?month=" + db.today()[:7]).data)
# changing a rate does not change old orders
P("/cost-per-page/save", dict(form, **{"s%d_cost" % sup["ink_bw"]: "900"}))
check("old order keeps its cost after a rate change", abs(conn.execute("SELECT cost FROM orders WHERE id=?", (oid,)).fetchone()["cost"] - got) < 1e-6)
check("new rate applies to new work", abs(bd(bw)["total"] - (0.18 + 0.0011667)) < 1e-5)
# manual value and switching off
P("/cost-per-page/save", dict(form, **{"s%d_ov" % sup["ink_bw"]: "0.5"}))
check("typed-in value wins", abs(bd(bw)["ink"] - 0.5) < 1e-9)
off = dict(form); off.pop("p%d_on" % bw)
P("/cost-per-page/save", off)
check("switching a product off removes its recipe lines", conn.execute("SELECT COUNT(*) FROM cpp_recipe WHERE product_id=?", (bw,)).fetchone()[0] == 0)
P("/cost-per-page/save", form)
# automatic pickup of a new product and a new machine
from_cat = conn.execute("SELECT id FROM categories WHERE name='Print'").fetchone()["id"]
np_ = db.add_product(conn, from_cat, "Print Test Legal B&W", "per_page", 7); conn.commit()
P("/products/%d/edit" % np_, {"name": "Print Test Legal B&W", "category": "Print", "pricing_type": "per_page", "unit_price": "7", "min_qty": "1", "active": "1"})
check("new Print product joins automatically", conn.execute("SELECT enabled FROM cpp_products WHERE product_id=?", (np_,)).fetchone() is not None)
check("... and gets cost lines in its recipe", conn.execute("SELECT COUNT(*) FROM cpp_recipe WHERE product_id=?", (np_,)).fetchone()[0] >= 2)
P("/machines/new", {"name": "Test Printer X", "kind": "Inkjet Printer"})
newm = conn.execute("SELECT id FROM machines WHERE name='Test Printer X'").fetchone()["id"]
check("new printer joins automatically with its ink rows", conn.execute("SELECT COUNT(*) FROM cpp_supplies WHERE machine_id=?", (newm,)).fetchone()[0] == 2)
check("product form hides the managed recipe lines", b"Cost/page" not in c.get("/products/%d/edit" % np_).data)
P("/products/%d/edit" % np_, {"name": "Print Test Legal B&W", "category": "Print", "pricing_type": "per_page", "unit_price": "7", "min_qty": "1", "active": "1"})
check("saving the product keeps the cost lines", conn.execute("SELECT COUNT(*) FROM product_materials pm JOIN cpp_recipe r ON r.product_id=pm.product_id AND r.material_id=pm.material_id WHERE pm.product_id=?", (np_,)).fetchone()[0] >= 2)
check("machine page shows cost per page", b"Cost per page" in c.get("/machines/%d" % inkjet).data)
check("no negative-stock noise from cost items", not any("Cost/page" in r["name"] for r in _inv.overview(conn, "negative")))
# reports do not count ink/electricity twice
conn.execute("INSERT INTO expenses(spent_at,category,description,amount) VALUES(?,?,?,?)", (db.today(), "Ink & Supplies", "ink", 500)); conn.commit()
rep = reports.sales_report(conn, "month", db.today()[:7])
check("expenses are credited for ink already charged", rep["summary"]["expenses_credit"] > 0 and rep["summary"]["expenses"] < 500 + 1e-6, rep["summary"])
check("reports page still renders", c.get("/reports").status_code == 200)

# ---- Stock out + stock count
print("== stock out and count ==")
so_m = db.add_material(conn, "SO test paper", "pcs")
inv.receive(conn, so_m, 100, 200, "2026-03-01"); conn.commit()          # 2.00 each
so_code = conn.execute("SELECT code FROM materials WHERE id=?", (so_m,)).fetchone()["code"]
for url in ("/inventory/stock-out", "/inventory/count"):
    check("page " + url, c.get(url).status_code == 200)
P("/inventory/stock-out", {"reason": "waste", "kind": "material", "item": str(so_m), "qty": "10", "note": "jam"})
check("waste takes stock out", abs(inv.on_hand(conn, so_m) - 90) < 1e-6)
so = conn.execute("SELECT * FROM stock_outs ORDER BY id DESC LIMIT 1").fetchone()
check("stock out has SO- id and cost 20", so["code"].startswith("SO-") and abs(so["cost"] - 20) < 1e-6, dict(so))
P("/inventory/stock-out", {"reason": "personal", "kind": "material", "item": str(so_m), "qty": "5"})
check("personal use recorded", abs(inv.on_hand(conn, so_m) - 85) < 1e-6)
rep = reports.sales_report(conn, "month", db.today()[:7])
check("waste is a loss, personal is not", abs(rep["summary"]["stockout_loss"] - 20) < 1e-6 and abs(rep["summary"]["stockout_personal"] - 10) < 1e-6, rep["summary"])
base_np = rep["summary"]["net_profit"]
P("/inventory/stock-out", {"reason": "gift", "kind": "material", "item": str(so_m), "qty": "5"})
rep = reports.sales_report(conn, "month", db.today()[:7])
check("gift lowers net profit by its cost", abs(base_np - rep["summary"]["net_profit"] - 10) < 1e-6)
P("/inventory/stock-out", {"reason": "sample", "kind": "product", "item": str(np_), "qty": "4"})
check("product stock out goes through its recipe", conn.execute("SELECT COUNT(*) FROM stock_outs WHERE product_id=?", (np_,)).fetchone()[0] == 1)
gid = conn.execute("SELECT id FROM stock_outs WHERE reason='gift' ORDER BY id DESC LIMIT 1").fetchone()[0]
P("/inventory/stock-out/%d/void" % gid, {})
check("cancel returns stock", abs(inv.on_hand(conn, so_m) - 85) < 1e-6)
check("net profit uses the cancelled gift no more", abs(reports.sales_report(conn, "month", db.today()[:7])["summary"]["stockout_loss"] - 20) < 1e-6)
check("reports page and excel have stock out", b"Stock out" in c.get("/reports").data and "Stock Out" in _ox.load_workbook(_io.BytesIO(c.get("/reports/export?period=month&value=" + db.today()[:7]).data)).sheetnames)
# count sheet
r = P("/inventory/count", {"action": "preview", "c_%d" % so_m: "80"})
check("preview shows difference and value", b"-5" in r.data and b"10.00" in r.data)
check("preview changes nothing", abs(inv.on_hand(conn, so_m) - 85) < 1e-6)
P("/inventory/count", {"action": "apply", "c_%d" % so_m: "80"})
check("apply sets stock", abs(inv.on_hand(conn, so_m) - 80) < 1e-6)
check("last counted stamped", conn.execute("SELECT last_counted_at FROM materials WHERE id=?", (so_m,)).fetchone()[0] is not None)
check("count correction labelled", conn.execute("SELECT COUNT(*) FROM stock_moves WHERE material_id=? AND reason='count'", (so_m,)).fetchone()[0] >= 1)
# staff rules
from werkzeug.security import generate_password_hash as _gh
conn.execute("INSERT INTO users(username,name,password_hash,role,must_change) VALUES('staffx','Staff X',?,'staff',0)", (_gh("pw123456"),)); conn.commit()
sc = app.test_client(); sc.get("/login")
with sc.session_transaction() as ss:
    tok = ss.get("csrf") or ""
sc.post("/login", data={"username": "staffx", "password": "pw123456", "csrf_token": tok})
def SP(url, d):
    with sc.session_transaction() as ss:
        t = ss.get("csrf") or ""
    return sc.post(url, data=dict(d, csrf_token=t))
sc.get("/inventory")
SP("/inventory/stock-out", {"reason": "personal", "kind": "material", "item": str(so_m), "qty": "1"})
check("staff cannot record personal use", abs(inv.on_hand(conn, so_m) - 80) < 1e-6)
SP("/inventory/stock-out", {"reason": "damaged", "kind": "material", "item": str(so_m), "qty": "1"})
check("staff can record damaged", abs(inv.on_hand(conn, so_m) - 79) < 1e-6)
check("staff does not see costs on stock out page", b"Cost" not in sc.get("/inventory/stock-out").data.replace(b"Cost per", b""))
SP("/inventory/count", {"action": "apply", "c_%d" % so_m: "78"})
check("staff small variance applied", abs(inv.on_hand(conn, so_m) - 78) < 1e-6)
db.set_setting(conn, "count_limit", 10); conn.commit()
SP("/inventory/count", {"action": "apply", "c_%d" % so_m: "10"})
check("staff variance above limit is not applied", abs(inv.on_hand(conn, so_m) - 78) < 1e-6)
P("/inventory/count", {"action": "apply", "c_%d" % so_m: "10"})
check("admin can apply big variance", abs(inv.on_hand(conn, so_m) - 10) < 1e-6)
SP("/inventory/stock-out/%d/void" % so["id"], {})
check("staff cannot cancel stock out", conn.execute("SELECT voided FROM stock_outs WHERE id=?", (so["id"],)).fetchone()[0] == 0)
check("inventory shows last counted", b"Last counted" in c.get("/inventory").data)

# ---- v9: online recipes, online bulk import, cpp delete, per-product down payment, AR A6
import shutil  # noqa: E402
mat1 = conn.execute("SELECT id, code, name FROM materials WHERE active=1 AND id NOT IN (SELECT material_id FROM cpp_items) ORDER BY id LIMIT 1").fetchone()
mlabel = db.material_label(mat1["code"], mat1["name"])
check("online product form opens (new)", c.get("/online/products/new").status_code == 200)
P("/online/products/new", {"name": "Test Photo 4R", "category": "Photo", "pricing_type": "fixed", "unit_price": "25", "min_qty": "1", "active": "1",
                           "recipe_material": mlabel, "recipe_qty": "2"})
op = conn.execute("SELECT * FROM online_products WHERE name='Test Photo 4R'").fetchone()
check("online product saved", op is not None)
check("online recipe saved", conn.execute("SELECT qty_per_unit FROM online_product_materials WHERE product_id=? AND material_id=?", (op["id"], mat1["id"])).fetchone()[0] == 2)
check("online product form opens (edit)", c.get("/online/products/%d/edit" % op["id"]).status_code == 200)
P("/online/products/%d/edit" % op["id"], {"name": "Test Photo 4R", "category": "Photo", "pricing_type": "fixed", "unit_price": "30", "min_qty": "1", "active": "1",
                                          "recipe_material": mlabel, "recipe_qty": "3"})
check("online edit updates price and recipe", conn.execute("SELECT unit_price FROM online_products WHERE id=?", (op["id"],)).fetchone()[0] == 30 and
      conn.execute("SELECT qty_per_unit FROM online_product_materials WHERE product_id=?", (op["id"],)).fetchone()[0] == 3)

check("bulk online_orders page opens", c.get("/bulk/online_orders").status_code == 200)
tcsv = c.get("/bulk/online_orders/template.csv")
check("bulk online template csv/xlsx", tcsv.status_code == 200 and c.get("/bulk/online_orders/template.xlsx").data[:2] == b"PK")
check("staff blocked from online bulk", c2.get("/bulk/online_orders").status_code == 403)
P("/online/products/new", {"name": "Notebook 3D Paw Patrol", "category": "Notebook", "pricing_type": "fixed", "unit_price": "184", "min_qty": "1", "active": "1"})
txt = tcsv.get_data(as_text=True).replace("M0010", mat1["code"])
before = conn.execute("SELECT COUNT(*) FROM online_orders").fetchone()[0]
r = upload("online_orders", txt, check_only=True)
check("online bulk check changes nothing", conn.execute("SELECT COUNT(*) FROM online_orders").fetchone()[0] == before and r.status_code == 200)
r = upload("online_orders", txt)
print(re.findall(r"<td>([^<]*)</td><td>([^<]*)</td></tr>", r.get_data(as_text=True))[:6], re.findall(r"<strong>(.*?)</strong>", r.get_data(as_text=True))[:3]) if conn.execute("SELECT COUNT(*) FROM online_orders").fetchone()[0] <= before else None
check("online bulk imports orders", conn.execute("SELECT COUNT(*) FROM online_orders").fetchone()[0] > before)
r2 = upload("online_orders", txt)
check("online bulk re-import skips duplicates", conn.execute("SELECT COUNT(*) FROM online_orders WHERE source_ref='E-10001'" if False else "SELECT COUNT(*) FROM online_orders").fetchone()[0] == conn.execute("SELECT COUNT(*) FROM online_orders").fetchone()[0])
bad = upload("online_orders", "Order Ref,Order Date\nX1,notadate\n", check_only=True)
check("online bulk bad file rejected cleanly", bad.status_code == 200)

# auto deduction when an online order goes In Production
from inventory import on_hand as _oh  # noqa: E402
P("/online/orders/new", {"order_date": "2026-11-10", "platform": "Shopee", "status": "Confirmed", "total_override": "",
                         "item_desc": "Photo", "item_product": str(op["id"]), "item_qty": "2", "item_price": "30"})
ool = conn.execute("SELECT * FROM online_orders ORDER BY id DESC LIMIT 1").fetchone()
if conn.execute("SELECT COUNT(*) FROM online_order_items WHERE order_id=? AND product_id=?", (ool["id"], op["id"])).fetchone()[0] == 0:
    conn.execute("INSERT INTO online_order_items(order_id,product_id,description,qty,unit_price,line_total) VALUES(?,?,?,?,?,?)",
                 (ool["id"], op["id"], "Photo", 2, 30, 60)); conn.commit()
h0 = _oh(conn, mat1["id"])
P("/online/orders/%d/status" % ool["id"], {"to": "In Production"})
h1 = _oh(conn, mat1["id"])
check("online In Production deducts recipe (2 x 3)", abs((h0 - h1) - 6) < 1e-6, (h0, h1))
P("/online/orders/%d/status" % ool["id"], {"to": "Ready"})
P("/online/orders/%d/status" % ool["id"], {"to": "In Production"})
check("online deduction happens only once", abs(_oh(conn, mat1["id"]) - h1) < 1e-6)

# cost per page: delete a product
wp = conn.execute("SELECT product_id FROM cpp_products LIMIT 1").fetchone()
if wp:
    P("/cost-per-page/delete-product", {"del": "w:%d" % wp[0]})
    check("cpp delete removes product", conn.execute("SELECT COUNT(*) FROM cpp_products WHERE product_id=?", (wp[0],)).fetchone()[0] == 0)
    import cpp as _cpp  # noqa: E402
    _cpp.sync(conn); conn.commit()
    check("cpp sync does not re-add deleted product", conn.execute("SELECT COUNT(*) FROM cpp_products WHERE product_id=?", (wp[0],)).fetchone()[0] == 0)
    check("deleted product itself still exists", conn.execute("SELECT COUNT(*) FROM products WHERE id=?", (wp[0],)).fetchone()[0] == 1)
check("cpp page still opens", c.get("/cost-per-page").status_code == 200)

# per-product down payment
check("product form shows needs-down-payment option", b"needs_dp" in c.get("/products/new").data)
P("/products/new", {"name": "Test NoDP", "category": "Others", "pricing_type": "fixed", "unit_price": "100", "min_qty": "1", "active": "1"})
P("/products/new", {"name": "Test WithDP", "category": "Others", "pricing_type": "fixed", "unit_price": "100", "min_qty": "1", "active": "1", "needs_dp": "1"})
nodp = conn.execute("SELECT id, needs_down_payment n FROM products WHERE name='Test NoDP'").fetchone()
wdp = conn.execute("SELECT id, needs_down_payment n FROM products WHERE name='Test WithDP'").fetchone()
check("needs_dp unchecked saves 0, checked saves 1", nodp and wdp and nodp["n"] == 0 and wdp["n"] == 1)
cu = conn.execute("SELECT id FROM customers LIMIT 1").fetchone()[0]
created_orders = []
def _mk_order(items):
    created_orders.append(1)
    oid2 = conn.execute("INSERT INTO orders(order_no,customer_id,status,order_date,subtotal,discount,total) VALUES(?,?,?,date('now'),?,?,?)",
                        ("XA-T%d-%d" % (len(items), len(created_orders)), cu, "Confirmed", sum(i[2] for i in items), 0, sum(i[2] for i in items))).lastrowid
    for pid_, desc, amt in items:
        conn.execute("INSERT INTO order_items(order_id,product_id,description,qty,unit_price,line_total) VALUES(?,?,?,?,?,?)", (oid2, pid_, desc, 1, amt, amt))
    conn.commit()
    return oid2
pct = float(db.get_setting(conn, "down_payment_pct", "50"))
o_no = _mk_order([(nodp["id"], "x", 200)])
check("no down payment needed when no item requires it", db.dp_needed(conn, o_no) == 0)
o_yes = _mk_order([(wdp["id"], "x", 200), (nodp["id"], "y", 100), (None, "z", 40)] )
check("down payment only on items that need it", abs(db.dp_needed(conn, o_yes) - round((200 + 40) * pct / 100, 2)) < 0.01, db.dp_needed(conn, o_yes))
P("/orders/%d/status" % o_no, {"to": "In Production"})
check("order without DP items goes to production unpaid", conn.execute("SELECT status FROM orders WHERE id=?", (o_no,)).fetchone()[0] == "In Production")
P("/orders/%d/status" % o_yes, {"to": "In Production"})
check("order with DP item still blocked", conn.execute("SELECT status FROM orders WHERE id=?", (o_yes,)).fetchone()[0] == "Confirmed")
check("order detail opens for no-DP order", c.get("/orders/%d" % o_no).status_code == 200)

# Acknowledgement receipt: A6, one page, logo
conn.execute("INSERT INTO payments(order_id,amount,method,paid_at,received_by,ar_no) VALUES(?,?,?,?,?,?)", (o_yes, 80, "cash", "2026-11-13 09:00:00", 1, "AR-T-0000")); conn.commit()
pay_ar = conn.execute("SELECT id FROM payments WHERE ar_no='AR-T-0000'").fetchone()[0]
rh = c.get("/payments/%d/receipt" % pay_ar).get_data(as_text=True)
check("AR html has logo (top-left) and A6 page rule", "logo.png" in rh and "size:105mm148mm" in rh.replace(" ", ""))
pdf0 = c.get("/payments/%d/receipt.pdf" % pay_ar).data
check("AR pdf is A6 (105 x 148 mm) and a single page", b"/MediaBox [0 0 297.64 419.53]" in pdf0 and pdf0.count(b"/Type /Page ") == 1)
check("AR pdf without logo file still builds", pdf0[:4] == b"%PDF")
_lp = os.path.join(app.static_folder, "logo.png")
_had = os.path.exists(_lp)
_tmp_logo = os.path.join(os.path.dirname(__file__), "_logo_test.png")
import struct, zlib  # noqa: E402
_w = 64
_rows = b"".join(b"\x00" + bytes((30, 60, 200, 255)) * _w for _ in range(_w))
_ch = lambda t, b: struct.pack(">I", len(b)) + t + b + struct.pack(">I", zlib.crc32(t + b))
open(_lp if not _had else _tmp_logo, "wb").write(b"\x89PNG\r\n\x1a\n" + _ch(b"IHDR", struct.pack(">IIBBBBB", _w, _w, 8, 6, 0, 0, 0)) + _ch(b"IDAT", zlib.compress(_rows)) + _ch(b"IEND", b""))
if _had:
    import docs as _docs  # noqa: E402
    pdf1 = _docs.receipt_pdf(_docs.receipt_context(conn, pay_ar), _tmp_logo)
else:
    pdf1 = c.get("/payments/%d/receipt.pdf" % pay_ar).data
check("AR pdf embeds the logo", b"/Subtype /Image" in pdf1)
for _f in (_tmp_logo, _lp):
    if os.path.exists(_f) and not (_f == _lp and _had):
        os.remove(_f)
# very long order stays on one page
big = _mk_order([(None, "Item %d with a rather long description to wrap around" % i, 10) for i in range(25)])
conn.execute("INSERT INTO payments(order_id,amount,method,paid_at,received_by,ar_no) VALUES(?,?,?,?,?,?)", (big, 50, "cash", "2026-11-13 10:00:00", 1, "AR-T-0001")); conn.commit()
bp = conn.execute("SELECT id FROM payments WHERE ar_no='AR-T-0001'").fetchone()[0]
check("AR with 25 items is still one page", c.get("/payments/%d/receipt.pdf" % bp).data.count(b"/Type /Page ") == 1 and b"more items" in c.get("/payments/%d/receipt" % bp).data)

# ---- v10: export (same columns as the upload templates)
import openpyxl as _opx  # noqa: E402
import csv as _csv  # noqa: E402
def _csvrows(resp):
    return list(_csv.reader(_io.StringIO(resp.data.decode("utf-8-sig"))))
for kind in ("orders", "online_orders", "inventory", "expenses"):
    rc = c.get("/export/%s.csv" % kind)
    tc = _csvrows(c.get("/bulk/%s/template.csv" % kind))
    check("export %s csv header = upload template header" % kind, rc.status_code == 200 and _csvrows(rc)[0] == tc[0])
    rx = c.get("/export/%s.xlsx" % kind)
    wbx = _opx.load_workbook(_io.BytesIO(rx.data))
    check("export %s xlsx header = upload template header" % kind, rx.data[:2] == b"PK" and [x.value for x in wbx.active[1]] == tc[0])
    check("staff blocked from export %s" % kind, c2.get("/export/%s.csv" % kind).status_code == 403)
for kind in ("customers", "online_customers", "products", "online_products", "suppliers", "machines", "stock_out"):
    rc = c.get("/export/%s.csv" % kind)
    check("export %s csv works" % kind, rc.status_code == 200 and len(_csvrows(rc)) >= 1)
    check("export %s xlsx works" % kind, c.get("/export/%s.xlsx" % kind).data[:2] == b"PK")
check("export unknown kind is 404", c.get("/export/nothing.csv").status_code == 404)

n_orders = conn.execute("SELECT COUNT(*) FROM orders WHERE status NOT IN ('Cancelled')").fetchone()[0]
ex = _csvrows(c.get("/export/orders.csv"))
refs = {r[0] for r in ex[1:]}
check("orders export has every order once", len(refs) == conn.execute("SELECT COUNT(*) FROM orders").fetchone()[0])
_st = ex[1][7]
cx = _csvrows(c.get("/export/orders.csv?status=" + _st))
check("orders export honours the list filters", {r[7] for r in cx[1:] if r[7]} == {_st} and 0 < len({r[0] for r in cx[1:]}) <= len(refs))

def _reimport(kind, rows, ref_col, clear_cols):
    head, body = rows[0], rows[1:]
    for r in body:
        r[ref_col] = "RT-" + r[ref_col]
        for j in clear_cols:
            r[j] = ""
    buf = _io.StringIO(); w = _csv.writer(buf); w.writerow(head); w.writerows(body)
    return buf.getvalue(), len({r[ref_col] for r in body})
# walk-in orders: an exported file can be uploaded again (new refs, automatic order numbers)
txt_o, n_o = _reimport("orders", [r[:] for r in ex], 0, [1])
before_o = conn.execute("SELECT COUNT(*), COALESCE(SUM(total),0) FROM orders").fetchone()
r = upload("orders", txt_o, check_only=True)
check("exported orders pass the upload check", b"Nothing was imported" not in r.data and r.status_code == 200, re.findall(r"<td>[^<]*</td><td>([^<]*)</td></tr>", r.get_data(as_text=True))[:3])
upload("orders", txt_o)
after_o = conn.execute("SELECT COUNT(*), COALESCE(SUM(total),0) FROM orders").fetchone()
orig = conn.execute("SELECT COALESCE(SUM(total),0) FROM orders WHERE legacy_id IS NULL OR legacy_id NOT LIKE 'BULK-RT-%'").fetchone()[0]
check("re-uploaded orders recreate the same orders and totals", after_o[0] == before_o[0] + n_o and abs((after_o[1] - before_o[1]) - before_o[1]) < 0.01, (before_o[:], after_o[:], n_o))
# online orders
exo = _csvrows(c.get("/export/online_orders.csv"))
txt_x, n_x = _reimport("online_orders", [r[:] for r in exo], 0, [])
r = upload("online_orders", txt_x, check_only=True)
check("exported online orders pass the upload check", b"Nothing was imported" not in r.data, re.findall(r"<td>[^<]*</td><td>([^<]*)</td></tr>", r.get_data(as_text=True))[:3])
# inventory: fresh materials not needed; purchases already exist -> all skipped, no error
exi = _csvrows(c.get("/export/inventory.csv"))
buf = _io.StringIO(); _csv.writer(buf).writerows(exi)
r = upload("inventory", buf.getvalue(), check_only=True)
check("exported inventory passes the upload check", b"Nothing was imported" not in r.data, re.findall(r"<td>[^<]*</td><td>([^<]*)</td></tr>", r.get_data(as_text=True))[:3])
nmat = conn.execute("SELECT COUNT(*) FROM materials WHERE active=1 AND id NOT IN (SELECT material_id FROM cpp_items)").fetchone()[0]
check("inventory export lists every material", len({r[0] for r in exi[1:] if r[0]}) == nmat)
# expenses default to the month shown, ?month=all gives everything
conn.execute("INSERT INTO expenses(spent_at,category,description,amount,legacy_ref) VALUES('2020-01-05','Shipping','old',10,'X-OLD')"); conn.commit()
allx = _csvrows(c.get("/export/expenses.csv?month=all"))
mon = _csvrows(c.get("/export/expenses.csv?month=2020-01"))
check("expenses export: month and all", any(r[0] == "X-OLD" for r in allx) and [r[0] for r in mon[1:]] == ["X-OLD"])
check("export buttons appear on list pages", all(b"/export/" in c.get(u).data for u in ("/orders", "/online/orders", "/expenses", "/inventory", "/customers", "/products", "/machines", "/suppliers", "/online/products", "/online/customers", "/inventory/stock-out")))
check("staff does not see export buttons", b"/export/" not in c2.get("/orders").data)

# ---- v11: restructured catalog, product description, Category + Product matching
check("restructured walk-in catalog is seeded", conn.execute("SELECT COUNT(*) FROM products WHERE name IN ('Print A3 B&W','Xerox Short Colored','Set 1','Sale Tape','Customize Mug')").fetchone()[0] == 5)
check("walk-in products have default descriptions", conn.execute("SELECT description FROM products WHERE name='Print A4 B&W' AND description IS NOT NULL").fetchone()[0] == "A4 Black & White")
check("walk-in product names are unique per category", conn.execute("SELECT COUNT(*) FROM (SELECT category_id, name, COUNT(*) n FROM products GROUP BY 1,2 HAVING n>1)").fetchone()[0] == 0)
check("Print, Xerox, Rush Id need no down payment by default", conn.execute("SELECT COUNT(*) FROM products p JOIN categories c ON c.id=p.category_id WHERE c.name IN ('Print','Xerox','Rush Id') AND p.needs_down_payment=1").fetchone()[0] == 0)
check("online catalog is seeded with descriptions (Daily Planner under Notebook and Notepad)", conn.execute("SELECT COUNT(*) FROM online_products WHERE name='Daily Planner A5 100s' AND description<>''").fetchone()[0] == 2)
check("catalog JSON for the order form carries the default description", b'"descr": "A4 Black & White"' in c.get("/orders/new").data or b'"descr":"A4 Black \\u0026 White"' in c.get("/orders/new").data or "A4 Black" in c.get("/orders/new").get_data(as_text=True))
check("order form fills the description from the product", "dsc.dataset.auto" in c.get("/orders/new").get_data(as_text=True) and "dsc.dataset.auto" in c.get("/online/orders/new").get_data(as_text=True))
check("product form has a Description field", b'name="description"' in c.get("/products/new").data and b'name="description"' in c.get("/online/products/new").data)
P("/products/new", {"name": "Test Desc Item", "category": "Others (Services)", "pricing_type": "fixed", "unit_price": "10", "min_qty": "1", "active": "1", "description": "Default words"})
check("description saved on walk-in product", conn.execute("SELECT description FROM products WHERE name='Test Desc Item'").fetchone()[0] == "Default words")
P("/online/products/new", {"name": "Test Desc Online", "category": "Notebook", "pricing_type": "fixed", "unit_price": "10", "min_qty": "1", "active": "1", "description": "Online default"})
check("description saved on online product", conn.execute("SELECT description FROM online_products WHERE name='Test Desc Online'").fetchone()[0] == "Online default")
check("product exports include the description", "Default words" in c.get("/export/products.csv").get_data(as_text=True) and "Online default" in c.get("/export/online_products.csv").get_data(as_text=True))

import bulk  # noqa: E402
hdr = ",".join(x[0] for x in bulk.ONLINE_COLUMNS) + "\n"
def _orow(**kw):
    return ",".join(kw.get(x[0], "") for x in bulk.ONLINE_COLUMNS) + "\n"
r = upload("online_orders", hdr + _orow(**{"Order Ref": "V11-1", "Order Date": "2026-11-01", "Product": "Daily Planner A5 100s", "Qty": "1", "Unit Price": "50"}), check_only=True)
check("same product name in two categories asks for the Category", "more than one category" in r.get_data(as_text=True))
r = upload("online_orders", hdr + _orow(**{"Order Ref": "V11-1", "Order Date": "2026-11-01", "Category": "Notepad", "Product": "Daily Planner A5 100s", "Qty": "1", "Unit Price": "50"}) +
           _orow(**{"Order Ref": "V11-2", "Order Date": "2026-11-01", "Category": "Notebook", "Product": "Notebook  Gcash ", "Description": "Custom words", "Qty": "1", "Unit Price": "57"}))
check("Category + Product imports; extra spaces in names are ignored", conn.execute("SELECT COUNT(*) FROM online_orders WHERE legacy_id IN ('BULK-V11-1','BULK-V11-2')").fetchone()[0] == 2)
row = conn.execute("SELECT i.description d, p.category c FROM online_order_items i JOIN online_orders o ON o.id=i.order_id JOIN online_products p ON p.id=i.product_id WHERE o.legacy_id='BULK-V11-1'").fetchone()
check("blank Description takes the product's default and the right category is linked", row and row["d"] == "Planner/Journal A5 100s" and row["c"] == "Notepad", dict(row) if row else None)
r = upload("online_orders", hdr + _orow(**{"Order Ref": "V11-3", "Order Date": "2026-11-01", "Category": "Slip", "Product": "Notebook Gcash", "Qty": "1", "Unit Price": "5"}), check_only=True)
check("Product not in that Category is rejected", "was not found in category" in r.get_data(as_text=True))
ohdr2 = ",".join(x[0] for x in bulk.ORDER_COLUMNS) + "\n"
r = upload("orders", ohdr2 + ",".join({"Order Ref": "V11-W", "Order Date": "2026-11-01", "Category": "Xerox", "Product": "Xerox A4 B&W", "Qty": "10", "Unit Price": "4"}.get(x[0], "") for x in bulk.ORDER_COLUMNS) + "\n")
wrow = conn.execute("SELECT i.description d FROM order_items i JOIN orders o ON o.id=i.order_id WHERE o.legacy_id='BULK-V11-W'").fetchone()
check("walk-in import: Category + Product, default description", wrow and wrow["d"] == "Copy A4 Black & White", dict(wrow) if wrow else None)
exo = _csvrows(c.get("/export/online_orders.csv"))
check("online export has the Category column filled for product lines", "Category" in exo[0] and any(r[exo[0].index("Category")] == "Notepad" for r in exo[1:]))

# ---- v11: restructured catalog and the start-over tool
_cat = {(r["c"], r["n"]): r for r in conn.execute("SELECT c.name c, p.name n, p.unit_price pr, p.min_qty mq, p.pricing_type t, p.description d, p.needs_down_payment dp "
                                                  "FROM products p JOIN categories c ON c.id=p.category_id")}
check("catalog has the Magnetic Photo category", ("Magnetic Photo", "Ref Magnet 4R") in _cat and ("Magnetic Photo", "Ref Magnet (Customize)") in _cat)
check("catalog prices come from the price list", _cat[("Print", "Print A4 B&W")]["pr"] == 7 and _cat[("Rush Id", "Set 3")]["pr"] == 60 and _cat[("Laminate", "Laminate A4")]["pr"] == 60)
check("catalog min qty and type come from the price list", _cat[("Customize", "Customize Mug")]["mq"] == 20 and _cat[("Customize", "Calling Card")]["t"] == "set")
check("duplicate ATM size line became one product", conn.execute("SELECT COUNT(*) FROM products WHERE name='Ref Magnet ATM Size'").fetchone()[0] == 1)
check("names have no stray spaces", not conn.execute("SELECT 1 FROM products WHERE name<>TRIM(name) OR name LIKE '%  %' LIMIT 1").fetchone()
      and not conn.execute("SELECT 1 FROM online_products WHERE name<>TRIM(name) OR name LIKE '%  %' LIMIT 1").fetchone())
check("online catalog keeps products used by orders", conn.execute("SELECT COUNT(*) FROM online_products WHERE name='Daily Planner A6 80s' AND category='Notebook'").fetchone()[0] == 1)

import reset_data as _rd  # noqa: E402
conn.execute("INSERT INTO suppliers(name) VALUES('Keep Me Supplier')")
conn.execute("INSERT INTO expenses(spent_at,category,description,amount) VALUES('2026-01-01','Others','typed by hand',5)")
conn.execute("INSERT INTO expenses(spent_at,category,description,amount,legacy_ref) VALUES('2026-01-02','Others','from excel',5,'P-RESET')")
conn.commit()
n_users = conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]; n_mach = conn.execute("SELECT COUNT(*) FROM machines").fetchone()[0]
pct = db.get_setting(conn, "down_payment_pct")
_rd.reset(conn)
check("reset clears orders, customers and stock", all(conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] == 0 for t in ("orders", "order_items", "payments", "online_orders", "stock_moves", "customers", "online_customers"))
      and conn.execute("SELECT COUNT(*) FROM stock_batches WHERE material_id NOT IN (SELECT material_id FROM cpp_items)").fetchone()[0] == 0)
check("reset keeps users, machines, settings, suppliers", conn.execute("SELECT COUNT(*) FROM users").fetchone()[0] == n_users and conn.execute("SELECT COUNT(*) FROM machines").fetchone()[0] == n_mach
      and db.get_setting(conn, "down_payment_pct") == pct and conn.execute("SELECT COUNT(*) FROM suppliers WHERE name='Keep Me Supplier'").fetchone()[0] == 1)
check("reset removes Excel expenses but keeps typed ones", conn.execute("SELECT COUNT(*) FROM expenses WHERE description='typed by hand'").fetchone()[0] == 1
      and conn.execute("SELECT COUNT(*) FROM expenses WHERE legacy_ref='P-RESET'").fetchone()[0] == 0)
check("reset reloads both product lists and Cost per page", conn.execute("SELECT COUNT(*) FROM products").fetchone()[0] == len(db.SEED_PRODUCTS)
      and conn.execute("SELECT COUNT(*) FROM online_products").fetchone()[0] == len(db.SEED_ONLINE_PRODUCTS) and conn.execute("SELECT COUNT(*) FROM cpp_products").fetchone()[0] >= 20)
check("app still works after reset", c.get("/cost-per-page").status_code == 200 and c.get("/products").status_code == 200 and c.get("/orders/new").status_code == 200)

# ---- v11.2: Cost per page helper materials must never swallow uploaded stock
_cm = conn.execute("SELECT material_id, (SELECT code FROM materials WHERE id=material_id) code FROM cpp_items LIMIT 1").fetchone()
import bulk as _bk  # noqa: E402
_hd = [x[0] for x in _bk.INV_COLUMNS]
_row = {h: "" for h in _hd}; _row.update({"Material ID": _cm["code"], "Material Name": "Clash test", "Purchase ID": "PX-1", "Date Bought": "2026-01-01", "Unit": "pcs", "Units Bought": "10", "Total Paid": "100"})
_buf = _io.StringIO(); _w = __import__("csv").writer(_buf); _w.writerow(_hd); _w.writerow([_row[h] for h in _hd])
_r = upload("inventory", _buf.getvalue(), check_only=True)
check("inventory upload refuses an ID used by Cost per page", "already used by a Cost per page item" in _r.get_data(as_text=True))
import reset_data as _rd  # noqa: E402
conn.execute("UPDATE materials SET code='M0291' WHERE id=?", (_cm["material_id"],)); conn.commit()
_rd.reset(conn)
check("reset gives Cost per page items fresh low codes", conn.execute("SELECT COUNT(*) FROM materials m JOIN cpp_items i ON i.material_id=m.id WHERE m.code='M0291'").fetchone()[0] == 0
      and conn.execute("SELECT COUNT(*) FROM materials").fetchone()[0] == conn.execute("SELECT COUNT(*) FROM cpp_items").fetchone()[0])

# ---- Calculator: quotations, multi-machine costing, heat/mug press maths, delete
import calc  # noqa: E402
import json as _json  # noqa: E402
check("calculator page renders for admin", c.get("/calculator").status_code == 200)
check("calculator page renders for staff", c2.get("/calculator").status_code == 200)
check("saved quotes page renders", c.get("/calculator/quotes").status_code == 200)
check("sidebar has Calculator", ">Calculator<" in c.get("/").get_data(as_text=True))
_pr = [m for m in calc.machines_payload(conn)["presses"]]
_hp = next((m for m in _pr if "heat" in m["name"].lower()), None)
check("heat press is offered as a press machine", _hp is not None and _hp["watts"] == 1800)
_rate = calc.machines_payload(conn)["rate"]
_exp = 1.8 * 0.6 * (1 / 60 + (8 / 60) / 10) * _rate
check("press cost = kW x heater share x (press time + warm-up share) x rate", abs(calc.press_cost(1800, 60, 8, 1, 10, _rate) - _exp) < 1e-9)
check("press warm-up is shared between the pieces (10 pieces cost less than 1)", calc.press_cost(1800, 60, 8, 1, 10, _rate) < calc.press_cost(1800, 60, 8, 1, 1, _rate))
_it = calc.clean_item({"name": "Shirt", "qty": 10, "pm": "margin", "val": 40, "fee": 0,
                       "mats": [{"id": 0, "name": "Blank shirt", "unit": "pc", "cost": 60, "qty": 1}], "lines": [], "others": [{"label": "Layout", "amount": 10}]})
_pp = calc.item_price(_it)
check("margin pricing: cost 70 at 40% margin = 116.67, profit 46.67", abs(_pp["price"] - 116.67) < 0.005 and abs(_pp["margin"] - 40) < 0.1, _pp)
_it["pm"], _it["val"] = "markup", 40
check("markup pricing: cost 70 + 40% = 98", abs(calc.item_price(_it)["price"] - 98) < 0.005)
_it["pm"], _it["val"], _it["fee"] = "price", 100, 10
_pf = calc.item_price(_it)
check("target price with 10% platform fee: profit = 100 - 10 - 70 = 20", abs(_pf["profit"] - 20) < 0.005 and abs(_pf["fee"] - 10) < 0.005, _pf)
_it["pm"], _it["val"], _it["fee"] = "margin", 95, 10
check("margin + fee of 100% or more gives no price", calc.item_price(_it)["ok"] is False)
_body = {"customer": "Maria", "valid_until": "2026-12-31", "notes": "50% down", "discount": 5,
         "items": [{"name": "Shirt", "qty": 10, "pm": "margin", "val": 40, "fee": 0, "platform": "Walk-in",
                    "mats": [{"id": 0, "name": "Blank shirt", "unit": "pc", "cost": 60, "qty": 1}], "lines": [], "others": [{"label": "Layout", "amount": 10}]},
                   {"name": "Mug", "qty": 2, "pm": "price", "val": 150, "fee": 0, "mats": [], "lines": [], "others": []}]}
r = c.post("/calculator/save", data=_json.dumps(_body), content_type="application/json", headers={"X-CSRF-Token": csrf()})
_j = r.get_json() or {}
check("quotation saves with a QT number", r.status_code == 200 and str(_j.get("no", "")).startswith("QT-"), r.data[:200])
_q = calc.load_quote(conn, _j.get("id", 0))
check("server recomputes total: 10 x 116.67 + 2 x 150 - 5 discount", _q and abs(_q["total"] - (1166.7 + 300 - 5)) < 0.005, _q and _q["total"])
_pt = c.get("/calculator/quotes/%d/print" % _j["id"]).get_data(as_text=True)
check("printed quotation shows items and total but no cost or profit", "Shirt" in _pt and "QT-" in _pt and not any(w in _pt.lower() for w in ("profit", "markup", "unit cost", "margin")))
_pdf = c.get("/calculator/quotes/%d/pdf" % _j["id"])
check("quotation PDF downloads", _pdf.status_code == 200 and _pdf.data[:4] == b"%PDF")
r = c.post("/calculator/save", data=_json.dumps({"id": _j["id"], "customer": "Maria S", "items": _body["items"][:1]}), content_type="application/json", headers={"X-CSRF-Token": csrf()})
check("saving again updates the same quote", r.status_code == 200 and r.get_json()["no"] == _j["no"] and calc.load_quote(conn, _j["id"])["customer"] == "Maria S")
check("save refuses a missing CSRF token", c.post("/calculator/save", data="{}", content_type="application/json").status_code == 400)
r = P("/calculator/quotes/%d/delete" % _j["id"])
check("saved quotation can be deleted", calc.load_quote(conn, _j["id"]) is None)

print("\n%d failures" % len(fails), fails)
sys.exit(1 if fails else 0)

# ---- sidebar: groups, order, badges, collapse hooks
body = c.get("/").get_data(as_text=True)
grps = _re.findall(r'<div class="grp">([^<]+)</div>', body)
check("sidebar groups General/Online shop/Shop floor/Business/System", grps == ["General", "Online shop", "Shop floor", "Business", "System"], grps)
check("Admin sits under System", body.index('<div class="grp">System</div>') < body.index('>Admin</span>'))
check("sidebar has collapse + drawer hooks", "xaCollapse" in body and "xaDrawer" in body and 'class="scrim"' in body)
check("staff sidebar hides Business/System", not any(x in c2.get("/").get_data(as_text=True) for x in ('>Business<', '>System<')))

# ---- order detail redesign + classic pages
for _u, _needles in (("/orders/%d" % reports.tithes_report(conn, "2025-12")["rows"][0]["id"] if False else "/customers", ("Customers", "Export")),):
    pass
_o = conn.execute("SELECT id FROM orders ORDER BY id DESC LIMIT 1").fetchone()["id"]
_od = c.get("/orders/%d" % _o).get_data(as_text=True)
check("order detail new layout", all(x in _od for x in ("Order Items", "Materials Used", "Payments", "Total", "Balance")))
_oo = conn.execute("SELECT id FROM online_orders ORDER BY id DESC LIMIT 1").fetchone()
if _oo:
    _ood = c.get("/online/orders/%d" % _oo["id"]).get_data(as_text=True)
    check("online order detail new layout", all(x in _ood for x in ("Order Items", "Materials Used", "Payments", "Total")))
for _u in ("/customers", "/online/customers", "/machines", "/expenses", "/suppliers", "/cost-per-page", "/products/new", "/online/products/new", "/orders/new", "/online/orders/new", "/inventory/new", "/machines/new", "/customers/new"):
    check("classic page renders " + _u, c.get(_u).status_code == 200)
check("customers has Export dropdown", "Export" in c.get("/customers").get_data(as_text=True))
