"""Database layer: schema, connection, settings, seed data."""
import datetime
import glob
import os
import re
import sqlite3

from werkzeug.security import generate_password_hash

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("XA_DATA", os.path.join(BASE_DIR, "data"))
DB_PATH = os.path.join(DATA_DIR, "xcelarts.db")

STATUSES = ["Quotation", "Confirmed", "In Production", "Ready", "Released", "Cancelled"]
NEXT_STATUS = {"Quotation": "Confirmed", "Confirmed": "In Production",
               "In Production": "Ready", "Ready": "Released"}
PAY_METHODS = {"cash": "Cash", "gcash": "GCash", "maya": "Maya",
               "bank": "Bank Transfer", "platform": "Online platform payout", "unspecified": "Unspecified (imported)"}
INPUT_METHODS = ["cash", "gcash", "maya", "bank"]
ONLINE_INPUT_METHODS = ["platform", "gcash", "maya", "bank", "cash"]
# Stock out reasons: (label, counts as business expense?, staff may record?)
STOCKOUT_REASONS = {"personal": ("Personal use (owner)", False, False), "gift": ("Gift / sponsorship", True, False),
                    "sample": ("Sample", True, True), "waste": ("Waste / reject", True, True),
                    "damaged": ("Damaged / expired", True, True)}
ONLINE_PLATFORMS = ["Shopee", "Lazada", "TikTok", "Facebook", "Other"]
ONLINE_STATUSES = ["Confirmed", "In Production", "Ready", "Released", "Cancelled"]
ONLINE_NEXT = {"Confirmed": "In Production", "In Production": "Ready", "Ready": "Released"}
ONLINE_PLACEHOLDER = "Online"   # customer used until the real username/name is filled in
CHANNELS = ["Walk-in", "Facebook", "Shopee", "Lazada", "TikTok", "Other"]
PRICING_TYPES = ["fixed", "per_piece", "per_page", "set", "custom"]
VALID_SALE = "status NOT IN ('Quotation','Cancelled')"
VALID = VALID_SALE

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY,
  username TEXT UNIQUE NOT NULL,
  name TEXT NOT NULL,
  password_hash TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('admin','staff')),
  active INTEGER NOT NULL DEFAULT 1,
  must_change INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS customers(
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  phone TEXT, address TEXT, notes TEXT,
  is_walkin INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));

CREATE TABLE IF NOT EXISTS categories(
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  sort_order INTEGER NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS products(
  id INTEGER PRIMARY KEY,
  category_id INTEGER NOT NULL REFERENCES categories(id),
  name TEXT NOT NULL,
  pricing_type TEXT NOT NULL DEFAULT 'fixed',
  unit_price REAL NOT NULL DEFAULT 0,
  min_qty INTEGER NOT NULL DEFAULT 1,
  notes TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  sort_order INTEGER NOT NULL DEFAULT 0,
  needs_down_payment INTEGER NOT NULL DEFAULT 1,
  description TEXT);

CREATE TABLE IF NOT EXISTS orders(
  id INTEGER PRIMARY KEY,
  order_no TEXT UNIQUE NOT NULL,
  legacy_id TEXT UNIQUE,
  customer_id INTEGER NOT NULL REFERENCES customers(id),
  channel TEXT NOT NULL DEFAULT 'Walk-in',
  external_ref TEXT,
  status TEXT NOT NULL DEFAULT 'Confirmed',
  order_date TEXT NOT NULL,
  due_date TEXT,
  staff_id INTEGER REFERENCES users(id),
  subtotal REAL NOT NULL DEFAULT 0,
  discount REAL NOT NULL DEFAULT 0,
  total REAL NOT NULL DEFAULT 0,
  amount_paid REAL NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0,
  cost_pending INTEGER NOT NULL DEFAULT 0,
  notes TEXT,
  paid_in_full_at TEXT,
  tithe_set_aside INTEGER NOT NULL DEFAULT 0,
  materials_deducted INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
CREATE INDEX IF NOT EXISTS ix_orders_date ON orders(order_date);
CREATE INDEX IF NOT EXISTS ix_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS ix_orders_status ON orders(status);
CREATE INDEX IF NOT EXISTS ix_orders_paid ON orders(paid_in_full_at);

CREATE TABLE IF NOT EXISTS order_items(
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  product_id INTEGER REFERENCES products(id),
  description TEXT,
  legacy_type TEXT,
  qty REAL NOT NULL DEFAULT 1,
  unit_price REAL NOT NULL DEFAULT 0,
  line_total REAL NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_items_order ON order_items(order_id);

CREATE TABLE IF NOT EXISTS payments(
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES orders(id),
  method TEXT NOT NULL,
  amount REAL NOT NULL,
  reference_no TEXT,
  ar_no TEXT UNIQUE,
  received_by INTEGER REFERENCES users(id),
  paid_at TEXT NOT NULL,
  voided INTEGER NOT NULL DEFAULT 0,
  void_reason TEXT);
CREATE INDEX IF NOT EXISTS ix_pay_order ON payments(order_id);
CREATE INDEX IF NOT EXISTS ix_pay_date ON payments(paid_at);

CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);

CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY,
  at TEXT NOT NULL DEFAULT (datetime('now','localtime')),
  user_id INTEGER, action TEXT NOT NULL, detail TEXT);

-- Phase 2: inventory (every purchase is a batch with its own unit cost; usage is taken oldest-first)
CREATE TABLE IF NOT EXISTS suppliers(
  id INTEGER PRIMARY KEY,
  name TEXT UNIQUE NOT NULL,
  contact TEXT, notes TEXT,
  active INTEGER NOT NULL DEFAULT 1);

CREATE TABLE IF NOT EXISTS materials(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE,                         -- permanent unique ID shown to people, e.g. M0042 (names may repeat)
  name TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT 'pcs',
  reorder_level REAL NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  track_stock INTEGER NOT NULL DEFAULT 1,   -- 0 = overhead allowance (ink, electricity...): costs count, stock is not tracked
  notes TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));

CREATE TABLE IF NOT EXISTS machines(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE,                         -- MC01, MC02...
  name TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'Other',
  model TEXT,
  serial_no TEXT,
  location TEXT,
  purchased_at TEXT,
  purchase_cost REAL NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'Working',
  notes TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));

