# Price Tracker — Roadmap

A desktop app that tracks price and stock of products (Amazon first, more stores
later), with per-user cloud accounts, price-history graphs, exports, and
notifications.

## Architecture

- **`core/`** — data + scraping (framework-agnostic)
  - `models.py`, `db.py`, `repository.py` — SQLAlchemy models + local SQLite repo
  - `datastore.py` — backend switch (local SQLite ↔ Supabase) used by UI/services
  - `cloud/` — Supabase config, client, auth, session store, cloud repository
  - `scraping/` — `RetailerAdapter` interface + `AmazonAdapter` + registry
- **`services/`** — scrape worker (threaded), refresh, export (CSV/Excel),
  timescales, stock classifier
- **`ui/`** — PySide6 windows/dialogs (`main_window`, `login_dialog`,
  `settings_dialog`, `graph_dialog`, `edit_dialog`), theming, icons
- **`main.py`** — entry point (login ↔ window loop, theme, app icon)
- Packaging: `PriceTracker.spec` (PyInstaller), `installer/PriceTracker.iss`
  (Inno Setup), `version_info.txt`

**Stack:** PySide6 · pyqtgraph · SQLAlchemy · Selenium + BeautifulSoup · Supabase
(Postgres + Auth) · keyring · pandas/openpyxl · PyInstaller + Inno Setup.

---

## Completed

### Phase 1 — Data layer
SQLAlchemy `Product` + `PriceHistory`, SQLite in `%LOCALAPPDATA%\PriceTracker`,
repository CRUD + change detection + hourly snapshots. Nullable `user_id` from
day one for the later accounts phase.

### Phase 2 — Pluggable scraper
`RetailerAdapter` interface + `ProductData`; `AmazonAdapter` (selectors, URL
normalization, parsing); registry dispatches by URL domain. Selenium-primary
fetch with a requests fallback and startup retries.

### Phase 3 — Desktop UI (PySide6)
Product table, add/edit/delete, clickable title links, orange change
highlighting; pyqtgraph price-history dialog with timescale selector; CSV/Excel
export.

### Phase 4 — Background updates
`QTimer` 5-minute auto-refresh (updates + tray notifications) and hourly history
snapshot; system tray keeps the app running when minimized.

### Phase 5 — Packaging
One-folder PyInstaller build (`.exe`) + Inno Setup installer.

### Phase 6 — Accounts & cloud sync
Supabase Auth (register + email confirmation, login) and cloud Postgres data
with row-level security; the app requires login and uses the cloud backend.

### Phase 7 — Click-to-sort headers
Product / Price / Stock / Last-checked cycle ascending → descending → manual
(position) order, with the native sort arrow; choice persisted.

### Phase 8 — Remember me / auto-login
"Remember me" stores the Supabase refresh token (never the password) in the OS
keyring; startup auto-login with fallback to the login dialog.

### Phase 9 — Stock graph *(later removed)*
Originally a Price | Stock toggle in the graph window. **Removed:** stock isn't
reported reliably across all sites, so the graph is **price-only** now. (The
stock classifier is still used for back-in-stock change detection.)

### Phase 10 — Settings page + logout
Change name / password / email and export data from Settings; Log out clears the
saved session and returns to the login screen.

### Phase 11 — Theming, font, icon, packaging hardening
Material (default) / Light / Dark themes, live-switchable; bundled Orbitron font
+ a "choose any font" picker; shopping-cart app icon (window/taskbar/tray);
manual row ordering with up/down arrows; layout persistence; "Close to tray"
switch. Hardened build: embedded version info, no UPX, per-user install,
bundled cloud config so the installed app is account-enabled on any machine.

### Phase 12 — Center-aligned columns
Price / Stock / Last-checked columns center-aligned; Product stays left-aligned.

