# XcelArts Printing Services — Phase 3+

Local order, sales and report manager. One PC runs the app; the other computers use it from a browser.

## Install (Windows server PC, once)
1. Install Python 3.11+ from python.org (tick "Add Python to PATH").
2. Copy this folder to the server PC (e.g. `C:\XcelArts`).
3. Double-click `run.bat`. The first run installs what it needs, then prints two addresses:
   - this PC: `http://localhost:8000`
   - other computers on the same Wi-Fi/LAN: `http://<server-ip>:8000` (bookmark it)
4. Log in as `admin` / `admin`. You will be asked to choose a new password.
5. If other computers cannot connect, allow "python" through Windows Firewall (private networks).

Leave the black `run.bat` window open while the shop is working. To start automatically with Windows, put a shortcut to `run.bat` in `shell:startup`.

## Locked out? Updating?
- **Forgot a password / cannot log in:** on the server PC double-click `reset_password.bat`, type the username (e.g. `admin`) and a temporary password. Your data is not touched; you choose a new password at the next login. No need to re-extract anything.
- **Installing a newer version:** close the black `run.bat` window, then extract the new zip *over* the existing folder (choose "Replace"). Your orders and settings live in the `data` folder, which is not in the zip, so they are kept. Starting the app upgrades the database automatically.
- Tip: if your browser offers to save the password, let it update the saved one, otherwise it may keep filling in the old password.

## First steps
1. **Admin → Business settings**: business name, address, TIN, backup folder (e.g. a USB drive or synced folder).
2. **Admin → Import from Excel**: choose `XA_Pricelist.xlsx` (imports Project, Online Shop, PrintShop sheets; safe to repeat).
3. **Admin → Add user** for each staff member (role *Staff* cannot see costs, profit, reports, tithes or admin).

## What Phase 1 does
- Products: drag the ⠿ handle (or press ▲▼) on the Products page to arrange categories and products; the order-form dropdown follows your order. New products go to the end of their category; "A–Z" re-sorts one category.
- Orders: Confirmed → In Production → Ready → Released (or Quotation / Cancelled), due dates, notes, channels.
- 50% down payment is required before *In Production* (admin can override with a logged reason; % is editable).
- Payments: cash, GCash, Maya, bank transfer, partial payments, balances; every payment gets an Acknowledgement Receipt (print or PDF); admin can void a payment with a reason.
- Reports (admin): daily / monthly / yearly — total sales, collections, by product/service, payment type, staff, channel, top customers, unpaid balances, profit; export to Excel, orders to CSV.
- **Tithes**: every 1st Saturday the dashboard shows the previous month's total and an Excel copy is saved to `data/reports/tithes_YYYY-MM.xlsx` while the server is running. Tithes = 10% × (amount − cost) on orders fully paid in that month, as in your Excel. Mark them "set aside" on the Tithes page.
- Daily automatic backup (keeps the last 30) + "Back up now". To restore, stop the app and copy a backup over `data/xcelarts.db`.

## What Phase 2 adds
- **Inventory** (all users can view quantities; only admin sees costs): each purchase is a batch with its own price; stock is used oldest-first (FIFO), so order costs follow what you really paid. Add stock on the material page, or do a **stock count** to correct quantities.
- **Recipes**: on a product's page, list the materials one unit uses (e.g. 1 mug = 1 mug blank + 1 box). When an order moves to *In Production* the materials are taken out of stock automatically (once per order) and the order's cost is filled in. Staff or admin can also add/remove materials on any order by hand.
- **Low stock**: set "Warn at or below" on a material; the dashboard lists what is low. Materials that go below zero are flagged for a recount.
- **Overhead allowances** (the "Others (...)" lines from your Excel) carry a cost but are not counted as stock and never flagged.
- **Expenses** (admin): rent, electricity, equipment, etc., plus a **Suppliers** list. Reports now show expenses, net profit (profit − expenses), stock bought and stock value.
- **Needs cost**: orders that have no cost yet are flagged (dashboard card and "Needs cost" filter on Orders) so profit and tithes stay right.
- Buying stock is *not* an expense: it becomes cost when used. Equipment and shipping from your Purchases sheet were imported as expenses.

