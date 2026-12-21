# IHaveTheReceipts - Strategic Roadmap

---

## 🟡 Near-Term Backlog

### 1. OCR Pipeline — PDF Fast-Path Polish
- [ ] **Polish `backend/app/services/pdf_parser.py` for Whole Foods & Amazon Fresh PDFs**: A 15-PDF A/B benchmark (Dec 2026) evaluated converting all PDFs to 300-DPI PNGs for Vision OCR and found it was a net regression vs. the current `pdfplumber` → JPEG pipeline (`91.2%` vs. `94.7%` price accuracy, `8.92` vs. `6.75` edits/10, `3×` slower, and an exact tie vs. JPEG on Vision-fallback PDFs). Keep the current pipeline and instead fix the remaining missed lines/totals directly in `pdf_parser.py` (instant, deterministic, zero API cost).

### 2. Barcode Scanning
- [ ] **Barcode Scanning**: Mobile camera integration pulling product metadata from OpenFoodFacts for zero-friction scanning and packaging metadata lookup.

### 3. Dynamic Trends & Dashboards
- [ ] **Interactive Chart Controllers**: Dropdown filters by date range, store, or category. Use `hx-push-url="true"` to keep state bookmarkable.
- [ ] **Shopping Habits Gallery**: Recurring trend charts with improved signal/noise filtering.

### 4. Custom Category Lenses
Let users create personally meaningful categories (e.g. "Protein-Maxxing") that cut across canonical lines. The data model and charts already support it — the work is UX only.

