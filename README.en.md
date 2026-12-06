# QuantDesk — A-share Paper Trading System

A modular, extensible A-share paper trading system (full-stack capstone project).
Data source: Tushare Pro · Database: MySQL · Backend: Flask (app factory + blueprint + three-layer architecture).

> English version of [README.md](README.md). See the Chinese file for the authoritative, up-to-date details.

## Quick Start

```bash
# 1. Initialize the database (create DB/tables + default admin 000000/admin123)
python scripts/init_db.py

# 2. Sync stock master data (5,564 tickers, used as a fallback quote cache)
python scripts/sync_basic.py

# 3. Run (port 5001, avoids clashing with the legacy system on 5000)
python run.py
# → http://127.0.0.1:5001
```

Dependencies are listed in `requirements.txt`; Python 3.11+ is supported.

## Configuration

All sensitive values are centralized in `config/.env` (never commit to Git):

| Key | Description |
|---|---|
| TUSHARE_TOKEN | Tushare Pro token |
| MYSQL_HOST / PORT / USER / PASSWORD / DATABASE | Database connection |
| FLASK_SECRET_KEY | Flask session secret |

`config/settings.py` loads `.env` and exposes constants (including trading rules:
0.025% commission with a ¥5 minimum, 0.05% stamp duty on sell only, 100-share lot size).

## Architecture & Modules

```
config/          Config center (.env secrets + settings.py constants)
app/
├── __init__.py  App factory create_app()
├── extensions.py   Connection pool + Flask-Login (shared components)
├── datasources/    Data access layer
│   ├── tushare_client.py  Tushare wrapper (singleton, failure cooldown, trading-day/17:00 rules)
│   └── local_cache.py     MySQL quote cache read/write (fallback source)
├── models/         DAO layer
│   ├── user_dao.py        Users / profiles
│   ├── asset_dao.py       Cash accounts
│   ├── trade_dao.py       Positions / orders / capital flows
│   ├── favorite_dao.py    Watchlist
│   └── market_dao.py      (quote cache queries live in datasources)
├── services/       Business logic layer
│   ├── trading_service.py    Buy/sell (cash check, commission/stamp duty, transactions, T+1 toggle)
│   ├── asset_service.py      Asset summary / deposit / withdraw
│   ├── market_service.py     Quote composition (online first → write cache → local fallback)
│   ├── backtest_service.py   Backtest engine (7 strategies + comparison + parameter search)
│   ├── factor_service.py     Multi-factor stock scoring
│   ├── regime_service.py     Market regime detection
│   ├── moneyflow_service.py  Fund flows (main force / northbound)
│   ├── valuation_service.py  Valuation indicators (PE/PB/dividend yield/market cap)
│   ├── earnings_calendar_service.py  Earnings calendar
│   ├── hk_service.py         Hong Kong market quotes (akshare)
│   └── ... (other services)
├── api/           REST layer (blueprints per domain; add a feature = add a blueprint)
│   ├── auth_bp.py     /login /register /forget_pwd /logout
│   ├── market_bp.py   /api/market/*   indexes, realtime quotes, search, K-line
│   ├── trade_bp.py    /api/trade/*    buy/sell, trade records
│   ├── asset_bp.py    /api/asset/*    assets, deposit/withdraw, flows
│   ├── favorite_bp.py /api/favorite/* watchlist
│   └── admin_bp.py    /api/admin/*    user management (admin_required decorator)
├── views/page_bp.py  Page routes
├── templates/     Jinja2 templates (base.html inheritance)
└── static/        Styles
scripts/          init_db.py (schema) / sync_basic.py (data sync)
```

**How to extend**: add a DAO + Service + Blueprint, register it in `api/__init__.py`;
append new tables to the `TABLES` dict in `scripts/init_db.py`.

## Database Design (quantdesk, 11 tables)

Improvements over the legacy version (Stock_Market/stock_data):