- **Material IDs**: every material has a permanent ID (M0001, M0002…). Names can repeat; the ID is what links a material to orders, recipes and stock. Pickers show "ID · name" and you can search the Inventory page by ID. Existing materials get IDs automatically when you update.
- **Editing**: admin can change a material's name, unit, warning level and notes, correct any purchase (date, supplier, quantity, price) and delete a purchase or material that has never been used. Changing a purchase price does not rewrite costs already charged to past orders.

## What Phase 3 adds
- **Machines**: list your printers, laser, plotter, heat press, mug press and hot binding press (admin adds them; everyone can see them). Each gets an ID (MC01…), status (Working / Needs attention / Under repair / Retired), model, serial number and purchase details.
- **Maintenance log**: anyone can record ink refills, cleaning, inspections, calibration, service, repairs and part replacements, with the printer's page counter. Ink refills show the pages printed since the last refill of the same colour. Admin also records the cost and can edit or delete entries.
- **Reminders**: admin sets "every N days and/or N pages" for a task (e.g. head cleaning every 1,000 pages). Overdue and due-soon items show on the dashboard and the Machines page.
- **Costs**: repair and part costs can be ticked to also count under Expenses (Repairs & Maintenance), so net profit stays right. Ink refills are not ticked by default because ink is already counted through purchases.
- **Excel import**: your Maintenance sheet is imported (ink refills with colours and page counters). Three refills had no date in the Excel and are shown with the previous entry's date.
- **Reports**: the monthly/yearly report and Excel export include a Maintenance section.

## Side menu and bulk import
- The menu is now a left side panel (icons, grouped sections, user and Log out). On a small screen it hides behind the ☰ button.
- **Bulk import (admin only)**: Orders → *Bulk import* and Inventory → *Bulk import*. Download the CSV or Excel template, fill it in, then upload. *Check file only* validates without saving; *Import* is all-or-nothing (any bad row = nothing is imported and every problem is listed with its row number) and makes a backup first. Each page lists every column with rules and examples.
- Orders: one row per item; rows with the same Order Ref form one order; an Order Ref that was already imported is skipped, so a file can be re-uploaded safely.
- Inventory: one row per purchase. Material ID = your own ID (M0001...): an existing ID adds stock, a new ID creates the material with that ID. Purchase ID (e.g. P1003) labels each purchase so orders can take stock from exactly that purchase.
- Orders: extra rows with Material ID, Material Qty and (optionally) Purchase ID record the materials an order used; they take stock out and set the order's cost. Also available: Order No, External Ref, Category (product group for reports), Tithe Set Aside.
- Expenses: a third bulk import (Expenses page) for equipment, shipping and other costs.
- Upload order for a fresh start: Inventory, then Expenses, then Orders.

