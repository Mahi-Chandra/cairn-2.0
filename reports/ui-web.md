# Cairn Web Console UI Redesign (`ui-web-stitch`)

Implemented the Cairn web console from the Stitch mockups extracted into `design/stitch/`, wired to real FastAPI + SQLAlchemy backend data and existing security controls across 7 incremental commits on branch `ui-web-stitch` (from `app-build` `b29f8e5`).

---

## 1. Screens

| Screen | Stitch Reference | Template | Live Route |
|---|---|---|---|
| Shared App Shell | Top bar, left sidebar, focus-trapped confirm dialog | `base.html`, `_icons.html` | Included by all authenticated console pages |
| Sign-In (dark only) | `sign_in_dark` | `login.html` | `GET /login` |
| Overview | `overview_light`, `overview_dark` | `overview.html` | `GET /overview` (post-OAuth redirect target) |
| Timeline & Detail Drawer | `timeline_light`, `timeline_dark` | `timeline.html`, `_edit_modal.html` | `GET /timeline` |
| Review Queue | `waiting_for_review_light`, `waiting_for_review_dark` | `review.html`, `_edit_modal.html` | `GET /review` |
| Raw Inputs | `raw_inputs_light`, `raw_inputs_dark` | `raw_inputs.html` | `GET /raw-inputs` (+ `GET /raw-inputs/{raw_input_id}/text`) |
| API Keys | `api_keys_light`, `api_keys_dark` | `keys.html` | `GET /keys`, `POST /keys` |
| Themes | `themes_light`, `themes_dark` | `themes.html` | `GET /themes` |
| About (What Cairn Knows) | No Stitch mockup (placed in new layout) | `about.html` | `GET /about` |
| Legacy Memories Browse | No Stitch mockup (restyled into new layout) | `memories.html` | `GET /memories` |
| Landing Page | Unchanged per spec 5.8 | `landing.html` | `GET /` |

---

## 2. Controls Table