- [ ] **Per-category item list with checkboxes** + bulk "move to…" + "create category from selection".
- [ ] **Re-categorization warning**: Warn (don't block) that moving items rewrites all historical chart data for those items.
- [ ] **Prerequisite**: Retire or redirect the orphaned `/categories` page left unlinked by the nav redesign.
- [ ] **Later**: Feedback-loop taxonomy learning so new item variants land in user lenses automatically.

### 5. UI/UX Refinements
- [ ] **Mobile Slide-out Drawers**: HTMX-powered slide-up drawers for Item Insights on mobile, replacing full-page navigations.

### 6. Automation & Scalability
- [ ] **Household Support**: Individual accounts with shared or separate grocery databases.
- [ ] **Cross-Device Sync (Offline-First)**: PWA with IndexedDB for offline scanning; syncs back to server on reconnect.

---

## 🔵 Longer-Term Roadmap

### Community-Shared Store Receipt Profiles & Anonymized Memory
- [ ] **Declarative Store Profiles (`store_rule.schema.json`)**: Replace fragile, hardcoded OCR heuristics with shareable JSON/YAML store profiles (e.g. `safeway_us.json`) covering header detection, line items, offset modifiers (`previous_item` / `next_item`), tax/CRV flags, and normalizations.
- [ ] **Initial Receipt Reviews & "Earned Autopilot"**: Guide users through initial receipt reviews to prevent garbage-in-garbage-out errors, build store-specific memory, and unlock automated parsing over time.
- [ ] **Sharing & Generation Workflow**: Add export/import buttons in the web dashboard for anonymized correction memory, prompts, and store profiles; host a community registry on GitHub where users can upload and download profiles by store name; and use LLMs to generate starter layouts for unrecognized merchants while keeping personal purchase data private.

### Agentifying with FastMCP
- [ ] **Read-Only FastMCP Server**: Expose the SQLite grocery database via a FastMCP server supporting both `stdio` and `HTTP` transports, with six analytical tools, merchant/schema resources, and prompts for receipt auditing, price-hike detection, and restocking.

### AI Agent Assistant Shopping
- [ ] **Agentic Shopping**: Hand off the prediction list to an agent that shops online for you and builds a cart based around optimal pricing and restock urgency *(currently prohibited / deferred by retailer TOS)*.

---

## 🏛️ Completed Milestones Archive

<details>
<summary><b>Evals, OCR Quality &amp; Corrections Polish (Dec 2026)</b></summary>

- **Drift-Free Paired Cohort Evals (`scripts/ocr_eval.py --cohorts --show-misses`)**: Chronological `id < N` paired replay (empty memory via `original_ocr_name` vs. earlier-receipts-only memory, zero leakage) proving `+28.9%` exact-match lift (`50.8% → 79.7%`) and `-2.84` edits/10 (`5.8 → 3.0`) across 457 receipts.
- **Costco CRV &amp; 1-Char Thermal Jitter (`receipt_review.js`, `store_names.py`)**: Extended review CRV detection to `CA REDEMP VA` / `CA Redemption Value` and added a corpus-calibrated 1-character Levenshtein alias fallback (`len >= 8`, identical digits, unique match — 29 hits, 0 wrong-product collisions).
- **Bulk Quantity Normalization &amp; Lesson Pruning (`ocr.py`, `correction_service.py`)**: Normalized weight-priced bulk items to `quantity = 1`, guarded against recording one-off `0.xx → 1.0` bulk quantity lessons, and pruned 64 noisy rows from `ocr_corrections`.
- **Settings &amp; Explainer Polish**: Filtered `/settings/corrections` Store dropdown to stores with learned corrections, updated `backend/static/how-it-learns.html` with live 457-receipt charts, linked it from `/settings/corrections`, and added a plain-English proof section to `README.md`.

</details>

<details>
<summary><b>TruePriceMemory Browser Extension (Oct 2026)</b></summary>

- **Phase 1 — Token Auth & Ping (`feat/ext-api-token`)**: `api_tokens` table with SHA-256 bearer token hashing at rest, one-time secret reveal, revocation, throttled `last_used_at`, Settings management UI card, `require_ext_token` FastAPI dependency, and `GET /api/ext/ping`.
- **Phase 2 — Product Lookup API (`feat/ext-lookup`)**: `ext_matcher.py` retail title cleaner + `rapidfuzz` token matcher, GTIN exact match, cross-store unit-compatible price comparison, and `GET /api/ext/lookup`.
- **Phase 3 — Extension Core (`feat/ext-extension-core`)**: Manifest V3 WebExtension skeleton (`extension/`), options page, background service worker, popup UI, right-click selection lookup, and Chrome/Firefox build script (`extension/scripts/build.mjs`).
- **Phase 4 — Retailer Adapters (`feat/ext-retailer-adapters`)**: Amazon Fresh and Safeway content scripts with JSON-LD extraction and DOM fallback, isolated Shadow DOM (`mode: "closed"`) on-page price memory badge, and deal verdict logic (`Good deal`, `Typical price`, `Above avg`).
- **Phase 5 — Offline Snapshot (`feat/ext-offline-snapshot`)**: `GET /api/ext/snapshot` compact cache endpoint and offline fallback enabling lookups when the local server is stopped. See [EXTENSION.md](EXTENSION.md).

</details>

<details>
<summary><b>Items Grid Modernization & Data Table (Oct 2026)</b></summary>

- **Items Page Pagination**: `/items` renders all items via a server-paginated Jinja fragment, eliminating ~80K DOM nodes and unblocking accessibility audits.
- **Broker-Style Reorderable Columns**: Drag-to-reorder data table headers (Category, qty, total spent, weight/vol, unit, $/unit) persisted across sessions in `localStorage`.
- **PDF Viewer 'Esc' Key Focus**: Native `<embed>` focus trap mitigated with auto-focus return on modal open.

</details>

<details>
<summary><b>Nutrition Catch-Up Pipeline (Sep–Oct 2026)</b></summary>

- **`NutritionEnricher` daemon**: Singleton background worker querying USDA FoodData Central for uncovered items prioritized by spend impact, storing candidates in `nutrition_suggestions`.
- **Automatic Trigger Logic**: Auto-fires after receipt saves when enrichable coverage drops below threshold (default 70%); manual "Run Catch-Up" action in Settings.
- **Review UI (`/settings/nutrition-review`)**: Spend-impact sorted review page with approve/reject/search actions and batch approval.
- **Persistent Notification Banner**: Cross-page banner indicating pending nutrition candidates until reviewed or dismissed.
- **Settings Card**: Coverage indicator gauge, threshold slider, and toggle excluding non-food lines.

</details>

<details>
<summary><b>Price Volatility & History Matrix (Sep–Oct 2026)</b></summary>

- **Retailer Overlays**: Multi-store overlays on individual item price history charts.
- **Volatility Alerts**: Notifications for items exhibiting >15% price shift within 30 days.
- **Advanced Spreadsheet Grid**: High-density thermal-coded matrix for cross-store price history analysis.
- **Low-Data "Bootstrap" Charts**: Quick Insights row on `/trends` for Basket Spend Composition, Identical Item Store Diff, and Weekly Spend Trajectory.

</details>

<details>
<summary><b>OCR Correction Memory & Store Aliases (Sep 2026)</b></summary>

- **Permanent Store Aliases**: `store_item_aliases` table mapping `(store_id, text_key) -> item_id` with `scripts/backfill_store_names.py` backfill script.
- **Correction Overrides & Pinning**: `correction_overrides` table for persistent user pinning and suppression of OCR corrections.
- **Prompt Usage Logging**: `correction_usage` table tracking which lessons were injected into OCR calls.
- **Item Rename Integration**: Renaming an item on its details page records lessons for every store that carried the item.

</details>

<details>
<summary><b>Public Static Demo (Aug 2026)</b></summary>

- **GitHub Pages demo**: The whole app, frozen onto fictional data and published at
  https://smcgarrigle.github.io/ihavethereceipts/ — no server, no database. Built by
  `scripts/build_static_demo.py` and deployed by `.github/workflows/pages.yml` on
  every push to `main` touching `backend/**`. Nothing is committed: CI rebuilds it
  each deploy so it cannot go stale. See [DEMO.md](DEMO.md).
- **Filters that actually filter**: Static hosts drop query strings, so every filter
  re-served unfiltered data with no error. Each trends filter combination is now
  pre-rendered to `api-variants/` behind a URL→file map; the receipts store pills
  (multi-select, too many combinations to pre-render) and nav search are matched
  client-side instead. All render through `htmx:beforeSwap`, since post-swap DOM
  changes are discarded when htmx settles.
- **Build-time guards**: The build fails rather than shipping something broken — no
  link may escape the base path, every template-literal `fetch` of an `/api/` URL
  must have a snapshot behind it, and the filter matrix must still match the
  template.
- **Insights fixes surfaced by the demo**: `/xray` tab renamed to Receipt X-Ray
  across all three nav renderings; Store Price Trends moved to the charts it
  describes; Best Value double-container alignment; volatility bars rescaled to the
  whole series (most were rendering off-track); click-to-pin tooltips on the
  complexity map.
- **Demo seed accounting fix**: `ReceiptItem.price` is a per-quantity price, but the
  seed stored line totals there, double-counting every qty>1 line — inflating all
  spend figures and firing the total-mismatch warning on all 52 receipts.

</details>

<details>
<summary><b>Accessibility & WCAG (Jul 2026)</b></summary>

- **Accessibility Sweep**: axe-core + Playwright smoke suite over 9 pages (`uv run pytest -m e2e`). All `<canvas>` charts carry `role="img"` + `aria-label`. All form fields and icon-only buttons have accessible names. Items-page tabs get full `role=tablist/tab/tabpanel` + roving tabindex. Accordions and disclosure buttons get `aria-expanded`/`aria-controls`. Toggle-mode buttons get `aria-pressed`. Every modal traps Tab and returns focus to its trigger. All `<img>` elements have alt text. Color-only signal in the category spend-stack widget fixed with `aria-label` + keyboard support. Fixed two pre-existing bugs surfaced by the audit.
- **WCAG AA Contrast**: All four themes satisfy SC 1.4.3 (≥4.5:1 text) and SC 1.4.11 (≥3:1 input borders). New `--text-subtle`, `--text-code`, `--border-input` tokens. Guarded by `scripts/check_contrast.py`. *(Chart-fill label contrast deferred.)*

</details>

<details>
<summary><b>OCR & AI Quality (Jul 2026)</b></summary>

- **OCR Feedback Loop**: Human review corrections persisted to `ocr_corrections` table and injected as few-shot examples into future OCR prompts. Cache keyed on image + prompt.
- **Gemini Structured Outputs**: API path passes `_ReceiptSchema`, guaranteeing valid JSON. `json-repair` retained as local-model fallback.
- **OCR Eval Harness**: `scripts/ocr_eval.py` scores extraction accuracy. Baseline: 91% item recall, 100% precision, 47% price accuracy.
- **Store-Scoped Matching**: `item_matcher.py` ranks items previously purchased at the current store ahead of near-tied text matches (raw-score gap ≤10). Never lowers the match threshold.
- **Full USDA FDC Sweep**: Checkpointed backfill matched 498 items via FDC + 24 via OpenFoodFacts. Nutrient coverage rose from 8% to 49% of items.

</details>

<details>
<summary><b>Taxonomy & Data Integrity (Jun–Jul 2026)</b></summary>

- **Category Taxonomy Collapse**: 92 fragment categories (338 items) merged into a strict 13-category canonical set. `category_mapper` interceptor prevents re-fragmentation.
- **Nutrition Pipeline Phase 1**: Full-payload FDC enrichment, package-size fallback, manual overrides, coverage badges on nutrition charts.
- **Structural Refactor**: `main.py` reduced to ~175 lines; page routes, analytics, and nutrition trends extracted into per-domain routers. Alembic is now the single schema authority.

</details>

<details>
<summary><b>Infrastructure & UI (Jun 2026)</b></summary>

- **Precompiled Tailwind + CSP**: Browser Play CDN replaced by a static build (`scripts/build_css.sh`); Inter vendored; zero external requests.
- **Local Folder-Watch Ingestion**: Drop PDFs/images into `data/inbox` for auto-ingest through the OCR + review pipeline. (`FOLDER_WATCH=0` to disable.)
- **Multi-Theme Engine**: CSS variable-based theming with Alpine.js. Light, Dark, Forest, Sunset themes across all 13 templates.
- **Shopping List Optimizer**: Store-grouped urgent restock view at `/restock`.
- **Reorder Prediction Engine**: Purchase cadence analysis with predicted exhaustion dates and urgency tiers. TTL-cached `/api/predictions/` endpoint suite.
- **Open Produce Mode**: Ultra-fast manual entry for loose/bulk items.
- **Export Data Engine**: One-click CSV/Excel export of full purchase history.
- **AI-Powered Size Extraction**: Automated unit pricing from OCR item names.
- **Bulk Pricing UI**: Hybrid ⚖️/🏷️ toggle for Per-Item vs Per-Weight pricing in the review screen.
- **PDF Receipt Viewer Fix**: `X-Frame-Options` set to `SAMEORIGIN` for in-app PDF embedding.
- **SSE Radar Pulse**: Live scanning feedback on the thermal view.

</details>

<details>
<summary><b>Phase 15: Data Quality Cleanup (Jun 2026)</b></summary>

- Deep audit of 158 PDF-imported receipts (Amazon/iHerb). 1,318 items patched for size/unit/price. 127 dates recovered. 86 junk items removed. Store names normalized. 33 receipts deleted. 5 reusable maintenance scripts added to `backend/scripts/`.

</details>

<details>
<summary><b>Phases 11–13: Performance & Local AI (Late May–Jun 2026)</b></summary>

- **Phase 13**: Bulk Receipt Loader & Background Processor.
- **Phase 12**: Weight Extraction Automation & Categorization History.
- **Phase 11**: Local OCR Support (Ollama, Granite 3.3 Vision).

</details>

<details>
<summary><b>Phases 6–10: Analytics & UX (May 2026)</b></summary>

- **Phase 10**: Duplicate Dismissal & Store History Modals.
- **Phase 9**: Mobile Responsiveness & Hamburger Menus.
- **Phase 8**: Bi-directional Price Calculation Logic.
- **Phase 7**: Dark Mode & Loading States.
- **Phase 6**: Initial Price Comparison Pills & Category Charts.

</details>

<details>
<summary><b>Phases 1–5: Foundation (Apr–May 2026)</b></summary>

- **Phase 5**: Duplicate Detection & Merging.
- **Phase 4**: Fuzzy Matching & AI Categorization.
- **Phase 3**: Receipt Review UI (Manual Adjustment).
- **Phase 2**: OCR Pipeline (Gemini 1.5).
- **Phase 1**: Core Infrastructure (FastAPI, SQLite, SQLAlchemy).

</details>

---
*Last Updated: December 20, 2026*
