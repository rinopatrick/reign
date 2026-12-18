![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)

# Reign

**Local-first personal finance tracker.** Your money, your machine, your rules. No hosted account or subscription required.

![Version](https://img.shields.io/badge/version-0.7.0-blue)
![License](https://img.shields.io/badge/license-MIT-green)
![Stack](https://img.shields.io/badge/stack-FastAPI%20%2B%20Vanilla%20JS-orange)

---

## Philosophy

Reign stores your ledger in a SQLite database for each local profile. Profiles keep data separate but aren’t separate logins. Reign listens on localhost by default; don’t expose it directly to the internet.

Forecasts are calculated by your Reign instance, not an external service. The web interface loads assets from CDNs, market-price lookups use Yahoo Finance, and optional alerts can contact configured providers.

---

## Features

### Core
- **Multi-account management** — Track checking, savings, cash, investment accounts
- **Categories with auto-categorization** — Keyword-based transaction categorization
- **Multi-currency support** — IDR, USD, AUD (easily extensible)
- **Dark mode** — Full dark/light theme toggle

### Productivity
| # | Feature | Shortcut |
|---|---------|----------|
| 1 | **Keyboard Shortcuts** | `Ctrl+N` Add, `Ctrl+S` Save, `/` Search, `Esc` Close, `C` Calendar |
| 2 | **Transaction Templates** | Save frequent transactions to localStorage |
| 3 | **Quick Add** | Floating + button on every page |
| 4 | **Bulk Edit** | Select multiple rows → edit category/date at once |
| 5 | **CSV Import + Preview** | Preview first 10 rows before confirming import |
| 6 | **Multi-format Export** | CSV + JSON export buttons |

### Intelligence
| # | Feature | Details |
|---|---------|---------|
| 7 | **Recurring Transactions** | Full CRUD for monthly recurring entries |
| 8 | **Dashboard Activity Summary** | Stats + upcoming recurring list |
| 9 | **Transaction Notes & Tags** | Expandable notes, tag badges, tag-filtered search |
| 10 | **Budget Alerts** | Color-coded progress bars + dashboard banner when >90% spent |
| 11 | **Calendar Heatmap** | Monthly calendar with income/expense dots, click day for details |
| 12 | **Multi-Account Transfers** | Create linked debit/credit transfers excluded from summaries |

### Reporting
- **Monthly trend charts** — Income vs expense line chart
- **Category breakdown** — Doughnut chart of spending by category
- **30-day account balance forecast** — Daily opening balance, projected change, and closing balance for a selected account
- **3-month cash flow forecast** — Separate IDR summary based on recurring transactions
- **PDF report generation** — One-click monthly PDF export
- **Backup & Restore** — Full JSON backup and restore for the selected profile

### Use the account forecast

1. Add an account under **Accounts** if you don’t have one yet.
2. Under **Recurring**, add monthly income or expenses for that account in its currency.
3. Open **Forecast** and choose the account above the table.

The opening balance adds the account’s initial balance to its same-currency, non-deleted transactions dated through today, including transfers. The table starts tomorrow. Monthly items set for days 29–31 appear on the last day in shorter months.

The forecast doesn’t create transactions or include future-dated ledger entries, currency conversion, or unscheduled spending. It needs a running Reign instance and doesn’t show cached balances offline. The separate three-month summary is below the account forecast.

---

## Tech Stack

| Layer | Technology |
|-------|------------|
| Backend | FastAPI + async SQLAlchemy |
| Database | SQLite (local file) |
| Frontend | Vanilla JavaScript + Tailwind CSS + Chart.js |
| Package Manager | `uv` |

---

## Installation

### Prerequisites

Only one tool required: [**uv**](https://docs.astral.sh/uv/getting-started/installation/)

```bash
# macOS/Linux
curl -LsSf https://astral.sh/uv/install.sh | sh

# Windows (PowerShell)
powershell -c "irm https://astral.sh/uv/install.ps1 | more"
```

### Run from Source

```bash
# 1. Clone the repository
git clone https://github.com/rinopatrick/reign.git
cd reign

# 2. Run (uv automatically creates venv + installs deps)
uv run python -m reign

# 3. Open browser
# http://localhost:8000
```

That's it. No `pip install`, no `requirements.txt` manual setup. `uv` handles everything.

### Easy Launch (No Terminal Typing)

Don't want to type commands every time? Use the included launcher:

| OS | What to do |
|----|-----------|
| **Windows** | Double-click `start.bat` |
| **macOS / Linux** | Double-click `start.sh` (or right-click → Open) |

Both scripts will start the app and print the address. Just open `http://localhost:8000` in your browser.

> **Tip:** You can bookmark the address. The app stays running until you close the terminal window.

### Desktop App (Recommended for Non-Technical Users)

For a true "just double-click and use" experience, build Reign as a standalone desktop app:

**1. Install build tools**
```bash
uv sync --dev
```

**2. Build the executable**
```bash
# Windows / macOS / Linux
python scripts/build_desktop.py
```

**3. Done!**

The executable will be at `dist/Reign` (or `dist/Reign.exe` on Windows). Double-click it to run — no terminal, no browser juggling. The app opens your default browser automatically and starts the server in the background.

Your data is stored in the OS user data folder, not inside the app:
- **Windows:** `%LOCALAPPDATA%\Reign\`
- **macOS:** `~/Library/Application Support/Reign/`
- **Linux:** `~/.local/share/Reign/`

This means you can move or replace the executable without losing your data.

> **Note:** Build on each target OS for best results. PyInstaller cannot cross-compile (e.g., you can't build a Windows .exe from macOS).

### Install as Tool (Advanced)

```bash
uv tool install git+https://github.com/rinopatrick/reign.git

# Then run anytime from anywhere:
reign
```

---

## Data Storage

For a source install, the default profile uses `reign.db` in the project directory. Other local profiles have their own database:

```
reign/
├── reign.db                      # Default profile
├── profiles/<profile>/reign.db   # Each additional profile
├── backups/                      # Default-profile scheduled backups
├── src/
└── ...
```

- **Manual backup:** Click "Backup Data" in the sidebar → downloads `reign_backup_YYYY-MM-DD.json`
- **Scheduled backup:** Go to **Settings → Scheduled Backups** → enable auto-backup (daily / weekly / monthly). Backups are saved to the `backups/` folder automatically.
- **Restore:** Click "Restore Data" → select JSON backup file
- **Investment backup (v3):** Includes holdings, price history, and price alerts, but not device push subscriptions. Restore it with a v3-compatible Reign release. Older backups lack investment data; restore those into a profile without holdings.
- **Migrate:** The app auto-creates tables on first run. For schema upgrades, run:
  ```bash
  uv run python migrate.py
  ```

Database and JSON backup files contain sensitive financial data and aren’t encrypted by Reign. Encrypt copies before moving them off-device, keep them in private storage you control, and don’t commit them to Git.

---

## Development

```bash
# Run tests
uv run pytest

# Type checking
uv run mypy src/reign

# Lint
uv run ruff check src/
```

---

## Architecture

```
reign/
├── src/reign/
│   ├── api/
│   │   ├── app.py              # FastAPI factory
│   │   ├── schemas.py          # Pydantic models
│   │   └── routes/             # Transaction, Budget, Dashboard, etc.
│   ├── adapters/
│   │   ├── database.py         # SQLAlchemy engine & session
│   │   └── repository.py       # Async repository layer
│   ├── domain/
│   │   └── models.py           # SQLAlchemy ORM models
│   ├── services/
│   │   ├── csv_parser.py       # Bank CSV auto-detection
│   │   ├── categorizer.py      # Keyword-based auto-categorization
│   │   └── pdf_generator.py    # Monthly report PDFs
│   └── static/
│       ├── index.html          # Single-page app shell
│       └── app.js              # All frontend logic (~1100 lines)
└── tests/
```

---

## Screenshots

| Dashboard | Transactions | Calendar |
|-----------|-------------|----------|
| ![Dashboard](docs/assets/dashboard.png) | ![Transactions](docs/assets/transactions.png) | ![Calendar](docs/assets/calendar.png) |

| Budgets |
|---------|
| ![Budgets](docs/assets/budgets.png) |

---

## Roadmap

- [x] **Bank statement import (OFX/QFX)** ✓
- [x] **Reconciliation with bank statements** ✓
- [x] **Separate local profiles** ✓
- [x] **Scheduled backups** ✓
- [x] **Mobile PWA support** ✓
- [ ] Investment/Stock tracking
- [x] **Split transactions** ✓

---

## Support

If this tool saves you time or money, consider supporting its development:

| Platform | Link | Payment Methods |
|----------|------|----------------|
| **Saweria** (Indonesia) | [saweria.co/rinopatrick](https://saweria.co/rinopatrick) | QRIS, GoPay, OVO, Dana, LinkAja |
| **Ko-fi** (International) | [ko-fi.com/rinopatrick](https://ko-fi.com/rinopatrick) | PayPal, Credit Card |

Every cup of coffee helps keep this project alive and growing.

---

## License

MIT License. Your data, your rules.

---

## Credits

Built with:
- [FastAPI](https://fastapi.tiangolo.com/)
- [SQLAlchemy](https://www.sqlalchemy.org/)
- [Tailwind CSS](https://tailwindcss.com/)
- [Chart.js](https://www.chartjs.org/)
- [uv](https://docs.astral.sh/uv/)

---

**Reign** — *Finance without surveillance.*

## Production-readiness status

Current state: **engineering sample / pre-production**.

Recommended next steps:
1. Add CI checks (tests + lint) on every push/PR
2. Add release/versioning policy
3. Add deployment/runtime hardening docs
4. Add monitoring and operational runbook
