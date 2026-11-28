"""Online shop section (Shopee / Lazada / ...): orders, customers and products kept apart from walk-in orders.
Material usage still comes out of the same inventory (stock_moves.online_order_id)."""
from flask import abort, flash, g, redirect, render_template, request, url_for

import cpp
import db
import inventory

LIST_SIZE = 100


def register(app, get_db, admin_required, fnum, money):
    def is_admin():
        return g.user["role"] == "admin"

    def catalog(conn):
        return [dict(r) for r in conn.execute(
            "SELECT id, name, category, unit_price price, COALESCE(description,'') descr FROM online_products WHERE active=1 "
            "ORDER BY sort_order, id")]

    def renumber(conn):
        """Keep one running order: categories by where their first product sits, products in their own order inside."""
        rows = conn.execute("SELECT id, category FROM online_products ORDER BY sort_order, id").fetchall()
        first = {}
        for i, r in enumerate(rows):
            first.setdefault(r["category"].lower(), i)
        rows = sorted(enumerate(rows), key=lambda t: (first[t[1]["category"].lower()], t[0]))
        for n, (_, r) in enumerate(rows, 1):
            conn.execute("UPDATE online_products SET sort_order=? WHERE id=?", (n, r["id"]))

    # ------------------------------------------------------------ orders list
    @app.route("/online")
    def online_home():
        return redirect(url_for("online_orders"))

    def online_filter(f):
        """WHERE parts for the Online orders list (also used by the export)."""
        where, args = ["1=1"], []
        if f["q"]:
            where.append("(o.order_no LIKE ? OR o.legacy_id LIKE ? OR o.platform_order_id LIKE ? OR cu.name LIKE ? OR "
                         "EXISTS(SELECT 1 FROM online_order_items i WHERE i.order_id=o.id AND i.description LIKE ?))")
            args += ["%" + f["q"] + "%"] * 5
        if f["status"] in db.ONLINE_STATUSES:
            where.append("o.status=?")
            args.append(f["status"])
        if f["platform"] in db.ONLINE_PLATFORMS:
            where.append("o.platform=?")
            args.append(f["platform"])
        if f["frm"]:
            where.append("o.order_date>=?")
            args.append(f["frm"])
        if f["to"]:
            where.append("o.order_date<=?")
            args.append(f["to"])
        if f["show"] == "customer":
            where.append("cu.is_placeholder=1")
        elif f["show"] == "cost":
            where.append("o.cost_pending=1 AND o.status<>'Cancelled'")
        elif f["show"] == "unpaid":
            where.append("o.total-o.amount_paid>0.009 AND o.status<>'Cancelled'")
        if f.get("valid"):
            where.append("o.status<>'Cancelled'")
        if f.get("product") not in (None, ""):
            if f["product"] == "0":
                where.append("EXISTS(SELECT 1 FROM online_order_items i WHERE i.order_id=o.id AND i.product_id IS NULL)")
            elif f["product"].isdigit():
                where.append("EXISTS(SELECT 1 FROM online_order_items i WHERE i.order_id=o.id AND i.product_id=?)")
                args.append(int(f["product"]))
        if f.get("category"):
            if f["category"] == "Uncategorized":
                where.append("EXISTS(SELECT 1 FROM online_order_items i WHERE i.order_id=o.id AND i.product_id IS NULL)")
            else:
                where.append("EXISTS(SELECT 1 FROM online_order_items i JOIN online_products p ON p.id=i.product_id "
                             "WHERE i.order_id=o.id AND p.category=?)")
                args.append(f["category"])
        return where, args

    app.online_filter = online_filter

    @app.route("/online/orders")
    def online_orders():
        conn = get_db()
        f = {k: request.args.get(k, "").strip() for k in ("q", "status", "platform", "frm", "to", "show", "product", "category", "valid")}
        if f["show"] == "cost" and not is_admin():
            f["show"] = ""
        where, args = online_filter(f)
        page = max(int(fnum(request.args.get("page"), 1)), 1)
        base = " FROM online_orders o JOIN online_customers cu ON cu.id=o.customer_id WHERE " + " AND ".join(where)
        total = conn.execute("SELECT COUNT(*) n" + base, args).fetchone()["n"]
        rows = conn.execute(
            "SELECT o.*, cu.name customer, cu.is_placeholder, (SELECT GROUP_CONCAT(description, ', ') FROM online_order_items i "
            "WHERE i.order_id=o.id) items" + base + " ORDER BY o.order_date DESC, o.id DESC LIMIT ? OFFSET ?",
            args + [LIST_SIZE, (page - 1) * LIST_SIZE]).fetchall()
        counts = conn.execute(
            "SELECT SUM(cu.is_placeholder=1) need_customer, SUM(o.cost_pending=1 AND o.status<>'Cancelled') need_cost "
            "FROM online_orders o JOIN online_customers cu ON cu.id=o.customer_id").fetchone()
        st = conn.execute(
            "SELECT COALESCE(SUM(o.status<>'Cancelled'),0) sold_n, COALESCE(SUM(CASE WHEN o.status<>'Cancelled' THEN o.total END),0) sales, "
            "COALESCE(SUM(o.status='Released'),0) rel_n, COALESCE(SUM(CASE WHEN o.status='Released' THEN o.total END),0) rel_amt, "
            "COALESCE(SUM(o.status<>'Cancelled' AND o.total-o.amount_paid>0.009),0) unpaid_n, "
            "COALESCE(SUM(CASE WHEN o.status<>'Cancelled' AND o.total-o.amount_paid>0.009 THEN o.total-o.amount_paid END),0) unpaid_amt, "
            "COALESCE(SUM(o.cost_pending=1 AND o.status<>'Cancelled'),0) cost_n" + base, args).fetchone()
        return render_template("online_orders.html", rows=rows, f=f, page=page, total=total, size=LIST_SIZE, st=st,
                               need_customer=counts["need_customer"] or 0, need_cost=counts["need_cost"] or 0)

    # ------------------------------------------------------------ order form
    def parse_items(form):
        items = []
        pids, descs = form.getlist("item_product"), form.getlist("item_desc")
        qtys, prices, costs = form.getlist("item_qty"), form.getlist("item_price"), form.getlist("item_cost")
        for i in range(len(qtys)):
            qty, price = fnum(qtys[i]), fnum(prices[i] if i < len(prices) else 0)
            desc = (descs[i] if i < len(descs) else "").strip()
            pid = int(pids[i]) if i < len(pids) and pids[i].isdigit() else None
            if qty <= 0 and price == 0 and not desc and pid is None:
                continue
            items.append({"product_id": pid, "description": desc, "qty": qty, "price": price,
                          "cost": max(fnum(costs[i]), 0) if i < len(costs) else 0})
        return items

    @app.route("/online/orders/new", methods=["GET", "POST"])
    @app.route("/online/orders/<int:oid>/edit", methods=["GET", "POST"])
    def online_order_form(oid=None):
        conn, admin = get_db(), is_admin()
        order = conn.execute("SELECT * FROM online_orders WHERE id=?", (oid,)).fetchone() if oid else None
        if oid and not order:
            abort(404)
        if order and (order["status"] == "Cancelled" or (not admin and order["status"] not in ("Confirmed",))):
            flash("This order can no longer be edited.", "error")
            return redirect(url_for("online_order_detail", oid=oid))
        old = conn.execute("SELECT * FROM online_order_items WHERE order_id=? ORDER BY id", (oid,)).fetchall() if oid else []
        if request.method == "POST":
            items, err = parse_items(request.form), None
            if not items or any(i["qty"] <= 0 or i["price"] < 0 for i in items):
                err = "Add at least one item with a quantity above zero."
            discount = max(fnum(request.form.get("discount")), 0)
            subtotal = sum(round(i["qty"] * i["price"], 2) for i in items)
            if not err and discount > subtotal:
                err = "Discount cannot be more than the subtotal."
            if not err and order and subtotal - discount < order["amount_paid"] - 0.004:
                err = "New total is less than what was already paid (%s)." % money(order["amount_paid"])
            cust = request.form.get("customer_id", "")
            if not err and cust == "new":
                nm = request.form.get("new_name", "").strip()
                if not nm:
                    err = "Enter the new customer's name."
                else:
                    cust = conn.execute("INSERT INTO online_customers(name,platform,phone) VALUES(?,?,?)",
                                        (nm, request.form.get("platform"), request.form.get("new_phone", "").strip())).lastrowid
            elif not cust.isdigit():
                cust = db.online_placeholder(conn)
            date = request.form.get("order_date") or db.today()
            if err:
                conn.rollback()
                flash(err, "error")
            else:
                platform = request.form.get("platform")
                platform = platform if platform in db.ONLINE_PLATFORMS else "Other"
                fields = (int(cust), platform, request.form.get("platform_order_id", "").strip() or None,
                          request.form.get("invoice_no", "").strip() or None, date, discount,
                          request.form.get("notes", "").strip())
                if order:
                    conn.execute("UPDATE online_orders SET customer_id=?, platform=?, platform_order_id=?, invoice_no=?, "
                                 "order_date=?, discount=?, notes=? WHERE id=?", fields + (oid,))
                    conn.execute("DELETE FROM online_order_items WHERE order_id=?", (oid,))
                else:
                    oid = conn.execute("INSERT INTO online_orders(customer_id,platform,platform_order_id,invoice_no,order_date,"
                                       "discount,notes,status,staff_id,materials_deducted) VALUES(?,?,?,?,?,?,?,'Confirmed',?,0)",
                                       fields + (g.user["id"],)).lastrowid
                for n, i in enumerate(items):
                    cost = i["cost"] if admin else (old[n]["cost"] if n < len(old) else 0)
                    desc = i["description"]
                    if not desc and i["product_id"]:
                        desc = conn.execute("SELECT name FROM online_products WHERE id=?", (i["product_id"],)).fetchone()["name"]
                    conn.execute("INSERT INTO online_order_items(order_id,product_id,description,qty,unit_price,line_total,cost) "
                                 "VALUES(?,?,?,?,?,?,?)", (oid, i["product_id"], desc, i["qty"], i["price"],
                                                           round(i["qty"] * i["price"], 2), cost))
                db.recalc_online(conn, oid)
                if not order:
                    conn.execute("UPDATE online_orders SET cost_pending=1 WHERE id=? AND cost<=0", (oid,))
                    if request.form.get("paid_now"):
                        t = conn.execute("SELECT total FROM online_orders WHERE id=?", (oid,)).fetchone()["total"]
                        m = request.form.get("paid_method")
                        conn.execute("INSERT INTO online_payments(order_id,method,amount,reference_no,received_by,paid_at) "
                                     "VALUES(?,?,?,?,?,?)", (oid, m if m in db.ONLINE_INPUT_METHODS else "platform", t,
                                                             request.form.get("platform_order_id", "").strip() or None,
                                                             g.user["id"], db.now()))
                        db.recalc_online(conn, oid)
                db.audit(conn, g.user["id"], "online_order_saved", str(oid))
                conn.commit()
                flash("Online order saved.", "ok")
                return redirect(url_for("online_order_detail", oid=oid))
        customers = conn.execute("SELECT id, name, platform FROM online_customers WHERE is_placeholder=0 "
                                 "ORDER BY name COLLATE NOCASE").fetchall()
        return render_template("online_order_form.html", o=order, items=old, customers=customers, catalog=catalog(conn),
                               today=db.today(), pre_customer=order["customer_id"] if order else None)

    # ------------------------------------------------------------ order detail
    @app.route("/online/orders/<int:oid>")
    def online_order_detail(oid):
        conn = get_db()
        o = conn.execute("SELECT o.*, cu.name customer, cu.is_placeholder, cu.phone, u.name staff FROM online_orders o "
                         "JOIN online_customers cu ON cu.id=o.customer_id LEFT JOIN users u ON u.id=o.staff_id WHERE o.id=?",
                         (oid,)).fetchone() or abort(404)
        items = conn.execute("SELECT i.*, p.category FROM online_order_items i LEFT JOIN online_products p ON p.id=i.product_id "
                             "WHERE i.order_id=? ORDER BY i.id", (oid,)).fetchall()
        pays = conn.execute("SELECT p.*, u.name by_name FROM online_payments p LEFT JOIN users u ON u.id=p.received_by "
                            "WHERE p.order_id=? ORDER BY p.id", (oid,)).fetchall()
        moves = conn.execute("SELECT sm.*, m.code, m.name material, m.unit, b.code pur FROM stock_moves sm "
                             "JOIN materials m ON m.id=sm.material_id LEFT JOIN stock_batches b ON b.id=sm.batch_id "
                             "WHERE sm.online_order_id=? AND sm.kind='used' ORDER BY sm.id", (oid,)).fetchall()
        mats = [db.material_label(r["code"], r["name"]) for r in
                conn.execute("SELECT code, name FROM materials WHERE active=1 AND id NOT IN (SELECT material_id FROM cpp_items) ORDER BY name COLLATE NOCASE, code")]
        customers = conn.execute("SELECT id, name FROM online_customers WHERE is_placeholder=0 ORDER BY name COLLATE NOCASE").fetchall()
        rate = float(db.get_setting(conn, "tithes_rate", "10"))
        return render_template("online_order_detail.html", o=o, items=items, pays=pays, moves=moves, mats=mats,
                               customers=customers, mat_cost=round(sum(m["amount"] for m in moves), 2),
                               balance=round(o["total"] - o["amount_paid"], 2), next_status=db.ONLINE_NEXT.get(o["status"]),
                               tithe=round((o["total"] - o["cost"]) * rate / 100, 2))

    @app.route("/online/orders/<int:oid>/status", methods=["POST"])
    def online_order_status(oid):
        conn = get_db()
        o = conn.execute("SELECT * FROM online_orders WHERE id=?", (oid,)).fetchone() or abort(404)
        to = request.form.get("to")
        ok = to in db.ONLINE_STATUSES and to != o["status"] and (
            is_admin() or to == db.ONLINE_NEXT.get(o["status"]) or (to == "Cancelled" and o["amount_paid"] == 0))
        if not ok:
            flash("That status change is not allowed.", "error")
        else:
            conn.execute("UPDATE online_orders SET status=? WHERE id=?", (to, oid))
            if to == "In Production":
                used, short, skipped = inventory.deduct_for_online_order(conn, oid, g.user["id"])
                if used:
                    flash("Stock deducted: " + "; ".join(used) + ".", "ok")
                if short:
                    flash("Not enough recorded stock for: %s. Stock now shows negative - check the count." % ", ".join(short), "warn")
                norec = [r["n"] for r in conn.execute(
                    "SELECT DISTINCT COALESCE(p.name, i.description) n FROM online_order_items i LEFT JOIN online_products p ON p.id=i.product_id "
                    "WHERE i.order_id=? AND (i.product_id IS NULL OR i.product_id NOT IN (SELECT product_id FROM online_product_materials))", (oid,))]
                if norec:
                    flash("No materials recipe for: %s. Add the product in Cost per page (or add its materials by hand), "
                          "otherwise ink and electricity are not counted." % ", ".join(norec), "warn")
                if skipped:
                    flash("Already added by hand, so not added again: %s." % ", ".join(skipped), "warn")
            db.audit(conn, g.user["id"], "online_status", "%s: %s -> %s" % (o["order_no"], o["status"], to))
            conn.commit()
        return redirect(url_for("online_order_detail", oid=oid))

    @app.route("/online/orders/<int:oid>/customer", methods=["POST"])
    def online_set_customer(oid):
        """Fill in the real buyer later (the order starts under the shared "Online" customer)."""
        conn = get_db()
        o = conn.execute("SELECT * FROM online_orders WHERE id=?", (oid,)).fetchone() or abort(404)
        cust, name = request.form.get("customer_id", ""), request.form.get("new_name", "").strip()
        if name:
            cust = conn.execute("INSERT INTO online_customers(name,platform,phone) VALUES(?,?,?)",
                                (name, o["platform"], request.form.get("new_phone", "").strip())).lastrowid
        if str(cust).isdigit() and conn.execute("SELECT 1 FROM online_customers WHERE id=?", (cust,)).fetchone():
            conn.execute("UPDATE online_orders SET customer_id=? WHERE id=?", (cust, oid))
            db.audit(conn, g.user["id"], "online_customer_set", "%s -> customer %s" % (o["order_no"], cust))
            conn.commit()
            flash("Customer updated.", "ok")
        else:
            flash("Pick a customer or type a new name.", "error")
        return redirect(url_for("online_order_detail", oid=oid))

    @app.route("/online/orders/<int:oid>/payment", methods=["POST"])
    def online_add_payment(oid):
        conn = get_db()
        o = conn.execute("SELECT * FROM online_orders WHERE id=?", (oid,)).fetchone() or abort(404)
        amount, method = round(fnum(request.form.get("amount")), 2), request.form.get("method")
        bal = round(o["total"] - o["amount_paid"], 2)
        if o["status"] == "Cancelled":
            flash("This order is cancelled.", "error")
        elif method not in db.ONLINE_INPUT_METHODS or amount <= 0:
            flash("Choose a method and enter an amount above zero.", "error")
        elif amount > bal + 0.004:
            flash("Amount is more than the remaining balance (%s)." % money(bal), "error")
        else:
            conn.execute("INSERT INTO online_payments(order_id,method,amount,reference_no,received_by,paid_at) VALUES(?,?,?,?,?,?)",
                         (oid, method, amount, request.form.get("reference_no", "").strip() or None, g.user["id"], db.now()))
            db.recalc_online(conn, oid)
            db.audit(conn, g.user["id"], "online_payment", "order %s: %s %s" % (o["order_no"], method, amount))
            conn.commit()
            flash("Payment recorded.", "ok")
        return redirect(url_for("online_order_detail", oid=oid))

    @app.route("/online/payments/<int:pid>/void", methods=["POST"])
    @admin_required
    def online_void_payment(pid):
        conn = get_db()
        p = conn.execute("SELECT * FROM online_payments WHERE id=?", (pid,)).fetchone() or abort(404)
        reason = request.form.get("reason", "").strip()
        if not reason:
            flash("A reason is required to void a payment.", "error")
        else:
            conn.execute("UPDATE online_payments SET voided=1, void_reason=? WHERE id=?", (reason, pid))
            conn.execute("UPDATE online_orders SET paid_in_full_at=NULL WHERE id=?", (p["order_id"],))
            db.recalc_online(conn, p["order_id"])
            db.audit(conn, g.user["id"], "online_payment_void", "payment %s: %s" % (pid, reason))
            conn.commit()
            flash("Payment voided.", "ok")
        return redirect(url_for("online_order_detail", oid=p["order_id"]))

    @app.route("/online/orders/<int:oid>/costs", methods=["POST"])
    @admin_required
    def online_save_costs(oid):
        conn = get_db()
        for iid, cost in zip(request.form.getlist("item_id"), request.form.getlist("cost")):
            conn.execute("UPDATE online_order_items SET cost=? WHERE id=? AND order_id=?", (max(fnum(cost), 0), iid, oid))
        # "No extra cost" is a valid answer: ticking it clears the Needs-cost flag even when the total is 0
        conn.execute("UPDATE online_orders SET cost_pending=0 WHERE id=?", (oid,))
        db.recalc_online(conn, oid)
        conn.commit()
        flash("Costs saved.", "ok")
        return redirect(url_for("online_order_detail", oid=oid))

    @app.route("/online/orders/<int:oid>/materials", methods=["POST"])
    def online_add_usage(oid):
        conn = get_db()
        o = conn.execute("SELECT * FROM online_orders WHERE id=?", (oid,)).fetchone() or abort(404)
        m, merr = db.find_material(conn, request.form.get("material", ""))
        qty = fnum(request.form.get("qty"))
        if o["status"] == "Cancelled":
            flash("This order is cancelled.", "error")
        elif not m or qty <= 0:
            flash(merr or "Enter a quantity above zero.", "error")
        else:
            cost, over = inventory.consume(conn, m["id"], qty, None, g.user["id"], online_order_id=oid,
                                           note=request.form.get("note", "").strip() or None)
            db.audit(conn, g.user["id"], "material_used", "online %s: %s x %s" % (o["order_no"], qty, m["name"]))
            conn.commit()
            flash("Added %g x %s." % (qty, m["name"]) + (" Stock is now negative - please check the count." if over else ""),
                  "warn" if over else "ok")
        return redirect(url_for("online_order_detail", oid=oid))

    # ------------------------------------------------------------ customers
    @app.route("/online/customers")
    def online_customers():
        conn, q = get_db(), request.args.get("q", "").strip()
        sql = ("SELECT cu.*, COUNT(o.id) orders, COALESCE(SUM(CASE WHEN o.status<>'Cancelled' THEN o.total END),0) sales, "
               "COALESCE(SUM(CASE WHEN o.status<>'Cancelled' THEN o.total-o.amount_paid END),0) balance "
               "FROM online_customers cu LEFT JOIN online_orders o ON o.customer_id=cu.id WHERE 1=1")
        args = []
        if q:
            sql += " AND (cu.name LIKE ? OR cu.phone LIKE ? OR cu.code LIKE ?)"
            args = ["%" + q + "%"] * 3
        rows = conn.execute(sql + " GROUP BY cu.id ORDER BY cu.is_placeholder DESC, cu.name COLLATE NOCASE LIMIT 500", args).fetchall()
        return render_template("online_customers.html", rows=rows, q=q)

    @app.route("/online/customers/<int:cid>", methods=["GET", "POST"])
    def online_customer(cid):
        conn = get_db()
        c = conn.execute("SELECT * FROM online_customers WHERE id=?", (cid,)).fetchone() or abort(404)
        if request.method == "POST" and not c["is_placeholder"]:
            name = request.form.get("name", "").strip()
            if not name:
                flash("Name is required.", "error")
            else:
                conn.execute("UPDATE online_customers SET name=?, platform=?, phone=?, address=?, notes=? WHERE id=?",
                             (name, request.form.get("platform", "").strip(), request.form.get("phone", "").strip(),
                              request.form.get("address", "").strip(), request.form.get("notes", "").strip(), cid))
                conn.commit()
                flash("Customer saved.", "ok")
            return redirect(url_for("online_customer", cid=cid))
        orders = conn.execute("SELECT * FROM online_orders WHERE customer_id=? ORDER BY order_date DESC, id DESC LIMIT 200", (cid,)).fetchall()
        return render_template("online_customer.html", c=c, orders=orders,
                               balance=sum(o["total"] - o["amount_paid"] for o in orders if o["status"] != "Cancelled"))

    @app.route("/online/customers/new", methods=["POST"])
    def online_customer_new():
        conn, name = get_db(), request.form.get("name", "").strip()
        if not name:
            flash("Name is required.", "error")
            return redirect(url_for("online_customers"))
        cid = conn.execute("INSERT INTO online_customers(name,platform,phone) VALUES(?,?,?)",
                           (name, request.form.get("platform", "").strip(), request.form.get("phone", "").strip())).lastrowid
        conn.commit()
        flash("Customer added.", "ok")
        return redirect(url_for("online_customer", cid=cid))

    # ------------------------------------------------------------ products
    @app.route("/online/products")
    def online_products():
        rows = get_db().execute(
            "SELECT p.*, COALESCE(SUM(CASE WHEN o.status<>'Cancelled' THEN i.qty END),0) qty_sold, "
            "COALESCE(SUM(CASE WHEN o.status<>'Cancelled' THEN i.line_total END),0) sales FROM online_products p "
            "LEFT JOIN online_order_items i ON i.product_id=p.id LEFT JOIN online_orders o ON o.id=i.order_id "
            "GROUP BY p.id ORDER BY p.sort_order, p.id").fetchall()
        groups = {}
        for r in rows:
            groups.setdefault(r["category"], []).append(r)
        cats = list(groups)
        return render_template("online_products.html", groups=[(c, groups[c]) for c in cats], cats=cats)

    @app.route("/online/products/new", methods=["GET", "POST"])
    @app.route("/online/products/<int:pid>/edit", methods=["GET", "POST"])
    @admin_required
    def online_product_form(pid=None):
        """Same New / Edit form as walk-in products: price, minimum qty, notes and the recipe taken out of stock."""
        conn = get_db()
        row = conn.execute("SELECT * FROM online_products WHERE id=?", (pid,)).fetchone() if pid else None
        if pid and not row:
            abort(404)
        if request.method == "POST":
            name, cat = request.form.get("name", "").strip(), request.form.get("category", "").strip() or "General"
            ptype = request.form.get("pricing_type", "fixed")
            if not name or ptype not in db.PRICING_TYPES:
                flash("Name and a valid pricing type are required.", "error")
            else:
                vals = (cat, name, ptype, max(fnum(request.form.get("unit_price")), 0), max(int(fnum(request.form.get("min_qty"), 1)), 1),
                        request.form.get("notes", "").strip(), 1 if request.form.get("active") else 0)
                descr = request.form.get("description", "").strip()
                if pid:
                    conn.execute("UPDATE online_products SET category=?, name=?, pricing_type=?, unit_price=?, min_qty=?, notes=?, active=?, "
                                 "description=? WHERE id=?", vals + (descr, pid))
                    if row["category"] != cat:
                        conn.execute("UPDATE online_products SET sort_order=1000000 WHERE id=?", (pid,))
                else:
                    pid = conn.execute("INSERT INTO online_products(category,name,pricing_type,unit_price,min_qty,notes,active,sort_order,description) "
                                       "VALUES(?,?,?,?,?,?,?,1000000,?)", vals + (descr,)).lastrowid
                renumber(conn)
                conn.execute("DELETE FROM online_product_materials WHERE product_id=? AND material_id NOT IN "
                             "(SELECT material_id FROM cpp_online_recipe WHERE product_id=?)", (pid, pid))
                seen = set()
                for mname, mqty in zip(request.form.getlist("recipe_material"), request.form.getlist("recipe_qty")):
                    m, _err = db.find_material(conn, mname, active_only=False)
                    if m and m["id"] not in seen and fnum(mqty) > 0:
                        seen.add(m["id"])
                        conn.execute("INSERT INTO online_product_materials(product_id,material_id,qty_per_unit) VALUES(?,?,?)",
                                     (pid, m["id"], fnum(mqty)))
                cpp.sync(conn)
                db.audit(conn, g.user["id"], "online_product_saved", name)
                conn.commit()
                flash("Online product saved.", "ok")
                return redirect(url_for("online_products"))
        cats = [r["c"] for r in conn.execute("SELECT DISTINCT category c FROM online_products ORDER BY c COLLATE NOCASE")]
        recipe = conn.execute("SELECT m.code, m.name, m.unit, pm.qty_per_unit FROM online_product_materials pm JOIN materials m ON m.id=pm.material_id "
                              "WHERE pm.product_id=? AND pm.material_id NOT IN (SELECT material_id FROM cpp_online_recipe WHERE product_id=?) "
                              "ORDER BY m.name", (pid, pid)).fetchall() if pid else []
        cppinfo = conn.execute("SELECT * FROM cpp_online_products WHERE product_id=?", (pid,)).fetchone() if pid else None
        cppbd = cpp.product_breakdown(conn, dict(cppinfo)) if cppinfo else None
        mats = [db.material_label(r["code"], r["name"]) for r in conn.execute(
            "SELECT code, name FROM materials WHERE active=1 AND id NOT IN (SELECT material_id FROM cpp_items) ORDER BY name COLLATE NOCASE, code")]
        return render_template("product_form.html", p=row, cats=cats, ptypes=db.PRICING_TYPES, recipe=recipe, mats=mats,
                               cppinfo=cppinfo, cppbd=cppbd, online=True, pct=float(db.get_setting(conn, "down_payment_pct", "50")))

    @app.route("/online/products/save", methods=["POST"])
    @admin_required
    def online_product_save():
        conn = get_db()
        name, cat = request.form.get("name", "").strip(), request.form.get("category", "").strip() or "General"
        pid = request.form.get("id", "")
        if not name:
            flash("Product name is required.", "error")
        elif pid.isdigit():
            old = conn.execute("SELECT category FROM online_products WHERE id=?", (int(pid),)).fetchone()
            conn.execute("UPDATE online_products SET name=?, category=?, unit_price=?, notes=?, active=? WHERE id=?",
                         (name, cat, max(fnum(request.form.get("unit_price")), 0), request.form.get("notes", "").strip(),
                          1 if request.form.get("active") else 0, int(pid)))
            if old and old["category"] != cat:  # moved to another category: list it last there
                conn.execute("UPDATE online_products SET sort_order=1000000 WHERE id=?", (int(pid),))
                renumber(conn)
            conn.commit()
            flash("Product saved.", "ok")
        else:
            conn.execute("INSERT INTO online_products(name,category,unit_price,notes,sort_order) VALUES(?,?,?,?,1000000)",
                         (name, cat, max(fnum(request.form.get("unit_price")), 0), request.form.get("notes", "").strip()))
            renumber(conn)
            conn.commit()
            flash("Product added.", "ok")
        return redirect(url_for("online_products"))

    @app.route("/online/products/reorder", methods=["POST"])
    @admin_required
    def online_products_reorder():
        """Save the arrangement sent by the drag-and-drop page: a list of {ids} blocks (one per category) in the order shown."""
        conn = get_db()
        try:
            blocks = [[int(x) for x in b.get("ids", [])] for b in (request.get_json(silent=True) or {}).get("order", [])]
        except (TypeError, ValueError, AttributeError):
            abort(400, "Bad order data.")
        n = 0
        for ids in blocks:
            for pid in ids:
                n += 1
                conn.execute("UPDATE online_products SET sort_order=? WHERE id=?", (n, pid))
        renumber(conn)
        db.audit(conn, g.user["id"], "online_products_reordered")
        conn.commit()
        return {"ok": True}
