# Candlify V2 🕯️ — Lean, Bandarmology-Powered IDX Engine

Candlify V2 adalah platform analisis saham Bursa Efek Indonesia (BEI/IDX) modern, ultra-ramping (*lean*), dan berorientasi pada visualisasi **KLineCharts**, perhitungan **Bandarmologi (HMB & Net Flow)**, screener multi-strategi, watchlist dinamis, dan jurnal trading plan dengan arsitektur *Zero-Cost Infrastructure*.

---

## 🏛️ Arsitektur & Tech Stack

```text
Candlify V2/
├── api/
│   └── index.py              # Vercel Serverless Function entrypoint
├── docs/
│   ├── 01_PANDUAN_CANDLIFY_PWA.md
│   └── 02_STRATEGI_DAN_KINERJA_PRE_BREAKOUT.md
├── lib/
│   ├── db.py                 # Unified thread-safe SQLAlchemy connection pool
│   ├── utils.py              # Shared timezone, ticker validation & TTL helpers
│   ├── metrics.py            # Shared IDX tick, VWAP, HMB & HHI/AAR calculations
│   ├── history.py            # Auto-Hybrid 1D (Neon DB + Yahoo live) & intraday engine
│   ├── bandarmologi.py       # HMB, Foreign Flow, Whale Trade Size & Broksum engine
│   ├── screener.py           # 4-preset scanner (Pre-Breakout V2, Foreign, Whale, Breakout 20D)
│   ├── portfolio.py          # Watchlist CRUD, fee-aware Trading Plan & Portfolio Heat
│   ├── pre_breakout_report.py# Read-only scorecard renderer (Open T+1 + Expectancy R)
│   └── database_monitor.py   # Sync calendar heatmap & atomic master emiten upsert
├── public/
│   ├── index.html            # 4-Tab PWA UI (Market, Screener, Portfolio, Settings + Chart)
│   ├── css/style.css         # Compact dark-theme mobile-first styling
│   ├── js/chart.js           # Lazy KLineCharts v9, Order Flow sheet & + Plan handoff
│   ├── js/marked.min.js      # Offline Markdown documentation renderer
│   └── sw.js                 # Service worker caching strategy (PWA v2.6.0)
├── scripts/
│   └── compare_v1_v2.py      # Offline V1 vs V2 signal evaluator (Open T+1 + R-multiple)
├── worker/
│   ├── run.py                # Pipeline + Harvester + Scanner + daily_sync_stats refresh
│   ├── sync_idx_daily.py     # Layer 1 Official IDX Trading Summary engine
│   ├── sync_daftar_saham.py  # Master emiten sync utility
│   ├── pipeline.py           # Layer 2 Daily OHLCV fallback via yfinance
│   ├── scanner_bali.py       # Institutional Pre-Breakout Base V2 scanner (ADT20 & FCA gates)
│   ├── harvester.py          # Broker summary scraper & circuit breaker
│   ├── scraper.py            # IndoPremier parser
│   ├── archiver.py           # Telegram monthly backup & rolling retention cleaner
│   ├── sync_seed.py          # Local SQLite seed builder
│   ├── db_config.py          # Shared DB setup & auto schema migration
│   └── schema.sql            # DDL database reference (PostgreSQL / Neon)
├── server.py                 # FastAPI application & lean API endpoints
├── CHANGELOG.md              # Release history & changelog
├── test_*.py                 # Pytest automated test suite
└── vercel.json               # Serverless deployment configuration
```