### Phase 13 — Product image in each row
Adapters extract the main image URL (`ProductData.image_url`); `image_url`
column added (local model + Supabase migration). An async loader
([ui/image_cache.py](../ui/image_cache.py)) downloads each thumbnail once,
caches it under `%LOCALAPPDATA%\PriceTracker\images\`, and shows it in a new
image column (56px thumbnails in 70px rows).

### Phase 14 — Away-changes + back-in-stock notifications
Channel-agnostic `NotificationService` ([services/notifications.py](../services/notifications.py))
with a tray channel. On launch, a one-shot background refresh diffs current
price/stock against the values persisted from the last session and notifies
("While you were away"). Back-in-stock is detected via the stock classifier's
`OUT → available` transition and surfaced separately, in both startup and the
5-minute refresh. Notifications are categorized (back in stock / price / stock).
**Later change:** the on-launch auto-refresh was removed (it froze the app
launching many scrapes at once), so refresh now runs only on the periodic timer
or manually — the startup "while you were away" diff/report no longer auto-runs.

### Phase 15 — Telegram notifications
`TelegramNotifier` ([services/telegram.py](../services/telegram.py)) plugs into
the NotificationService: self-gating, async (never blocks the UI). Settings →
Telegram: bot token (stored in keyring), chat ID + enabled (QSettings), a
"Send test" button, and an in-app step-by-step setup guide with clickable
@BotFather / @userinfobot links. The Settings dialog is scrollable so it never
squeezes as sections grow. Token is never logged.

### Phase 16 — Beyond Amazon (generic structured-data adapter)
A `GenericAdapter` ([core/scraping/generic.py](../core/scraping/generic.py))
handles any non-Amazon site by reading standardized structured data —
schema.org JSON-LD `Product` first, then Open Graph / product meta tags — for
name, price, currency, availability, and image. Registered as the catch-all
after Amazon. This covers many stores (Trendyol, Hepsiburada, …) without
per-site selectors; sites exposing neither return a clear error, and we can add
a bespoke adapter for those later. Robust price parsing handles US/EU formats.
Dedicated adapters so far:
- **n11** ([core/scraping/n11.py](../core/scraping/n11.py)) — title, image, and
  price read from the embedded JS state (`"priceFloat"`), since the visible
  price is a bot-gated XHR; no reliable stock, so it's skipped.
- **Hepsiburada** ([core/scraping/hepsiburada.py](../core/scraping/hepsiburada.py))
  — uses stable `data-test-id` hooks (classes are hashed) for title/price, with
  the `data-hbus` JSON price as fallback; best-effort stock.
- **AliExpress** ([core/scraping/aliexpress.py](../core/scraping/aliexpress.py))
  — title (`h1[data-pl=product-title]`) + current price via stable class prefix
  (`[class*="price-default--current"]`) and `og:image`; stock skipped. Has
  anti-bot (baxia) that may occasionally serve a challenge instead of the page.
- **İtopya** ([core/scraping/itopya.py](../core/scraping/itopya.py)) — clean
  class names: title, visible DOM price (`.product-details__sidebar_newprice`),
  `img[data-id=imgMain]` image, best-effort stock. Deliberately ignores the
  JSON-LD price (it's stale/different from the displayed price here).
- **Sinerji** ([core/scraping/sinerji.py](../core/scraping/sinerji.py)) — clean
  class names: title (`.pageTitle h1`), price (`.priceWrapper .price` /
  `.defaultPrice`), carousel image (`data-img`), best-effort stock.
- **İncehesap** ([core/scraping/incehesap.py](../core/scraping/incehesap.py)) —
  microdata hooks (`itemprop` name/price/image) that survive the Tailwind utility
  classes; price from machine-readable `[itemprop=price]`, relative image URL
  made absolute. Also fixed the shared price parser to read Turkish thousands
  without decimals (`5.009` → 5009).
- **Trendyol** — *parked.* It actively blocks headless automation (serves an
  obfuscated anti-bot page); undetected-chromedriver also failed here. Would need
  a paid scraping API / residential proxy, so it's deferred.

### Phase 17 — Updater & version engine
Single `__version__` source ([core/version.py](../core/version.py)), shown in the
window title and a **File → About** dialog. On startup (and via **File → Check
for updates…**), a background check queries the GitHub Releases "latest" API
([services/updater.py](../services/updater.py)). If a newer release exists, the
app **downloads the attached installer (.exe) in the background and runs it**,
then closes so the install can finish (falls back to opening the release page if
the release has no installer asset). The downloaded installer is unsigned, so
SmartScreen may warn ("More info → Run anyway") until code signing is added.

### Phase 18 — Startup changes report window
After the launch "while you were away" refresh, if any price/stock changes were
detected, a report window ([ui/changes_dialog.py](../ui/changes_dialog.py)) lists
them in a table — product, old → new price, and stock / back-in-stock — alongside
the tray notification. Scope is **this startup only** (changes between last
shutdown and this launch); it doesn't show history and doesn't appear when
nothing changed. The 5-minute refresh still only notifies (no window).

### Phase 19 — Configurable refresh interval
A dropdown in the toolbar (5 / 15 / 30 minutes / 1 hour) for the auto-refresh
interval. Changing it takes effect **immediately** (restarts the refresh
`QTimer`), is persisted in `QSettings`, and is restored on launch.

### Phase 20 — Directional change colors
Price/Stock cells are colored by direction: **increase → yellow, decrease →
green** (orange when changed but direction is indeterminate). Price compares
`last_price` vs `prev_price`; stock compares the classifier level (out→in =
increase), then quantity as a tiebreaker.

### Phase 22 — Row numbers
A `#` column at the far left showing each row's 1-based **display position**
(muted gray), set in `_append_row` from the append order so it re-sequences
automatically on sort/reorder. (Done before Phase 21.)

### Phase 23 — Site logo per row
Retailer logo column **between the move arrows and the product image**, mapped
via the scraper registry (`get_adapter(url).name`) to a bundled PNG in
`assets/logos/`, with `generic.png` as the fallback. `ui/logos.py` caches scaled
pixmaps; `scripts/normalize_logos.py` trims + uniform-scales the raw originals.

### Phase 24 — Per-row refresh + status indicator
A **Refresh** button on each row (`_refresh_one`) re-scrapes just that product
and updates only its row, plus a **Status** column indicator: `⟳` refreshing →
`✓` done / `✗` error (tooltip shows the reason). Works for "Refresh All" too —
rows flip to ✓/✗ live as each async task finishes. Batch and single refresh
share `_persist_scrape`; single-row refresh is gated while a batch runs.

### Phase 21 — Scraping performance
`requests`-first fast path: each adapter now splits fetch from parse (`_parse`),
so `RetailerAdapter.scrape()` tries a plain HTTP fetch and reads the price from
the initial HTML (embedded JSON like n11's `priceFloat`, microdata, JSON-LD,
server-rendered DOM), only launching headless Chrome when the data isn't there
— ~100x faster for server-rendered sites. Also: image loading disabled on all
platforms (was Linux-only), a shared keep-alive HTTP session, and scraping moved
to a dedicated pool capped at 3 so "Refresh All" can't spawn a swarm of Chrome
instances (the global pool stays free for thumbnails/notifications).
Persistent-browser reuse (Part D) was deferred — see Upcoming.

