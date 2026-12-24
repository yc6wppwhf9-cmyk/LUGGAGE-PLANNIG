# High Spirit · Luggage operations

Monthly planning, plant stock, production, sales and dispatch for luggage, for High Spirit Commercial Ventures Pvt Ltd.
Distributors keep ordering through the existing **DMS**. The DMS reads luggage stock from this app and sends luggage orders back to it.

```
Planning ─ BOM + plant stock + plan (Excel) ─▶ material plan, FG-wise shortage, requests
Warehouse ─ ships/receives material, counts stock, dispatches POs, bookings and DMS orders
Production ─ starts batches (uses stock) → Shell moulding → Assembly → Packing → Packed → barcode
Sales ─ holds (expire automatically) and bookings on ready or incoming stock
DMS ◀── /api/dms/* ── open-pool stock, distributor orders, pre-bookings
```

| Part | Stack | Host |
|---|---|---|
| `backend/` | FastAPI · SQLAlchemy 2 (async) · asyncpg | Render (or any Python host) |
| database | PostgreSQL | Supabase |
| `frontend/` | React 18 · Vite · React Router | Vercel |

## 1. Database (Supabase)

1. Create a project in Supabase.
2. Go to **Project settings → Database → Connection string**. Copy the **Session pooler** URI (port 5432) and put in your database password.
   The direct connection (`db.<ref>.supabase.co`) also works where IPv6 is available.
3. That's it. The API creates its tables on first start; `backend/schema.sql` is the same schema if you prefer to run it in the SQL editor. No extensions are needed.

Row level security is switched on for every table with no policies. That closes Supabase's public REST API, which this app does not use. The API connects as the database owner, so it is not affected. Supabase's advisor will list "RLS enabled, no policy" as info: that is intended.

Put the API on Render in the same part of the world as the database (each screen makes several queries).

Every change runs in one transaction under a Postgres advisory lock, so two people pressing buttons at once can never double-count stock.
The prepared-statement cache is switched off, so the Supabase pooler works.