| Screen | Control | Route / Storage | Status | Notes |
|---|---|---|---|---|
| Shared Shell | Logo link (`Cairn`) | `GET /overview` | Working | Returns to Overview |
| Shared Shell | Top search bar (`Enter`) | `GET /timeline?q=<text>` | Working | Server-side substring filter |
| Shared Shell | Live clock pill | Client-side (`console-shell.js`) | Working | Updates every 15s (`#live-datetime-text`) |
| Shared Shell | Theme toggle (Sun/Moon) | `localStorage['cairn_theme']` | Working | Synced with `/themes` via `cairn:themechange` |
| Shared Shell | Avatar menu & Sign out | `POST /logout` | Working | Displays session name & email; CSRF POST |
| Shared Shell | Sidebar links & pending badge | Console `GET` routes | Working | Live quarantined count on Review; collapses `<1024px` |
| Sign-In | `Sign in with Google` button | `GET /auth/google/login` | Working | Dark-only screen; preserves Authlib OIDC flow |
| Overview | 4 Stat tiles | `GET /timeline?status=active`, `/review`, `/timeline?status=superseded`, `/raw-inputs` | Working | Live SQL counts + relative last capture time |
| Overview | Recent 5 activity rows | `GET /timeline?selected=<id>` | Working | Click opens Timeline pre-selecting the item |
| Overview | Services panel | Server config (`get_provider_health_names`) | Working | Displays Extraction, Embeddings, Database |
| Timeline | Left Browse date tree (Year/Month/ISO Week) | `GET /timeline?week=...` / `?month=...` / `?year=...` | Working | Mon–Sun ISO weeks; chevrons collapse/expand; computed from existing rows until Step 6 |
| Timeline | Kind chips (`Fact`, `Preference`, `Decision`, `Project`, `Goal`) | `GET /timeline?kind=...` | Working | Multi-select URL links (`Goal` added per 5.2) |
| Timeline | Status & Source dropdowns | `GET /timeline?status=...&source=...` | Working | Real `<select>` elements |
| Timeline | Date presets + Custom From/To | `GET /timeline?preset=...` / `?from=...&to=...` | Working | `Today`, `This week`, `This month`, `Last 3 months`, `All time`, `Custom` |
| Timeline | Filter text & `Copy link` | `GET /timeline?q=...` / Clipboard API | Working | Copies full active query URL |
| Timeline | Memory row & Detail drawer | DOM + `textContent` | Working | Focus moves to Close, Escape restores focus |
| Timeline | Drawer `Open` conversation | `GET /timeline?conversation_id=<id>` | Working | Hidden when `conversation_id` is absent |
| Timeline | Drawer `Forget` button | `POST /memories/{id}/forget` | Working | Opens `#confirm-dialog`; CSRF POST; removes row |
| Timeline | Drawer `Edit` -> Modal `Save` | `#edit-memory-modal` | Disabled with reason | Modal opens & traps focus; `Save` disabled ("Available after Step 8") |
| Review | Server filter tabs (`All`, `Sensitive`, `Conflicts`, `Low confidence`, `From import`) | `GET /review?tab=...` | Working | Filters server-side |
| Review | Inline `Approve` / `Reject` buttons | `POST /review/{id}/approve`, `POST /review/{id}/reject` | Working | Same CSRF POST routes; updates card & badge without reload |
| Review | Selection bar (`Approve selected` / `Reject selected`) | Sequential `POST /review/{id}/approve|reject` | Working | Skips `sensitive` items during bulk approve with explanation |
| Review | `Edit` card button -> Modal `Save` | `#edit-memory-modal` | Disabled with reason | Shows "What will change" preview when conflict exists; `Save` disabled ("Available after Step 8") |
| Review | `Bulk approve batch` button | `POST /review/approve-batch` preserved for tests | Disabled with reason | Button disabled on UI ("Available after Step 9") |
| Raw Inputs | Status filter chips & Search input | `GET /raw-inputs?status=...&q=...` | Working | Server-side counts & filtering |
| Raw Inputs | `Show` / `Hide` message button | `GET /raw-inputs/{id}/text` | Working | Raw text absent from initial HTML; rendered via `textContent` |
| Raw Inputs | `Retry` button (failed rows) | `POST /raw-inputs/{id}/requeue` | Working | CSRF POST; resets failed job |
| Raw Inputs | `Delete text` button | `POST /raw-inputs/{id}/delete` | Working | Behind `#confirm-dialog` confirmation |
| Raw Inputs | `Purge expired` button | `POST /raw-inputs/purge-expired` | Working | Confirmation explains retention cutoff |
| API Keys | `Create key` -> Modal (`Assistant` + trust ceiling) | `POST /keys` | Working | Reveals key once inside `<code>`, Copy button clears on `Done` |
| API Keys | `Self-capture` & `Export` type radios | `#create-key-modal` | Disabled with reason | Disabled ("Available after Step 5") |
| API Keys | `Reject all quarantined (N)` | `POST /keys/{id}/reject-quarantined` | Working | Preserved action behind `#confirm-dialog` |
| API Keys | `Revoke` button | `POST /keys/{id}/revoke` | Working | Confirmation modal; updates row to `Revoked` inline |
| Themes | `Light` / `Dark` / `System` segmented control | `localStorage['cairn_theme']` | Working | Instant switch + OS dark preference tracking |
| Themes | 6 Accent `Save` buttons | `localStorage['cairn_accent']` (`data-accent`) | Working | Instant preview + "Saved on this device." note |
| About | Grouped facts, inline `Update`, `Forget`, `Revoke all sessions` | `POST /memories/{id}/edit`, `/forget`, `/sessions/revoke-all` | Working | Existing functionality in Stitch card layout |

---

## 3. Security Changes

1. **Before (console CSP on `app-build` before this redesign):**
   ```
   default-src 'none'; style-src 'self'; script-src 'self'; media-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'
   ```