### Phase 25 — Auth confirmation email + post-confirmation page
Polish the sign-up confirmation experience (Supabase Auth):
- **Confirmation email:** a proper branded HTML template — Price Tracker name +
  cart logo, clear "Confirm your email" CTA button, plain-text fallback, sane
  subject/sender. Configured in the Supabase dashboard (Auth → Email Templates)
  using its template variables (`{{ .ConfirmationURL }}` etc.).
- **After-confirmation page:** the link currently lands on a bare/default page.
  Point Supabase's redirect at a small branded "Email confirmed — you can now
  sign in to Price Tracker" page (or a clear in-app deep-link/message) instead.
- Mostly dashboard config + a static page; no app code beyond the redirect URL.

### Phase 26 — Consistent row selection highlight
Selecting a row highlights the plain text cells blue, but the **widget cells
don't follow** — move arrows, logo, image, status, and the Actions buttons keep
their default background (see screenshot), so a selected row looks patchy.
- Cause: `setCellWidget` cells paint the widget over the cell, so the table's
  selection brush never shows through.
- Fix options: make widget containers transparent and let the row brush show
  (`setAutoFillBackground(False)` + transparent stylesheet), **or** drive the
  selection color via the table's stylesheet / a custom delegate / a
  `selectionChanged` handler that tints each row's widgets to match.
- Goal: the entire row (including widget columns) reads as one consistent
  selection. UI-only; no schema.

### Phase 27 — Preserve scroll position on reload
After scrolling down, adding a URL or refreshing jumps the table back to the
top, because `reload()` clears and rebuilds every row (resetting the scrollbar).
- Fix: capture `table.verticalScrollBar().value()` before the rebuild and
  restore it after (and ideally keep the selected/added product in view). Guard
  against the new content being shorter than the old offset.
- Applies to `reload()` callers: Add Product, single/batch refresh, move,
  edit/delete. UI-only; no schema.

### Phase 28 — Google Stitch / Material 3 visual restyle
Adopt the look of Google Stitch (Google's AI UI-design tool, Material 3
aesthetic). Stitch outputs **web** designs/HTML-CSS, so there's no direct import
into Qt — we emulate the style with a Qt stylesheet (QSS) theme:
- Material-3 color tokens (primary/surface/on-surface), rounded corners, subtle
  elevation/shadows, consistent spacing, and a clean type scale.
- Restyle the high-traffic widgets: toolbar, buttons, inputs, the product
  table (header, rows, selection), status/menu bar.
- Workflow: optionally generate a reference mockup in Stitch, then translate it
  to QSS; build on the app's existing theming/dark-mode so both themes get the
  new look.
- Coordinate with Phase 26 (selection highlight) so the table styling is done
  once. UI-only; no schema; no new runtime deps (pure QSS, optional design-time
  use of Stitch).

*Shipped:* new "Stitch (Material 3)" theme (default) + M3 tokens on every theme;
tonal pill buttons, filled-primary CTAs (`Add Product` / `Refresh All`), filled
rounded inputs, card-like table, refined header/scrollbars; transparent
`#rowcell` wrappers so rows/selection render consistently.

### Post-v0.5.0 fixes & polish (v0.6.x – v0.7.0)
Incremental fixes/features shipped after Phase 28 (not numbered phases):
- **Scraping / build:** bundled Selenium's lazily-imported Chrome submodules so
  browser-fallback scraping works in the packaged app; Sinerji/İtopya now wait
  for the title *text* (JS-rendered SPA) instead of mere element presence.
- **Price graph:** single line with hoverable dots only at price changes, marked
  at **both ends** of each segment; tooltips show price, time, and the +/- delta.
- **Notifications:** manual "Refresh All" now notifies (was auto-refresh only);
  per-product **list** format with directional price arrows (red/up = rose,
  green/down = fell) and the **store name** leading each line.
- **Window state:** maximized/full-screen restored after close-to-tray or restart.
- **Duplicate guard:** adding an already-tracked URL is blocked with a warning
  (canonical URL compare; normalizes Amazon /dp vs /gp).
- **Logos:** lookup falls back to the domain word for adapter-less sites; added
  Teknosa, Vatan Bilgisayar, Akakçe, Media Markt, Trendyol.

### Phase 29 — "Never" auto-refresh option
**Never** added to the auto-refresh dropdown; selecting it stops the refresh
`QTimer` so the app tracks **only on demand** (manual "Refresh All" / per-row).
New `_apply_refresh_interval` guards the `0` case (`QTimer.start(0)` would
otherwise fire continuously); persisted in `QSettings` and restored on launch.

### Phase 30 — Theme-aware link (URL) color
Each theme gained a tuned `link` token, and `link_color()` reads the active
theme — so the product-name link harmonizes per theme instead of a fixed blue.
Changing the theme reloads the table so the new color applies live.