## 2. API (`backend/`)

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env        # fill in DATABASE_URL, SECRET_KEY, DMS_KEY, ADMIN_*
uvicorn app.main:app --reload --env-file .env
```

The first start creates the admin from `ADMIN_EMAIL` / `ADMIN_PASSWORD`. That only happens while there are no users. Then sign in and add the team under **Admin → Team**.

**Render:** easiest is **New → Blueprint** with this repo (`render.yaml` fills in everything except the values it asks for). Or create a Web Service with root directory `backend`.
- Build command: `pip install -r requirements.txt`
- Start command: `uvicorn app.main:app --host 0.0.0.0 --port $PORT`
- Environment variables: those in `.env.example`, with `ENV=production`.

### Roles

| Role | Can |
|---|---|
| planning | load BOM and plan, change and send the plan, request material |
| warehouse | load stock counts, ship/receive material, receipts, dispatch |
| production | start batches, move stages, barcode |
| sales | holds and bookings |
| viewer | look only |
| admin | everything, plus team, settings and closing the month |

Warehouse and Production people can be set to one plant (**Admin → Team → Plant**). They then see both plants but change only their own: stock counts, material and batches. Barcoding and dispatch happen at B15. Set people who record both B15 and Cosmus, or ship from the central store, to **Both**. Planning, Sales and Admin always work across both.

After 10 wrong passwords for an email, sign-in for it pauses for up to 15 minutes. An admin can end that at once by setting a new password.

## 3. Web app (`frontend/`)

```bash
cd frontend
npm install
npm run dev                 # http://localhost:5173, /api is proxied to :8000
```

**Vercel:** import the repo with root directory `frontend` and the Vite framework preset.
- Set `VITE_API_URL` to the API's URL.
- Add that Vercel URL to the API's `CORS_ORIGINS`.
- `vercel.json` already sends every path to the app.

## 4. Excel formats

Download templates from **Planning → Monthly inputs**. Every sheet in a file is read. Sheets without the columns (such as a "SKU list") are ignored. All row problems are reported at once.

| File | Columns |
|---|---|
| BOM | `FG INV` · `ITEM_NAME` · `RM INV` · `DEPARTMENT` · `COMPONENT NAME` · `COMPONENT_QUANTITY` |
| Plant stock (B15, Cosmus) | `Component Code` · `Component` · `Unit` · `Available` |
| Plan | `Plant` · `FG INV` · `Planned packs` · optional `Channel` · `PO` · `Rate` |

BOM details:
- `SKU` and `MFG INV` are accepted for `FG INV`.
- BASIC / BARCODE / MAKING rows are skipped.
- Sub-assemblies such as shells are exploded into their materials.
- The same RM in two departments adds up.

Plan details:
- A blank PO (or `STOCK` / `OPEN`) means the open pool. Those packs go on sale on the DMS.
- A line with a PO is reserved for that customer.

Stock details: before the month starts, a stock file is the plant's opening stock (material already in transit stays in transit). After that, or once material has been received at the plant, it is a stock count that sets on-hand for the components in the file only.

### Container packing lists

When a container is loaded for a plant, the warehouse uploads its packing list in **Material inward → Upload packing list** instead of pressing **Ship**. Columns: `Component Code` and/or `Component`, `Unit`, `Qty` (also read as Quantity, Shipped Qty, Packed Qty), and optionally `Container`. Rows for the same component (one per carton) are added up.

- Each row ships the plant's open requests for that component, oldest first, with the quantity really loaded. If Planning asked for 100 and the container carries 70, the request goes in transit with 70 and a new request for the other 30 is raised automatically.
- Anything loaded beyond the open requests also goes in transit, so it is not lost.
- Requests for components not on the list stay open for the next container.
- Planning sees the real numbers: the material plan's "In transit" column, and **Count material in transit** on the FG shortage page shows what each line can start once the container arrives. The upload message says how many packs the affected lines can start.

### The month

1. Planning loads the BOM, plant stock and the plan. The plan is a draft until Planning presses **Send plan to production**; Production cannot start batches before that. Sending locks the BOM and plan files; receipts and material requests do not, so a wrong file can still be replaced until then.
   - **Request all** in the material plan requests every short component on the list in one step.
   - A batch can move on in parts: the packs that move become a new batch, the rest stay.
2. Mistakes can be undone. Production can move a batch back a stage; cancel packs from a batch (material goes back to plant stock) or scrap them (material lost, also for packs that never come back from Cosmus); and undo a barcode, which sends free released packs back to Packed. Cancelled and scrapped packs are still to make on the plan.
3. An admin closes the month in **Admin → Settings**. The month is saved under **Past months** (download as Excel) and everything still in flight carries over: plant stock and transit, batches in production, unsold and reserved packs, holds, bookings, undispatched DMS orders and open material requests. Carried lines are marked "from <month>" and sell first on the DMS. Selling them does not lock the new month's plan.
   - Packs that were never started are not carried. Put any still needed, including the rest of a customer PO, in the new plan.
   - The app remembers what earlier months sent against a PO. If the new plan asks for more than is left, Planning gets a warning on loading, in **Production plan** and before sending. It can still be sent, for a PO the customer raised; the higher figure then becomes the PO quantity.
   - If the new plan has a rate for a carried FG, the DMS charges that rate on the carried packs too. Planning can change a rate at any time in **Production plan**.
   - Finished orders and bookings stay visible as history.

### Cosmus (job worker)

Cosmus makes packs for us; our own people record its stock and batches. When a Cosmus batch is packed, its packs still have to come back:

1. **Warehouse → Material inward → Finished packs coming back**: receive what reached B15. Part of a batch is fine; the rest stays listed as still at Cosmus.
2. **Production → Barcode & release**: barcode the received packs. Only then do they fill bookings or go on sale on the DMS. Until then the DMS shows them as arriving soon.

## 5. DMS integration

Every call sends the header `X-Luggage-Key: <DMS_KEY>`.

| Call | Purpose |
|---|---|
| `GET /api/dms/stock` | `{version, at, sync_on, min_order, skus:[{sku, name, rate, orderable, open, incoming, next_ready}]}`. "Ready stock" = `open`, "Arriving soon" = `incoming`. Poll it, or reload when `version` changes. `orderable` is false while the rate is missing, or differs between this month's lines of the SKU: orders are refused until Planning sets one rate in Production plan. |
| `POST /api/dms/orders` `{sku, qty, distributor, ref}` | Places an order from ready stock. Send the DMS order id as `ref`: a retry with the same `ref` returns the same order and never doubles. The same `ref` with a different SKU, quantity or distributor is refused (HTTP 400). |
| `POST /api/dms/orders/{no}/cancel?distributor=` | Cancels while still processing. Packs go back on sale. |
| `GET /api/dms/orders?distributor=` | The distributor's luggage orders and their status. |
| `POST /api/dms/bookings` `{sku, qty, distributor, ref}` | Pre-books incoming stock. It fills automatically, oldest first, as packs are barcoded. Always send `ref`: it works as for orders, and without it a retry books twice. |
| `POST /api/dms/bookings/{no}/cancel?distributor=` | Cancels the distributor's own pre-booking (`distributor` is required). Packs not yet sent go back on sale. |
| `GET /api/dms/bookings?distributor=` | The distributor's pre-bookings. |

On the DMS side, luggage SKUs should come from `/api/dms/stock` instead of the ERP stock import.
Those DMS changes are a separate step, done in the DMS repository.

## 6. Tests

The tests need a disposable Postgres database. They drop and recreate every table.

```bash
cd backend
TEST_DATABASE_URL=postgresql://postgres@localhost:5432/luggage_test pytest -q
```

They cover file parsing, roles, a full month from upload to dispatch, bookings on incoming stock, stock counts, sending the plan, undoing production steps, and closing a month with carry-over.
A consistency check after every step confirms produced = open + held + to ship + dispatched.
