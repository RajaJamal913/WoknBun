# Wok & Bun POS Terminal

An Electron desktop app for order punching at the counter — the cashier-facing
half of Phase 1 (the Django backend is the other half, delivered earlier).

## Setup

```bash
cd pos-terminal
npm install

# better-sqlite3 is a native module - it must be rebuilt against
# Electron's Node.js ABI, not your system Node's. This is a one-time step
# after every npm install:
npx electron-rebuild -f -w better-sqlite3

npm start

# Tests run on plain Node and need better-sqlite3 built for system Node:
npm rebuild better-sqlite3 && npm test
```

Point it at your Django backend by setting `WOKNBUN_API_URL` before running
(defaults to `http://localhost:8000/api`):

```bash
WOKNBUN_API_URL=https://your-server.com/api npm start
```

Configure your receipt printer via `PRINTER_TYPE` and `PRINTER_INTERFACE`
environment variables (see `print/receiptPrinter.js` for the format —
`tcp://<printer-ip>:9100` for a network thermal printer is the most common
setup).

## Cor and Shangyaki

The menu screen has a button row: **Wok & Bun | Cor | Shangyaki**. Pressing a button opens
that restaurant's menu. Each bill is for one restaurant (switching with items in the cart asks
first and clears the order). Cor and Shangyaki menus come from `/api/cor/...` and
`/api/shangyaki/...`, and their sales are sent to `/api/<restaurant>/pos-orders/`, so they are
stored in that restaurant's own order table (see `restaurants.js`).

Their records stay separate everywhere, each under its own heading:

- **Order Histories** - one headed section per restaurant (Wok & Bun, Cor, Shangyaki) for the current
  shift. Settle, Refund, Cancel and Print on a Cor / Shangyaki order go to that restaurant's own endpoints.
- **Reports** - a *Restaurant* picker: Wok & Bun, Cor, Shangyaki, or *All restaurants* (each under its own
  heading). Sales Summary, Sales by item, Hourly and Cancellations & Refunds exist for all three;
  Profit & Loss and the manager Dashboard remain Wok & Bun only.
- **Close shift / cash count** - the dialog lists each restaurant's cash and card sales and refunds, then
  the expected cash in the drawer (opening cash + all cash sales - cash refunds) and whether the counted
  amount is over or short. A shift can't be closed while any restaurant still has unpaid orders on it.

## What's here

- **`main.js`** — Electron main process: window creation, all IPC handlers,
  periodic background sync
- **`preload.js`** — the narrow, safe bridge exposed to the UI as `window.pos`
- **`db/localDb.js`** — local SQLite: the offline order queue + cached menu
- **`sync/syncEngine.js`** — pushes queued orders to Django; the core of the
  offline-first design
- **`print/receiptPrinter.js`** — ESC/POS thermal receipt printing
- **`renderer/`** — the on-screen UI (plain HTML/CSS/JS, no bundler)
- **`tests/syncEngine.test.js`** — automated tests for the offline queue and
  sync logic (`npm test`)

## What's actually been verified vs. not

**Verified with automated tests (`npm test`, 20 tests: sync queue, dead-letter handling, local DB upgrade, auth refresh):**
- Orders queue locally and are never lost on a network failure
- A failed order never blocks the rest of the queue from syncing
- Duplicate submissions (e.g. a retried sync) don't create duplicate orders
- Offline menu caching round-trips correctly

**Verified with a real running instance** (launched via Electron in a
headless Linux sandbox with a virtual display, driven by an automated
browser controller, screenshotted):
- The app launches and renders the login screen correctly
- Login → Open Shift → the real menu loads from a live Django backend
  (confirmed: 11 categories, correct items and prices)
- Adding an item to the cart and submitting creates a real row in the
  Django database with the correct item and total

**Not verified — needs your confirmation on real hardware:**
- Actual receipt printing to a physical thermal printer (no hardware in
  this sandbox)
- The full offline→reconnect→sync cycle running live end-to-end (the
  underlying logic is unit-tested and the pieces are each verified
  separately, but I wasn't able to get a live "kill the network mid-order"
  browser-driven test to complete cleanly within this sandbox's tooling
  limits — worth you testing directly: unplug the network, punch an order,
  plug it back in, confirm it appears in Django)
- Settle and Refund screens specifically via UI clicks (the backend logic
  for these is fully tested — see the earlier Phase 1 backend delivery —
  but I didn't click through these specific screens in the live Electron
  session before running out of testing time)

## Next steps

- Test settle/refund/close-shift by clicking through them on your machine
- Confirm real printer output with your actual Xprinter/Epson hardware
- Package into a distributable installer (`electron-builder`, not yet
  set up) once you're happy with the core flow

## UI redesign notes

- `renderer/styles.css` is rebuilt around CSS variables (colours, radii) at the top of the file.
- Menu photos live in `renderer/images/menu/` (400x267 JPEGs). `renderer/itemImages.js` matches
  menu item and deal names to photos; add a line to `ALIASES` to fix a wrong or missing match.
  Items with no photo show a coloured letter tile.
- The Plus Jakarta Sans font is bundled in `renderer/fonts/` (the CSP blocks remote fonts).
- `alert()` / `confirm()` were replaced by `toast()` and `confirmDialog()` in `renderer.js`.
- Not yet click-tested in real Electron: Settle, Refund, Close shift. Run through them once.

## Takeaway delivery charges and bill preview

- Pressing **Place order** on a **Takeaway** order first asks for the delivery distance in km
  (Rs. 15 per km, whole-rupee rounding; "No delivery" skips it). The rate lives in
  `renderer/delivery.js` (`DELIVERY_RATE_PER_KM`).
- Every order then shows a **bill preview** (items, subtotal, discount, tax, delivery, total) and is
  only recorded when the cashier taps **Place order** on it. Takeaway bills have a **Change distance** button.
- Printing a receipt (after settling, or from History / Online Orders) also shows the bill first and
  prints only on **Print receipt**. The automatic kitchen slip for an accepted website order still prints directly.
- Delivery is added after tax and is not discounted. The POS sends `delivery_charges` and
  `delivery_distance_km` with the order; the Django order endpoint must accept them (see below).
- Tests: `tests/delivery.test.js`.

## Several restaurants on one terminal (Wok & Bun, CORR, Shangyaki)

- The terminal downloads every restaurant's menu (`?restaurant=all`) and shows a switcher above the menu.
  It is hidden when the server has only one restaurant, or is an older server without restaurants.
- A bill is for **one restaurant**. Switching restaurant with items in the cart asks first and clears the cart.
  The server also refuses a mixed cart.
- The bill preview and the printed receipt show that restaurant's name, address and phone numbers.
- History shows which restaurant each order was rung up on.
- The restaurants, their phones and menus are managed on the server (Django admin -> Restaurants;
  `python manage.py load_restaurant_menus`). Deploy the backend first; terminals without this update keep
  working and keep seeing the Wok & Bun menu.