### Phase 31 — Refresh progress counter
The bottom-left status bar shows a live `done/total` counter ("Refreshing
15/100…") that ticks up in `_on_refreshed` as each async fetch finishes.

### Phase 32 — Inline price-change arrow in the Price column
Price cells show **red ▲ up / green ▼ down** next to the price when it changed,
and nothing when a later scan finds no change. Price colors now match the
notification convention (Phase 20's yellow-up replaced by red for price; stock
colors unchanged).

### Phase 33 — Target-price alerts
Per-product **target price** (set in the Edit dialog): the price cell shows a 🎯
badge when the current price is at/below it, and a **"🎯 Target price reached"**
alert (tray + Telegram) fires on the scan that crosses below — not on every scan
after, re-arming if it goes back above. Stored as `products.target_price`,
checked in `_persist_scrape`. (Percent-drop / recent-average variant deferred.)

### Phase 34 — Product groups (manual comparison sets)
User-defined comparison sets. New `groups` + `group_members` tables (both
backends; RLS on Supabase). Right-click a product → add to / remove from groups;
the **Groups** menu lists every group (one click opens it) plus a manager
(create / rename / delete). The **group view** shows members **cheapest-first**
with a color swatch, logo, clickable name link, current price, and 30-day low
(cheapest highlighted), above a **combined price graph** — each line + legend
tagged by store, with hover tooltips (`site · product · price · time`); a
draggable splitter sizes the table vs. graph. Membership is a reference (FK
`on delete cascade`), so deleting/refreshing a product flows through
automatically. Group-level alerts can layer on later via Phase 33. **v0.17.1:**
right-click a product in the group view → **Delete** removes it from the group
(`remove_from_group`) and the main list (`delete_product`, soft — history kept);
the view rebuilds and the main window refreshes via an `on_changed` callback.
**v0.17.2:** the same right-click menu also offers **Move to group** (other
groups + New group… — `remove_from_group` + `add_to_group`, product stays
tracked) and **Add to cart** (immediate `add_to_cart`). **v0.17.3:** adds
**Remove from group** (this group only; product stays tracked everywhere else).
**v0.17.6:** adds **Refresh** (re-scrape via `_refresh_one`); the main window
rebuilds the open group view (`reload_view` hooked into the refresh-completion
paths) so the new price / low / ordering / graph update in place.

### Phase 35 — "Search on Google" (find it elsewhere)
Per-product **"Search on Google…"** (right-click) opens a Google web search for
the product name in the browser, so the user can find it **in stock / cheaper**
on other sites. Chosen over scraping a comparison site (Akakçe/Cimri) or a paid
search API: it's **instant** (no Selenium), **robust** (no anti-bot/ToS issues —
we just open a URL), and broad (any site Google indexes, and it tends to rank
in-stock retailer pages). Human-in-the-loop. *(An in-app, pre-matched seller
list was prototyped against Akakçe but dropped: its per-seller store names are
obfuscated / JS-rendered / lazy-loaded and too fragile to scrape reliably.)*

### Phase 36 — Complementary product suggestions ("you might also track…")
Right-click a product → **"You might also need"** lists complementary items for
its category; clicking one opens a Google search (Phase 35). **Free &
deterministic** — a curated category→complement map (`services/suggestions.py`)
with Turkish-aware keyword detection (`İşlemci → işlemci`); no scraping (would be
as fragile as the dropped Akakçe seller list), no ML, no API. Extensible by
adding a row to the rule table. *(Optional Ollama upgrade and a persistent
suggestions strip left as future enhancements.)*

### Phase 37 — Price trend indicator (rising / falling / stable)
A **Trend column** marks each product's tendency over a 7-day window: ▼ green
(falling), ▲ red (rising), → gray (stable), blank (too few points), with a
`% change` tooltip; distinct from Phase 32 (last-scan move). `services/trend.py`
uses a least-squares slope (robust to a single blip); a `_trend_cache` is filled
by one **batched** `recent_history` query at startup and after each refresh —
never per-row on reload — and the column is **sortable** by % change. The cloud
query is **paginated** (Supabase caps a response at 1000 rows, which a week of
snapshots exceeds — otherwise most trends came back empty).

---

### Phase 39 — Theme-aware graphs
The price-history graph and the group comparison graph hardcoded a **white
background** and fixed axis/grid/line colors, so they clashed on the dark /
Stitch / Material themes (a white chart in a dark window). They now pull their
styling from the active theme via a shared helper
([ui/graph_style.py](../ui/graph_style.py) `style_plot()` + a new
`theme.active_theme()` accessor): background = surface (`base`), tick labels =
`subtext`, axis/grid = `border`, the single-product line + hover dots = the
theme `accent` (dot halo = `base`), and the group view's per-line palette + the
legend/hover use theme-legible colors. Applied in `ui/graph_dialog.py` and
`ui/group_view_dialog.py`; re-applied each time a graph opens, so switching the
theme and reopening picks up the new look. UI-only; no schema; no new deps.