2. **After (UI Step 1 `font-src 'self'`, plus UI Step 7 `connect-src 'self'` approved via owner prompt):**
   ```
   default-src 'none'; style-src 'self'; script-src 'self'; font-src 'self'; connect-src 'self'; media-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'
   ```
   - **Why `font-src 'self'`:** Required for self-hosted `@font-face` `.woff2` files in `/static/fonts/`.
   - **Why `connect-src 'self'`:** Real browser testing in headless Brave hit a CSP refusal on `fetch('/raw-inputs/{id}/text')` because Chromium falls back `connect-src` to `default-src 'none'` when `connect-src` is omitted. Owner explicitly approved adding `connect-src 'self'` so same-origin `fetch()` works for Raw inputs `Show`, inline Review `Approve`/`Reject`, inline Key `Revoke`, and Timeline `Forget`.
   - **Unchanged headers:** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store`, and the separate landing-page CSP (`_LANDING_SECURITY_HEADERS`, which omits `font-src` and `connect-src`) were not altered.
   - **Static route alias:** Mounted existing `CONSOLE_STATIC_DIR` at both `/console/static` (used by legacy/landing) and `/static` (used by the Stitch console templates and self-hosted fonts/JS).

---

## 4. Dependencies & Self-Hosted Assets

- **Python dependencies (`server/pyproject.toml` / `server/uv.lock`):** **None added** (`uv lock --check` reports the exact 68-package lockfile unchanged).
- **Build-time CLI (not committed, not needed at runtime):** Tailwind standalone binary `v3.4.17` in `/tmp/tailwindcss` compiled `server/app/console/static/src/tailwind.css` into committed `server/app/console/static/css/app.css`.
- **Self-hosted fonts (`server/app/console/static/fonts/`):** Latin subsets for `Inter` (`400`, `500`, `600`), `JetBrains Mono` (`400`, `500`), and `Newsreader` (`400`, `500`).
- **Icons (`server/app/console/templates/_icons.html`):** All 26 `material-symbols-outlined` icons referenced in the Stitch mockups implemented as inline SVGs (`0` external icon font requests).
- **Browser verification:** Used pre-installed `/usr/bin/brave` headless over CDP instead of adding Playwright.

---

## 5. Accent Contrast Ratios (WCAG AA)

Computed against Light surface (`#FFFFFF`), Dark surface (`#1F1F1D`), button label pairs (`light-on-primary`, `dark-on-primary`), and tint badge pairs (`light-on-primary-tint` / `light-primary-tint`, `dark-on-primary-tint` / `dark-primary-tint`). Every ratio exceeds `4.5:1`.

| Accent | Light Primary / `#FFFFFF` | Light Btn (`on-primary`) | Light Tint Pair | Dark Primary / `#1F1F1D` | Dark Btn (`on-primary`) | Dark Tint Pair |
|---|---|---|---|---|---|---|
| Sage Mist (default) | **4.91:1** | **4.91:1** | **7.63:1** | **6.99:1** | **6.99:1** | **8.50:1** |
| Soft Lavender | **5.91:1** | **5.91:1** | **8.24:1** | **7.42:1** | **8.00:1** | **9.32:1** |
| Dusty Rose | **5.73:1** | **5.73:1** | **8.10:1** | **7.80:1** | **8.50:1** | **9.49:1** |
| Periwinkle Sky | **5.67:1** | **5.67:1** | **7.83:1** | **8.14:1** | **8.61:1** | **9.67:1** |
| Warm Apricot | **5.45:1** | **5.45:1** | **7.75:1** | **8.20:1** | **8.72:1** | **9.40:1** |
| Moss Meadow | **5.66:1** | **5.66:1** | **7.99:1** | **8.59:1** | **9.00:1** | **9.49:1** |

---

## 6. Verification & Test Results

### Automated Gates (`server/`)

- `uv lock --check`: **Passed** (`Resolved 68 packages in 2ms`)
- `uv run ruff check app migrations tests scripts ../eval`: **Passed** (`All checks passed!`)
- `uv run ruff format --check app migrations tests scripts ../eval`: **Passed** (`66 files already formatted`)
- `uv run mypy app migrations tests scripts ../eval`: **Passed** (`Success: no issues found in 66 source files`)
- `TEST_DATABASE_URL="postgresql+psycopg://cairn:cairn@localhost:5432/cairn_test" uv run pytest -q`: **Passed** (`339 passed in 32.47s`, zero skipped)

### Section 7 Security Tests (`tests/test_console_ui_security.py`)

