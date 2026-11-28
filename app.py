"""XcelArts Printing Services - local order, sales and report manager (Flask + SQLite).

Run on one "server" PC; other computers open http://<server-ip>:8000 in a browser.
"""
import datetime
import functools
import os
import secrets
import socket
import shutil
import tempfile
import threading
import time

from flask import (Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import db
import docs
import importer
import bulk
import export
import inventory
import cpp
import calc
import dashboard as dash
import maintenance
import online
import reports
import theme

# The user's own arrangement (Products page), used by both the Products list and the order-form dropdown.
PRODUCT_ORDER = ("ORDER BY c.sort_order, c.name COLLATE NOCASE, p.sort_order, p.name COLLATE NOCASE")


def create_app(data_dir=None, start_background=False):
    if data_dir:
        db.DATA_DIR = data_dir
        db.DB_PATH = os.path.join(data_dir, "xcelarts.db")
    os.makedirs(db.DATA_DIR, exist_ok=True)
    app = Flask(__name__)
    key_file = os.path.join(db.DATA_DIR, "secret.key")
    if not os.path.exists(key_file):
        with open(key_file, "w") as f:
            f.write(secrets.token_hex(32))
    app.secret_key = open(key_file).read().strip()
    app.config["MAX_CONTENT_LENGTH"] = 50 * 1024 * 1024
    # Own cookie name: browsers share cookies across ports on localhost, so another Flask app running on this
    # computer (cookie name "session") would otherwise overwrite ours and break logins.
    app.config["SESSION_COOKIE_NAME"] = "xcelarts_session"
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.permanent_session_lifetime = datetime.timedelta(hours=12)

    boot = db.connect()
    db.init_db(boot)
    cpp.seed_machines(boot)      # first start after the cost-per-page update: add the owner's machines (once)
    cpp.sync(boot)
    boot.commit()
    boot.close()

    # ------------------------------------------------------------ plumbing
    def get_db():
        if "db" not in g:
            g.db = db.connect()
        return g.db

    @app.teardown_appcontext
    def close_db(_):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    def csrf_token():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        return session["csrf"]

    @app.before_request
    def guard():
        g.user = None
        if session.get("uid"):
            g.user = get_db().execute("SELECT * FROM users WHERE id=? AND active=1", (session["uid"],)).fetchone()
            if g.user is None:
                session.clear()
        # The login form is exempt: a stale or foreign cookie must never be able to lock someone out of logging in.
        if request.method == "POST" and request.endpoint != "login":
            sent = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
            if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
                abort(400, "Session expired - please go back, refresh the page and try again.")
        if request.endpoint in ("static", "login", "app_css") or request.endpoint is None:
            return None
        if g.user is None:
            return redirect(url_for("login", next=request.full_path if request.method == "GET" else None))
        if g.user["must_change"] and request.endpoint not in ("change_password", "logout"):
            return redirect(url_for("change_password"))

    def admin_required(fn):
        @functools.wraps(fn)
        def wrapper(*a, **kw):
            if not g.user or g.user["role"] != "admin":
                abort(403)
            return fn(*a, **kw)
        return wrapper

    _nav_cache = {"t": 0, "v": {}}

    def nav_counts():
        """Sidebar badges: open orders, online orders needing work, stock alerts, machines due. Cached for 20 seconds."""
        import time
        if time.time() - _nav_cache["t"] < 20 and _nav_cache["v"]:
            return _nav_cache["v"]
        conn = get_db()
        one = lambda s: conn.execute(s).fetchone()[0]
        try:
            v = {"orders": one("SELECT COUNT(*) FROM orders WHERE status IN ('Confirmed','In Production','Ready')"),
                 "online": one("SELECT COUNT(*) FROM online_orders WHERE status IN ('Confirmed','In Production','Ready')"),
                 "stock": len(inventory.overview(conn, "low")) + inventory.negative_count(conn),
                 "maint": len(maintenance.due_list(conn))}
        except Exception:
            v = {"orders": 0, "online": 0, "stock": 0, "maint": 0}
        _nav_cache.update(t=time.time(), v=v)
        return v

    @app.context_processor
    def inject():
        biz = get_db().execute("SELECT value FROM settings WHERE key='business_name'").fetchone()
        return {"nav": nav_counts() if g.get("user") else {}, "csrf_token": csrf_token, "user": g.get("user"), "STATUSES": db.STATUSES,
                "PAY_METHODS": db.PAY_METHODS, "STOCKOUT_REASONS": db.STOCKOUT_REASONS, "INPUT_METHODS": db.INPUT_METHODS,
                "CHANNELS": db.CHANNELS, "business_name": biz["value"] if biz else "XcelArts",
                "css_ver": _css_version()}

    @app.template_global("export_url")
    def export_url(kind, ext, **extra):
        """Link to the export of a list page, keeping the filters currently applied (not the page number)."""
        args = {k: v for k, v in request.args.items() if k != "page" and v != ""}
        args.update(extra)
        return url_for("export_data", kind=kind, ext=ext, **args)

    @app.template_filter("money")
    def money(v):
        return "{:,.2f}".format(v or 0)

    @app.errorhandler(403)
    def forbidden(e):
        return render_template("error.html", code=403, msg="Admin access required."), 403

    @app.errorhandler(400)
    def bad(e):
        return render_template("error.html", code=400, msg=getattr(e, "description", "Bad request")), 400

    @app.errorhandler(404)
    def missing(e):
        return render_template("error.html", code=404, msg="Not found."), 404

    def fnum(v, default=0.0):
        try:
            return float(str(v).replace(",", "").strip())
        except (TypeError, ValueError):
            return default

    # ------------------------------------------------------------ cost per page (Print and Xerox)
    def _month_ok(v):
        return bool(v) and len(v) == 7 and v[4] == "-" and v[:4].isdigit() and v[5:].isdigit() and 1 <= int(v[5:]) <= 12

    @app.route("/cost-per-page")
    @admin_required
    def cost_per_page():
        conn = get_db()
        cpp.sync(conn)
        conn.commit()
        st = cpp.settings(conn)
        machines = []
        for m in conn.execute("SELECT m.*, cm.enabled cm_on, cm.watts_printing, cm.watts_ready, cm.watts_sleep, cm.ppm, cm.warmup_sec, "
                              "cm.elec_override FROM machines m JOIN cpp_machines cm ON cm.machine_id=m.id WHERE m.active=1 ORDER BY m.id"):
            cmd = {"elec_override": m["elec_override"], "watts_printing": m["watts_printing"], "ppm": m["ppm"], "warmup_sec": m["warmup_sec"]}
            sup = []
            for sp in conn.execute("SELECT * FROM cpp_supplies WHERE machine_id=? ORDER BY id", (m["id"],)):
                d = dict(sp)
                d.update(label=cpp.PART_LABEL[sp["kind"]], per_page=cpp.supply_per_page(d), hint=cpp.suggest_pages(conn, m["id"], sp["kind"]))
                sup.append(d)
            machines.append(dict(m, elec=cpp.elec_per_page(cmd, st), supplies=sup, laser=cpp.PRINTER_KINDS[m["kind"]] == "laser"))
        prods = []
        for r in conn.execute("SELECT cp.*, p.name, p.unit_price, c.name category FROM cpp_products cp JOIN products p ON p.id=cp.product_id "
                              "JOIN categories c ON c.id=p.category_id WHERE p.active=1 ORDER BY c.name, p.sort_order, p.name"):
            d = dict(r, kind="w", key="p%d" % r["product_id"])
            d["bd"] = cpp.product_breakdown(conn, d, st)
            prods.append(d)
        for r in conn.execute("SELECT cp.*, p.name, p.unit_price, p.category FROM cpp_online_products cp JOIN online_products p ON p.id=cp.product_id "
                              "WHERE p.active=1 ORDER BY p.sort_order, p.id"):
            d = dict(r, kind="o", key="o%d" % r["product_id"])
            d["bd"] = cpp.product_breakdown(conn, d, st)
            prods.append(d)
        others = [dict(r, kind="w") for r in conn.execute(
            "SELECT p.id, p.name, c.name category FROM products p JOIN categories c ON c.id=p.category_id WHERE p.active=1 "
            "AND p.id NOT IN (SELECT product_id FROM cpp_products) AND p.pricing_type<>'custom' ORDER BY c.name, p.name")]
        others += [dict(r, kind="o") for r in conn.execute(
            "SELECT id, name, category FROM online_products WHERE active=1 AND id NOT IN (SELECT product_id FROM cpp_online_products) "
            "AND pricing_type<>'custom' ORDER BY category, name")]
        month = request.args.get("month", "")
        month = month if _month_ok(month) else db.today()[:7]
        y, mo = int(month[:4]), int(month[5:])
        nxt = "%04d-%02d-01" % (y + (mo == 12), mo % 12 + 1)
        ch = cpp.charged(conn, month + "-01", nxt)
        exp = {r["category"]: r["a"] for r in conn.execute("SELECT category, SUM(amount) a FROM expenses WHERE substr(spent_at,1,7)=? GROUP BY category", (month,))}
        trend = []
        for k in range(5, -1, -1):
            yy, mm = y, mo - k
            while mm < 1:
                yy, mm = yy - 1, mm + 12
            a = "%04d-%02d-01" % (yy, mm)
            b = "%04d-%02d-01" % (yy + (mm == 12), mm % 12 + 1)
            c = cpp.charged(conn, a, b)
            trend.append(("%04d-%02d" % (yy, mm), c["ink"], c["drum"], c["elec"]))
        return render_template("cost_per_page.html", st=st, machines=machines, prods=prods, others=others, month=month,
                               mrows=cpp.monthly(conn, month), ch=ch, exp_ink=exp.get("Ink & Supplies", 0), exp_elec=exp.get("Electricity", 0),
                               trend=trend, coverage=cpp.COVERAGE, mach_opts=[(m["id"], m["name"], m["kind"]) for m in machines])

    def _f(name, default=None, lo=0):
        v = request.form.get(name, "").strip()
        return max(fnum(v), lo) if v != "" else default

    @app.route("/cost-per-page/save", methods=["POST"])
    @admin_required
    def cost_per_page_save():
        conn, F = get_db(), request.form
        for key, form, lo in (("cpp_rate", "rate", 0), ("cpp_job_pages", "jobp", 1), ("cpp_cov_text", "cov_text", 0),
                              ("cpp_cov_graphics", "cov_graphics", 0), ("cpp_cov_photo", "cov_photo", 0)):
            v = _f(form, None, lo)
            if v is not None:
                db.set_setting(conn, key, v)
        for m in conn.execute("SELECT machine_id FROM cpp_machines").fetchall():
            i = m["machine_id"]
            conn.execute("UPDATE cpp_machines SET enabled=?, watts_printing=?, watts_ready=?, watts_sleep=?, ppm=?, warmup_sec=?, elec_override=? "
                         "WHERE machine_id=?", (1 if F.get("m%d_on" % i) else 0, _f("m%d_w" % i), _f("m%d_wr" % i), _f("m%d_ws" % i),
                                                _f("m%d_ppm" % i), _f("m%d_warm" % i, 0), _f("m%d_eo" % i), i))
        for s_ in conn.execute("SELECT id FROM cpp_supplies").fetchall():
            i = s_["id"]
            conn.execute("UPDATE cpp_supplies SET enabled=?, cost=?, pages=?, override=? WHERE id=?",
                         (1 if F.get("s%d_on" % i) else 0, _f("s%d_cost" % i, 0), _f("s%d_pages" % i, 0), _f("s%d_ov" % i), i))
        for table, pre in (("cpp_products", "p"), ("cpp_online_products", "o")):
            for p in conn.execute("SELECT product_id FROM " + table).fetchall():
                i = p["product_id"]
                k = "%s%d" % (pre, i)
                if (k + "_m") not in F:
                    continue  # this product was not on the page (e.g. added while the page was open)
                mid = F.get(k + "_m", "")
                conn.execute("UPDATE %s SET enabled=?, machine_id=?, mode=?, coverage=?, pages_per_unit=? WHERE product_id=?" % table,
                             (1 if F.get(k + "_on") else 0, int(mid) if mid.isdigit() else None,
                              "color" if F.get(k + "_mode") == "color" else "bw",
                              F.get(k + "_cov") if F.get(k + "_cov") in ("text", "graphics", "photo") else "graphics",
                              _f(k + "_ppu", 1, 0.0001) or 1, i))
        cpp.apply(conn)
        db.audit(conn, g.user["id"], "cost_per_page_saved", "")
        conn.commit()
        flash("Cost per page saved. New Print and Xerox orders will use these rates (existing orders keep their cost).", "ok")
        return redirect(url_for("cost_per_page"))

    @app.route("/cost-per-page/add-product", methods=["POST"])
    @admin_required
    def cost_per_page_add_product():
        conn = get_db()
        kind, _, pid = request.form.get("product_id", "").partition(":")
        if not pid:                      # old form value: a plain walk-in product id
            kind, pid = "w", kind
        table, prod = ("cpp_online_products", "online_products") if kind == "o" else ("cpp_products", "products")
        if pid.isdigit() and conn.execute("SELECT 1 FROM %s WHERE id=?" % prod, (pid,)).fetchone():
            first = conn.execute("SELECT machine_id FROM cpp_machines ORDER BY machine_id LIMIT 1").fetchone()
            conn.execute("INSERT OR IGNORE INTO %s(product_id,enabled,machine_id) VALUES(?,1,?)" % table, (int(pid), first["machine_id"] if first else None))
            conn.execute("DELETE FROM cpp_skip WHERE kind=? AND product_id=?", ("o" if kind == "o" else "w", int(pid)))
            cpp.apply(conn)
            conn.commit()
            flash("Product added. Choose its machine and mode, then save.", "ok")
        return redirect(url_for("cost_per_page"))

    @app.route("/cost-per-page/delete-product", methods=["POST"])
    @admin_required
    def cost_per_page_delete_product():
        """Take a product out of Cost per page. The product stays; it just stops being charged ink / electricity,
        and the automatic sync will not add it back (add it again from the form below if you change your mind)."""
        conn = get_db()
        kind, _, pid = request.form.get("del", "").partition(":")
        if kind in ("w", "o") and pid.isdigit():
            table = "cpp_online_products" if kind == "o" else "cpp_products"
            conn.execute("DELETE FROM %s WHERE product_id=?" % table, (int(pid),))
            conn.execute("INSERT OR IGNORE INTO cpp_skip(kind,product_id) VALUES(?,?)", (kind, int(pid)))
            cpp.apply(conn)       # removes its managed ink / electricity lines from the recipe
            db.audit(conn, g.user["id"], "cpp_product_removed", "%s:%s" % (kind, pid))
            conn.commit()
            flash("Removed from Cost per page. New orders of that product will no longer be charged ink and electricity.", "ok")
        return redirect(url_for("cost_per_page"))

    online.register(app, get_db, admin_required, fnum, lambda v: "{:,.2f}".format(v or 0))
    calc.register(app, get_db, fnum, lambda v: "{:,.2f}".format(v or 0))

    # ------------------------------------------------------------ auth
    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            u = get_db().execute("SELECT * FROM users WHERE username=? AND active=1",
                                 (request.form.get("username", "").strip().lower(),)).fetchone()
            if u and check_password_hash(u["password_hash"], request.form.get("password", "")):
                session.clear()
                session.permanent = True
                session["uid"] = u["id"]
                nxt = request.args.get("next") or ""
                return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("dashboard"))
            flash("Wrong username or password.", "error")
        return render_template("login.html")

    @app.route("/logout", methods=["POST"])
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.route("/account/password", methods=["GET", "POST"])
    def change_password():
        if request.method == "POST":
            conn = get_db()
            new = request.form.get("new", "")
            if not check_password_hash(g.user["password_hash"], request.form.get("current", "")):
                flash("Current password is wrong.", "error")
            elif len(new) < 6 or new != request.form.get("confirm", ""):
                flash("New password must be at least 6 characters and match the confirmation.", "error")
            elif new == "admin":
                flash("Please choose a different password.", "error")
            else:
                conn.execute("UPDATE users SET password_hash=?, must_change=0 WHERE id=?",
                             (generate_password_hash(new), g.user["id"]))
                db.audit(conn, g.user["id"], "password_changed")
                conn.commit()
                flash("Password updated.", "ok")
                return redirect(url_for("dashboard"))
        return render_template("password.html")

    # ------------------------------------------------------------ dashboard
    @app.route("/")
    def dashboard():
        conn, t = get_db(), db.today()
        pct = float(db.get_setting(conn, "down_payment_pct", "50"))
        key, start, end = dash.resolve_range(request.args, t)
        return render_template("dashboard.html", k=dash.kpis(conn, t), ch=dash.channel_series(conn, start, end),
                               ranges=dash.RANGES, rkey=key, rfrom=start.isoformat(), rto=end.isoformat(),
                               ac=dash.action_center(conn, t, pct, g.user["role"] == "admin"),
                               recent=dash.recent_orders(conn), today=datetime.date.fromisoformat(t))

    # ------------------------------------------------------------ customers
    @app.route("/customers")
    def customers():
        q = request.args.get("q", "").strip()
        sql = ("SELECT cu.*, COUNT(o.id) orders, COALESCE(SUM(CASE WHEN " + db.VALID.replace("status", "o.status")
               + " THEN o.total-o.amount_paid ELSE 0 END),0) balance FROM customers cu "
               "LEFT JOIN orders o ON o.customer_id=cu.id WHERE cu.is_walkin=0")
        args = []
        if q:
            sql += " AND (cu.name LIKE ? OR cu.phone LIKE ?)"
            args = ["%" + q + "%"] * 2
        sql += " GROUP BY cu.id ORDER BY cu.name COLLATE NOCASE LIMIT 300"
        return render_template("customers.html", rows=get_db().execute(sql, args).fetchall(), q=q)

    @app.route("/customers/new", methods=["GET", "POST"])
    @app.route("/customers/<int:cid>/edit", methods=["GET", "POST"])
    def customer_form(cid=None):
        conn = get_db()
        row = conn.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone() if cid else None
        if cid and not row:
            abort(404)
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            if not name:
                flash("Name is required.", "error")
            else:
                vals = (name, request.form.get("phone", "").strip(), request.form.get("address", "").strip(),
                        request.form.get("notes", "").strip())
                if cid:
                    conn.execute("UPDATE customers SET name=?, phone=?, address=?, notes=? WHERE id=?", vals + (cid,))
                else:
                    cid = conn.execute("INSERT INTO customers(name,phone,address,notes) VALUES(?,?,?,?)", vals).lastrowid
                conn.commit()
                flash("Customer saved.", "ok")
                return redirect(url_for("customer_detail", cid=cid))
        return render_template("customer_form.html", c=row)

    @app.route("/customers/<int:cid>")
    def customer_detail(cid):
        conn = get_db()
        c = conn.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone() or abort(404)
        orders = conn.execute("SELECT * FROM orders WHERE customer_id=? ORDER BY order_date DESC, id DESC LIMIT 200",
                              (cid,)).fetchall()
        bal = sum(o["total"] - o["amount_paid"] for o in orders if o["status"] not in ("Quotation", "Cancelled"))
        return render_template("customer_detail.html", c=c, orders=orders, balance=bal)

    # ------------------------------------------------------------ products
    @app.route("/products")
    def products():
        rows = get_db().execute("SELECT p.*, c.name category FROM products p JOIN categories c ON c.id=p.category_id "
                                + PRODUCT_ORDER).fetchall()
        groups = {}
        for r in rows:
            groups.setdefault(r["category_id"], {"id": r["category_id"], "name": r["category"], "items": []})["items"].append(r)
        return render_template("products.html", groups=list(groups.values()))

    @app.route("/products/reorder", methods=["POST"])
    @admin_required
    def products_reorder():
        """Save a new category order and, per category, a new product order (sent by the drag-and-drop page)."""
        data = request.get_json(silent=True) or {}
        conn = get_db()
        try:
            cats = [int(x) for x in data.get("categories", [])]
            prods = {int(k): [int(x) for x in v] for k, v in (data.get("products") or {}).items()}
        except (TypeError, ValueError):
            abort(400, "Bad order data.")
        for i, cid in enumerate(cats, 1):
            conn.execute("UPDATE categories SET sort_order=? WHERE id=?", (i, cid))
        for cid, pids in prods.items():
            for j, pid in enumerate(pids, 1):
                conn.execute("UPDATE products SET sort_order=? WHERE id=? AND category_id=?", (j, pid, cid))
        db.audit(conn, g.user["id"], "products_reordered")
        conn.commit()
        return {"ok": True}

    @app.route("/products/new", methods=["GET", "POST"])
    @app.route("/products/<int:pid>/edit", methods=["GET", "POST"])
    @admin_required
    def product_form(pid=None):
        conn = get_db()
        row = conn.execute("SELECT p.*, c.name category FROM products p JOIN categories c ON c.id=p.category_id "
                           "WHERE p.id=?", (pid,)).fetchone() if pid else None
        if pid and not row:
            abort(404)
        if request.method == "POST":
            name, cat = request.form.get("name", "").strip(), request.form.get("category", "").strip()
            ptype = request.form.get("pricing_type", "fixed")
            if not name or not cat or ptype not in db.PRICING_TYPES:
                flash("Name, category and a valid pricing type are required.", "error")
            else:
                vals = (db.get_category(conn, cat), name, ptype, fnum(request.form.get("unit_price")),
                        max(int(fnum(request.form.get("min_qty"), 1)), 1), request.form.get("notes", "").strip(),
                        1 if request.form.get("active") else 0)
                descr = request.form.get("description", "").strip()
                dpflag = 1 if request.form.get("needs_dp") else 0
                if pid:
                    conn.execute("UPDATE products SET category_id=?, name=?, pricing_type=?, unit_price=?, min_qty=?, "
                                 "notes=?, active=?, needs_down_payment=?, description=? WHERE id=?", vals + (dpflag, descr, pid))
                    if row["category_id"] != vals[0]:  # moved to another category: list it last there
                        conn.execute("UPDATE products SET sort_order=(SELECT COALESCE(MAX(sort_order),0)+1 FROM products "
                                     "WHERE category_id=? AND id<>?) WHERE id=?", (vals[0], pid, pid))
                else:
                    pid = db.add_product(conn, *vals)
                    conn.execute("UPDATE products SET needs_down_payment=?, description=? WHERE id=?", (dpflag, descr, pid))
                conn.execute("DELETE FROM product_materials WHERE product_id=? AND material_id NOT IN "
                             "(SELECT material_id FROM cpp_recipe WHERE product_id=?)", (pid, pid))
                seen = set()
                for mname, mqty in zip(request.form.getlist("recipe_material"), request.form.getlist("recipe_qty")):
                    m, _err = db.find_material(conn, mname, active_only=False)
                    if m and m["id"] not in seen and fnum(mqty) > 0:
                        seen.add(m["id"])
                        conn.execute("INSERT INTO product_materials(product_id,material_id,qty_per_unit) VALUES(?,?,?)",
                                     (pid, m["id"], fnum(mqty)))
                cpp.sync(conn)       # a new Print/Xerox product joins Cost per page automatically
                db.audit(conn, g.user["id"], "product_saved", name)
                conn.commit()
                flash("Product saved.", "ok")
                return redirect(url_for("products"))
        cats = [r["name"] for r in conn.execute("SELECT name FROM categories ORDER BY name")]
        recipe = conn.execute("SELECT m.code, m.name, m.unit, pm.qty_per_unit FROM product_materials pm JOIN materials m ON m.id=pm.material_id "
                              "WHERE pm.product_id=? AND pm.material_id NOT IN (SELECT material_id FROM cpp_recipe WHERE product_id=?) "
                              "ORDER BY m.name", (pid, pid)).fetchall() if pid else []
        cppinfo = conn.execute("SELECT * FROM cpp_products WHERE product_id=?", (pid,)).fetchone() if pid else None
        cppbd = cpp.product_breakdown(conn, dict(cppinfo)) if cppinfo else None
        mats = [db.material_label(r["code"], r["name"]) for r in conn.execute("SELECT code, name FROM materials WHERE active=1 AND id NOT IN (SELECT material_id FROM cpp_items) ORDER BY name COLLATE NOCASE, code")]
        return render_template("product_form.html", p=row, cats=cats, ptypes=db.PRICING_TYPES, recipe=recipe, mats=mats,
                               cppinfo=cppinfo, cppbd=cppbd, pct=float(db.get_setting(conn, "down_payment_pct", "50")), online=False)

    # ------------------------------------------------------------ orders
    def order_filter(f):
        """WHERE parts for the Orders list (also used by the export so both show the same rows)."""
        where, args = ["1=1"], []
        if f["q"]:
            where.append("(o.order_no LIKE ? OR o.legacy_id LIKE ? OR cu.name LIKE ? OR EXISTS(SELECT 1 FROM order_items oi "
                         "WHERE oi.order_id=o.id AND oi.description LIKE ?))")
            args += ["%" + f["q"] + "%"] * 4
        if f["status"] in db.STATUSES:
            where.append("o.status=?")
            args.append(f["status"])
        if f["channel"] in db.CHANNELS:
            where.append("o.channel=?")
            args.append(f["channel"])
        if f["frm"]:
            where.append("o.order_date>=?")
            args.append(f["frm"])
        if f["to"]:
            where.append("o.order_date<=?")
            args.append(f["to"])
        if f["unpaid"]:
            where.append("o.total-o.amount_paid>0.009 AND o." + db.VALID)
        if f["costpending"]:
            where.append("o.cost_pending=1 AND o." + db.VALID)
        if f.get("valid"):          # coming from Sales by category: same orders as the Reports page
            where.append("o." + db.VALID)
        if f.get("product") not in (None, ""):
            if f["product"] == "0":
                where.append("EXISTS(SELECT 1 FROM order_items oi WHERE oi.order_id=o.id AND oi.product_id IS NULL)")
            elif f["product"].isdigit():
                where.append("EXISTS(SELECT 1 FROM order_items oi WHERE oi.order_id=o.id AND oi.product_id=?)")
                args.append(int(f["product"]))
        if f.get("category"):
            if f["category"] == reports.UNCAT:
                where.append("EXISTS(SELECT 1 FROM order_items oi WHERE oi.order_id=o.id AND oi.product_id IS NULL)")
            else:
                where.append("EXISTS(SELECT 1 FROM order_items oi JOIN products p ON p.id=oi.product_id JOIN categories c ON c.id=p.category_id "
                             "WHERE oi.order_id=o.id AND c.name=?)")
                args.append(f["category"])
        return where, args

    @app.route("/orders")
    def orders():
        conn = get_db()
        f = {k: request.args.get(k, "").strip() for k in ("q", "status", "channel", "frm", "to")}
        f["unpaid"] = request.args.get("unpaid", "")
        f["costpending"] = request.args.get("costpending", "") if g.user["role"] == "admin" else ""
        for k in ("product", "category", "valid"):
            f[k] = request.args.get(k, "").strip()
        where, args = order_filter(f)
        page = max(int(fnum(request.args.get("page"), 1)), 1)
        base = " FROM orders o JOIN customers cu ON cu.id=o.customer_id LEFT JOIN users u ON u.id=o.staff_id WHERE " \
               + " AND ".join(where)
        total = conn.execute("SELECT COUNT(*) n" + base, args).fetchone()["n"]
        rows = conn.execute("SELECT o.*, cu.name customer, u.name staff" + base +
                            " ORDER BY o.order_date DESC, o.id DESC LIMIT 100 OFFSET ?", args + [(page - 1) * 100]).fetchall()
        v = db.VALID
        st = conn.execute(
            "SELECT COALESCE(SUM(o." + v + "),0) sold_n, COALESCE(SUM(CASE WHEN o." + v + " THEN o.total END),0) sales, "
            "COALESCE(SUM(o.status='Released'),0) rel_n, COALESCE(SUM(CASE WHEN o.status='Released' THEN o.total END),0) rel_amt, "
            "COALESCE(SUM(o." + v + " AND o.total-o.amount_paid>0.009),0) unpaid_n, "
            "COALESCE(SUM(CASE WHEN o." + v + " AND o.total-o.amount_paid>0.009 THEN o.total-o.amount_paid END),0) unpaid_amt, "
            "COALESCE(SUM(o.cost_pending=1 AND o." + v + "),0) cost_n" + base, args).fetchone()
        return render_template("orders.html", rows=rows, f=f, page=page, total=total, st=st)

    def product_catalog(conn):
        return [dict(r) for r in conn.execute(
            "SELECT p.id, p.name, p.unit_price price, p.min_qty, c.name category, p.pricing_type, p.needs_down_payment dp, COALESCE(p.description,'') descr FROM products p "
            "JOIN categories c ON c.id=p.category_id WHERE p.active=1 " + PRODUCT_ORDER)]

    def parse_items(form):
        items = []
        pids, descs = form.getlist("item_product"), form.getlist("item_desc")
        qtys, prices = form.getlist("item_qty"), form.getlist("item_price")
        for i in range(len(qtys)):
            qty, price = fnum(qtys[i], 0), fnum(prices[i] if i < len(prices) else 0, 0)
            desc = (descs[i] if i < len(descs) else "").strip()
            pid = int(pids[i]) if i < len(pids) and pids[i].isdigit() else None
            if qty <= 0 and price == 0 and not desc and pid is None:
                continue
            items.append({"product_id": pid, "description": desc, "qty": qty, "price": price})
        return items

    def walkin_customer(conn):
        r = conn.execute("SELECT id FROM customers WHERE is_walkin=1 AND name='Walk-in'").fetchone()
        return r["id"] if r else conn.execute("INSERT INTO customers(name,is_walkin) VALUES('Walk-in',1)").lastrowid

    @app.route("/orders/new", methods=["GET", "POST"])
    @app.route("/orders/<int:oid>/edit", methods=["GET", "POST"])
    def order_form(oid=None):
        conn, admin = get_db(), g.user["role"] == "admin"
        order = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone() if oid else None
        if oid and not order:
            abort(404)
        if order and (order["status"] in ("Cancelled", "Released") or
                      (not admin and order["status"] not in ("Quotation", "Confirmed"))):
            flash("This order can no longer be edited.", "error")
            return redirect(url_for("order_detail", oid=oid))
        old_items = conn.execute("SELECT * FROM order_items WHERE order_id=? ORDER BY id", (oid,)).fetchall() if oid else []
        if request.method == "POST":
            items = parse_items(request.form)
            err = None
            if not items or any(i["qty"] <= 0 or i["price"] < 0 for i in items):
                err = "Add at least one item with a quantity above zero."
            discount = max(fnum(request.form.get("discount")), 0)
            subtotal = sum(round(i["qty"] * i["price"], 2) for i in items)
            if not err and discount > subtotal:
                err = "Discount cannot be more than the subtotal."
            if not err and order and subtotal - discount < order["amount_paid"] - 0.004:
                err = "New total is less than what the customer already paid (%s)." % money(order["amount_paid"])
            cust = request.form.get("customer_id", "")
            if not err and cust == "new":
                nm = request.form.get("new_name", "").strip()
                if not nm:
                    err = "Enter the new customer's name."
                else:
                    cust = conn.execute("INSERT INTO customers(name,phone) VALUES(?,?)",
                                        (nm, request.form.get("new_phone", "").strip())).lastrowid
            elif not cust.isdigit():
                cust = walkin_customer(conn)
            if err:
                conn.rollback()
                flash(err, "error")
            else:
                fields = (int(cust), request.form.get("channel") if request.form.get("channel") in db.CHANNELS else "Walk-in",
                          request.form.get("external_ref", "").strip() or None, request.form.get("due_date") or None,
                          discount, request.form.get("notes", "").strip())
                if order:
                    conn.execute("UPDATE orders SET customer_id=?, channel=?, external_ref=?, due_date=?, discount=?, notes=? "
                                 "WHERE id=?", fields + (oid,))
                    conn.execute("DELETE FROM order_items WHERE order_id=?", (oid,))
                else:
                    status = "Quotation" if request.form.get("quotation") else "Confirmed"
                    oid = conn.execute(
                        "INSERT INTO orders(order_no,customer_id,channel,external_ref,due_date,discount,notes,status,order_date,staff_id) "
                        "VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (db.next_order_no(conn),) + fields + (status, db.today(), g.user["id"])).lastrowid
                costs = request.form.getlist("item_cost")
                for n, i in enumerate(items):
                    if admin:
                        cost = fnum(costs[n]) if n < len(costs) else 0
                    else:
                        cost = old_items[n]["cost"] if n < len(old_items) else 0
                    desc = i["description"]
                    if not desc and i["product_id"]:
                        desc = conn.execute("SELECT name FROM products WHERE id=?", (i["product_id"],)).fetchone()["name"]
                    conn.execute("INSERT INTO order_items(order_id,product_id,description,qty,unit_price,line_total,cost) "
                                 "VALUES(?,?,?,?,?,?,?)", (oid, i["product_id"], desc, i["qty"], i["price"],
                                                           round(i["qty"] * i["price"], 2), cost))
                db.recalc_order(conn, oid)
                if not order:  # no cost known yet: flag it so it shows up for the admin to complete
                    conn.execute("UPDATE orders SET cost_pending=1 WHERE id=? AND cost<=0 AND total>0 AND status<>'Quotation'", (oid,))
                msg = "Order saved."
                dep = fnum(request.form.get("deposit"))
                if not order and dep > 0:
                    o = conn.execute("SELECT status, total FROM orders WHERE id=?", (oid,)).fetchone()
                    if o["status"] == "Quotation":
                        msg += " No deposit was recorded because quotations cannot take payments."
                    elif dep > o["total"] + 0.004:
                        msg += " Deposit was higher than the total, so it was not recorded."
                    else:
                        method = request.form.get("deposit_method")
                        conn.execute("INSERT INTO payments(order_id,method,amount,reference_no,ar_no,received_by,paid_at) "
                                     "VALUES(?,?,?,?,?,?,?)",
                                     (oid, method if method in db.INPUT_METHODS else "cash", dep,
                                      request.form.get("deposit_ref", "").strip() or None, db.next_ar_no(conn),
                                      g.user["id"], db.now()))
                        db.recalc_order(conn, oid)
                db.audit(conn, g.user["id"], "order_saved", str(oid))
                conn.commit()
                flash(msg, "ok")
                return redirect(url_for("order_detail", oid=oid))
        customers_ = conn.execute("SELECT id, name, phone FROM customers WHERE is_walkin=0 ORDER BY name COLLATE NOCASE").fetchall()
        pre = request.args.get("customer_id", type=int)
        return render_template("order_form.html", o=order, items=old_items, customers=customers_,
                               catalog=product_catalog(conn), pre_customer=(order["customer_id"] if order else pre),
                               pct=float(db.get_setting(conn, "down_payment_pct", "50")))

    def money(v):
        return "{:,.2f}".format(v or 0)

    @app.route("/orders/<int:oid>")
    def order_detail(oid):
        conn = get_db()
        o = conn.execute("SELECT o.*, cu.name customer, cu.phone phone, u.name staff FROM orders o JOIN customers cu "
                         "ON cu.id=o.customer_id LEFT JOIN users u ON u.id=o.staff_id WHERE o.id=?", (oid,)).fetchone() or abort(404)
        items = conn.execute("SELECT oi.*, c.name category FROM order_items oi LEFT JOIN products p ON p.id=oi.product_id "
                             "LEFT JOIN categories c ON c.id=p.category_id WHERE oi.order_id=? ORDER BY oi.id", (oid,)).fetchall()
        pays = conn.execute("SELECT p.*, u.name by_name FROM payments p LEFT JOIN users u ON u.id=p.received_by "
                            "WHERE p.order_id=? ORDER BY p.id", (oid,)).fetchall()
        pct = float(db.get_setting(conn, "down_payment_pct", "50"))
        rate = float(db.get_setting(conn, "tithes_rate", "10"))
        need = db.dp_needed(conn, oid, pct)
        moves = conn.execute("SELECT sm.*, m.code, m.name material, m.unit FROM stock_moves sm JOIN materials m ON m.id=sm.material_id "
                             "WHERE sm.order_id=? AND sm.kind='used' ORDER BY sm.id", (oid,)).fetchall()
        mats = [db.material_label(r["code"], r["name"]) for r in conn.execute("SELECT code, name FROM materials WHERE active=1 AND id NOT IN (SELECT material_id FROM cpp_items) ORDER BY name COLLATE NOCASE, code")]
        return render_template("order_detail.html", o=o, items=items, pays=pays, pct=pct, need_dp=need,
                               moves=moves, mats=mats, mat_cost=round(sum(m["amount"] for m in moves), 2),
                               dp_ok=o["amount_paid"] >= need - 0.004, balance=round(o["total"] - o["amount_paid"], 2),
                               next_status=db.NEXT_STATUS.get(o["status"]), tithe=round((o["total"] - o["cost"]) * rate / 100, 2))

    @app.route("/orders/<int:oid>/status", methods=["POST"])
    def order_status(oid):
        conn = get_db()
        o = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone() or abort(404)
        to, admin = request.form.get("to"), g.user["role"] == "admin"
        if to not in db.STATUSES or to == o["status"]:
            flash("Invalid status change.", "error")
            return redirect(url_for("order_detail", oid=oid))
        allowed = (to == db.NEXT_STATUS.get(o["status"])) or admin or \
                  (to == "Cancelled" and o["status"] in ("Quotation", "Confirmed") and o["amount_paid"] == 0)
        if not allowed:
            flash("Only an admin can make that status change.", "error")
            return redirect(url_for("order_detail", oid=oid))
        if to == "In Production":
            pct = float(db.get_setting(conn, "down_payment_pct", "50"))
            need = db.dp_needed(conn, oid, pct)
            if need > 0 and o["amount_paid"] < need - 0.004:
                reason = request.form.get("override_reason", "").strip()
                if admin and request.form.get("override") and reason:
                    db.audit(conn, g.user["id"], "down_payment_override", "order %s: %s" % (o["order_no"], reason))
                    flash("Down payment requirement overridden (logged).", "warn")
                else:
                    flash("Cannot start production: a %g%% down payment (%s) is required first." % (pct, money(need)), "error")
                    return redirect(url_for("order_detail", oid=oid))
        if to == "Released" and o["total"] - o["amount_paid"] > 0.004:
            flash("Released with an unpaid balance of %s - it will stay in Unpaid Balances." % money(o["total"] - o["amount_paid"]), "warn")
        conn.execute("UPDATE orders SET status=? WHERE id=?", (to, oid))
        if to == "In Production":
            used, short = inventory.deduct_for_order(conn, oid, g.user["id"])
            if used:
                flash("Stock deducted: " + "; ".join(used) + ".", "ok")
            if short:
                flash("Not enough recorded stock for: %s. Stock now shows negative - check the count." % ", ".join(short), "warn")
        db.audit(conn, g.user["id"], "status", "%s: %s -> %s" % (o["order_no"], o["status"], to))
        conn.commit()
        return redirect(url_for("order_detail", oid=oid))

    @app.route("/orders/<int:oid>/payment", methods=["POST"])
    def add_payment(oid):
        conn = get_db()
        o = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone() or abort(404)
        amount, method = round(fnum(request.form.get("amount")), 2), request.form.get("method")
        bal = round(o["total"] - o["amount_paid"], 2)
        if o["status"] in ("Quotation", "Cancelled"):
            flash("Confirm the order before taking a payment.", "error")
        elif method not in db.INPUT_METHODS or amount <= 0:
            flash("Choose a payment method and enter an amount above zero.", "error")
        elif amount > bal + 0.004:
            flash("Amount is more than the remaining balance (%s)." % money(bal), "error")
        else:
            pid = conn.execute("INSERT INTO payments(order_id,method,amount,reference_no,ar_no,received_by,paid_at) "
                               "VALUES(?,?,?,?,?,?,?)",
                               (oid, method, amount, request.form.get("reference_no", "").strip() or None,
                                db.next_ar_no(conn), g.user["id"], db.now())).lastrowid
            db.recalc_order(conn, oid)
            db.audit(conn, g.user["id"], "payment", "order %s: %s %s" % (o["order_no"], method, amount))
            conn.commit()
            flash("Payment recorded.", "ok")
            return redirect(url_for("order_detail", oid=oid, receipt=pid))
        return redirect(url_for("order_detail", oid=oid))

    @app.route("/payments/<int:pid>/void", methods=["POST"])
    @admin_required
    def void_payment(pid):
        conn = get_db()
        p = conn.execute("SELECT * FROM payments WHERE id=?", (pid,)).fetchone() or abort(404)
        reason = request.form.get("reason", "").strip()
        if not reason:
            flash("A reason is required to void a payment.", "error")
        else:
            conn.execute("UPDATE payments SET voided=1, void_reason=? WHERE id=?", (reason, pid))
            conn.execute("UPDATE orders SET paid_in_full_at=NULL WHERE id=?", (p["order_id"],))
            db.recalc_order(conn, p["order_id"])
            db.audit(conn, g.user["id"], "payment_void", "payment %s: %s" % (pid, reason))
            conn.commit()
            flash("Payment voided.", "ok")
        return redirect(url_for("order_detail", oid=p["order_id"]))

    @app.route("/orders/<int:oid>/costs", methods=["POST"])
    @admin_required
    def save_costs(oid):
        conn = get_db()
        for iid, cost in zip(request.form.getlist("item_id"), request.form.getlist("cost")):
            conn.execute("UPDATE order_items SET cost=? WHERE id=? AND order_id=?", (max(fnum(cost), 0), iid, oid))
        conn.execute("UPDATE orders SET cost_pending=0 WHERE id=?", (oid,))
        db.recalc_order(conn, oid)
        conn.commit()
        flash("Costs saved.", "ok")
        return redirect(url_for("order_detail", oid=oid))

    # ------------------------------------------------------------ material usage on orders
    @app.route("/orders/<int:oid>/materials", methods=["POST"])
    def add_usage(oid):
        conn = get_db()
        o = conn.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone() or abort(404)
        m, merr = db.find_material(conn, request.form.get("material", ""))
        qty = fnum(request.form.get("qty"))
        if o["status"] == "Cancelled" or (o["status"] == "Released" and g.user["role"] != "admin"):
            flash("Materials can no longer be added to this order.", "error")
        elif not m or qty <= 0:
            flash(merr or "Enter a quantity above zero.", "error")
        else:
            cost, over = inventory.consume(conn, m["id"], qty, oid, g.user["id"], note=request.form.get("note", "").strip() or None)
            db.audit(conn, g.user["id"], "material_used", "order %s: %s x %s" % (o["order_no"], qty, m["name"]))
            conn.commit()
            flash("Added %g x %s." % (qty, m["name"]) + (" Stock is now negative - please check the count." if over else ""),
                  "warn" if over else "ok")
        return redirect(url_for("order_detail", oid=oid))

    @app.route("/usage/<int:mid>/delete", methods=["POST"])
    @admin_required
    def delete_usage(mid):
        conn = get_db()
        m = inventory.remove_usage(conn, mid)
        if not m:
            abort(404)
        db.audit(conn, g.user["id"], "material_usage_removed", "move %s qty %s" % (mid, m["qty"]))
        conn.commit()
        flash("Removed; the quantity went back into stock.", "ok")
        if m["online_order_id"]:
            return redirect(url_for("online_order_detail", oid=m["online_order_id"]))
        return redirect(url_for("order_detail", oid=m["order_id"]) if m["order_id"] else url_for("inventory_page"))

    # ------------------------------------------------------------ inventory
    @app.route("/inventory")
    def inventory_page():
        view = request.args.get("view", "instock")
        if view not in ("instock", "low", "negative", "all"):
            view = "instock"
        q = request.args.get("q", "").strip()
        conn = get_db()
        rows = inventory.overview(conn, view, q)
        counts = {v: len(inventory.overview(conn, v)) for v in ("instock", "low", "negative", "all")}
        return render_template("inventory.html", rows=rows, view=view, q=q, counts=counts,
                               total_value=round(sum(r["value"] for r in rows), 2))

    @app.route("/inventory/new", methods=["GET", "POST"])
    @admin_required
    def material_new():
        conn = get_db()
        if request.method == "POST":
            name, unit = request.form.get("name", "").strip(), request.form.get("unit", "").strip() or "pcs"
            if not name:
                flash("Name is required.", "error")
            else:
                mid = db.add_material(conn, name, unit, max(fnum(request.form.get("reorder_level")), 0),
                                      0 if request.form.get("overhead") else 1)
                units = fnum(request.form.get("packs"), 1) * fnum(request.form.get("units_per_pack"), 1)
                total = fnum(request.form.get("packs"), 1) * fnum(request.form.get("price_per_pack"))
                if request.form.get("price_per_pack") and units > 0:
                    inventory.receive(conn, mid, units, total, request.form.get("date") or db.today(),
                                      inventory.get_supplier(conn, request.form.get("supplier")),
                                      request.form.get("brand", "").strip(), user_id=g.user["id"])
                db.audit(conn, g.user["id"], "material_created", name)
                conn.commit()
                flash("Material added.", "ok")
                return redirect(url_for("material_detail", mid=mid))
        return render_template("material_new.html", suppliers=conn.execute("SELECT name FROM suppliers WHERE active=1 ORDER BY name").fetchall(),
                               today=db.today())

    @app.route("/inventory/<int:mid>")
    def material_detail(mid):
        conn = get_db()
        m = conn.execute("SELECT * FROM materials WHERE id=?", (mid,)).fetchone() or abort(404)
        batches = conn.execute("SELECT b.*, COALESCE(s.name,'') supplier FROM stock_batches b LEFT JOIN suppliers s ON s.id=b.supplier_id "
                               "WHERE b.material_id=? ORDER BY b.purchased_at DESC, b.id DESC", (mid,)).fetchall()
        moves = conn.execute("SELECT sm.*, o.order_no, o.id oid, oo.order_no online_no, b.code pur FROM stock_moves sm "
                             "LEFT JOIN orders o ON o.id=sm.order_id LEFT JOIN online_orders oo ON oo.id=sm.online_order_id "
                             "LEFT JOIN stock_batches b ON b.id=sm.batch_id WHERE sm.material_id=? ORDER BY sm.moved_at DESC, sm.id DESC LIMIT 60", (mid,)).fetchall()
        used_30 = conn.execute("SELECT COALESCE(SUM(qty),0) s FROM stock_moves WHERE material_id=? AND kind='used' AND "
                               "date(moved_at)>=date('now','localtime','-30 day')", (mid,)).fetchone()["s"]
        in_recipes = conn.execute("SELECT 1 FROM product_materials WHERE material_id=?", (mid,)).fetchone() is not None
        return render_template("material_detail.html", m=m, batches=batches, in_recipes=in_recipes, moves=moves, used_30=used_30,
                               on_hand=inventory.on_hand(conn, mid), today=db.today(),
                               suppliers=conn.execute("SELECT name FROM suppliers WHERE active=1 ORDER BY name").fetchall())

    @app.route("/inventory/<int:mid>/edit", methods=["POST"])
    @admin_required
    def material_edit(mid):
        conn = get_db()
        conn.execute("SELECT 1 FROM materials WHERE id=?", (mid,)).fetchone() or abort(404)
        name = request.form.get("name", "").strip()
        if not name:
            flash("Name is required.", "error")
        else:
            conn.execute("UPDATE materials SET name=?, unit=?, reorder_level=?, active=?, track_stock=?, notes=? WHERE id=?",
                         (name, request.form.get("unit", "").strip() or "pcs", max(fnum(request.form.get("reorder_level")), 0),
                          1 if request.form.get("active") else 0, 0 if request.form.get("overhead") else 1, request.form.get("notes", "").strip() or None, mid))
            conn.commit()
            flash("Saved.", "ok")
        return redirect(url_for("material_detail", mid=mid))

    @app.route("/batches/<int:bid>/edit", methods=["POST"])
    @admin_required
    def batch_edit(bid):
        """Correct a purchase that was typed wrong: date, supplier, brand, quantity bought, price paid."""
        conn = get_db()
        b = conn.execute("SELECT * FROM stock_batches WHERE id=?", (bid,)).fetchone() or abort(404)
        qty, total = fnum(request.form.get("qty_in")), round(fnum(request.form.get("total_cost")), 2)
        date = request.form.get("purchased_at", "")
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            date = ""
        if qty <= 0 or total < 0 or not date:
            flash("Date, a quantity above zero and a price are required.", "error")
        else:
            unit_cost = round(total / qty, 6)
            used = round(b["qty_in"] - b["qty_left"], 4)   # what has already been taken from this purchase stays taken
            conn.execute("UPDATE stock_batches SET purchased_at=?, supplier_id=?, brand=?, pack_desc=?, notes=?, qty_in=?, qty_left=?, "
                         "unit_cost=?, total_cost=? WHERE id=?",
                         (date, inventory.get_supplier(conn, request.form.get("supplier")), request.form.get("brand", "").strip() or None,
                          request.form.get("pack_desc", "").strip() or None, request.form.get("notes", "").strip() or None,
                          qty, round(qty - used, 4), unit_cost, total, bid))
            db.audit(conn, g.user["id"], "stock_batch_edited", "batch %s of material %s: %g units for %.2f" % (bid, b["material_id"], qty, total))
            conn.commit()
            flash("Purchase updated. Costs already charged to past orders are not changed.", "ok")
        return redirect(url_for("material_detail", mid=b["material_id"]))

    @app.route("/batches/<int:bid>/delete", methods=["POST"])
    @admin_required
    def batch_delete(bid):
        conn = get_db()
        b = conn.execute("SELECT * FROM stock_batches WHERE id=?", (bid,)).fetchone() or abort(404)
        if conn.execute("SELECT 1 FROM stock_moves WHERE batch_id=?", (bid,)).fetchone():
            flash("This purchase has already been used on orders or counts, so it cannot be deleted. Edit it instead.", "error")
        else:
            conn.execute("DELETE FROM stock_batches WHERE id=?", (bid,))
            db.audit(conn, g.user["id"], "stock_batch_deleted", "batch %s of material %s" % (bid, b["material_id"]))
            conn.commit()
            flash("Purchase deleted.", "ok")
        return redirect(url_for("material_detail", mid=b["material_id"]))

    @app.route("/inventory/<int:mid>/delete", methods=["POST"])
    @admin_required
    def material_delete(mid):
        conn = get_db()
        m = conn.execute("SELECT * FROM materials WHERE id=?", (mid,)).fetchone() or abort(404)
        if any(conn.execute("SELECT 1 FROM %s WHERE material_id=?" % t, (mid,)).fetchone()
               for t in ("stock_batches", "stock_moves", "product_materials")):
            flash("This material has purchases, usage or recipes, so it cannot be deleted. Untick Active to hide it instead.", "error")
            return redirect(url_for("material_detail", mid=mid))
        conn.execute("DELETE FROM materials WHERE id=?", (mid,))
        db.audit(conn, g.user["id"], "material_deleted", "%s %s" % (m["code"], m["name"]))
        conn.commit()
        flash("Material deleted.", "ok")
        return redirect(url_for("inventory_page"))

    @app.route("/inventory/<int:mid>/receive", methods=["POST"])
    @admin_required
    def material_receive(mid):
        conn = get_db()
        conn.execute("SELECT 1 FROM materials WHERE id=?", (mid,)).fetchone() or abort(404)
        packs, per, price = fnum(request.form.get("packs"), 1), fnum(request.form.get("units_per_pack"), 1), fnum(request.form.get("price_per_pack"))
        if packs <= 0 or per <= 0 or price < 0:
            flash("Enter packs, units per pack and a price.", "error")
        else:
            inventory.receive(conn, mid, packs * per, packs * price, request.form.get("date") or db.today(),
                              inventory.get_supplier(conn, request.form.get("supplier")), request.form.get("brand", "").strip(),
                              "%g x %g" % (packs, per), user_id=g.user["id"])
            db.audit(conn, g.user["id"], "stock_in", "material %s: %g units for %.2f" % (mid, packs * per, packs * price))
            conn.commit()
            flash("Stock added: %g units at %.4f each." % (packs * per, price / per), "ok")
        return redirect(url_for("material_detail", mid=mid))

    @app.route("/inventory/<int:mid>/adjust", methods=["POST"])
    @admin_required
    def material_adjust(mid):
        conn = get_db()
        conn.execute("SELECT 1 FROM materials WHERE id=?", (mid,)).fetchone() or abort(404)
        if request.form.get("counted", "").strip() == "":
            flash("Enter the counted quantity.", "error")
        else:
            delta = inventory.adjust_to_count(conn, mid, fnum(request.form.get("counted")), g.user["id"],
                                              request.form.get("note", "").strip() or "stock count")
            db.audit(conn, g.user["id"], "stock_adjust", "material %s: %+g" % (mid, delta))
            conn.commit()
            flash("Stock set to the counted quantity (%+g)." % delta if delta else "Count already matches.", "ok")
        return redirect(url_for("material_detail", mid=mid))

    # ------------------------------------------------------------ stock out (not a sale) and count sheet
    def _stockout_items(conn):
        mats = conn.execute("SELECT id, code, name, unit FROM materials WHERE active=1 AND track_stock=1 "
                            "AND id NOT IN (SELECT material_id FROM cpp_items) ORDER BY name COLLATE NOCASE").fetchall()
        prods = conn.execute("SELECT p.id, p.name, c.name category FROM products p JOIN categories c ON c.id=p.category_id "
                             "WHERE p.active=1 ORDER BY c.name COLLATE NOCASE, p.name COLLATE NOCASE").fetchall()
        return mats, prods

    @app.route("/inventory/stock-out", methods=["GET", "POST"])
    def stock_out_page():
        conn = get_db()
        admin = g.user["role"] == "admin"
        reasons = {k: v for k, v in db.STOCKOUT_REASONS.items() if admin or v[2]}
        if request.method == "POST":
            reason, kind = request.form.get("reason", ""), request.form.get("kind", "material")
            item, qty = request.form.get("item", ""), fnum(request.form.get("qty"))
            if reason not in reasons:
                flash("Choose a reason you are allowed to record.", "error")
            elif not item.isdigit() or qty <= 0:
                flash("Choose the item and enter a quantity above zero.", "error")
            else:
                mid = int(item) if kind == "material" else None
                pid = int(item) if kind == "product" else None
                ok = conn.execute("SELECT 1 FROM %s WHERE id=?" % ("materials" if mid else "products"), (int(item),)).fetchone()
                if not ok:
                    abort(404)
                sid, cost, no_recipe = inventory.stock_out(conn, reason, qty, mid, pid, request.form.get("note", "").strip(),
                                                           g.user["id"], request.form.get("date") or db.today())
                db.audit(conn, g.user["id"], "stock_out", "%s %s: %g x %s" % (reason, sid, qty, item))
                conn.commit()
                if no_recipe:
                    flash("Recorded, but this product has no materials in its recipe, so nothing was taken from stock. "
                          "Record the materials used instead (choose 'Material').", "warn")
                else:
                    flash("Stock out recorded." + (" Cost ₱%.2f." % cost if admin else ""), "ok")
            return redirect(url_for("stock_out_page"))
        mats, prods = _stockout_items(conn)
        recent = conn.execute(
            "SELECT so.*, COALESCE(m.name, p.name) item, COALESCE(m.unit,'pcs') unit, u.name staff FROM stock_outs so "
            "LEFT JOIN materials m ON m.id=so.material_id LEFT JOIN products p ON p.id=so.product_id "
            "LEFT JOIN users u ON u.id=so.user_id ORDER BY so.id DESC LIMIT 60").fetchall()
        return render_template("stock_out.html", reasons=reasons, mats=mats, prods=prods, recent=recent, today=db.today())

    @app.route("/inventory/stock-out/<int:sid>/void", methods=["POST"])
    @admin_required
    def stock_out_void(sid):
        conn = get_db()
        if inventory.void_stock_out(conn, sid):
            db.audit(conn, g.user["id"], "stock_out_void", str(sid))
            conn.commit()
            flash("Stock out cancelled and the quantity returned to stock.", "ok")
        return redirect(url_for("stock_out_page"))

    @app.route("/inventory/count", methods=["GET", "POST"])
    def stock_count():
        conn = get_db()
        admin = g.user["role"] == "admin"
        limit = fnum(db.get_setting(conn, "count_limit", "500"), 500)
        q = request.args.get("q", "").strip()
        order = request.args.get("order", "oldest")
        if request.method == "POST":
            counts = []
            for k, v in request.form.items():
                if k.startswith("c_") and k[2:].isdigit() and v.strip() != "":
                    counts.append((int(k[2:]), fnum(v)))
            action = request.form.get("action", "preview")
            if not counts:
                flash("Type at least one counted quantity.", "error")
                return redirect(url_for("stock_count"))
            if action == "apply":
                applied, skipped = inventory.apply_count(conn, counts, g.user["id"], admin, limit)
                db.audit(conn, g.user["id"], "stock_count", "%d applied, %d need admin" % (len(applied), len(skipped)))
                conn.commit()
                changed = sum(1 for r in applied if r["delta"])
                flash("Count saved for %d materials (%d corrected)." % (len(applied), changed), "ok")
                if skipped:
                    flash("%d variances are above the staff limit and were not applied. An admin must approve them: %s." % (
                        len(skipped), ", ".join(r["name"] for r in skipped[:8])), "warn")
                return redirect(url_for("stock_count"))
            prev = inventory.count_preview(conn, counts)
            for r in prev:
                r["needs_admin"] = (not admin) and abs(r["peso"]) > limit
            return render_template("stock_count.html", preview=prev, rows=None, q=q, order=order, limit=limit,
                                   total=round(sum(r["peso"] for r in prev), 2))
        sql = ("SELECT m.id, m.code, m.name, m.unit, m.last_counted_at FROM materials m WHERE m.active=1 AND m.track_stock=1 "
               "AND m.id NOT IN (SELECT material_id FROM cpp_items)")
        args = []
        if q:
            sql += " AND (m.name LIKE ? OR m.code LIKE ?)"
            args += ["%" + q + "%"] * 2
        sql += " ORDER BY " + ("m.name COLLATE NOCASE" if order == "name" else "COALESCE(m.last_counted_at,'') , m.name COLLATE NOCASE")
        rows = [dict(r, system=inventory.on_hand(conn, r["id"])) for r in conn.execute(sql, args)]
        return render_template("stock_count.html", preview=None, rows=rows, q=q, order=order, limit=limit, total=0)

    # ------------------------------------------------------------ suppliers
    @app.route("/suppliers", methods=["GET", "POST"])
    @admin_required
    def suppliers_page():
        conn = get_db()
        if request.method == "POST":
            name, sid = request.form.get("name", "").strip(), request.form.get("id", "")
            dup = conn.execute("SELECT id FROM suppliers WHERE name=? COLLATE NOCASE", (name,)).fetchone()
            if not name or (dup and str(dup["id"]) != sid):
                flash("Supplier name is required and must be unique.", "error")
            elif sid.isdigit():
                conn.execute("UPDATE suppliers SET name=?, contact=?, notes=?, active=? WHERE id=?",
                             (name, request.form.get("contact", "").strip(), request.form.get("notes", "").strip(),
                              1 if request.form.get("active") else 0, int(sid)))
                conn.commit()
                flash("Supplier saved.", "ok")
            else:
                conn.execute("INSERT INTO suppliers(name,contact,notes) VALUES(?,?,?)",
                             (name, request.form.get("contact", "").strip(), request.form.get("notes", "").strip()))
                conn.commit()
                flash("Supplier added.", "ok")
            return redirect(url_for("suppliers_page"))
        rows = conn.execute("SELECT s.*, (SELECT COUNT(*) FROM stock_batches b WHERE b.supplier_id=s.id) batches, "
                            "(SELECT COALESCE(SUM(total_cost),0) FROM stock_batches b WHERE b.supplier_id=s.id) spent "
                            "FROM suppliers s ORDER BY s.name COLLATE NOCASE").fetchall()
        return render_template("suppliers.html", rows=rows)

    # ------------------------------------------------------------ bulk import (admin)
    BULK_TITLES = {"orders": "Bulk import orders", "online_orders": "Bulk import online orders", "inventory": "Bulk import inventory", "expenses": "Bulk import expenses"}

    @app.route("/bulk/<kind>", methods=["GET", "POST"])
    @admin_required
    def bulk_import(kind):
        if kind not in bulk.SPECS:
            abort(404)
        result = None
        if request.method == "POST":
            f = request.files.get("file")
            if not f or not f.filename:
                flash("Choose a file first.", "error")
            else:
                rows, err = bulk.read_table(f, kind)
                if err:
                    flash(err, "error")
                else:
                    conn = get_db()
                    check_only = bool(request.form.get("check"))
                    if not check_only:
                        db.backup_database(conn)  # safety copy first
                    fn = {"orders": bulk.import_orders, "online_orders": bulk.import_online_orders, "inventory": bulk.import_inventory, "expenses": bulk.import_expenses}[kind]
                    result = fn(conn, rows, g.user["id"])
                    result["rows"] = len(rows)
                    result["check_only"] = check_only
                    if result["errors"] or check_only:
                        conn.rollback()
                    else:
                        db.audit(conn, g.user["id"], "bulk_import_" + kind, str({k: v for k, v in result.items() if k != "errors"}))
                        conn.commit()
        back = {"orders": "orders", "online_orders": "online_orders", "inventory": "inventory_page", "expenses": "expenses_page"}[kind]
        return render_template("bulk_import.html", back=back, kind=kind, title=BULK_TITLES[kind], cols=bulk.SPECS[kind][0], result=result)

    @app.route("/bulk/<kind>/template.<ext>")
    @admin_required
    def bulk_template(kind, ext):
        if kind not in bulk.SPECS or ext not in ("csv", "xlsx"):
            abort(404)
        data = bulk.template_csv(kind) if ext == "csv" else bulk.template_xlsx(kind)
        mime = "text/csv" if ext == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return Response(data, mimetype=mime, headers={"Content-Disposition": "attachment; filename=xcelarts_%s_template.%s" % (kind, ext)})

    # ------------------------------------------------------------ export (admin)
    @app.route("/export/<kind>.<ext>")
    @admin_required
    def export_data(kind, ext):
        """Download what a list page shows. Orders / Online orders / Inventory / Expenses use the upload-template columns."""
        if kind not in export.KINDS or ext not in ("csv", "xlsx"):
            abort(404)
        conn, a = get_db(), request.args
        suffix = ""
        if kind == "orders":
            f = {k: a.get(k, "").strip() for k in ("q", "status", "channel", "frm", "to", "unpaid", "costpending", "product", "category", "valid")}
            where, args = order_filter(f)
            cols, rows = export.orders_table(conn, " AND ".join(where), args)
        elif kind == "online_orders":
            f = {k: a.get(k, "").strip() for k in ("q", "status", "platform", "frm", "to", "show", "product", "category", "valid")}
            where, args = app.online_filter(f)
            cols, rows = export.online_orders_table(conn, " AND ".join(where), args)
        elif kind == "inventory":
            cols, rows = export.inventory_table(conn)
        elif kind == "expenses":
            month = a.get("month", "") or datetime.date.today().strftime("%Y-%m")   # same default as the page
            try:
                start, end, _label = reports.period_range("month", month)
                suffix = "_" + month
            except ValueError:        # month=all (or anything else): every expense
                start = end = None
            cols, rows = export.expenses_table(conn, start, end)
        else:
            cols, rows = export.simple_table(conn, kind, a.get("q", "").strip())
        db.audit(conn, g.user["id"], "export_" + kind, "%d rows" % len(rows))
        conn.commit()
        name = "xcelarts_%s%s_%s.%s" % (kind, suffix, db.today(), ext)
        data = export.to_csv(cols, rows) if ext == "csv" else export.to_xlsx(cols, rows, kind.replace("_", " ").title())
        mime = "text/csv" if ext == "csv" else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        return Response(data, mimetype=mime, headers={"Content-Disposition": "attachment; filename=" + name})

    # ------------------------------------------------------------ machines & maintenance
    def _date_ok(v):
        try:
            datetime.date.fromisoformat(v)
            return True
        except ValueError:
            return False

    def _opt(name):
        v = request.form.get(name, "").strip()
        return fnum(v) if v else None

    @app.route("/machines")
    def machines_page():
        conn = get_db()
        rows = []
        for m in conn.execute("SELECT * FROM machines WHERE active=1 ORDER BY (status='Retired'), name COLLATE NOCASE"):
            last = conn.execute("SELECT logged_at, kind FROM machine_logs WHERE machine_id=? ORDER BY logged_at DESC, id DESC LIMIT 1",
                                (m["id"],)).fetchone()
            rows.append(dict(m, last=last, counter=maintenance.current_counter(conn, m["id"]),
                             due=[d for d in maintenance.due_list(conn) if d["machine_id"] == m["id"]]))
        return render_template("machines.html", rows=rows, due=maintenance.due_list(conn))

    @app.route("/machines/new", methods=["GET", "POST"])
    @admin_required
    def machine_new():
        conn = get_db()
        if request.method == "POST":
            name = request.form.get("name", "").strip()
            if not name:
                flash("Machine name is required.", "error")
            else:
                mid = maintenance.add_machine(conn, name, request.form.get("kind", "Other"))
                _save_machine(conn, mid)
                cpp.sync(conn)
                db.audit(conn, g.user["id"], "machine_added", name)
                conn.commit()
                flash("Machine added.", "ok")
                return redirect(url_for("machine_detail", mid=mid))
        return render_template("machine_form.html", m=None, types=db.MACHINE_TYPES, statuses=db.MACHINE_STATUS)

    def _save_machine(conn, mid):
        f = request.form
        pdate = f.get("purchased_at", "")
        conn.execute("UPDATE machines SET name=?, kind=?, model=?, serial_no=?, location=?, purchased_at=?, purchase_cost=?, "
                     "status=?, notes=?, active=? WHERE id=?",
                     (f.get("name", "").strip(), f.get("kind") if f.get("kind") in db.MACHINE_TYPES else "Other",
                      f.get("model", "").strip() or None, f.get("serial_no", "").strip() or None,
                      f.get("location", "").strip() or None, pdate if _date_ok(pdate) else None,
                      max(fnum(f.get("purchase_cost")), 0), f.get("status") if f.get("status") in db.MACHINE_STATUS else "Working",
                      f.get("notes", "").strip() or None, 0 if f.get("hidden") else 1, mid))

    @app.route("/machines/<int:mid>")
    def machine_detail(mid):
        conn = get_db()
        m = conn.execute("SELECT * FROM machines WHERE id=?", (mid,)).fetchone() or abort(404)
        logs = [dict(r) for r in conn.execute("SELECT l.*, COALESCE(u.username,'') by_user FROM machine_logs l LEFT JOIN users u ON u.id=l.user_id "
                                              "WHERE l.machine_id=? ORDER BY l.logged_at, l.id", (mid,))]
        between = maintenance.pages_between(logs)
        logs.reverse()
        scheds = [dict(s, **maintenance.schedule_status(conn, s)) for s in
                  conn.execute("SELECT * FROM machine_schedules WHERE machine_id=? AND active=1 ORDER BY task", (mid,))]
        total_cost = round(sum(l["cost"] for l in logs), 2)
        cppm = conn.execute("SELECT * FROM cpp_machines WHERE machine_id=?", (mid,)).fetchone()
        cppelec = cpp.elec_per_page(dict(cppm), cpp.settings(conn)) if cppm else 0
        return render_template("machine_detail.html", cppm=cppm, cppelec=cppelec, m=m, logs=logs, between=between, scheds=scheds, total_cost=total_cost,
                               counter=maintenance.current_counter(conn, mid), kinds=db.LOG_KINDS, costly=db.COSTLY_KINDS,
                               types=db.MACHINE_TYPES, statuses=db.MACHINE_STATUS, today=db.today())

    @app.route("/machines/<int:mid>/edit", methods=["POST"])
    @admin_required
    def machine_edit(mid):
        conn = get_db()
        conn.execute("SELECT 1 FROM machines WHERE id=?", (mid,)).fetchone() or abort(404)
        if not request.form.get("name", "").strip():
            flash("Machine name is required.", "error")
        else:
            _save_machine(conn, mid)
            cpp.sync(conn)
            db.audit(conn, g.user["id"], "machine_edited", request.form.get("name", "").strip())
            conn.commit()
            flash("Machine saved.", "ok")
        return redirect(url_for("machine_detail", mid=mid))

    @app.route("/machines/<int:mid>/delete", methods=["POST"])
    @admin_required
    def machine_delete(mid):
        conn = get_db()
        m = conn.execute("SELECT * FROM machines WHERE id=?", (mid,)).fetchone() or abort(404)
        if conn.execute("SELECT 1 FROM machine_logs WHERE machine_id=?", (mid,)).fetchone():
            flash("This machine has a maintenance history, so it cannot be deleted. Set its status to Retired instead.", "error")
            return redirect(url_for("machine_detail", mid=mid))
        conn.execute("DELETE FROM machine_schedules WHERE machine_id=?", (mid,))
        conn.execute("UPDATE cpp_products SET machine_id=NULL WHERE machine_id=?", (mid,))
        conn.execute("DELETE FROM cpp_supplies WHERE machine_id=?", (mid,))
        conn.execute("DELETE FROM cpp_machines WHERE machine_id=?", (mid,))
        conn.execute("DELETE FROM machines WHERE id=?", (mid,))
        db.audit(conn, g.user["id"], "machine_deleted", m["name"])
        conn.commit()
        flash("Machine deleted.", "ok")
        return redirect(url_for("machines_page"))

    def _log_fields():
        f = request.form
        kind = f.get("kind", "")
        return {"logged_at": f.get("logged_at", ""), "kind": kind if kind in db.LOG_KINDS else "", "detail": f.get("detail", "").strip() or None,
                "counter_total": _opt("counter_total"), "colour_copy": _opt("colour_copy"), "mono_copy": _opt("mono_copy"),
                "print_count": _opt("print_count"), "list_count": _opt("list_count"), "done_by": f.get("done_by", "").strip() or None,
                "notes": f.get("notes", "").strip() or None}

    @app.route("/machines/<int:mid>/log", methods=["POST"])
    def log_add(mid):
        conn = get_db()
        m = conn.execute("SELECT * FROM machines WHERE id=?", (mid,)).fetchone() or abort(404)
        v, admin = _log_fields(), g.user["role"] == "admin"
        if not _date_ok(v["logged_at"]) or not v["kind"]:
            flash("Pick a date and what was done.", "error")
            return redirect(url_for("machine_detail", mid=mid))
        cost = max(fnum(request.form.get("cost")), 0) if admin else 0
        expense_id = None
        if admin and cost > 0 and request.form.get("as_expense"):
            expense_id = conn.execute("INSERT INTO expenses(spent_at,category,description,amount,created_by) VALUES(?,?,?,?,?)",
                                      (v["logged_at"], "Repairs & Maintenance", ("%s - %s %s" % (m["name"], v["kind"], v["detail"] or "")).strip(),
                                       cost, g.user["id"])).lastrowid
        conn.execute("INSERT INTO machine_logs(machine_id,logged_at,kind,detail,cost,counter_total,colour_copy,mono_copy,print_count,"
                     "list_count,done_by,notes,expense_id,user_id) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (mid, v["logged_at"], v["kind"], v["detail"], cost, v["counter_total"], v["colour_copy"], v["mono_copy"],
                      v["print_count"], v["list_count"], v["done_by"], v["notes"], expense_id, g.user["id"]))
        db.audit(conn, g.user["id"], "maintenance_logged", "%s: %s %s" % (m["name"], v["kind"], v["detail"] or ""))
        conn.commit()
        flash("Maintenance recorded.", "ok")
        return redirect(url_for("machine_detail", mid=mid))

    @app.route("/machine-logs/<int:lid>/edit", methods=["POST"])
    @admin_required
    def log_edit(lid):
        conn = get_db()
        l = conn.execute("SELECT * FROM machine_logs WHERE id=?", (lid,)).fetchone() or abort(404)
        v = _log_fields()
        if not _date_ok(v["logged_at"]) or not v["kind"]:
            flash("Pick a date and what was done.", "error")
        else:
            cost = max(fnum(request.form.get("cost")), 0)
            conn.execute("UPDATE machine_logs SET logged_at=?, kind=?, detail=?, cost=?, counter_total=?, colour_copy=?, mono_copy=?, "
                         "print_count=?, list_count=?, done_by=?, notes=? WHERE id=?",
                         (v["logged_at"], v["kind"], v["detail"], cost, v["counter_total"], v["colour_copy"], v["mono_copy"],
                          v["print_count"], v["list_count"], v["done_by"], v["notes"], lid))
            if l["expense_id"]:  # keep the linked expense in step
                conn.execute("UPDATE expenses SET spent_at=?, amount=? WHERE id=?", (v["logged_at"], cost, l["expense_id"]))
            db.audit(conn, g.user["id"], "maintenance_edited", "log %s" % lid)
            conn.commit()
            flash("Entry updated.", "ok")
        return redirect(url_for("machine_detail", mid=l["machine_id"]))

    @app.route("/machine-logs/<int:lid>/delete", methods=["POST"])
    @admin_required
    def log_delete(lid):
        conn = get_db()
        l = conn.execute("SELECT * FROM machine_logs WHERE id=?", (lid,)).fetchone() or abort(404)
        conn.execute("DELETE FROM machine_logs WHERE id=?", (lid,))
        if l["expense_id"]:
            conn.execute("DELETE FROM expenses WHERE id=?", (l["expense_id"],))
        db.audit(conn, g.user["id"], "maintenance_deleted", "log %s (%s)" % (lid, l["kind"]))
        conn.commit()
        flash("Entry deleted.", "ok")
        return redirect(url_for("machine_detail", mid=l["machine_id"]))

    @app.route("/machines/<int:mid>/schedule", methods=["POST"])
    @admin_required
    def schedule_add(mid):
        conn = get_db()
        conn.execute("SELECT 1 FROM machines WHERE id=?", (mid,)).fetchone() or abort(404)
        task, kind = request.form.get("task", "").strip(), request.form.get("log_kind", "")
        days, pages = int(fnum(request.form.get("every_days"))), int(fnum(request.form.get("every_pages")))
        if not task or kind not in db.LOG_KINDS or (days <= 0 and pages <= 0):
            flash("Give the reminder a name, what counts as doing it, and how often (days and/or pages).", "error")
        else:
            conn.execute("INSERT INTO machine_schedules(machine_id,task,log_kind,every_days,every_pages) VALUES(?,?,?,?,?)",
                         (mid, task, kind, days or None, pages or None))
            conn.commit()
            flash("Reminder added.", "ok")
        return redirect(url_for("machine_detail", mid=mid))

    @app.route("/schedules/<int:sid>/delete", methods=["POST"])
    @admin_required
    def schedule_delete(sid):
        conn = get_db()
        s = conn.execute("SELECT * FROM machine_schedules WHERE id=?", (sid,)).fetchone() or abort(404)
        conn.execute("DELETE FROM machine_schedules WHERE id=?", (sid,))
        conn.commit()
        flash("Reminder removed.", "ok")
        return redirect(url_for("machine_detail", mid=s["machine_id"]))

    # ------------------------------------------------------------ expenses
    @app.route("/expenses")
    @admin_required
    def expenses_page():
        conn = get_db()
        month = request.args.get("month") or datetime.date.today().strftime("%Y-%m")
        try:
            start, end, label = reports.period_range("month", month)
        except ValueError:
            month = datetime.date.today().strftime("%Y-%m")
            start, end, label = reports.period_range("month", month)
        rows = conn.execute("SELECT e.*, COALESCE(s.name,'') supplier FROM expenses e LEFT JOIN suppliers s ON s.id=e.supplier_id "
                            "WHERE e.spent_at>=? AND e.spent_at<? ORDER BY e.spent_at DESC, e.id DESC", (start, end)).fetchall()
        bycat = conn.execute("SELECT category, SUM(amount) amount FROM expenses WHERE spent_at>=? AND spent_at<? GROUP BY category "
                             "ORDER BY amount DESC", (start, end)).fetchall()
        cats = sorted(set(db.EXPENSE_CATEGORIES) | {r["category"] for r in conn.execute("SELECT DISTINCT category FROM expenses")})
        return render_template("expenses.html", rows=rows, bycat=bycat, month=month, label=label, cats=cats, today=db.today(),
                               total=round(sum(r["amount"] for r in rows), 2),
                               suppliers=conn.execute("SELECT name FROM suppliers WHERE active=1 ORDER BY name").fetchall())

    @app.route("/expenses/save", methods=["POST"])
    @admin_required
    def expense_save():
        conn = get_db()
        eid, amount = request.form.get("id", ""), round(fnum(request.form.get("amount")), 2)
        cat, date = request.form.get("category", "").strip(), request.form.get("spent_at", "")
        try:
            datetime.date.fromisoformat(date)
        except ValueError:
            date = ""
        if amount <= 0 or not cat or not date:
            flash("Date, category and an amount above zero are required.", "error")
        else:
            vals = (date, cat, request.form.get("description", "").strip(), amount, inventory.get_supplier(conn, request.form.get("supplier")))
            if eid.isdigit():
                conn.execute("UPDATE expenses SET spent_at=?, category=?, description=?, amount=?, supplier_id=? WHERE id=?", vals + (int(eid),))
            else:
                conn.execute("INSERT INTO expenses(spent_at,category,description,amount,supplier_id,created_by) VALUES(?,?,?,?,?,?)",
                             vals + (g.user["id"],))
            db.audit(conn, g.user["id"], "expense_saved", "%s %.2f" % (cat, amount))
            conn.commit()
            flash("Expense saved.", "ok")
        return redirect(url_for("expenses_page", month=(date or db.today())[:7]))

    @app.route("/expenses/<int:eid>/delete", methods=["POST"])
    @admin_required
    def expense_delete(eid):
        conn = get_db()
        e = conn.execute("SELECT * FROM expenses WHERE id=?", (eid,)).fetchone() or abort(404)
        conn.execute("DELETE FROM expenses WHERE id=?", (eid,))
        db.audit(conn, g.user["id"], "expense_deleted", "%s %s %.2f %s" % (e["spent_at"], e["category"], e["amount"], e["description"] or ""))
        conn.commit()
        flash("Expense deleted.", "ok")
        return redirect(url_for("expenses_page", month=e["spent_at"][:7]))

    # ------------------------------------------------------------ receipts
    @app.route("/payments/<int:pid>/receipt")
    def receipt(pid):
        ctx = docs.receipt_context(get_db(), pid) or abort(404)
        if not ctx["payment"]["ar_no"]:
            abort(404)
        return render_template("receipt.html", **ctx)

    @app.route("/payments/<int:pid>/receipt.pdf")
    def receipt_pdf(pid):
        ctx = docs.receipt_context(get_db(), pid) or abort(404)
        if not ctx["payment"]["ar_no"]:
            abort(404)
        return Response(docs.receipt_pdf(ctx, os.path.join(app.static_folder, "logo.png")), mimetype="application/pdf",
                        headers={"Content-Disposition": "inline; filename=%s.pdf" % ctx["payment"]["ar_no"]})

    # ------------------------------------------------------------ reports
    @app.route("/reports")
    @admin_required
    def report_page():
        today = datetime.date.today()
        try:
            period, value, key, rfrom, rto = reports.parse_args(request.args, today)
            data = reports.sales_report(get_db(), period, value)
        except ValueError:
            flash("Invalid date range. Showing this month instead.", "error")
            period, value, key, rfrom, rto = reports.parse_args({}, today)
            data = reports.sales_report(get_db(), period, value)
        return render_template("reports.html", d=data, period=period, value=value, rkey=key, rfrom=rfrom.isoformat(),
                               rto=rto.isoformat(), ranges=reports.REPORT_RANGES, today=today.isoformat())

    @app.route("/reports/export")
    @admin_required
    def report_export():
        try:
            period, value, _k, _a, _b = reports.parse_args(request.args, datetime.date.today())
        except ValueError:
            flash("Invalid date range.", "error")
            return redirect(url_for("report_page"))
        conn = get_db()
        if request.args.get("fmt") == "csv":
            body, mime, ext = reports.orders_csv(conn, period, value), "text/csv", "csv"
        elif request.args.get("fmt") == "csv_online":
            body, mime, ext = reports.online_orders_csv(conn, period, value), "text/csv", "csv"
        else:
            body = reports.workbook_bytes(reports.build_report_workbook(reports.sales_report(conn, period, value)))
            mime, ext = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
        return Response(body, mimetype=mime, headers={"Content-Disposition": "attachment; filename=%s_%s.%s" % (
            "online" if request.args.get("fmt") == "csv_online" else "sales", value.replace("..", "_to_"), ext)})

    @app.route("/reports/categories")
    @admin_required
    def report_categories():
        today = datetime.date.today()
        a = request.args
        try:
            period, value, key, rfrom, rto = reports.parse_args(a, today)
        except ValueError:
            flash("Invalid date range. Showing this month instead.", "error")
            period, value, key, rfrom, rto = reports.parse_args({}, today)
        conn = get_db()
        sec = a.getlist("src") or ["w", "o"]
        sec = [x for x in sec if x in ("w", "o")] or ["w", "o"]
        cat, pid = a.get("cat", "").strip(), a.get("product", "").strip()
        start, end, label = reports.period_range(period, value)
        sections = reports.category_summary(conn, start, end, sec, cat, pid)
        for s in sections:
            s["chart"] = reports.cat_bars_html([(c["name"], c["sales"], "") for c in s["cats"][:8]])
        return render_template("report_categories.html", sections=sections, sel=sec, cat=cat, pid=pid, label=label, rkey=key,
                               rfrom=rfrom.isoformat(), rto=rto.isoformat(), ranges=reports.REPORT_RANGES,
                               catalog=reports.category_catalog(conn), UNCAT=reports.UNCAT)

    @app.route("/reports/categories/export")
    @admin_required
    def report_categories_export():
        try:
            period, value, _k, _a, _b = reports.parse_args(request.args, datetime.date.today())
        except ValueError:
            flash("Invalid date range.", "error")
            return redirect(url_for("report_categories"))
        a = request.args
        sec = [x for x in (a.getlist("src") or ["w", "o"]) if x in ("w", "o")] or ["w", "o"]
        start, end, label = reports.period_range(period, value)
        sections = reports.category_summary(get_db(), start, end, sec, a.get("cat", "").strip(), a.get("product", "").strip())
        if a.get("fmt") == "csv":
            body, mime, ext = reports.category_csv(sections), "text/csv", "csv"
        else:
            body = reports.workbook_bytes(reports.category_workbook(sections, label))
            mime, ext = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "xlsx"
        return Response(body, mimetype=mime, headers={"Content-Disposition": "attachment; filename=sales_by_category_%s.%s" % (
            value.replace("..", "_to_"), ext)})

    def tithes_args(src):
        """Read month range / year / pending-only from a query string or form. Returns (from, to, pending_only)."""
        default = reports.prev_month(datetime.date.today())
        year = (src.get("year") or "").strip()
        if year.isdigit() and len(year) == 4:
            m1, m2 = "%s-01" % year, "%s-12" % year
        else:
            m1 = src.get("from") or src.get("month") or default
            m2 = src.get("to") or m1
        for m in (m1, m2):
            datetime.datetime.strptime(m, "%Y-%m-%d" if len(m) == 10 else "%Y-%m")   # ValueError if malformed
        return m1, m2, src.get("pending") == "1"

    @app.route("/reports/tithes")
    @admin_required
    def tithes_page():
        try:
            m1, m2, pend = tithes_args(request.args)
            t = reports.tithes_report(get_db(), m1, m2, pend)
        except ValueError:
            flash("Invalid month.", "error")
            t = reports.tithes_report(get_db(), reports.prev_month(datetime.date.today()))
        today = datetime.date.today()
        lm = datetime.date.fromisoformat(reports.prev_month(today) + "-01")
        quick = [("Last month", lm.isoformat(), (today.replace(day=1) - datetime.timedelta(days=1)).isoformat()),
                 ("This month", today.replace(day=1).isoformat(), today.isoformat()),
                 ("This year", "%d-01-01" % today.year, today.isoformat()),
                 ("Last year", "%d-01-01" % (today.year - 1), "%d-12-31" % (today.year - 1))]
        return render_template("tithes.html", t=t, first_sat=reports.first_saturday(today.year, today.month), quick=quick)

    @app.route("/reports/tithes/mark", methods=["POST"])
    @admin_required
    def tithes_mark():
        conn = get_db()
        try:
            m1, m2, pend = tithes_args(request.form)
        except ValueError:
            flash("Invalid month.", "error")
            return redirect(url_for("tithes_page"))
        t = reports.tithes_report(conn, m1, m2)
        ids = set(t["all_keys"])
        shown = {r["key"] for r in reports.tithes_report(conn, m1, m2, pend)["rows"]}
        picked = set(request.form.getlist("order_id")) & ids
        action = request.form.get("action")
        targets, flag = {"all": (shown, 1), "set": (picked, 1), "unmark": (picked, 0)}.get(action, (set(), 0))
        for k in targets:
            conn.execute("UPDATE %s SET tithe_set_aside=? WHERE id=?" % ("online_orders" if k[0] == "o" else "orders"), (flag, int(k[1:])))
        db.audit(conn, g.user["id"], "tithes_mark", "%s..%s %s" % (m1, m2, action))
        conn.commit()
        flash(("%d order%s %s." % (len(targets), "" if len(targets) == 1 else "s", "marked as set aside" if flag else "unmarked"))
              if targets else "Nothing was selected.", "ok" if targets else "warn")
        return redirect(url_for("tithes_page", **{"from": m1, "to": m2, "pending": "1" if pend else None}))

    @app.route("/reports/tithes/export")
    @admin_required
    def tithes_export():
        try:
            m1, m2, pend = tithes_args(request.args)
        except ValueError:
            flash("Invalid month.", "error")
            return redirect(url_for("tithes_page"))
        t = reports.tithes_report(get_db(), m1, m2, pend)
        tag = t["month"] if t["month"] == t["to"] else "%s_to_%s" % (t["month"], t["to"])
        suffix = "_pending" if pend else ""
        if request.args.get("fmt") == "csv":
            return Response(reports.tithes_csv(t), mimetype="text/csv",
                            headers={"Content-Disposition": "attachment; filename=tithes_%s%s.csv" % (tag, suffix)})
        body = reports.workbook_bytes(reports.build_tithes_workbook(t))
        return Response(body, mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                        headers={"Content-Disposition": "attachment; filename=tithes_%s%s.xlsx" % (tag, suffix)})

    # ------------------------------------------------------------ admin
    @app.route("/admin", methods=["GET", "POST"])
    @admin_required
    def admin_page():
        conn = get_db()
        if request.method == "POST":
            for k in ("business_name", "business_address", "business_contact", "business_tin", "backup_dir"):
                db.set_setting(conn, k, request.form.get(k, "").strip())
            db.set_setting(conn, "down_payment_pct", min(max(fnum(request.form.get("down_payment_pct"), 50), 0), 100))
            db.set_setting(conn, "tithes_rate", max(fnum(request.form.get("tithes_rate"), 10), 0))
            db.set_setting(conn, "count_limit", max(fnum(request.form.get("count_limit"), 500), 0))
            db.set_setting(conn, "tithes_enabled", "1" if request.form.get("tithes_enabled") else "0")
            db.set_setting(conn, "keep_backups", max(int(fnum(request.form.get("keep_backups"), 30)), 1))
            conn.commit()
            flash("Settings saved.", "ok")
            return redirect(url_for("admin_page"))
        s = {k: db.get_setting(conn, k) for k in db.DEFAULT_SETTINGS}
        bdir = s["backup_dir"] or os.path.join(db.DATA_DIR, "backups")
        backups = sorted((f for f in os.listdir(bdir) if f.startswith("xcelarts_")), reverse=True)[:10] if os.path.isdir(bdir) else []
        return render_template("admin.html", s=s, backups=backups, bdir=bdir,
                               users=conn.execute("SELECT * FROM users ORDER BY role, name").fetchall())

    # ------------------------------------------------------------ appearance (central theme)
    _css_cache = {}

    def _base_css():
        path = os.path.join(app.static_folder, "style.css")
        st = os.stat(path)
        key = (st.st_mtime_ns, st.st_size)
        if _css_cache.get("key") != key:
            with open(path, encoding="utf-8") as fh:
                _css_cache.update(key=key, text=fh.read())
        return _css_cache["text"], key

    def _css_version():
        try:
            th = theme.load(get_db())
            return theme.version(th, _base_css()[1])
        except Exception:
            return "0"

    @app.route("/app.css")
    def app_css():
        th = theme.load(get_db())
        base, key = _base_css()
        body = theme.mode_rewrite(base, th["mode"]) + "\n" + theme.build_css(th)
        resp = Response(body, mimetype="text/css")
        resp.headers["Cache-Control"] = "no-cache"
        resp.set_etag(theme.version(th, key))
        return resp.make_conditional(request)

    @app.route("/admin/appearance", methods=["GET", "POST"])
    @admin_required
    def appearance_page():
        conn = get_db()
        if request.method == "POST":
            if request.form.get("action") == "reset":
                theme.reset(conn)
                conn.commit()
                flash("Appearance reset to the default look.", "ok")
                return redirect(url_for("appearance_page"))
            f = request.form
            raw = {k: f.get(k, "") for k in ("preset", "mode", "brand", "sidebar", "font", "size", "radius", "density")}
            for mode in ("light", "dark"):
                raw[mode] = {k: f.get("%s_%s" % (mode, k), "") for k in theme.KEYS}
            theme.save(conn, raw)
            conn.commit()
            flash("Appearance saved. It now applies to every page and every user.", "ok")
            return redirect(url_for("appearance_page"))
        return render_template("appearance.html", t=theme.load(conn), PRESETS=theme.PRESETS, FONTS=theme.FONTS, SIZES=list(theme.SIZES),
                               RADII=list(theme.RADII), SIDEBARS=theme.SIDEBARS, DEFAULT=theme.default_theme(),
                               FONT_STACKS={k: v[1] for k, v in theme.FONTS.items()}, RADIUS_K=theme.RADII)

    @app.route("/admin/backup", methods=["POST"])
    @admin_required
    def backup_now():
        path = db.backup_database(get_db())
        flash("Backup saved: %s" % path, "ok")
        return redirect(url_for("admin_page"))

    @app.route("/admin/import", methods=["POST"])
    @admin_required
    def import_excel():
        f = request.files.get("file")
        if not f or not f.filename.lower().endswith((".xlsx", ".xlsm")):
            flash("Choose the Excel (.xlsx) file to import.", "error")
            return redirect(url_for("admin_page"))
        conn = get_db()
        db.backup_database(conn)
        tmp = tempfile.mkdtemp()
        try:
            path = os.path.join(tmp, "import.xlsx")
            f.save(path)
            try:
                stats = importer.import_workbook(conn, path, g.user["id"])
            except Exception as e:  # unreadable or unexpected layout: nothing partial is kept
                conn.rollback()
                if isinstance(e, KeyError):
                    flash("This workbook is not in the old layout this button expects (sheets 'Project' and 'Online Shop'). "
                          "For the restructured workbook use Admin > Bulk import with the four upload files. Nothing was changed.", "error")
                else:
                    flash("Import failed: %s. A backup was made first and nothing was changed." % e, "error")
                return redirect(url_for("admin_page"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)   # Windows may still hold the file for a moment: never let that fail the request
        db.audit(conn, g.user["id"], "excel_import", str({k: v for k, v in stats.items() if k != "warnings"}))
        conn.commit()
        flash("Imported %(orders)d orders, %(payments)d payments, %(customers)d customers, %(materials)d materials "
              "(%(batches)d purchases, %(moves)d usage lines) and %(expenses)d expenses. "
              "%(skipped_existing)d orders already present; %(cost_pending)d orders still need a cost." % stats, "ok")
        for w in stats["warnings"]:
            flash(w, "warn")
        return redirect(url_for("admin_page"))

    @app.route("/admin/users/new", methods=["POST"])
    @admin_required
    def user_new():
        conn = get_db()
        un, name, pw = request.form.get("username", "").strip().lower(), request.form.get("name", "").strip(), request.form.get("password", "")
        role = request.form.get("role") if request.form.get("role") in ("admin", "staff") else "staff"
        if not un or not name or len(pw) < 6:
            flash("Username, name and a password of at least 6 characters are required.", "error")
        elif conn.execute("SELECT 1 FROM users WHERE username=?", (un,)).fetchone():
            flash("That username is taken.", "error")
        else:
            conn.execute("INSERT INTO users(username,name,password_hash,role,must_change) VALUES(?,?,?,?,1)",
                         (un, name, generate_password_hash(pw), role))
            conn.commit()
            flash("User created. They will be asked to change the password on first login.", "ok")
        return redirect(url_for("admin_page"))

    @app.route("/admin/users/<int:uid>", methods=["POST"])
    @admin_required
    def user_update(uid):
        conn = get_db()
        if request.form.get("action") == "reset":
            pw = request.form.get("password", "")
            if len(pw) < 6:
                flash("Password must be at least 6 characters.", "error")
            else:
                conn.execute("UPDATE users SET password_hash=?, must_change=1 WHERE id=?", (generate_password_hash(pw), uid))
                flash("Password reset.", "ok")
        elif request.form.get("action") == "toggle" and uid != g.user["id"]:
            conn.execute("UPDATE users SET active = 1-active WHERE id=?", (uid,))
            flash("User updated.", "ok")
        else:
            flash("You cannot deactivate your own account.", "error")
        conn.commit()
        return redirect(url_for("admin_page"))

    if start_background:
        threading.Thread(target=scheduler, daemon=True).start()
    return app


# ---------------------------------------------------------------- background jobs
def scheduler():
    """Nightly backup + first-Saturday tithes workbook. Runs inside the server process."""
    while True:
        try:
            conn = db.connect()
            bdir = db.get_setting(conn, "backup_dir") or os.path.join(db.DATA_DIR, "backups")
            stamp = datetime.date.today().strftime("%Y%m%d")
            if not any(f.startswith("xcelarts_" + stamp) for f in (os.listdir(bdir) if os.path.isdir(bdir) else [])):
                db.backup_database(conn)
            today = datetime.date.today()
            if db.get_setting(conn, "tithes_enabled", "1") == "1" and today >= reports.first_saturday(today.year, today.month):
                month = reports.prev_month(today)
                out = os.path.join(db.DATA_DIR, "reports")
                os.makedirs(out, exist_ok=True)
                path = os.path.join(out, "tithes_%s.xlsx" % month)
                if not os.path.exists(path):
                    with open(path, "wb") as f:
                        f.write(reports.workbook_bytes(reports.build_tithes_workbook(reports.tithes_report(conn, month))))
            conn.close()
        except Exception as e:
            print("scheduler error:", e)
        time.sleep(1800)


def lan_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


if __name__ == "__main__":
    application = create_app(start_background=True)
    port = int(os.environ.get("XA_PORT", "8000"))
    print("\n XcelArts is running.\n   On this PC:        http://localhost:%d\n   On other computers: http://%s:%d\n"
          "   First login: admin / admin (you will be asked to change it)\n" % (port, lan_ip(), port))
    try:
        from waitress import serve
        serve(application, host="0.0.0.0", port=port, threads=8)
    except ImportError:
        application.run(host="0.0.0.0", port=port, threaded=True)
