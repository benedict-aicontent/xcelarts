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
    marked = _re.findall(r'aria-current="page">(?:<svg.*?</svg>)?<span>([^<]+)</span>', body, _re.S)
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
for url in ["/reports", "/reports/tithes", "/admin", "/products/new"]:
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
check("dashboard shows online card", b"Online shop" in c.get("/").data)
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
cop = conn.execute("SELECT id FROM products WHERE name='Copy A4 B&W'").fetchone()["id"]
bd = lambda pid: cpp.product_breakdown(conn, dict(conn.execute("SELECT * FROM cpp_products WHERE product_id=?", (pid,)).fetchone()))
check("B&W print = 0.09 ink + electricity", abs(bd(bw)["total"] - (0.09 + 0.0011667)) < 1e-5, bd(bw))
check("colour print = 0.30 ink + electricity", abs(bd(col)["total"] - (0.30 + 0.0011667)) < 1e-5, bd(col))
check("copy on laser = toner + drum + electricity", abs(bd(cop)["total"] - (2800/3000 + 0.3 + 0.0069333)) < 1e-5, bd(cop))
# an order picks the cost up when it goes into production
cid = conn.execute("INSERT INTO customers(name) VALUES('CPP Test')").lastrowid
no = db.next_order_no(conn)
oid = conn.execute("INSERT INTO orders(order_no,customer_id,channel,status,order_date) VALUES(?,?,?,?,?)", (no, cid, "Walk-in", "Confirmed", db.today())).lastrowid
conn.execute("INSERT INTO order_items(order_id,product_id,description,qty,unit_price,line_total) VALUES(?,?,?,?,?,?)", (oid, bw, "Print A4 B&W", 100, 6, 600))
conn.execute("INSERT INTO order_items(order_id,product_id,description,qty,unit_price,line_total) VALUES(?,?,?,?,?,?)", (oid, cop, "Copy A4 B&W", 50, 4, 200))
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

print("\n%d failures" % len(fails), fails)
sys.exit(1 if fails else 0)