### Phase 38 — Virtual shopping cart
A single cart the user builds from tracked products, with a **live total cost**.
New `cart_items` table (both backends; RLS on Supabase) referencing a product +
a quantity (a product appears at most once). Right-click a product → **Add to /
Remove from cart**; a **Cart** menu opens the cart (label shows the item count)
or clears it. The cart view ([ui/cart_dialog.py](../ui/cart_dialog.py)) lists
each item with logo, clickable name link, site, unit price, an inline **Qty**
spinbox, and a **line total**, with a pinned **grand total**. Because items
reference tracked products, prices flow through automatically: editing a quantity
updates the line + grand total instantly (and persists), and a refresh while the
cart is open **reloads it live** (`reload_prices()` hooked into
`_finalize_refresh` / `_on_one_refreshed`). The total is summed **per currency**
and shows a **▲/▼ delta** from the most recent refresh; products scraped without
a currency label are folded into the cart's single known currency so there's one
combined total (only genuinely different currencies split). *(Single cart for
now; cart-level target alerts via Phase 33 left as a future enhancement.)*
**v0.17.2:** each cart row has a **Delete** button (besides **Remove**) that
soft-deletes the product from the list and the cart (`delete_product` +
`remove_from_cart`, history kept); the main window refreshes via `on_changed`.
**v0.17.3:** `delete_product` now also drops the product from the cart + all
groups (they're current collections, not history), and `cart_count()` /
`cart_product_ids()` (and group member counts) ignore soft-deleted products — so
the cart badge can't show a phantom count for a deleted item. **v0.17.6:** each
cart row also has a **Refresh** button (`on_refresh` → `_refresh_one`); the price
updates in place via the existing `reload_prices` hook when the scrape lands.

### Phase 40 — In-app notifications center
A **🔔 bell button** in the toolbar with an **unread badge** (e.g. `🔔 3`), so the
user reviews recent changes inside the app — not only via Telegram/tray. After
every refresh (Refresh All, auto-refresh, single-row, and the startup "while you
were away" scan) each price move, back-in-stock, stock change, and 🎯 target hit
is appended to a history log via `_log_notifications`, reusing the existing
change pipeline (`_make_event` extracted so single-row refreshes are captured
too). Clicking the bell opens a **When · Product · Change** window
([ui/notification_center.py](../ui/notification_center.py)), newest first, with
**Clear all**; opening marks everything read and clears the badge. History is
**persisted** as JSON next to the DB ([services/notification_log.py](../services/notification_log.py),
`core.paths.notifications_path()`), capped at 200 and degrading gracefully on a
missing/corrupt file, so it survives restarts (unread state included). *(Per-row
deep-link to the product graph left as a future enhancement.)* **v0.14.1:** the
notifications window's columns are user-resizable and its size + column widths
persist across opens (`QSettings`).

### Phase 41 — Single running instance (no duplicate launch)
Clicking the shortcut while the app was already running started a **second copy**,
doubling the scrapers/timers. Now a Qt-native guard
([services/single_instance.py](../services/single_instance.py)) enforces one
instance per OS user via a named `QLocalServer` / `QLocalSocket`. At startup in
`main()` — before `init_db` or any window — `already_running()` tries to connect
to `PriceTracker-instance-<user>`: if it connects, it pings the running instance
to surface and **exits immediately**; otherwise it clears any stale socket (crash
leftover) and starts listening. On each repeat-launch connection the primary
`_surface()`s its window — clears the minimized bit (keeping maximized), un-hides
from the tray, then `raise_()` + `activateWindow()`. Each `MainWindow` (including
after a logout/login cycle) is bound via `guard.bind_window()`. `QtNetwork` is
bundled automatically by the PySide6 PyInstaller hook, so no spec change. No
schema; no new dependencies. **v0.16.1:** the tray menu gained an **Auto-refresh**
submenu (5 / 15 / 30 min / 1 hour / Never, checkable) that changes the interval
without opening the window, mirroring the toolbar combo.

### Phase 42 — Forgot / reset password
There was no way to recover a forgotten password. The login dialog now has a
**"Forgot password?"** button (evenly sized on one row with Log in / Register)
that opens a two-step dialog ([ui/reset_password_dialog.py](../ui/reset_password_dialog.py),
email prefilled from the saved email). Chosen a **fully in-app OTP** flow — **no
hosted page, no redirect config**: (1) enter email → `auth.send_password_reset()`
→ `reset_password_for_email()` (neutral confirmation, no account-existence leak);
(2) enter the code from the email + a new password (confirm + length checks,
Resend button) → `auth.verify_recovery_otp()`
(`verify_otp({email, token, type: "recovery"})`) opens a short recovery session,
then the existing `auth.update_password()` sets it. The **only** Supabase-side
requirement is the *Reset Password* email template containing `{{ .Token }}`
(branded template in [docs/reset_password_email.html](reset_password_email.html));
`confirmed.html` stays the plain Phase-25 confirmation page. The code length is
whatever the project's OTP length is (e.g. 8), and pasted codes are
whitespace-stripped. No schema; no new Python deps. *(A web-link variant was
prototyped and dropped — it required hosting/redirect config that added friction
for no benefit over the in-app code.)*

### Phase 43 — Removed-product history revival (soft delete)
Removing a product used to cascade-delete its `price_history`, so re-adding the
same link started blank. Removal is now a **soft delete** — a new `deleted_at`
column hides the product but keeps its row and history. Re-adding the same URL
**revives** that record (matched by canonical URL, so query-string differences
still match): `add_product` clears `deleted_at`, refreshes the values, moves it to
the end, appends a new history point, and returns a transient `revived` flag (the
UI shows "Restored: … — price history reattached"). `delete_product` sets
`deleted_at`; `list_products` / `group_members` / cart queries filter it out (both
backends). Local DBs get the column via a tiny `db._migrate()` (`ALTER TABLE`);
cloud via `alter table … add column if not exists deleted_at` in
[supabase/schema.sql](../supabase/schema.sql). The remove dialog is reworded to
explain history is kept. *(Trade-off: a removed-and-never-re-added product lingers
hidden; a "delete permanently" option can be added later.)*

### Phase 44 — Actionable notifications center
The notifications window (Phase 40) is now interactive, reusing the main window's
handlers. Notification entries carry the product's `id` + `url` (threaded through
`_make_event` / `_target_hit_record`), so in the list: **clicking a product opens
its link** (rendered as a themed link), and **right-click → Graph / Delete** open
the price-history graph (`_show_graph`) or remove the product (`_delete_product`,
same confirm + soft delete — the graph still works afterward since history is
kept). Older entries without an `id`/`url` degrade to plain text (no link/menu).
**v0.17.1:** the Change cell is colored by price direction (rose → red, fell →
green, keyed off the ▲/▼ already in the text, so it colors old entries too).
**v0.17.4:** the right-click menu also offers **Add to group** (submenu of groups
the product isn't already in + New group…) and **Add to cart** — the dialog calls
`repo` directly, so no extra callbacks — to act on a well-priced item on the spot.
**v0.17.5:** adds **Refresh** and **Edit** to the same menu (wired to the main
window's `_refresh_one` / `_edit_product`), so a notification row exposes the full
set of product actions.

### Phase 45 — Persistent scrape status (v0.18.0)
The **Status** column showed a ✓/✗ only *during* a refresh — it was transient UI
state, so it was empty on startup and the batch `_finalize_refresh` `reload()`
wiped it. Now the last-scrape outcome is **stored** per product (new
`last_scrape_ok` bool + `last_error` text; both backends, local migration +
`alter table … add column` for cloud): `apply_scrape_result` records success,
`set_scrape_status` records failure, and `_render_persisted_status` draws the
✓/✗ (with the error as tooltip) in `_append_row`, so it's populated on load and
survives every reload — for both "Refresh All" and per-row Refresh.
Also **cloud resilience (v0.18.0):** `_resilient` now retries transient gateway/
timeout/rate-limit responses (429/500/502/503/504/52x), not just dropped
connections — a 504 comes back as an `APIError`, not a `TransportError` — while
re-raising genuine client errors immediately; `_add_product` degrades to a
"connection problem" message instead of crashing if the server stays unreachable.
**v0.18.1 — refresh summary:** a batch now tracks its failures
(`_refresh_failures`) and `_notify_refresh_summary` reports the outcome to
notifications + Telegram — `x/y products were fetched.` followed by the failed
products with their URLs (capped at 20, "…and N more") — and logs one
`fetch_error` entry per failure to the bell, so each failed product is visible
and actionable (right-click → Refresh). Sent only when something failed, so a
fully-successful refresh doesn't ping every cycle.

### Phase 46 — Stop button (v0.19.0)
**Refresh All** turns into a red **Stop** while any refresh (batch or per-row) is
running; also **Stop refresh** in the tray menu and the **Esc** key. Stop cancels
the current run only — products fetched before it stay saved, auto-refresh keeps
its schedule. Three layers, since Python threads can't be killed: queued scrapes
are removed from the pool (`QThreadPool.tryTake`); in-flight ones share the run's
`CancelToken` ([core/scraping/browser.py](../core/scraping/browser.py)), whose
`cancel()` quits their headless Chrome and makes `check_cancelled()` raise before
any further fetch; and a refresh *generation* counter drops any result that still
arrives, so nothing is written after Stop. The table reloads (⟳ → stored ✓/✗),
and no change/failure notifications are sent for a stopped run. Adding a product
is not cancellable. Also **Edit** in the group view's right-click menu and as a
button on each cart row (the main window's `_edit_product`, opened over that
window, which then rebuilds).

### Phase 47 — Change % column + per-group / cart refresh (v0.20.0)
A **Change** column on the main table, the group view and the cart shows each
product's last price move (`prev_price` → `last_price`) as a percentage —
▲ red when it rose, ▼ green when it fell, "—" when no change is recorded yet; the
tooltip shows both prices and the main table can sort by it. One shared helper
([ui/change_cell.py](../ui/change_cell.py)) builds the cell for all three, so they
always agree; it's one division per row on data already loaded (~1.6 ms for 200
rows). The main table's saved header state key moved to `header_state_v9`.
The group view gets a **Refresh group** button and the cart a **Refresh cart**
button: they refresh just those products through the same batch path as Refresh
All (`_run_refresh(products=…)`), so saving, the price guard, status marks,
notifications and the x/y summary all apply and the main table updates too.
While any refresh runs, those buttons become a red **Stop (done/total)** wired to
the main window's Stop; a Stop also rebuilds an open group/cart view. The red
Stop style now lives in [ui/theme.py](../ui/theme.py) (`STOP_BUTTON_QSS`).

### Phase 48 — Change period selector + Graph in the cart (v0.21.0)
Clicking the **Change ▾** header opens a menu: **Last change / 1 week / 1 month /
3 months / 6 months / 1 year**, plus sort (biggest drop / rise first, back to
manual order). The choice is remembered (`change_period`) and the group view and
cart follow it, so all three still show the same value; the header shows the
period, e.g. "Change (1M)". A period compares the current price with the latest
history point at or before *now − N days*; products tracked for less than that
show "—", an unchanged price shows a grey "0.0%". Cost stays flat: one batched
`repo.prices_at(cutoffs)` call fetches all five periods' base prices at startup
and after each batch refresh and caches them in
[ui/change_cell.py](../ui/change_cell.py) — switching periods / sorting never
queries (~23 ms to build all six periods × 200 cells). Locally it's one indexed
SQL query per cutoff; on Supabase it's the `public.prices_at(timestamptz[])`
function in [supabase/schema.sql](../supabase/schema.sql) (a lateral
latest-point lookup on `price_history_product_idx`, run as the caller so RLS
applies) — **existing projects must run that SQL once**; until then the periods
show "—" and "Last" keeps working. Also a **Graph** button on each cart row (the
main window's `_show_graph`, opened over the cart).

**v0.21.1:** the period menu also opens from the **Change ▾** header in the group
view and the cart (shared `add_period_actions` helper in
[ui/change_cell.py](../ui/change_cell.py)). A choice made there goes through the
main window's `_set_change_period`, so it's saved and the main table, group view
and cart all switch together.

**v0.21.2:** the group view's combined graph gets a **Timescale** dropdown
(1 Day / 1 Week / 1 Month / 3 Months / All time — the same options as a
product's graph, from `services/timescales.py`). Changing it redraws only the
graph with history since that cutoff; the choice survives the view's rebuilds
(refresh / edit / move) while it's open, and less history is loaded for short
timescales.

**v0.21.3:** Change periods are now *bands*, not exact ages. A product first
tracked within a period's band (1W: 0–7 days, 1M: 7 days–1 month, 3M: 1–3 months,
6M: 3–6 months, 1Y: 6–12 months) has no price from exactly N days ago, so it falls
back to its first tracked price — e.g. a product added 4–5 months ago now shows a
6M change instead of "—". Younger products still show "—" (a shorter period covers
them). Tooltips say which base was used ("N ago: …" vs "Since tracking began
(date): …"). First prices come from one extra cached query, `repo.first_prices()`
(local: one SQL query; cloud: products with an embedded, ordered, limit-1
`price_history` — no new SQL function).

**v0.21.4:** product **thumbnails** in the group view and the cart (a column after
the store logo; shared `thumbnail_label` helper in
[ui/image_cache.py](../ui/image_cache.py)). Both reuse the main window's
`ImageLoader`, so images it already loaded show instantly and nothing downloads
twice; a group view opened from Manage groups uses its own loader (disk cache).
And a **List** column on the main table, after Product: which groups each product
is in (comma-separated, empty if none; tooltip with the full list; sortable,
ungrouped last). One batched `repo.group_names_by_product()` per reload (local: one
join; cloud: groups + memberships, two requests); right-click group changes and
closing the notifications window reload it. Header state key → `header_state_v10`.

**v0.21.5:**
- **Fast startup.** The main window shows immediately with "Loading data…"; a
  worker ([ui/startup_loader.py](../ui/startup_loader.py)) fetches the products
  first (rows appear), then trends, Change base prices, first prices and group
  names (columns fill in). Add / Refresh All / sorting / groups / cart wait with a
  "Still loading…" note; timers skip quietly. A failed load shows "Couldn't load
  data — retrying…" and retries with back-off (3 s → 30 s).
- **UI state remembered** ([ui/ui_state.py](../ui/ui_state.py)): product graph
  (timescale, size), group view (timescale, size, table/graph split, column
  widths), cart (size, column widths), export timescale, and the size of Manage
  groups / Settings / the startup report — on top of what the main window and
  notifications already saved.
- **List dropdown** left of Add Product: "No list", each group, or "New list…";
  a newly added product goes straight into the chosen group. Items refresh when
  it opens, the choice is remembered, and a deleted group falls back to "No list".

**v0.21.6:** the group view's color-swatch column is now a **checkbox** per
product: unticked products are left off the combined graph; **Select all** /
**Deselect all** sit next to Timescale. The selection is saved per group
(`group_view/hidden/<group id>`, stored as the *hidden* ids so newly added
products show by default). Loaded history is cached per timescale while the
window is open, so toggling redraws without re-querying; a rebuild (refresh /
edit / move) clears the cache.

**v0.21.7:**
- **Column filters.** The List, Change, Trend and Status headers have a funnel
  button that opens an Excel-style checklist
  ([ui/column_filter.py](../ui/column_filter.py)): Select all, Apply, Clear filter.
  Filters on several columns combine; a filled funnel marks a filtered column and
  the status bar shows "Showing x of y". A product in several lists matches if any
  is ticked. Filters are not saved between sessions. Refresh All still covers every
  product, and ▲ / ▼ step over hidden rows.
- **Groups in alphabetical order** everywhere (right-click menus, Manage groups,
  Groups menu, List dropdown and column). Both repositories sort with
  `name_sort_key` ([core/naming.py](../core/naming.py)), so Ç sits next to C.
- **List dropdown resets to "No list"** after a product is added, and is no longer
  remembered between sessions. If the add fails the choice stays, for a retry.

**v0.21.8:** fewer Supabase requests and far less memory; nothing looks different.
- **Requests.** The hourly snapshot is one bulk insert (`record_price_snapshots`).
  ▲ / ▼ write only the positions that change (two for a swap; the first move after
  sorting still rewrites the list). Refreshing one product reloads only its own
  history for the Trend column, and each scrape saves with one read fewer.
  `group_memberships()` loads all groups and members in two requests; the List
  column, List dropdown and right-click menu share it, and `list_groups()` counts
  from it instead of asking per group.
- **Memory.** `ImageLoader` keeps only scaled thumbnails, not the full-size photos.

**v0.21.9:** database calls no longer block the window.
- Every call runs on **one background thread**
  ([ui/db_worker.py](../ui/db_worker.py)): `db.run(fn, done, error)`. Jobs run in
  the order they were submitted and callbacks arrive on the GUI thread in that order,
  so "submit a write, then a reload" always shows the write. One thread also means the
  shared HTTP/2 connection is never used by two calls at once. Long read-only loads
  are `background` jobs: they give way to the user's actions between pages.
- The main window keeps the products, groups and cart in memory. Sorting, filtering,
  menus and the Edit dialog use that, and ▲ / ▼ show the new order before it's saved.
- The group view opens at once and loads each product's history once (it was twice),
  a few products at a time; the graph, cart and Manage groups windows show "Loading…".
- A failed save opens a "Not saved" message, and the list goes back to what is stored.
- `main.py` waits up to 15 s for pending saves on quit / log out (`db.flush`).

**v0.21.10:** signing in and account changes no longer block the window.
- Log in, Register, the password-reset steps and the name / password / email changes in
  Settings run on the same background thread (`db.run`). Buttons are disabled while a
  request runs, and pressing Enter again doesn't send it twice.
- Closing the sign-in window while it is signing in cancels it: nothing is remembered.
  Closing Settings or the reset window doesn't stop a change that was already sent; the
  result is still shown.

**v0.21.11:** the Telegram **Send test** button no longer blocks the window.
- It runs on a second background thread (`web` in
  [ui/db_worker.py](../ui/db_worker.py)), so saves don't wait while Telegram is slow to
  answer (up to 10 s). The button shows "Sending…" meanwhile, and the result is shown
  even if Settings was closed.

**v0.21.12:** the automatic sign-in at launch runs in the background.
- [core/cloud/auto_login.py](../core/cloud/auto_login.py) runs on the `db` thread. If it
  takes more than a second (e.g. no network yet after a restart), the sign-in window
  appears with "Signing you in…"; before, nothing was on screen. Closing it cancels.
- If it fails, the window says why: the saved sign-in expired, or there's no connection
  (the saved token is kept for the next launch).
- Starting the app a second time brings up the sign-in window if it is open.

**v0.21.13:** signing out runs in the background.
- After Log out the user is forgotten on this computer at once and the sign-in window
  opens; the server is told on the `db` thread. A new sign-in waits for that to finish.
- Fixed: logging out without a connection ended the app with an error and kept the saved
  sign-in, so the next launch signed the user in again.
- Saves still pending at Log out are finished first (`db.flush`, up to 15 s), as before.

**v0.21.14:** Log out no longer waits for pending saves.
- The sign-in window opens at once. `db.detach()` lets the queued writes finish on the
  `db` thread, still as the old user; the sign-out and any new sign-in run after them.
  Writes not started within 15 s are dropped, as before.
- Closing the sign-in window meanwhile still waits (up to 15 s) for those saves.
- Log out stops a running refresh and the old window's timers, so nothing is saved
  after the sign-out.
- Quitting still waits for pending saves, with no window open.

**v0.21.15:** reopening right after quitting, and three roadmap follow-ups.
- While the last saves finish after quitting (`db.drain`, up to 15 s), the app keeps
  answering: starting it again reopens the window. Before, that launch did nothing.
  Quitting also stops a running refresh.
- **Currency:** a scrape without a price no longer blanks the stored currency, and the
  Amazon adapter fills in a missing symbol for stores with a single currency.
- **Amazon price:** plain-text prices in Turkish style ("1.299,50 TL") were read as
  1.2995; they are now read correctly.
- **Old local databases:** `init_db` adds every column the models have and the file lacks.
- **Tests:** price parsing, all store adapters (small made-up pages), stock text, the
  notification log and the database upgrade.

**v0.21.16:** removed the old Streamlit version (`app.py`, `scraper.py`, `storage.py`)
and the unused `services/refresh.py`. The desktop app never imported them, so nothing
changes for users. They stay in the git history.

**v0.21.17:** fixed v0.21.16 not starting after an update ("module 'pyarrow' has no
attribute '__version__'").
- v0.21.16 no longer bundles `pyarrow`, but the installer left the old version's
  `pyarrow` folder in place, and pandas tried to use it. The installer now deletes the
  old `_internal` folder first (`[InstallDelete]`). User data is stored elsewhere.
- *When removing a library:* test the installer as an update over the previous version,
  not only the fresh build.

---

## Upcoming

No numbered phases queued — the planned set (through Phase 48) is shipped.
Candidate next work lives under **Known follow-ups / tech debt** below.

*Deferred:* Phase 21 Part D (persistent browser reuse) — keep one headless Chrome
alive across a batch; low value now that the fast path skips Chrome for most
sites, so revisit only if browser-fallback sites come to dominate a refresh.

---

## Known follow-ups / tech debt
- **Adapter tests use made-up pages**: saved HTML from real product pages would also
  catch layout changes.
- **Dedicated adapters** for Teknosa / Vatan / Media Markt / Trendyol (currently
  scraped via the generic adapter, which may misread price/stock).
- **Transient price spikes (v0.17.7 fix):** adapters could grab a *recommended*
  product's price (N11's `priceFloat` first-match; the generic adapter's first
  `@type:Product` node), producing one-off spikes in history that self-correct on
  the next scan. Fixed at the source for **N11** — `_extract_price` now prefers
  the scoped main-product DOM (`.pdpMainInfo … .newPrice ins`) + OG/JSON-LD over
  the `priceFloat` regex. Backstopped everywhere by a **save-time guard**
  (`main_window._guard_price`, `SUSPECT_JUMP_FACTOR`): a ≥2.5× jump is held until
  a second consecutive scan confirms it, so a bad read never enters history.
  *Still to root-cause: the generic/Trendyol first-Product-node pick (needs a
  saved HTML of a spiking page); the guard protects it meanwhile.*
- **Cloud graph truncation (v0.17.8 fix):** cloud `get_price_history` had no
  pagination, so PostgREST's 1000-row default cap returned only the OLDEST 1000
  points — products with a long history showed a graph that stopped in the past
  and never displayed recent prices (manual refreshes saved but weren't shown).
  Fixed by paginating it in 1000-row chunks (same as `recent_history`). Prices
  were always stored; only the read was capped. Local/SQLite was unaffected.
- **Amazon currency on amazon.com**: a price shown without its symbol is still stored
  without a currency there, as that store shows prices in the visitor's own currency.
- **Code signing**: unsigned exe/installer triggers SmartScreen. Needs an
  Authenticode certificate (see `BUILD.md`).
- The `.exe` must be rebuilt (`build.bat`) after dependency or asset changes.
- Target machines need **Google Chrome** installed (Selenium Manager fetches the
  driver on first run).
