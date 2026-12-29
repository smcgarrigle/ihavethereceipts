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
*Last Updated: December 21, 2026*