### ⚡ Komponen Utama
1. **Frontend PWA:** Vanilla JS + lazy-initialized KLineCharts v9 + Service Worker (`candlify-v2-2.6.0`) dalam layout 4-tab (*Market, Screener, Portfolio, Settings*) dengan pembaca dokumentasi offline.
2. **Backend API:** FastAPI dengan GZip compression, non-blocking sync threadpool, bounded FIFO cache, CDN caching headers (`/api/market/*`, `/api/screen`, `/api/trading-plans` + Portfolio Heat summary).
3. **Database:** Neon PostgreSQL Cloud dengan *denormalized* `daily_sync_stats`, indeks tanggal/ticker, serta `TEST_MODE=true` SQLite WAL untuk unit test offline.
4. **Data Worker:** GitHub Actions cron runner (Senin-Jumat 18:17 WIB) yang mengeksekusi Layer 1 Official IDX Engine, Layer 2 Yahoo fallback, broker summary harvesting, Pre-Breakout Base V2 scanner, dan Telegram archiver.

---

## 🚀 Fitur Unggulan

- **Auto-Hybrid Multi-Timeframe Candlestick:**
  - `1D`: Otomatis menggabungkan arsip resmi Neon PostgreSQL dengan candle hari ini dari Yahoo Finance pada hari & jam bursa tanpa toggle manual.
  - `5m, 15m, 1h, 4h, 1w`: Streaming via Yahoo Finance dengan auto-resample 4 jam.
  - `1m Intraday BYOT`: Opsional via Stockbit Exodus API token (`Cache-Control: private, no-store`).
- **Bandarmologi & Official Market Intelligence Engine (`lib/metrics.py`):**
  - **HMB (Harga Modal Bandar):** VWAP *Net-Inventory* akumulator teratas dengan penanda `hmb_nego_distorted`.
  - **Foreign Flow (1D, 5D, 20D):** Arus dana asing resmi BEI menggunakan VWAP harian (`Value / Volume`).
  - **Whale Footprint & Pasar Nego Inline:** Rasio *Lot per Trade* vs baseline 20D berbobot volume dan panel accordion crossing pasar negosiasi.
  - **Daily Market Insight (`/api/market/*`):** Net Foreign BEI, Market Breadth, tren 20 hari, dan Multi-Broker Radar 1D/5D/20D dengan pemilih tanggal.
- **IDX Stock Screener & Pre-Breakout V2 (4 Preset Inti + 6 Sort):**
  - Preset: *🎯 Pre-Breakout Base V2 (badge `Late +X%`), 🌐 Foreign Inflow, 🐳 Whale Footprint, 💥 Breakout 20D* — semuanya terfilter `ADT20 >= Rp 1M` & non-FCA.
- **Portfolio (Watchlist + Fee-Aware Trading Plan & Heat):**
  - Quick `+ Plan` langsung dari Chart toolbar atau kartu Watchlist dengan saran SL HMB/base.
  - Kalkulasi R:R dan PnL memperhitungkan fee IDX (`0.15%` buy / `0.25%` sell), peringatan fraksi tick & *Over-Risk*, serta metrik **Portfolio Heat (%)** dan sisa kas.
- **System Health & Sync Monitor (di Settings):**
  - Kalender sinkronisasi bulanan berbasis `daily_sync_stats` (klik tanggal untuk langsung membuka Market Insight hari itu), Bot Issues 48h, dan upload master emiten `.xlsx`.

---

## 🛠️ Menjalankan Secara Lokal

### 1. Prasyarat
- Python 3.10+
- Database PostgreSQL (misal Neon DB) atau SQLite untuk pengujian lokal.

### 2. Instalasi Dependensi
```bash
pip install -r requirements.txt
```

### 3. Konfigurasi Environment (`.env`)
Salin atau buat file `.env` di root direktori:
```env
DATABASE_URL=postgresql://user:password@ep-sample.neon.tech/candlify?sslmode=require
PORT=8000
# Opsional:
CORS_ORIGINS=*
TELE_BOT_DHIKSDHIKY=your_bot_token
TELE_CHAT_ID_DHIKA=your_chat_id
```

### 4. Menjalankan Server
```bash
python server.py
```
Buka browser di: [http://localhost:8000](http://localhost:8000)

---

## 🧪 Pengujian (Tests)

Jalankan test suite menggunakan `pytest`:
```bash
pytest
```
Semua endpoint, integritas data feed, bandarmologi, watchlist, dan trading plan dicakup dalam test suite.