| Improvement | Old problem → New solution |
|---|---|
| Stricter types | stock_basic all-text columns → varchar + primary key |
| Trading costs | no fees → orders record commission + stamp duty |
| Fund freezing | only available_balance → added frozen_balance (reserved for limit orders) |
| T+1 support | none → positions split quantity / available_quantity (config toggle) |
| Transaction safety | raw UPDATE → SELECT ... FOR UPDATE + explicit transactions |
| Query performance | stock_daily lacked trade_date index (12s full scan) → added idx_trade_date |
| Index cache | none → index_daily table |
| Capital flows | user_recharge → capital_flows (deposit/withdraw unified) |

Core tables: `users`, `user_profiles`, `accounts`, `positions`, `orders`,
`capital_flows`, `watchlist`, `stock_basic` / `stock_daily` / `index_daily`.

## Reliability Design (Data Source Fallback)

When Tushare is unstable (intermittent token failures / rate limiting / network errors),
the system degrades gracefully:

1. **Failure cooldown** — 3 consecutive failures → 5-minute cooldown, reading local cache meanwhile;
2. **Read-through cache** — successful online quotes are written to `stock_daily` / `index_daily` as fallback data;
3. **Source labeling** — responses carry `source: tushare / local_cache`, shown as "实时/缓存" (realtime/cached) in the UI.

## Implemented Features

**Users & Security**
- Registration (auto-assigned six-digit account), login (failed-attempt lockout), password recovery with identity verification, admin user management
- Hardening: hashed passwords, fully parameterized SQL, `admin_required` authorization, Jinja auto-escaping, centralized secrets in `.env`

**Market & Quotes**
- Six-index overview and K-lines, per-stock K-line (daily + intraday + 5-level order book), four technical indicator suites (MACD/KDJ/RSI/BOLL/MA), time-range switching (6M / 3Y / 5Y / custom)
- Industry heatmap + industry detail, limit-up/down review (both boards + LHB top-traded list), 24/7 news feed (**Chinese/English toggle** — East Money/Sina for Chinese, CNBC + MarketWatch RSS for English)
- **Hong Kong market** (realtime quotes + K-lines via akshare, three major index cards with constituent drill-down, multi-field sorting: price / change / market cap / PE / PB)
- **Northbound capital** (HSSC northbound/southbound net inflow trends, SH/SZ connect breakdown, summary metrics)

**Screening & Quant**
- Conditional screening (9-dimension filters + server-side paging/sorting)
- **Multi-factor scoring** (valuation PE/PB + value dividend yield + momentum change, cross-sectional percentile-weighted ranking)
- **Strategy backtest** (7 strategies: dual MA / MACD / KDJ / Bollinger / Donchian / momentum / grid + comparison + parameter-search heatmap)
- **Market regime detection** (MA arrangement + volatility percentile, three-way classification with strategy recommendations)

**Valuation & Fund Flows**
- **Valuation indicators** (PE/PB/dividend yield/market-cap historical trends + percentile + date annotations)
- **Fund flows** (main force / super-large / large / medium / small daily net inflow + northbound)
- **Earnings calendar** (flash-report revenue/profit YoY + disclosure calendar)

**Paper Trading**
- Deposit/withdraw, buy/sell at market price (commission + stamp duty), position average-cost amortization, equity curve (account vs CSI 300), watchlist, price alerts

**Market Sentiment & Dashboard**
- Home dashboard (account assets + market breadth + index trends + sentiment thermometer)
- Sentiment page (limit-up / broken-board / limit-down pools + consecutive-board ladder + hot industries)
- Price alerts (set "rise to / fall to" target prices, auto-triggered on reach)

## Default Accounts (local paper-trading testing only)

- Admin: `000000 / admin123`
- Test user: `000001 / test123` (contains simulated trading data)

> These are local development test accounts, not production credentials. Change or disable them for real deployments.