## Phase 3.5 — your data is already loaded, plus the Online shop section
- `data/xcelarts.db` ships with everything from XcelArts.xlsx already inside: 290 materials, 424 purchases, 59 equipment/shipping/ink
  expenses, 633 shop orders and 188 online orders (sales, payments marked "Unspecified", tithes flags, and which purchase each
  order's materials came from). Nothing to import. Log in as `admin` / `admin` and choose a new password.
- New permanent IDs: shop orders `XA-000001`, online orders `OL-000001`, purchases `PUR-000001`, expenses `EXP-000001`,
  online customers `OC-0001`, online products `OP-001`, materials `M0001`. The old Excel IDs are kept as "Old ID" (orders: 10001 / E-10001,
  purchases: P1057) and you can search by them.
- **Online shop** (left menu): Online orders, Online customers, Online products. Stored in their own tables, never mixed with walk-in
  orders, but materials used come out of the same Inventory.
- Online orders with no buyer name sit under the shared customer "Online" (badge "add name"); filter "Needs customer name", open the
  order and fill it in. Orders with no cost show "add cost" (admin; filter "Needs cost"); enter it on the order page. Same "Needs cost"
  flag for the 18 shop orders without a cost.
- Dashboard and Reports have an orange Online block (trend chart, by platform, by category, top products). The Excel export has
  Online sheets, and Tithes lists shop and online orders together.
- Negative stock: usage that exceeded one purchase was moved onto other purchases of the same material. Five materials are still
  negative because nothing else of the same material was ever bought (Inventory > Negative): fix with a stock count or a new purchase.
- Cost lines with no quantity and the one orphan project (10902) were dropped.

## Phase 3.6 — Cost per page (Print and Xerox)
- New **Cost per page** screen (admin, left menu > Business). It turns ink / toner / drum and printer electricity into a cost for every
  printed or copied page and adds it to each Print / Xerox order automatically when the order goes into production. Old and imported
  orders keep their cost. Other products are untouched (you still add their extra cost by hand).
- Electricity per page = printing watts x rate / 3,600,000 x seconds per page (60 / pages per minute), plus the laser's warm-up spread
  over the average pages per job. Ink per page = refill cost / pages it prints. Colour ink is scaled by the coverage level of the product
  (text 0.5x, graphics 1x, photo 2x, editable). The Machine log hint shows how many pages your last refills actually lasted.
- Linked to the Machines and Products tabs: every Inkjet / Laser printer and every Print or Xerox per-page product appears on this screen
  automatically. Each machine, cost part and product has an on/off switch and every figure can be typed in by hand ("Type your own").
- Your machines were added to the Machines tab (4 printers with their watts; the laminator, heat press and impulse sealer with their power
  noted). **Ink / toner prices are not filled in** (only electricity is charged until you enter them), and the pages-per-minute values are
  my assumptions: please adjust them.
- Monthly section: ink / toner, drum and electricity charged to orders per machine and per month, compared with what you recorded in Expenses.
  In Reports the net profit does not subtract ink (category Ink & Supplies) or electricity that was already charged to orders.

## Phase 3.7 — Stock out and Stock count (Inventory screen buttons)
- **Stock out** records stock that leaves without a sale: personal use (owner), gift / sponsorship, sample, waste / reject, damaged / expired.
  Pick a material (paper, ink, notebook stock) or a product (taken through its recipe), the quantity, date and a note. Each gets an ID like SO-000001
  and can be cancelled by an admin, which returns the quantity to stock. No recipient or sponsor is recorded.
- **Net profit:** gifts, samples, waste and damaged are deducted as a business loss. Personal use is shown separately as an owner withdrawal and is not deducted.
  Reports show a Stock out section and a Stock Out sheet in Excel.
- **Staff:** may record samples, waste / reject, damaged / expired and stock counts up to a limit per material (Admin > Settings, default ₱500). Personal use,
  gifts, cancelling and bigger count differences are admin only. Staff do not see peso values.
- **Stock count sheet:** type the counted quantity for many materials, check the differences (with peso value for admin), then apply. Each difference is
  saved as a "Count correction" and the material gets a last-counted date (also shown on the Inventory list). Count corrections are reported for information and are not deducted from profit.

## Phase 3.8 — Arrange online products
- Online products now have the same drag-and-drop and ▲▼ arrows as the Products screen (categories and products, plus A–Z per category). The order is saved automatically and is the order shown in the online order form's product list.

## Phase 3.9 — Online recipes, online bulk import, down payment per product, A6 receipt
- **Online products use their own recipe.** Online products > New / Edit now uses the same form as walk-in products (price, minimum qty, notes, recipe). The recipe is taken out of stock when an online order goes to *In Production* (once per order). Photo, Rush ID and other online products can also join Cost per page (ink + electricity).
- **Bulk import for online orders.** Online orders > Bulk import, with downloadable Excel and CSV templates (same rules as walk-in orders).
- **Delete a product in Cost per page.** Use the Delete button on its row. The product stays; it just stops being charged ink and electricity and is not added back automatically. Add it again from the form below if needed.
- **Down payment per product.** Walk-in product form has a *Needs down payment* checkbox (uses the % from the Admin page). Only the items that need it count toward the required down payment. Online products never need one. After upgrading, existing Print, Xerox and Rush ID products are set to *no down payment*; tick it on any other product that should keep it.
- **Acknowledgement Receipt (AR)** is now A6 (105 x 148 mm) on one page, with your logo at the top-left from `static/logo.png` (square PNG; the PDF uses it too). Orders with more than 8 items show "+ N more items" with their subtotal.

## Phase 3.10 — Export
Export Excel / Export CSV buttons (admin only) on: Orders, Online orders, Inventory, Expenses, Customers, Online customers, Products, Online products, Suppliers, Machines and Stock out.
- **Orders, Online orders, Inventory and Expenses** are exported with exactly the same columns as their upload templates, so a file can be edited and uploaded again. Orders and Online orders export every row that matches the filters on the page (not just the page you see). Expenses export the month shown; "Export all months" gives everything.
- Only one payment fits the template: orders with several payments export the total received, the first payment's method and date. Cancelled payments are left out.
- Inventory exports purchases only (not stock count corrections), so re-uploading it skips purchases that already exist.
- The other lists export the columns you see, plus a few useful extras.

## Phase 3.11 — Restructured products (Category / Product / Description)
- A product is identified by Category + Product, so the same name can exist in two categories (e.g. Daily Planner A5 100s under Notebook and Notepad).
- **Description is a default.** It is stored on the product (New / Edit forms) and filled in on the order form when the product is picked. You can edit it on each order; text you typed yourself is never overwritten. A blank Description on a bulk upload takes the product's default.
- **Down payment:** Print, Xerox, Rush Id, Others (Services) and Consumable Sales start with "needs down payment" off. Online products never need one.
- The built-in catalog now follows your restructured workbook and price list: 82 walk-in products (new **Magnetic Photo** category with the Ref Magnet products) and 46 online products (the 40 from the price list plus the 5 Customize products and Daily Planner A6 80s that orders use). Each product has a Category, a Product name and a **Description** that fills in on new order lines (you can edit it per line). Prices, minimum quantities and pricing types come from the price list. "Ref Magnet ATM Size" is one product at the 20+ price; its note says PHP 25 each for 50 pcs or more.
- **Start over tool (`reset_data.bat`)** replaces orders, customers, stock and the old product lists with the new catalog. It keeps users and passwords, settings, machines and maintenance logs, suppliers, printer Cost-per-page settings and expenses you typed yourself. A backup is saved first. Stop the app before running it.
- After that, upload four files in this order (Admin > Bulk import): 1 Inventory, 2 Expenses, 3 Walk-in orders, 4 Online orders. Each order line already carries its new Category and Product.

## Not built yet (next phases)
BIR invoice format, price calculator, audit-log viewer, Windows installer.

## Notes
- Amounts are rounded to the centavo; all data is in `data/xcelarts.db` (SQLite).
- Imported payments have no method recorded (shown as "Unspecified (imported)") because the Excel does not keep one.
- Some imported orders have no cost in your Excel (marked "cost pending"; see the Needs cost filter). Enter their costs on the order page so profit and tithes are right. Importing the Cost sheet does not fill these in.
- Run the self-test with: `python tests/smoke_test.py path\to\XA_Pricelist.xlsx`

## Windows blocks a package ("Application Control policy has blocked this file")
The app only needs three packages (Flask, openpyxl, waitress) and no compiled libraries such as pandas, numpy or Pillow, so it starts on PCs with strict security policies. If you ran an older version, delete the `venv` folder once so only the needed packages are installed, then start `run.bat` again.
