# 🧾 IHaveTheReceipts

A self-hosted, AI-powered receipt tracker that builds a personal price history database from your grocery receipts. Built with **FastAPI**, **SQLite**, **HTMX**, **Tailscale** and **Google Gemini**.

## What I'm building and why

I wanted to know what I was really spending my money on at the grocery store, and receipts, collected over time, are a surprisingly dense data source, once you interpret them.

An applied-AI pipeline built end to end: from messy real-world input to data a person can trust, with every improvement measured rather than assumed. **[Try the live demo →](https://smcgarrigle.github.io/ihavethereceipts/)**

- **Problem:** Grocery receipts are a hard extraction problem. Every store's register prints a different format, basket discounts float free of the items they apply to, and "2 for $5" lines break naive parsers.
- **Approach:** Vision LLMs (Google Gemini, or local models via Ollama or LM Studio) read photos, PDFs and pasted text into structured line items. A person approves every receipt before it is saved, and each correction is kept and reused on later receipts from the same store.
- **Built on APIs:** Model calls go out through the Gemini API, an OpenAI-compatible client pointed at Ollama, LM Studio or OpenRouter, and are swappable by configuration. Nutrition and product data come from the USDA FoodData Central and Open Food Facts APIs. The app itself is a REST API of about 130 endpoints, which the web UI and the browser extension both use.
- **Measured, not assumed:** Every receipt you review becomes a built-in accuracy test. Replaying 457 real receipts (4,373 items) with memory off vs. memory on raised items that arrive already named right from **50.8% to 79.7%** and cut review edits nearly in half (**5.8 → 3.0 edits per 10 items**). See [Does It Actually Learn?](#-does-it-actually-learn-proof-not-guesswork) below.
- **Results:** Price trends and store comparison on unit prices, USDA nutrition data, and a companion browser extension that shows price history on Amazon Fresh and Safeway.
- **Quality bar:** 1,300+ automated tests, automated WCAG accessibility checks, typed code and versioned database migrations.
- **Run like a delivery program:** Built by a technical program manager with 20+ years of shipping web platforms. Work is scoped into small, reviewed pull requests; a 22-finding self-audit was worked through to closure; and each evaluation has a data threshold set before it runs.

## 📈 Does It Actually Learn? (Proof, Not Guesswork)

Most AI apps claim they "learn from your edits" without ever showing proof. Because every receipt you approve here is saved alongside what the AI originally read, the app can grade itself honestly on your real shopping history.

**The result across 457 real receipts (4,373 items):**
- **Items that arrive already named right:** **50.8% → 79.7%** (+28.9 points)
- **Fixes needed during review:** **5.8 → 3.0 edits per 10 items** — nearly half the manual work eliminated

**How we keep the test honest:**
- Every receipt is replayed in order, **twice** — once with a blank memory, and once using *only* what the app had learned from earlier receipts.
- Because both runs score the exact same receipt scan, a smarter AI model later on can't artificially inflate the numbers, and a receipt can never peek at its own saved answers.
- When we tweak how receipts are matched — for example, forgiving a single-letter typo on blurry thermal paper or recognizing Costco's `CA REDEMP VA` deposit lines — we re-run the replay and check whether your review work actually went down.

**You can run the same check on your own receipts** (zero AI cost, runs locally in ~15 seconds from `backend/`):
```bash
uv run python scripts/ocr_eval.py --cohorts --show-misses
```

## 🧪 Quick Demo (No Receipts Needed)

**Just want a look?** Try the [live demo](https://smcgarrigle.github.io/ihavethereceipts/) — the
whole app on fictional data, no install. See [DEMO.md](DEMO.md) for how it's built.

To run it locally with the same data, use the demo seed script:

```bash
cd backend
uv run python scripts/seed_demo.py
```
This populates the database with a few month's worth of fictional receipts across made up stores, it's enough to make all the dashboards charts and trends pages look nice and useful.

## 🚀 Key Features

### 📄 Intelligent Receipt Processing
- **AI OCR**: Takes images (JPG/PNG) or PDFs and extracts data using **Google Gemini 3.x** (Flash or Pro) or local models like **Qwen2.5-VL** via **LM Studio** or **Ollama**.
- **Paste-Text Ingestion**: Got a digital receipt or order-confirmation email? Just copy-paste the text — no screenshot or PDF needed.
- **Local Model Support**: Run OCR entirely on your own hardware for privacy and zero API costs.
- **Smart Parsing**: Handles discounts, varied unit types (oz, lb, etc.), and complex "2 for $X" deals.
- **Interactive Review (Human-in-the-Loop)**: Verify, edit, and approve OCR results before saving. Your analytics remain untouched until you explicitly click "Save". *It's your data, you approve it.*
- **Self-Improving OCR (Feedback Loop)**: Every correction you make is remembered. Renames, price edits, and missed items are stored per-store and injected into future OCR prompts as few-shot examples — the extractor literally learns your stores' receipt dialects over time.
  - **Two ways in**: fixing a line on the review screen, or renaming an item later on its item page. A rename becomes a name lesson for every store the item was bought at, using the text the model actually read on those receipts, so the next receipt comes back with the new name.
  - **Kept per store and per input type**: photo, PDF and pasted-text lessons stay separate, and each prompt carries up to `CORRECTION_PROMPT_LIMIT` lessons (default 10) — pinned ones first, then the newest.
  - **Reviewable**: **Settings → Corrections** lists every lesson with how often it was recorded and sent. Remove a bad lesson, pin a good one, and see which ones came from the item editor.
  - **Permanent store names**: the prompt only has room for recent lessons, so every saved review also records what each store printed for each item. The next receipt with that text is matched to the same item, however long it has been and after any rename, without using prompt space. Fill it from receipts already reviewed with `uv run python scripts/backfill_store_names.py --apply` (run from `backend/`; without `--apply` it only previews). When a review changes what a store's text means, the review page offers to move that store's earlier lines with the same text to the new item, after showing exactly which lines would change.
- **Structured Outputs + Eval Harness**: The Gemini path uses a response schema for guaranteed-valid JSON. `scripts/ocr_eval.py` measures extraction accuracy against your own reviewed receipts (`--stored` for a free baseline, `--live` to benchmark prompt or model changes).
- **Reprocessing Tool**: CLI script to re-run OCR on historical receipts to test different models.
- **Auto-Ingest**: Drop PDFs/images into `data/inbox` and they process automatically through the full OCR + review pipeline. (`FOLDER_WATCH=0` to disable.)

> [!NOTE]
> **Edge Cases & Why Things Don't Always Add Up**
> Every store's POS system has its own dialect. Some stores (like Target) distribute a basket discount proportionally across every item. Others put a "-$5.00" line at the bottom, leaving the AI to guess what it applies to. The **Sandbox Review** step exists to smooth out these idiosyncrasies — separate basket-level rewards into negative line items, or manually adjust prices before data hits your analytics. These corrections are remembered and improve future OCR.

### 📊 Powerful Analytics
- **Dashboard**: At-a-glance view of monthly spending, top categories, and recent trips.
- **Trends Page**: Visualize price history for any item with interactive charts.
- **Store Comparison**: See which store offers the best price for your favorite items.
- **Spending History**: Searchable, filterable history of every dollar spent.
- **Build your own**: Connect an agentic harness e.g Antigravity to the code and prompt the analytics you want to see.

### 🧠 Advanced Item Management
- **Duplicate Detection**: Fuzzy matching identifies duplicate items across receipts (e.g., "Bananas" vs "Banana Organic").
- **Smart Merging**: Merge duplicates to keep price history clean while preserving original receipt data.
- **Auto-Categorization**: AI automatically tags items into a strict 13-category canonical taxonomy.
- **Dismissal Memory**: "Dismiss" incorrect duplicate suggestions, and the system remembers them.

### 🥦 Nutrition Insights
- **Automatic Enrichment**: Items are matched against the **USDA FoodData Central** database for nutrition facts, brands, and categories.
- **User-Entered Nutrition Data**: When databases don't know a product, enter or correct nutrition facts from the item's insights page — your values take precedence everywhere.
- **Honest Coverage**: The trends page shows exactly what share of your spending has nutrition data coverage, so charts never silently overstate coverage.
- **Extensible Sources**: The enrichment layer is pluggable — an [OpenFoodFacts](https://world.openfoodfacts.org/) integration is scaffolded.

### 🔐 Your Data, In and Out
- **Export Everything**: Download any receipt or your entire purchase history as **CSV or Excel** at any time.
- **Delete Anything**: Remove individual items, whole receipts, or wipe **all** data from the Settings page. Self-hosted means easy exit, not just easy entry.

### 📱 Mobile-First Design
- **Responsive UI**: Fully optimized for phones with a collapsible hamburger menu and touch-friendly controls.
- **Multi-Theme Engine**: Light, Dark, Forest, and Sunset themes — all CSS-variable based, dark mode first.
- **Drawers**: Complex data on the Items page is tucked into collapsible drawers for a clean mobile experience.
- **Remote upload**: Mesh VPN/ZTNA like Tailscale or Twingate provide direct mobile upload from your phone camera to your home server.

### 🧩 TruePriceMemory Browser Extension
- **In-Store Price Memory While Shopping Online**: Unpacked Chrome and Firefox WebExtension (`extension/`) that surfaces your personal purchase history while browsing **Amazon Fresh**, **Whole Foods on Amazon**, and **Safeway** (`safeway.com`).
- **Cross-Store Comparisons & Deal Verdicts**: Shows what you last paid, your best price across all stores, and a unit-compatible deal verdict (`Good deal`, `Typical price`, `Above avg`).
- **Offline Snapshot Fallback**: Caches a compact price snapshot locally so lookups continue working even when your local server is stopped. See [EXTENSION.md](EXTENSION.md) for setup instructions on Windows and macOS.

## 🛠️ Technology Stack

### 🏗️ Frameworks & Backend
- **FastAPI**: Modern, high-performance web framework for Python 3.11+.
- **SQLAlchemy**: SQL toolkit and ORM (synchronous sessions; endpoints run in FastAPI's threadpool).
- **Alembic**: Database migration tool — the single schema authority, runs at startup.
- **Jinja2**: Python templating engine for server-driven HTML fragments.
- **Pydantic v2**: Data validation and schema management.
- **Tailscale**: Use Tailscale or similar to remotely upload images directly from your phone.

### 🛠️ Developer Tools & Quality
- **Ruff**: Python linter and code formatter.
- **Mypy**: Static type checking.
- **Pre-commit**: Automated git hooks to enforce code quality on every commit.
- **pytest**: Unit and integration testing framework.

### 🎨 Frontend & Styling
- **Tailwind CSS**: Utility-first CSS (precompiled to `static/css/tailwind.css` — no Node required).
- **HTMX**: Server-driven interactivity without heavy JS frameworks.
- **Alpine.js**: Lightweight reactivity for client-side logic (modals, drawers, tabs).
- **Chart.js**: Interactive data visualization for price trends and spending analytics.

### 📊 Data & AI Tools
- **Google GenAI (Gemini 3.x)**: Primary engine for high-accuracy OCR and categorization (Flash models recommended for free-tier use).
- **LM Studio / Ollama**: Local, privacy-preserving vision models (IBM Granite 3.3 Vision, Qwen2-VL).
- **RapidFuzz**: High-performance string matching for item deduplication.
- **pdfplumber / pdf2image**: Structured data extraction from digital and scanned PDFs.
- **json-repair**: Automated correction of malformed JSON from AI outputs.

### 🗄️ Database
- **SQLite**: Primary database for portability and single-user simplicity. WAL mode is enabled by default to minimize locking under the background bulk loader.


## 🤖 AI Development (Ensemble Programming)

This project is developed through **Ensemble AI Programming** — a coordinated group of AI harnesses and models, each with a distinct role:

- **Primary Harness**: [Antigravity](https://antigravity.google) (Google) drives the main implementation work, with **Gemini Pro/Flash** and **Gemini 3.5** as the primary coding models.
- **Review & Improvement**: **Anthropic Claude** (Opus, Sonnet, and Fable via Claude Code/Claude CLI) runs code review, refactoring, and hardening passes.
- **Independent Sanity Reviews**: Periodic whole-project reviews with **Z.ai (GLM)** and other models — a deliberately different model family to catch blind spots the primary models might share.
- **Runtime OCR**: **Gemini Flash** (cloud) or **IBM Granite 3.* Vision / Qwen2.5-VL** (local) perform the actual receipt extraction inside the app.

Different models specialize in specific tasks — architectural planning, precise code execution, adversarial review, and OCR parsing — so no single model's weaknesses go unchecked.

## ⚡ Quick Start

### Prerequisites
- Python 3.11+
- [uv](https://docs.astral.sh/uv/getting-started/installation/) (`curl -LsSf https://astral.sh/uv/install.sh | sh`)
- Google Gemini API Key **OR** a local model server ([LM Studio](https://lmstudio.ai/) or [Ollama](https://ollama.com/))

> [!TIP]
> **Getting a free Gemini API key** takes about a minute:
> 1. Go to [Google AI Studio](https://aistudio.google.com/apikey) and sign in with any Google account.
> 2. Click **Create API key** and copy the key.
> 3. Paste it into your `.env` as `GEMINI_API_KEY=...` (see step 1 below).
>
> The **free tier** is plenty for personal receipt volume — the app minimizes API calls with a rule-based fast path for digital PDFs, OCR result caching, and token-light text-paste ingestion. No credit card required.

### Setup

1.  **Clone & Configure**:
    ```bash
    git clone https://github.com/smcgarrigle/ihavethereceipts.git
    cd ihavethereceipts
    cp .env.example .env
    # Edit .env and pick an OCR backend:
    #   OCR_BACKEND=gemini    + GEMINI_API_KEY=your_key        (cloud)
    # or
    #   OCR_BACKEND=local     + OCR_MODEL=granite3.3-vision:2b (LM Studio/Ollama)
    #                         + OCR_BACKEND_URL=http://localhost:11434/v1
    ```

2.  **Install & Run**:
    ```bash
    cd backend
    uv sync                          # installs runtime dependencies only
    uv run uvicorn app.main:app --reload
    ```

    > [!TIP]
    > **Contributing?** Install dev tools (linter, type checker, tests) with:
    > ```bash
    > uv sync --extra dev
    > uv run pre-commit install
    > ```

3.  **Optional: Local AI models (LM Studio or Ollama)**:
    ```bash
    # LM Studio: download from https://lmstudio.ai and load a qwen2.5-vl or Granite model
    # Ollama:
    ollama pull granite3.3-vision:2b   # or qwen2.5-vl
    ```

4.  **Access App**: Open `http://127.0.0.1:8000`
5.  **Optional: Run Tailscale or similar on your device to remotely and securely connect to your server**


## 🔀 OpenRouter Connector

Option 4 in `./start_server.sh` runs receipts through **your own** OpenRouter account, on a model you choose. For users who already have OpenRouter credits and provider preferences.

```bash
# root .env
OCR_BACKEND=openrouter
OPENROUTER_API_KEY=sk-or-v1-...            # https://openrouter.ai/keys
OCR_MODEL=google/gemma-4-26b-a4b-it:free   # any model accepting image input
```
**Privacy Note.** When using OpenRoutes receipts leave your machine. Every request carries `provider.data_collection=deny`, so OpenRouter refuses providers that retain or train on inputs, enforced server-side. Whether a given model still has an endpoint under that policy depends on its providers — some free models do, some don't, and a model with none returns a 404 explaining the options. You can remove that request paramenter from @/app/services/ocr.py ```return {"provider": {"data_collection": "deny"}}```

<https://openrouter.ai/models?zdr=true&max_price=0&input_modalities=image>


## 📦 Dependency Management

Dependencies are declared in `backend/pyproject.toml` and pinned in `backend/uv.lock`.

| Audience | Install command | What you get |
|---|---|---|
| **Users** | `uv sync` | Runtime deps only (FastAPI, SQLAlchemy, Gemini, etc.) |
| **Contributors** | `uv sync --extra dev` | Runtime + dev tools (Ruff, Mypy, pytest, pre-commit) |

### Frontend assets are NOT covered by uv

`uv.lock` pins Python packages only. The frontend stack is vendored and updated manually:

| Asset | Where | How to update |
|---|---|---|
| Tailwind CSS | `static/css/tailwind.css` (compiled) | Bump `VERSION` in `scripts/build_css.sh`, delete `tools/tailwindcss`, re-run the script, then visually check key pages. **Major versions (v4+) change the config format — do not bump casually.** |
| HTMX / Alpine.js / Chart.js | `static/js/vendor/` | Download the new minified build over the old file, update [SBOM.md](SBOM.md), and exercise the UI (modals, drawers, charts). |
| Inter font | `static/fonts/` | Re-vendor the woff2 subsets and regenerate `inter.css`. |

**Tailwind precautions (precompiled build):**

1. `static/css/tailwind.css` only contains classes that existed in templates when it was last built. **After adding any new Tailwind class, re-run `./scripts/build_css.sh`** and commit the rebuilt CSS together with the template change — otherwise the class silently renders unstyled.
2. The content scan covers `templates/**/*.html`, `app/api/pages.py`, and `static/js/**/*.js`. If you embed Tailwind classes elsewhere, add that path to `content` in `tailwind.config.js`.
3. Dynamically constructed class names are invisible to the scanner — always write full literal class names, or add them to a `safelist`.
4. Do not swap Alpine.js for its CSP build or remove `'unsafe-eval'` from the CSP: the standard Alpine build evaluates inline expressions via `AsyncFunction`, and every modal/drawer/tab depends on it.

### Keeping Python dependencies up to date

The committed `uv.lock` keeps installs reproducible indefinitely. Refresh it deliberately (every few months, or after a CVE) rather than routinely, and always run the tests before committing the new lock.

```bash
cd backend

# Upgrade everything to latest compatible versions
uv lock --upgrade
uv sync --extra dev
uv run pytest && uv run ruff check . && uv run mypy .   # verify

# Or upgrade a single package
uv lock --upgrade-package fastapi
```

Commit the updated `uv.lock` after a successful test run.

> [!NOTE]
> For security auditing, run `uv run pip-audit` periodically. See [SBOM.md](SBOM.md) for the full dependency inventory.


## 🔮 Roadmap

See [ROADMAP.md](ROADMAP.md) for the full strategic backlog. Highlights:

- [ ] **Interactive Chart Filters**: Dropdown menus to filter charts by date, store, or category.
- [ ] **Barcode Scanning**: Mobile camera integration via OpenFoodFacts.
- [ ] **Volatility Alerts**: Notify when an item's price shifts >15% in 30 days.
- [ ] **Items Page Pagination**: Full paginated fragment to replace the current unbound item list.
- [ ] **PWA / Offline Mode**: Scan receipts in-store without connectivity.


## 🐧 Running on Linux - Windows 11 WSL2 (Ubuntu / Debian)

Install system dependencies before running `uv sync`:

```bash
# PDF processing + file-type detection
sudo apt install -y poppler-utils

# Optional: local AI via Ollama
curl -fsSL https://ollama.com/install.sh | sh
ollama pull granite3.3-vision:2b   # or qwen2.5-vl
```

Then follow the standard [Setup](#setup) steps. The `Makefile` in the project root wraps common commands:

```bash
make setup   # uv sync + pre-commit install
make run     # start the dev server
make test    # run pytest suite
make lint    # ruff check + format check
```

**Common Linux issues:**

| Issue | Resolution |
|---|---|
| `pdfplumber` fails to open PDFs | Run `sudo apt install poppler-utils` |
| Port 8000 already in use | `make run PORT=8001` |
| Ollama slow on first run | First inference downloads model weights — normal |
| SQLite `database is locked` | WAL mode is on by default; this is rare under normal use |

> [!NOTE]
> **WSL2 users**: The app runs fine under WSL2. Access it at `http://127.0.0.1:8000` in your Windows browser. For best performance, clone the repo into the WSL2 filesystem (`~/projects/`) rather than a Windows-mounted path (`/mnt/c/...`) — cross-filesystem I/O adds latency to file watching and uploads.


## 🍎 Running on Mac M1 / M2 (Apple Silicon)

The app runs natively on Apple Silicon. After cloning, install system dependencies first:

```bash
# Homebrew (if not installed)
/bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"

brew install uv poppler   # uv + PDF + file-type detection

# Optional: local AI via Ollama
brew install ollama
ollama pull granite3.3-vision:2b   # or qwen2.5-vl
```

Then follow the standard [Setup](#setup) steps above. A `Makefile` in the project root also wraps common commands:

```bash
make setup   # uv sync + pre-commit install
make run     # start the dev server
make test    # run pytest suite
make lint    # ruff check + format check
```

**Common Mac issues:**

| Issue | Resolution |
|---|---|
| `pdfplumber` fails to open PDFs | Run `brew install poppler` |
| Port 8000 already in use | `make run PORT=8001` |
| LM Studio / Ollama slow on first run | First inference downloads model weights — normal |
| SQLite `database is locked` | WAL mode is on by default; this is rare under normal use |

> [!TIP]
> The app defaults to **SQLite** (zero config). No extra database setup needed for single-user use on Mac.
