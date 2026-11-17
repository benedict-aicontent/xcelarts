"""Start over with the restructured product list: clears orders, customers, stock and the old product lists, then loads the
built-in product catalog. KEEPS users and passwords, settings, machines and maintenance logs, suppliers, the printer
Cost-per-page settings, and expenses you typed in yourself.

Run reset_data.bat (or:  python reset_data.py).  A backup of the database is saved first.
After this, upload the four files in this order: Inventory, Expenses, Walk-in orders, Online orders (Admin > Bulk import).
"""
import sys

import cpp
import db

WIPE = ("stock_outs", "stock_moves", "payments", "order_items", "orders", "customers",
        "online_payments", "online_order_items", "online_orders", "online_customers",
        "product_materials", "online_product_materials",
        "cpp_products", "cpp_recipe", "cpp_online_products", "cpp_online_recipe", "cpp_skip",
        "products", "online_products", "categories", "stock_batches")


def reset(conn):
    conn.execute("UPDATE machine_logs SET expense_id=NULL WHERE expense_id IN (SELECT id FROM expenses WHERE legacy_ref IS NOT NULL)")
    conn.execute("DELETE FROM expenses WHERE legacy_ref IS NOT NULL")       # the ones that came from an Excel upload
    for t in WIPE:
        conn.execute("DELETE FROM " + t)
    # materials: drop ALL of them, including the helper items Cost per page owns. Those helpers are created again below with fresh low
    # codes (M0001...), so they can never share a Material ID with the stock you upload (an old helper called M0291 used to swallow
    # the real material M0291 from the Inventory file).
    conn.execute("DELETE FROM cpp_items")
    conn.execute("DELETE FROM materials")
    conn.execute("UPDATE settings SET value='1' WHERE key='ar_next'")
    db.seed_catalog(conn)
    cpp.sync(conn)
    conn.commit()


def main():
    conn = db.connect()
    db.init_db(conn)
    if "--yes" not in sys.argv:
        print(__doc__)
        if input("Type YES to continue: ").strip() != "YES":
            print("Nothing was changed.")
            return 1
    path = db.backup_database(conn)
    print("Backup saved: %s" % path)
    reset(conn)
    n = conn.execute("SELECT (SELECT COUNT(*) FROM products) w, (SELECT COUNT(*) FROM online_products) o").fetchone()
    print("Done. %d walk-in and %d online products loaded. Now upload the four files (Admin > Bulk import)." % (n["w"], n["o"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