1. **Template & static scan (`test_section7_template_and_static_hygiene_scan`):** Verified all console templates, JS modules, and CSS source contain zero inline `<script>`, zero `style=`, zero `on*=`, zero `https?://` external URLs, and zero `.innerHTML` / `.outerHTML` / `.insertAdjacentHTML` / `eval` / `new Function` / `|safe` sinks.
2. **Console POST CSRF (`test_section7_all_console_post_routes_require_csrf`):** Dynamically checked all 14 `@router.post` console endpoints return `403` when CSRF is missing or invalid.
3. **Auth redirects (`test_section7_all_console_pages_auth_redirect_and_csp_headers`):** Verified all 8 HTML console pages plus `/raw-inputs/{id}/text` redirect unauthenticated callers `303 -> /login`.
4. **Security headers (`test_section7_all_console_pages_auth_redirect_and_csp_headers`, `test_console_and_landing_csp_headers_step1`):** Verified exact `_CONSOLE_SECURITY_HEADERS` on `/login` and all 8 authenticated console pages, and verified `/` landing keeps unchanged `_LANDING_SECURITY_HEADERS`.
5. **Raw inputs HTML omission (`test_raw_inputs_excludes_body_from_html_and_filters_step3`):** Confirmed message text is never present in `GET /raw-inputs` HTML and requires `GET /raw-inputs/{id}/text` (enforcing T11 404 across users).
6. **XSS inert rendering (`test_overview_page_renders_live_user_data_and_escapes_xss`, `test_timeline_tree_filters_drawer_forget_and_xss_safety_step4`):** Tested `<img src=x onerror=alert(1)>` memory facts across Overview, Timeline drawer (`textContent`), Review, About, and Raw Inputs `Show`.

### Headless Browser Smoke & 1440px Screenshots (`reports/ui/`)

- Ran live `uvicorn app.main:app` with `/usr/bin/brave --headless=new` at `1440x960` across all pages in Light & Dark modes (`15` PNG screenshots saved in `reports/ui/`).
- Verified `0` console errors, `0` uncaught JS exceptions, `0` CSP violations, live font loading (`Inter`, `JetBrains Mono`, `Newsreader`), `<img src=x onerror=alert(1)>` rendered inertly, Raw inputs `Show`/`Hide` toggling cleanly against `/raw-inputs/{id}/text`, Timeline detail drawer opening without overlapping content, and `/themes` accent switching updating `data-accent`.

---

## 7. Differences from Stitch Mockups

- **Sign-in footer (`login.html`):** Removed non-existent `Docs` and `Privacy` links per Section 5.7.
- **Live & empty states:** Replaced all mockup sample strings (`Hello, User!`, `user@gmail.com`, fixed counts `142`, `7`, `23`, sample facts) with live SQL/session queries and real empty states.
- **Timeline additions (Section 5.2):** Added multi-select `Goal` chip alongside Fact/Preference/Decision/Project, added `All time` / `Today` / `This week` / `This month` / `Last 3 months` / `Custom` date range preset controls with custom `From`/`To` inputs, and added `Copy link`. Made the status/source controls real `<select>` inputs, added `lg:static` drawer responsiveness so opening a row at `1440px` never overlaps filter controls, and omitted `Stated timing` when absent (`""`).
- **Raw inputs `Show` (`raw_inputs.html`):** Mockup toggled hard-coded sample text; real page fetches `GET /raw-inputs/{id}/text` lazily so raw message text is absent from initial HTML. Also kept status filter chips clickable (`All`, `Pending`, `Processing`, `Done`, `Failed`) and added a server search filter input.
- **API keys dialog (`keys.html`):** Disabled `Self-capture` and `Export` types (`Available after Step 5`), kept a compact Trust ceiling `<select>` matching the existing low-trust safety model, and kept `Reject all quarantined (N)` actions where applicable.
- **Review queue (`review.html`):** Added server-side `?tab=` filtering links, kept instruction warning + creating-key badge for rule clarity, wired card `Edit` to open the Edit dialog stub (`Available after Step 8`), and disabled `Bulk approve batch` (`Available after Step 9`).
- **Themes page (`themes.html`):** Added an explicit `Save` / `Saved` button on each accent card alongside the light/dark color dots and mini-preview, plus the `"Saved on this device."` note per Section 5.6.
- **About & Memories (`about.html`, `memories.html`):** Placed existing grouped knowledge/history/restore views cleanly inside the shared Stitch shell and design tokens.

---

## 8. Open Items (Blocked on Later Plan Steps)

- **Key type selection (`Self-capture`, `Export`):** Unblocked by **Step 5**.
- **Precomputed timeline aggregates & stored `stated_when` / `evidence` columns:** Unblocked by **Step 6** (currently Timeline browse counts compute cleanly from `memories.created_at` scoped by `user_id`, and `stated_timing` hides until populated).
- **Edit memory `Save` & live re-supersession `"What will change"` computation:** Unblocked by **Step 8**.
- **Grouped `"Bulk approve batch"` workflow:** Unblocked by **Step 9**.