CREATE TABLE IF NOT EXISTS machine_logs(
  id INTEGER PRIMARY KEY,
  machine_id INTEGER NOT NULL REFERENCES machines(id),
  logged_at TEXT NOT NULL,
  kind TEXT NOT NULL,
  detail TEXT,                              -- e.g. ink colour, part replaced
  cost REAL NOT NULL DEFAULT 0,
  counter_total REAL,                       -- printer page counter at that time
  colour_copy REAL, mono_copy REAL, print_count REAL, list_count REAL,
  done_by TEXT,
  notes TEXT,
  expense_id INTEGER REFERENCES expenses(id),
  legacy_ref TEXT UNIQUE,
  user_id INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
CREATE INDEX IF NOT EXISTS idx_machine_logs ON machine_logs(machine_id, logged_at);

CREATE TABLE IF NOT EXISTS machine_schedules(
  id INTEGER PRIMARY KEY,
  machine_id INTEGER NOT NULL REFERENCES machines(id),
  task TEXT NOT NULL,                       -- shown to people, e.g. "Head cleaning"
  log_kind TEXT NOT NULL,                   -- which kind of log entry counts as doing it
  every_days INTEGER,
  every_pages INTEGER,
  active INTEGER NOT NULL DEFAULT 1);

CREATE TABLE IF NOT EXISTS stock_batches(
  id INTEGER PRIMARY KEY,
  code TEXT,                                -- permanent purchase ID, e.g. PUR-000123 (legacy_code keeps the old Excel ID)
  material_id INTEGER NOT NULL REFERENCES materials(id),
  supplier_id INTEGER REFERENCES suppliers(id),
  legacy_code TEXT UNIQUE,
  purchased_at TEXT NOT NULL,
  brand TEXT, pack_desc TEXT, notes TEXT,
  qty_in REAL NOT NULL,
  qty_left REAL NOT NULL,
  unit_cost REAL NOT NULL DEFAULT 0,
  total_cost REAL NOT NULL DEFAULT 0,
  created_by INTEGER REFERENCES users(id));
CREATE INDEX IF NOT EXISTS ix_batch_mat ON stock_batches(material_id, purchased_at);

CREATE TABLE IF NOT EXISTS stock_moves(
  id INTEGER PRIMARY KEY,
  material_id INTEGER NOT NULL REFERENCES materials(id),
  batch_id INTEGER REFERENCES stock_batches(id),
  order_id INTEGER REFERENCES orders(id),
  kind TEXT NOT NULL CHECK(kind IN ('used','adjust')),
  qty REAL NOT NULL,            -- used: units taken out (positive); adjust: signed correction
  unit_cost REAL NOT NULL DEFAULT 0,
  amount REAL NOT NULL DEFAULT 0,
  moved_at TEXT NOT NULL,
  auto INTEGER NOT NULL DEFAULT 0,
  note TEXT,
  user_id INTEGER REFERENCES users(id),
  legacy_ref TEXT UNIQUE,
  online_order_id INTEGER REFERENCES online_orders(id),
  reason TEXT,                  -- adjust moves: count | personal | gift | sample | waste | damaged
  stockout_id INTEGER);
CREATE INDEX IF NOT EXISTS ix_moves_order ON stock_moves(order_id);
CREATE INDEX IF NOT EXISTS ix_moves_mat ON stock_moves(material_id, moved_at);

CREATE TABLE IF NOT EXISTS product_materials(
  product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
  material_id INTEGER NOT NULL REFERENCES materials(id),
  qty_per_unit REAL NOT NULL,
  PRIMARY KEY(product_id, material_id));

CREATE TABLE IF NOT EXISTS expenses(
  id INTEGER PRIMARY KEY,
  spent_at TEXT NOT NULL,
  category TEXT NOT NULL,
  description TEXT,
  amount REAL NOT NULL,
  supplier_id INTEGER REFERENCES suppliers(id),
  legacy_ref TEXT UNIQUE,
  code TEXT,                                -- EXP-000123
  created_by INTEGER REFERENCES users(id),
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
CREATE INDEX IF NOT EXISTS ix_exp_date ON expenses(spent_at);

-- Online shop (Shopee / Lazada / ...): kept apart from walk-in orders, but uses the same inventory
CREATE TABLE IF NOT EXISTS online_customers(
  id INTEGER PRIMARY KEY,
  code TEXT,                                -- OC-0001
  name TEXT NOT NULL,                       -- username / buyer name
  platform TEXT, phone TEXT, address TEXT, notes TEXT,
  is_placeholder INTEGER NOT NULL DEFAULT 0, -- the shared "Online" customer used until the real one is known
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));

CREATE TABLE IF NOT EXISTS online_products(
  id INTEGER PRIMARY KEY,
  code TEXT,                                -- OP-001
  category TEXT NOT NULL DEFAULT 'General',
  name TEXT NOT NULL,
  unit_price REAL NOT NULL DEFAULT 0,
  notes TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  sort_order INTEGER NOT NULL DEFAULT 0,
  pricing_type TEXT NOT NULL DEFAULT 'fixed',
  min_qty INTEGER NOT NULL DEFAULT 1,
  description TEXT);

CREATE TABLE IF NOT EXISTS online_product_materials(   -- recipe of an online product (same idea as product_materials)
  product_id INTEGER NOT NULL REFERENCES online_products(id) ON DELETE CASCADE,
  material_id INTEGER NOT NULL REFERENCES materials(id),
  qty_per_unit REAL NOT NULL,
  PRIMARY KEY(product_id, material_id));

CREATE TABLE IF NOT EXISTS online_orders(
  id INTEGER PRIMARY KEY,
  order_no TEXT,                            -- OL-000123
  legacy_id TEXT UNIQUE,                    -- old Excel Project ID (E-10001)
  customer_id INTEGER NOT NULL REFERENCES online_customers(id),
  platform TEXT NOT NULL DEFAULT 'Other',
  platform_order_id TEXT,
  invoice_no TEXT,
  status TEXT NOT NULL DEFAULT 'Confirmed',
  order_date TEXT NOT NULL,
  staff_id INTEGER REFERENCES users(id),
  subtotal REAL NOT NULL DEFAULT 0,
  discount REAL NOT NULL DEFAULT 0,
  total REAL NOT NULL DEFAULT 0,
  amount_paid REAL NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0,
  cost_pending INTEGER NOT NULL DEFAULT 0,
  notes TEXT,
  paid_in_full_at TEXT,
  tithe_set_aside INTEGER NOT NULL DEFAULT 0,
  materials_deducted INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
CREATE INDEX IF NOT EXISTS ix_oo_date ON online_orders(order_date);
CREATE INDEX IF NOT EXISTS ix_oo_customer ON online_orders(customer_id);

CREATE TABLE IF NOT EXISTS online_order_items(
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES online_orders(id) ON DELETE CASCADE,
  product_id INTEGER REFERENCES online_products(id),
  description TEXT,
  qty REAL NOT NULL DEFAULT 1,
  unit_price REAL NOT NULL DEFAULT 0,
  line_total REAL NOT NULL DEFAULT 0,
  cost REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS ix_ooi_order ON online_order_items(order_id);

CREATE TABLE IF NOT EXISTS online_payments(
  id INTEGER PRIMARY KEY,
  order_id INTEGER NOT NULL REFERENCES online_orders(id),
  method TEXT NOT NULL,
  amount REAL NOT NULL,
  reference_no TEXT,
  received_by INTEGER REFERENCES users(id),
  paid_at TEXT NOT NULL,
  voided INTEGER NOT NULL DEFAULT 0,
  void_reason TEXT);
CREATE INDEX IF NOT EXISTS ix_op_order ON online_payments(order_id);
"""

# Run after _migrate (they touch columns that older databases only get during migration).
# Every new row gets its permanent ID from the row number, whichever screen or import created it.
SCHEMA_AFTER = """
CREATE UNIQUE INDEX IF NOT EXISTS ux_batch_code ON stock_batches(code);
CREATE UNIQUE INDEX IF NOT EXISTS ux_exp_code ON expenses(code);
CREATE UNIQUE INDEX IF NOT EXISTS ux_oc_code ON online_customers(code);
CREATE UNIQUE INDEX IF NOT EXISTS ux_op_code ON online_products(code);
CREATE UNIQUE INDEX IF NOT EXISTS ux_oo_no ON online_orders(order_no);
CREATE INDEX IF NOT EXISTS ix_moves_online ON stock_moves(online_order_id);
CREATE TABLE IF NOT EXISTS calc_presses(      -- Calculator: power figures of heat presses, mug presses, laminators ...
  machine_id INTEGER PRIMARY KEY REFERENCES machines(id) ON DELETE CASCADE,
  watts REAL NOT NULL DEFAULT 0, duty_pct REAL NOT NULL DEFAULT 60, warmup_min REAL NOT NULL DEFAULT 8);
CREATE TABLE IF NOT EXISTS calc_quotes(       -- Calculator: saved quotations (a snapshot of the screen as JSON)
  id INTEGER PRIMARY KEY, quote_no TEXT NOT NULL UNIQUE, customer TEXT, valid_until TEXT, notes TEXT,
  discount REAL NOT NULL DEFAULT 0, total REAL NOT NULL DEFAULT 0, n_items INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL,
  created_by INTEGER, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cpp_machines(      -- printers that take part in Cost per page
  machine_id INTEGER PRIMARY KEY REFERENCES machines(id),
  enabled INTEGER NOT NULL DEFAULT 1,
  watts_printing REAL, watts_ready REAL, watts_sleep REAL,
  ppm REAL,                                   -- real-life pages per minute
  warmup_sec REAL NOT NULL DEFAULT 0,         -- warm-up per job (laser)
  elec_override REAL);                        -- typed-in electricity per page (replaces the calculation)
CREATE TABLE IF NOT EXISTS cpp_supplies(      -- ink / toner / drum of a printer
  id INTEGER PRIMARY KEY,
  machine_id INTEGER NOT NULL REFERENCES machines(id),
  kind TEXT NOT NULL,                         -- ink_bw | ink_color | toner | drum
  enabled INTEGER NOT NULL DEFAULT 1,
  cost REAL NOT NULL DEFAULT 0, pages REAL NOT NULL DEFAULT 0,
  override REAL,
  UNIQUE(machine_id, kind));
CREATE TABLE IF NOT EXISTS cpp_products(
  product_id INTEGER PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
  enabled INTEGER NOT NULL DEFAULT 1,
  machine_id INTEGER REFERENCES machines(id),
  mode TEXT NOT NULL DEFAULT 'bw',            -- bw | color
  coverage TEXT NOT NULL DEFAULT 'graphics',  -- text | graphics | photo (colour only)
  pages_per_unit REAL NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS cpp_items(         -- the overhead material that carries each cost part
  material_id INTEGER PRIMARY KEY REFERENCES materials(id),
  machine_id INTEGER NOT NULL, part TEXT NOT NULL,
  UNIQUE(machine_id, part));
CREATE TABLE IF NOT EXISTS cpp_recipe(        -- recipe lines owned by Cost per page
  product_id INTEGER NOT NULL, material_id INTEGER NOT NULL, PRIMARY KEY(product_id, material_id));
CREATE TABLE IF NOT EXISTS cpp_online_products(   -- same as cpp_products, for online products
  product_id INTEGER PRIMARY KEY REFERENCES online_products(id) ON DELETE CASCADE,
  enabled INTEGER NOT NULL DEFAULT 1,
  machine_id INTEGER REFERENCES machines(id),
  mode TEXT NOT NULL DEFAULT 'bw',
  coverage TEXT NOT NULL DEFAULT 'graphics',
  pages_per_unit REAL NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS cpp_online_recipe(
  product_id INTEGER NOT NULL, material_id INTEGER NOT NULL, PRIMARY KEY(product_id, material_id));
CREATE TABLE IF NOT EXISTS cpp_skip(            -- products the owner removed from Cost per page (sync must not add them back)
  kind TEXT NOT NULL, product_id INTEGER NOT NULL, PRIMARY KEY(kind, product_id));
CREATE TABLE IF NOT EXISTS stock_outs(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE,
  out_date TEXT NOT NULL,
  reason TEXT NOT NULL,
  material_id INTEGER REFERENCES materials(id),
  product_id INTEGER REFERENCES products(id),
  qty REAL NOT NULL,
  cost REAL NOT NULL DEFAULT 0,
  note TEXT,
  user_id INTEGER REFERENCES users(id),
  voided INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
CREATE TRIGGER IF NOT EXISTS trg_so_code AFTER INSERT ON stock_outs WHEN NEW.code IS NULL
  BEGIN UPDATE stock_outs SET code='SO-'||printf('%06d',NEW.id) WHERE id=NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_batch_code AFTER INSERT ON stock_batches WHEN NEW.code IS NULL
  BEGIN UPDATE stock_batches SET code='PUR-'||printf('%06d',NEW.id) WHERE id=NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_exp_code AFTER INSERT ON expenses WHEN NEW.code IS NULL
  BEGIN UPDATE expenses SET code='EXP-'||printf('%06d',NEW.id) WHERE id=NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_oc_code AFTER INSERT ON online_customers WHEN NEW.code IS NULL
  BEGIN UPDATE online_customers SET code='OC-'||printf('%04d',NEW.id) WHERE id=NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_op_code AFTER INSERT ON online_products WHEN NEW.code IS NULL
  BEGIN UPDATE online_products SET code='OP-'||printf('%03d',NEW.id) WHERE id=NEW.id; END;
CREATE TRIGGER IF NOT EXISTS trg_oo_no AFTER INSERT ON online_orders WHEN NEW.order_no IS NULL
  BEGIN UPDATE online_orders SET order_no='OL-'||printf('%06d',NEW.id) WHERE id=NEW.id; END;
"""
SCHEMA_MATERIALS = """
CREATE TABLE IF NOT EXISTS materials(
  id INTEGER PRIMARY KEY,
  code TEXT UNIQUE,                         -- permanent unique ID shown to people, e.g. M0042 (names may repeat)
  name TEXT NOT NULL,
  unit TEXT NOT NULL DEFAULT 'pcs',
  reorder_level REAL NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  track_stock INTEGER NOT NULL DEFAULT 1,   -- 0 = overhead allowance (ink, electricity...): costs count, stock is not tracked
  notes TEXT,
  last_counted_at TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now','localtime')));
"""


EXPENSE_CATEGORIES = ["Rent", "Electricity", "Water", "Internet & Load", "Salaries", "Transportation",
                      "Shipping", "Equipment & Tools", "Repairs & Maintenance", "Ink & Supplies",
                      "Marketing", "Taxes & Permits", "Other"]

MACHINE_TYPES = ["Inkjet Printer", "Laser Printer", "Plotter", "Heat Press", "Mug Press", "Hot Binding Press", "Other"]
MACHINE_STATUS = ["Working", "Needs attention", "Under repair", "Retired"]
LOG_KINDS = ["Ink Refill", "Cleaning", "Inspection", "Calibration", "Service", "Repair", "Part Replacement", "Other"]
# kinds that are real repair spending (ink refills are paid for through stock/expense purchases already)
COSTLY_KINDS = ["Service", "Repair", "Part Replacement"]

DEFAULT_SETTINGS = {
    "count_limit": "500", "cpp_rate": "16", "cpp_job_pages": "10", "cpp_cov_text": "0.5", "cpp_cov_graphics": "1", "cpp_cov_photo": "2",
    "business_name": "XcelArts Printing Services",
    "business_address": "",
    "business_contact": "",
    "business_tin": "",
    "down_payment_pct": "50",
    "tithes_enabled": "1",
    "tithes_rate": "10",
    "backup_dir": "",
    "keep_backups": "30",
    "ar_next": "1",
}

# Walk-in catalog: (category, name, pricing_type, price, min_qty, notes, description). From the restructured workbook and price list.
SEED_PRODUCTS = [
    ('Print', 'Print A3 B&W', 'per_page', 15, 1, 'x2 for back-to-back', 'A3 Black & White'),
    ('Print', 'Print A3 Colored', 'per_page', 20, 1, 'x2 for back-to-back', 'A3 Colored'),
    ('Print', 'Print A4 B&W', 'per_page', 7, 1, 'x2 for back-to-back', 'A4 Black & White'),
    ('Print', 'Print A4 Colored', 'per_page', 11, 1, 'x2 for back-to-back', 'A4 Colored'),
    ('Print', 'Print A5 B&W', 'per_page', 4, 1, 'x2 for back-to-back', 'A5 Black & White'),
    ('Print', 'Print A5 Colored', 'per_page', 8, 1, 'x2 for back-to-back', 'A5 Colored'),
    ('Print', 'Print Letter B&W', 'per_page', 5, 1, 'x2 for back-to-back', 'Letter Black & White'),
    ('Print', 'Print Letter Colored', 'per_page', 10, 1, 'x2 for back-to-back', 'Letter Colored'),
    ('Print', 'Print Long B&W', 'per_page', 7, 1, 'x2 for back-to-back', 'Long Black & White'),
    ('Print', 'Print Long Colored', 'per_page', 12, 1, 'x2 for back-to-back', 'Long Colored'),
    ('Print', 'Print Only B&W', 'per_page', 3, 1, 'x2 for back-to-back', 'Only Black & White'),
    ('Print', 'Print Only Colored', 'per_page', 6, 1, 'x2 for back-to-back', 'Only Colored'),
    ('Xerox', 'Xerox A3 B&W', 'per_page', 10, 1, 'x2 for back-to-back', 'Copy A3 Black & White'),
    ('Xerox', 'Xerox A3 Colored', 'per_page', 15, 1, 'x2 for back-to-back', 'Copy A3 Colored'),
    ('Xerox', 'Xerox A4 B&W', 'per_page', 4, 1, 'x2 for back-to-back', 'Copy A4 Black & White'),
    ('Xerox', 'Xerox A4 Colored', 'per_page', 8, 1, 'x2 for back-to-back', 'Copy A4 Colored'),
    ('Xerox', 'Xerox Long B&W', 'per_page', 5, 1, 'x2 for back-to-back', 'Copy Long Black & White'),
    ('Xerox', 'Xerox Long Colored', 'per_page', 10, 1, 'x2 for back-to-back', 'Copy Long Colored'),
    ('Xerox', 'Xerox Short B&W', 'per_page', 3, 1, 'x2 for back-to-back', 'Copy Short Black & White'),
    ('Xerox', 'Xerox Short Colored', 'per_page', 7, 1, 'x2 for back-to-back', 'Copy Short Colored'),
    ('Photo', 'Print Photo Paper 3R', 'per_piece', 20, 1, None, 'Photo Paper 3R'),
    ('Photo', 'Print Photo Paper 4R', 'per_piece', 30, 1, None, 'Photo Paper 4R'),
    ('Photo', 'Print Photo Paper 5R', 'per_piece', 40, 1, None, 'Photo Paper 5R'),
    ('Photo', 'Print Photo Paper A3', 'per_piece', 80, 1, None, 'Photo Paper A3'),
    ('Photo', 'Print Photo Paper A4', 'per_piece', 60, 1, None, 'Photo Paper A4'),
    ('Rush Id', 'Set 1', 'set', 40, 1, None, 'Set 1 1x1 12s 3R'),
    ('Rush Id', 'Set 2', 'set', 40, 1, None, 'Set 2 2x2 2s, 1x1 4s 3R'),
    ('Rush Id', 'Set 3', 'set', 60, 1, None, 'Set 3 Passport Size 5R'),
    ('Rush Id', 'Set 4', 'set', 60, 1, None, 'Set 4 2x2 4s, 1x1 8s'),
    ('Rush Id', 'Set 5', 'set', 60, 1, None, 'Set 5 2x2 6s'),
    ('Rush Id', 'Rush Id (Customize)', 'set', 0, 1, None, 'Rush Id (Customize)'),
    ('Laminate', 'Laminate ID', 'per_piece', 30, 1, None, 'Laminate ID'),
    ('Laminate', 'Laminate 3R', 'per_piece', 35, 1, None, 'Laminate 3R'),
    ('Laminate', 'Laminate 4R', 'per_piece', 40, 1, None, 'Laminate 4R'),
    ('Laminate', 'Laminate 5R', 'per_piece', 45, 1, None, 'Laminate 5R'),
    ('Laminate', 'Laminate A4', 'per_piece', 60, 1, None, 'Laminate A4'),
    ('Laminate', 'Laminate A4 125micron', 'per_piece', 50, 1, None, 'Laminate A4 125micron'),
    ('Laminate', 'Laminate Short 125micron', 'per_piece', 40, 1, None, 'Laminate Short 125micron'),
    ('Laminate', 'Laminate (Others)', 'per_piece', 0, 1, None, 'Laminate (Others)'),
    ('Others (Services)', 'Layout', 'per_piece', 150, 1, None, 'Layout'),
    ('Others (Services)', 'Scan', 'per_page', 10, 1, None, 'Scan'),
    ('Others (Services)', 'Typing Job', 'per_page', 30, 1, None, 'Typing Job'),
    ('Consumable Sales', 'Sale Eyelet', 'per_piece', 5, 1, None, 'Sale Eyelet'),
    ('Consumable Sales', 'Sale Long', 'per_piece', 2, 1, None, 'Sale Long'),
    ('Consumable Sales', 'Sale Short', 'per_piece', 1, 1, None, 'Sale Short'),
    ('Consumable Sales', 'Sale Tape', 'per_piece', 40, 1, None, 'Sale Tape'),
    ('Customize', 'Calling Card', 'set', 250, 1, None, 'Calling Card'),
    ('Customize', 'Customize T-shirt', 'per_piece', 250, 20, None, 'Customize T-shirt'),
    ('Customize', 'Customize Cake Toppers', 'custom', 200, 1, None, 'Customize Cake Toppers'),
    ('Customize', 'Customize Sintra', 'per_piece', 180, 1, None, 'Customize Sintra'),
    ('Customize', 'Customize Invitation', 'per_piece', 0, 10, None, 'Customize Invitation'),
    ('Customize', 'Customize Mouse Pad', 'per_piece', 30, 20, None, 'Customize Mouse Pad'),
    ('Customize', 'Customize Mug', 'per_piece', 110, 20, None, 'Customize Mug'),
    ('Customize', 'Customize Souvenir', 'custom', 0, 1, None, 'Customize Souvenir'),
    ('Customize', 'Customize (Others)', 'custom', 0, 1, None, 'Customize (Others)'),
    ('Magnetic Photo', 'Ref Magnet A4', 'per_piece', 250, 1, None, 'A4'),
    ('Magnetic Photo', 'Ref Magnet 5R', 'per_piece', 125, 10, None, '5R'),
    ('Magnetic Photo', 'Ref Magnet 4R', 'per_piece', 80, 15, None, '4R'),
    ('Magnetic Photo', 'Ref Magnet 3R', 'per_piece', 60, 20, None, '3R'),
    ('Magnetic Photo', 'Ref Magnet ATM Size', 'per_piece', 30, 20, 'PHP 25 each for 50 pcs or more', 'ATM Size'),
    ('Magnetic Photo', 'Ref Magnet with Glass Case', 'per_piece', 35, 20, None, 'Glass Case'),
    ('Magnetic Photo', 'Ref Magnet (Customize)', 'per_piece', 0, 1, None, 'Ref Magnet (Customize)'),
    ('Notebook', 'Notebook A4', 'per_piece', 0, 1, None, 'Notebook A4'),
    ('Notebook', 'Notebook A5', 'per_piece', 0, 1, None, 'Notebook A5'),
    ('Notebook', 'Notebook A6', 'per_piece', 0, 1, None, 'Notebook A6'),
    ('Notebook', 'Notebook Gcash', 'per_piece', 0, 1, None, 'Notebook Gcash'),
    ('Notebook', 'Notebook Recipe', 'per_piece', 195, 1, None, 'Notebook Recipe'),
    ('Notebook', 'Notebook Daily Planner', 'per_piece', 180, 1, None, 'Notebook Daily Planner'),
    ('Notebook', 'Notebook Weekly Planner', 'per_piece', 220, 1, None, 'Notebook Weekly Planner'),
    ('Notebook', 'Notebook (Customize)', 'per_piece', 0, 1, None, 'Notebook (Customize)'),
    ('Notepad', 'Notepad A5', 'per_piece', 130, 1, None, 'Notepad A5'),
    ('Notepad', 'Notepad A6', 'per_piece', 70, 1, None, 'Notepad A6'),
    ('Notepad', 'Notepad (Customize)', 'per_piece', 0, 1, None, 'Notepad (Customize)'),
    ('Sticker', 'Print Photo Sticker A3', 'per_piece', 110, 1, None, 'Print Photo Sticker A3'),
    ('Sticker', 'Print Photo Sticker A4', 'per_piece', 80, 1, None, 'Print Photo Sticker A4'),
    ('Calendar', 'Commercial A3', 'per_piece', 40, 1, None, 'Commercial A3'),
    ('Calendar', 'Commercial A4', 'per_piece', 30, 1, None, 'Commercial A4'),
    ('Calendar', 'Ring Binded A3', 'per_piece', 80, 1, None, 'Ring Binded A3'),
    ('Calendar', 'Ring Binded A4', 'per_piece', 70, 1, None, 'Ring Binded A4'),
    ('Calendar', 'Ring Binded A5', 'per_piece', 60, 1, None, 'Ring Binded A5'),
    ('Calendar', 'Desk Calendar A5', 'per_piece', 80, 1, None, 'Desk Calendar A5'),
    ('Calendar', 'Others (Customize)', 'per_piece', 0, 1, None, 'Others (Customize)'),
]

# Online catalog: (category, name, pricing_type, price, min_qty, description). From the restructured workbook and price list.
SEED_ONLINE_PRODUCTS = [
    ('Bundle', 'Bundle 1 Gcash', 'fixed', 0, 1, 'Gcash Notebook + Slip'),
    ('Bundle', 'Bundle 1 Gcash Portrait', 'fixed', 0, 1, 'Gcash Notebook + Slip'),
    ('Bundle', 'Bundle 2 Maya', 'fixed', 0, 1, 'Maya Notebook + Slip'),
    ('Bundle', 'Bundle 2 Maya Portrait', 'fixed', 0, 1, 'Maya Notebook + Slip'),
    ('Bundle', 'Bundle 3 Gcash + Maya', 'fixed', 0, 1, 'Gcash Maya Notebook + Slip'),
    ('Bundle', 'Bundle 3 Gcash + Maya Portrait', 'fixed', 0, 1, 'Gcash Maya Notebook + Slip'),
    ('Laminate', 'Laminated Chart', 'fixed', 0, 1, 'Chart A4'),
    ('Notebook', 'Daily Planner A5 100s', 'fixed', 0, 1, 'Planner/Journal A5 100s'),
    ('Notebook', 'Daily Planner A5 50s', 'fixed', 0, 1, 'Planner/Journal A5 50s'),
    ('Notebook', 'Daily Planner A5 80s', 'fixed', 0, 1, 'Planner/Journal A5 80s'),
    ('Notebook', 'Daily Planner A6 60s', 'fixed', 0, 1, 'Planner/Journal A6 60s'),
    ('Notebook', 'Daily Planner A6 100s', 'fixed', 0, 1, 'Planner/Journal A6 100s'),
    ('Notebook', 'Daily Planner A6 200s', 'fixed', 0, 1, 'Planner/Journal A6 200s'),
    ('Notebook', 'Notebook Gcash', 'fixed', 0, 1, 'Gcash Notebook'),
    ('Notebook', 'Notebook Gcash + Maya', 'fixed', 0, 1, 'Gcash Maya Notebook'),
    ('Notebook', 'Notebook Gcash + Maya Portrait', 'fixed', 0, 1, 'Gcash Maya Notebook'),
    ('Notebook', 'Notebook Gcash Portrait', 'fixed', 0, 1, 'Gcash Notebook'),
    ('Notebook', 'Notebook Maya', 'fixed', 0, 1, 'Maya Notebook'),
    ('Notebook', 'Notebook Maya Portrait', 'fixed', 0, 1, 'Maya Notebook'),
    ('Notebook', 'Notebook Recipe Layout 1', 'fixed', 0, 1, 'Recipe Layout 1'),
    ('Notebook', 'Notebook Recipe Layout 2', 'fixed', 0, 1, 'Recipe Layout 2'),
    ('Notebook', 'Notebook Weekly Planner', 'fixed', 0, 1, 'Planner/Journal A4'),
    ('Notebook', 'Notebook Weekly Planner Minimalist', 'fixed', 0, 1, 'Planner/Journal A4'),
    ('Notebook', 'Notebook (Customize)', 'fixed', 0, 1, 'Others'),
    ('Notepad', 'Daily Planner A5 100s', 'fixed', 0, 1, 'Planner/Journal A5 100s'),
    ('Notepad', 'Daily Planner A5 50s', 'fixed', 0, 1, 'Planner/Journal A5 50s'),
    ('Notepad', 'Daily Planner A5 80s', 'fixed', 0, 1, 'Planner/Journal A5 80s'),
    ('Notepad', 'Daily Planner A6 100s', 'fixed', 0, 1, 'Planner/Journal A6 100s'),
    ('Notepad', 'Daily Planner A6 50s', 'fixed', 0, 1, 'Planner/Journal A6 50s'),
    ('Notepad', 'Daily Planner A6 60s', 'fixed', 0, 1, 'Planner/Journal A6 60s'),
    ('Notepad', 'Daily Planner A6 80s', 'fixed', 0, 1, 'Planner/Journal A6 80s'),
    ('Slip', 'Slip Gcash', 'fixed', 0, 1, 'Gcash Slip A6'),
    ('Slip', 'Slip Gcash + Maya', 'fixed', 0, 1, 'Gcash Maya Slip A6'),
    ('Slip', 'Slip Maya', 'fixed', 0, 1, 'Maya Slip A6'),
    ('Tracing Pad', 'Tracing Pad Alphabet', 'fixed', 0, 1, 'Alphabet'),
    ('Tracing Pad', 'Tracing Pad Colors', 'fixed', 0, 1, 'Colors'),
    ('Tracing Pad', 'Tracing Pad Numbers', 'fixed', 0, 1, 'Numbers'),
    ('Tracing Pad', 'Tracing Pad Shapes', 'fixed', 0, 1, 'Shapes'),
    ('Tracing Pad', 'Tracing Pad Vowels', 'fixed', 0, 1, 'Vowels'),
    ('Tracing Pad', 'Tracing Pad (Customize)', 'fixed', 0, 1, 'Others'),
    ('Notebook', 'Daily Planner A6 80s', 'fixed', 41.24, 1, 'Planner/Journal A6 80s'),
    ('Customize', 'Customize Calling Card', 'custom', 0, 1, 'Calling Card ATM Size'),
    ('Customize', 'Customize T-shirt', 'custom', 0, 1, 'T-Shirt Print'),
    ('Customize', 'Customize Mousepad', 'custom', 0, 1, 'Mousepad'),
    ('Customize', 'Customize Invitation', 'custom', 0, 1, 'Invitation'),
    ('Customize', 'Customize Cake Toppers', 'custom', 0, 1, 'Cake Toppers'),
]

NO_DOWN_PAYMENT_CATEGORIES = ("Print", "Xerox", "Rush Id", "Others (Services)", "Consumable Sales")


def now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today():
    return datetime.date.today().isoformat()


def connect(path=None):
    path = path or DB_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def get_setting(conn, key, default=None):
    row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row is not None:
        return row["value"]
    return DEFAULT_SETTINGS.get(key, default)


def set_setting(conn, key, value):
    conn.execute("INSERT INTO settings(key,value) VALUES(?,?) "
                 "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, str(value)))


def get_category(conn, name):
    row = conn.execute("SELECT id FROM categories WHERE name=?", (name,)).fetchone()
    if row:
        return row["id"]
    return conn.execute("INSERT INTO categories(name,sort_order) VALUES(?, "
                        "(SELECT COALESCE(MAX(sort_order),0)+1 FROM categories))", (name,)).lastrowid


def add_product(conn, category_id, name, pricing_type="fixed", unit_price=0, min_qty=1, notes=None, active=1):
    """Insert a product at the end of its category's list."""
    return conn.execute(
        "INSERT INTO products(category_id,name,pricing_type,unit_price,min_qty,notes,active,sort_order) "
        "VALUES(?,?,?,?,?,?,?,(SELECT COALESCE(MAX(sort_order),0)+1 FROM products WHERE category_id=?))",
        (category_id, name, pricing_type, unit_price, min_qty, notes, active, category_id)).lastrowid


def add_material(conn, name, unit="pcs", reorder_level=0, track_stock=1, code=None):
    """Create a material and give it its permanent unique code (M0001, M0002...). Names may repeat; codes never do.
    A code can be supplied (bulk import); otherwise the next free one is used."""
    mid = conn.execute("INSERT INTO materials(name,unit,reorder_level,track_stock) VALUES(?,?,?,?)",
                       (name, unit, reorder_level, track_stock)).lastrowid
    if not code:
        n = mid
        while conn.execute("SELECT 1 FROM materials WHERE code=?", ("M%04d" % n,)).fetchone():
            n += 1
        code = "M%04d" % n
    conn.execute("UPDATE materials SET code=? WHERE id=?", (code, mid))
    return mid


def material_label(code, name):
    return "%s · %s" % (code, name)


def find_material(conn, text, active_only=True):
    """Resolve what was typed/picked in a material box: the code ("M0042" or "M0042 · Name") or, failing that, a name
    that belongs to exactly one material. Returns (row, error_message)."""
    text = (text or "").strip()
    extra = " AND active=1" if active_only else ""
    m = re.match(r"^([Mm]\d+)\b", text)
    if m:
        row = conn.execute("SELECT id, code, name FROM materials WHERE code=?" + extra, (m.group(1).upper(),)).fetchone()
        return (row, None) if row else (None, "No material with code %s." % m.group(1).upper())
    rows = conn.execute("SELECT id, code, name FROM materials WHERE name=? COLLATE NOCASE" + extra, (text,)).fetchall()
    if len(rows) == 1:
        return rows[0], None
    if len(rows) > 1:
        return None, "Several materials are named \"%s\" - pick one from the list (it shows the ID)." % text
    return None, "Pick a material from the list."


def _columns(conn, table):
    return {r["name"] for r in conn.execute("PRAGMA table_info(%s)" % table)}


def _rebuild_materials(conn):
    """Older databases forced material names to be unique and had no code. Rebuild the table (ids unchanged, so every
    link from stock, recipes and orders stays valid), then give each material its code."""
    cols = _columns(conn, "materials")
    conn.commit()
    conn.execute("PRAGMA foreign_keys=OFF")
    conn.executescript(SCHEMA_MATERIALS.replace("materials(", "materials_new(", 1))
    keep = [c for c in ("id", "name", "unit", "reorder_level", "active", "track_stock", "notes", "created_at") if c in cols]
    conn.execute("INSERT INTO materials_new(%s) SELECT %s FROM materials" % (",".join(keep), ",".join(keep)))
    conn.execute("DROP TABLE materials")
    conn.execute("ALTER TABLE materials_new RENAME TO materials")  # standard SQLite rebuild: other tables keep pointing at "materials"
    conn.execute("PRAGMA foreign_keys=ON")


def _migrate(conn):
    """Upgrade a database made by an earlier version, keeping all data."""
    if "materials_deducted" not in _columns(conn, "orders"):
        conn.execute("ALTER TABLE orders ADD COLUMN materials_deducted INTEGER NOT NULL DEFAULT 0")
        conn.execute("UPDATE orders SET materials_deducted=1")  # everything so far predates stock tracking
    for table, col in (("stock_moves", "online_order_id INTEGER REFERENCES online_orders(id)"),
                       ("stock_batches", "code TEXT"), ("expenses", "code TEXT")):
        if col.split()[0] not in _columns(conn, table):
            conn.execute("ALTER TABLE %s ADD COLUMN %s" % (table, col))
    for col in ("reason TEXT", "stockout_id INTEGER"):
        if col.split()[0] not in _columns(conn, "stock_moves"):
            conn.execute("ALTER TABLE stock_moves ADD COLUMN " + col)
    conn.execute("UPDATE stock_moves SET reason='count' WHERE kind='adjust' AND reason IS NULL")
    conn.execute("UPDATE stock_batches SET code='PUR-'||printf('%06d',id) WHERE code IS NULL OR code=''")
    conn.execute("UPDATE expenses SET code='EXP-'||printf('%06d',id) WHERE code IS NULL OR code=''")
    if "code" not in _columns(conn, "materials") or "name TEXT UNIQUE" in conn.execute(
            "SELECT sql FROM sqlite_master WHERE name='materials'").fetchone()["sql"]:
        _rebuild_materials(conn)
    conn.execute("UPDATE materials SET code='M'||substr('0000'||id, -4, 4) WHERE code IS NULL OR code=''")
    if "needs_down_payment" not in _columns(conn, "products"):
        conn.execute("ALTER TABLE products ADD COLUMN needs_down_payment INTEGER NOT NULL DEFAULT 1")
        # Print, Xerox and Rush ID are paid on release: no down payment needed (the owner can change it per product)
        conn.execute("UPDATE products SET needs_down_payment=0 WHERE category_id IN (SELECT id FROM categories WHERE name IN ('Print','Xerox')) "
                     "OR name LIKE '%rush id%'")
    if "description" not in _columns(conn, "products"):
        conn.execute("ALTER TABLE products ADD COLUMN description TEXT")
    for col, ddl in (("pricing_type", "TEXT NOT NULL DEFAULT 'fixed'"), ("min_qty", "INTEGER NOT NULL DEFAULT 1"), ("description", "TEXT")):
        if col not in _columns(conn, "online_products"):
            conn.execute("ALTER TABLE online_products ADD COLUMN %s %s" % (col, ddl))
    if "materials_deducted" not in _columns(conn, "online_orders"):
        conn.execute("ALTER TABLE online_orders ADD COLUMN materials_deducted INTEGER NOT NULL DEFAULT 1")  # old orders: never auto-deduct
        conn.execute("UPDATE online_orders SET materials_deducted=1")
        conn.execute("UPDATE online_orders SET materials_deducted=0 WHERE status='Confirmed'")
    # databases made before this column existed keep its old DEFAULT 1, so orders created since were never auto-costed:
    # a Confirmed order with no stock lines has had nothing taken yet, so let it be costed when it goes In Production
    conn.execute("UPDATE online_orders SET materials_deducted=0 WHERE status='Confirmed' AND materials_deducted=1 "
                 "AND NOT EXISTS (SELECT 1 FROM stock_moves s WHERE s.online_order_id=online_orders.id)")
    if "sort_order" not in _columns(conn, "online_products"):  # start from the order people already saw (A-Z)
        conn.execute("ALTER TABLE online_products ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0")
        for i, r in enumerate(conn.execute("SELECT id FROM online_products ORDER BY category COLLATE NOCASE, name COLLATE NOCASE").fetchall(), 1):
            conn.execute("UPDATE online_products SET sort_order=? WHERE id=?", (i, r["id"]))
    if "last_counted_at" not in _columns(conn, "materials"):
        conn.execute("ALTER TABLE materials ADD COLUMN last_counted_at TEXT")
    if "track_stock" not in _columns(conn, "materials"):
        conn.execute("ALTER TABLE materials ADD COLUMN track_stock INTEGER NOT NULL DEFAULT 1")
        conn.execute("UPDATE materials SET track_stock=0 WHERE name LIKE 'Others (%'")
    added = False
    for table in ("categories", "products"):
        if "sort_order" not in _columns(conn, table):
            conn.execute("ALTER TABLE %s ADD COLUMN sort_order INTEGER NOT NULL DEFAULT 0" % table)
            added = True
    if added:  # start from the order people already saw (A-Z), so nothing jumps around
        cats = conn.execute("SELECT id FROM categories ORDER BY name COLLATE NOCASE").fetchall()
        for i, c in enumerate(cats, 1):
            conn.execute("UPDATE categories SET sort_order=? WHERE id=?", (i, c["id"]))
            prods = conn.execute("SELECT id FROM products WHERE category_id=? ORDER BY name COLLATE NOCASE",
                                 (c["id"],)).fetchall()
            for j, p in enumerate(prods, 1):
                conn.execute("UPDATE products SET sort_order=? WHERE id=?", (j, p["id"]))


def seed_catalog(conn):
    """Load the built-in walk-in and online product lists (only into an empty catalog)."""
    if not conn.execute("SELECT 1 FROM products").fetchone():
        for cat, name, ptype, price, minq, notes, desc in SEED_PRODUCTS:
            pid = add_product(conn, get_category(conn, cat), name, ptype, price, minq, notes)
            conn.execute("UPDATE products SET description=?, needs_down_payment=? WHERE id=?",
                         (desc, 0 if cat in NO_DOWN_PAYMENT_CATEGORIES else 1, pid))
    if not conn.execute("SELECT 1 FROM online_products").fetchone() and not conn.execute("SELECT 1 FROM online_orders").fetchone():
        for i, (cat, name, ptype, price, minq, desc) in enumerate(SEED_ONLINE_PRODUCTS, 1):
            conn.execute("INSERT INTO online_products(category,name,pricing_type,unit_price,min_qty,description,sort_order) "
                         "VALUES(?,?,?,?,?,?,?)", (cat, name, ptype, price, minq, desc, i))


def init_db(conn):
    conn.executescript(SCHEMA)
    _migrate(conn)
    conn.executescript(SCHEMA_AFTER)
    for k, v in DEFAULT_SETTINGS.items():
        conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES(?,?)", (k, v))
    if not conn.execute("SELECT 1 FROM users").fetchone():
        conn.execute("INSERT INTO users(username,name,password_hash,role,must_change) "
                     "VALUES('admin','Administrator',?,'admin',1)",
                     (generate_password_hash("admin"),))
    seed_catalog(conn)
    conn.commit()


def audit(conn, user_id, action, detail=""):
    conn.execute("INSERT INTO audit_log(user_id,action,detail) VALUES(?,?,?)",
                 (user_id, action, detail))


def next_order_no(conn):
    """Walk-in/shop order numbers look like XA-000123 (old purely numeric ones are left alone)."""
    row = conn.execute("SELECT MAX(CAST(substr(order_no,4) AS INTEGER)) m FROM orders "
                       "WHERE order_no GLOB 'XA-[0-9]*'").fetchone()
    return "XA-%06d" % ((row["m"] or 0) + 1)


def online_placeholder(conn):
    """The shared "Online" customer, used until a real buyer name is filled in."""
    r = conn.execute("SELECT id FROM online_customers WHERE is_placeholder=1").fetchone()
    return r["id"] if r else conn.execute("INSERT INTO online_customers(name,is_placeholder) VALUES(?,1)",
                                          (ONLINE_PLACEHOLDER,)).lastrowid


def next_ar_no(conn):
    n = int(get_setting(conn, "ar_next", "1"))
    set_setting(conn, "ar_next", n + 1)
    return "AR-%06d" % n


def recalc_order(conn, order_id):
    """Recompute totals, paid amount, and paid-in-full date for an order."""
    items = conn.execute("SELECT COALESCE(SUM(line_total),0) s, COALESCE(SUM(cost),0) c "
                         "FROM order_items WHERE order_id=?", (order_id,)).fetchone()
    o = conn.execute("SELECT discount, paid_in_full_at, order_date FROM orders WHERE id=?",
                     (order_id,)).fetchone()
    subtotal = round(items["s"], 2)
    total = round(max(subtotal - (o["discount"] or 0), 0), 2)
    paid = conn.execute("SELECT COALESCE(SUM(amount),0) s FROM payments "
                        "WHERE order_id=? AND voided=0", (order_id,)).fetchone()["s"]
    paid = round(paid, 2)
    pif = o["paid_in_full_at"]
    if total > 0 and paid >= total - 0.004:
        if not pif:
            last = conn.execute("SELECT MAX(date(paid_at)) d FROM payments "
                                "WHERE order_id=? AND voided=0", (order_id,)).fetchone()["d"]
            pif = last or today()
    else:
        pif = None
    # order cost = materials taken from stock for this order + any extra per-item cost (outsourcing, shipping...)
    mats = conn.execute("SELECT COALESCE(SUM(amount),0) s FROM stock_moves WHERE order_id=? AND kind='used'",
                        (order_id,)).fetchone()["s"]
    cost = round(items["c"] + mats, 2)
    conn.execute("UPDATE orders SET subtotal=?, total=?, amount_paid=?, cost=?, paid_in_full_at=?, "
                 "cost_pending=CASE WHEN ?>0 THEN 0 ELSE cost_pending END WHERE id=?",
                 (subtotal, total, paid, cost, pif, cost, order_id))


def dp_needed(conn, oid, pct=None):
    """Down payment required before production: pct% of the part of the order made of products that need one.
    Products with the "needs down payment" box off (Print, Xerox, Rush ID ...) are left out; custom items count."""
    if pct is None:
        pct = float(get_setting(conn, "down_payment_pct", "50"))
    o = conn.execute("SELECT total, subtotal FROM orders WHERE id=?", (oid,)).fetchone()
    if not o or not o["subtotal"]:
        return 0.0
    base = conn.execute("SELECT COALESCE(SUM(oi.line_total),0) s FROM order_items oi LEFT JOIN products p ON p.id=oi.product_id "
                        "WHERE oi.order_id=? AND COALESCE(p.needs_down_payment,1)=1", (oid,)).fetchone()["s"]
    return round(o["total"] * (base / o["subtotal"]) * pct / 100, 2)


def recalc_online(conn, oid):
    """Same job as recalc_order, for the online tables."""
    items = conn.execute("SELECT COALESCE(SUM(line_total),0) s, COALESCE(SUM(cost),0) c FROM online_order_items "
                         "WHERE order_id=?", (oid,)).fetchone()
    o = conn.execute("SELECT discount, paid_in_full_at FROM online_orders WHERE id=?", (oid,)).fetchone()
    subtotal = round(items["s"], 2)
    total = round(max(subtotal - (o["discount"] or 0), 0), 2)
    paid = round(conn.execute("SELECT COALESCE(SUM(amount),0) s FROM online_payments WHERE order_id=? AND voided=0",
                              (oid,)).fetchone()["s"], 2)
    pif = o["paid_in_full_at"]
    if total > 0 and paid >= total - 0.004:
        if not pif:
            last = conn.execute("SELECT MAX(date(paid_at)) d FROM online_payments WHERE order_id=? AND voided=0",
                                (oid,)).fetchone()["d"]
            pif = last or today()
    else:
        pif = None
    mats = conn.execute("SELECT COALESCE(SUM(amount),0) s FROM stock_moves WHERE online_order_id=? AND kind='used'",
                        (oid,)).fetchone()["s"]
    cost = round(items["c"] + mats, 2)
    conn.execute("UPDATE online_orders SET subtotal=?, total=?, amount_paid=?, cost=?, paid_in_full_at=?, "
                 "cost_pending=CASE WHEN ?>0 THEN 0 ELSE cost_pending END WHERE id=?",
                 (subtotal, total, paid, cost, pif, cost, oid))


def backup_database(conn, dest_dir=None, keep=None):
    """Consistent copy of the live DB using SQLite's backup API. Returns the path."""
    dest_dir = dest_dir or get_setting(conn, "backup_dir") or os.path.join(DATA_DIR, "backups")
    os.makedirs(dest_dir, exist_ok=True)
    path = os.path.join(dest_dir, "xcelarts_%s.db" % datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
    out = sqlite3.connect(path)
    try:
        conn.backup(out)
    finally:
        out.close()
    keep = int(keep or get_setting(conn, "keep_backups", "30"))
    files = sorted(glob.glob(os.path.join(dest_dir, "xcelarts_*.db")))
    for old in files[:-keep]:
        try:
            os.remove(old)
        except OSError:
            pass
    return path
