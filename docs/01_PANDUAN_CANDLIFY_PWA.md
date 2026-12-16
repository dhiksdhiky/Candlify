# 📱 PANDUAN PENGGUNAAN CANDLIFY PWA & KAMUS FITUR

> **Buku Manual Resmi Candlify v2.6 — Antarmuka Pengguna & Navigasi Kuantitatif**  
> *Panduan ringkas 4 tab utama PWA, Auto-Hybrid 1D chart, 4 preset Screener, `+ Plan` handoff, Portfolio Heat, dan kamus notasi BEI.*

---

## 📑 DAFTAR ISI
1. [Sekilas tentang Candlify V2](#1-sekilas-tentang-candlify-v2)
2. [Navigasi 4 Tab Utama](#2-navigasi-4-tab-utama)
3. [Kamus Tombol & Fitur Chart Interaktif](#3-kamus-tombol--fitur-chart-interaktif)
4. [Membaca Order Flow & Broker Summary](#4-membaca-order-flow--broker-summary)
5. [Portfolio: Watchlist & Trading Plan (+ Heat)](#5-portfolio-watchlist--trading-plan--heat)
6. [Screener (4 Preset & 6 Sort)](#6-screener-4-preset--6-sort)
7. [Settings & System Health](#7-settings--system-health)
8. [🚀 Catatan Rilis & Log Pembaruan (Changelog)](#8--catatan-rilis--log-pembaruan-changelog)

---

## 1. Sekilas tentang Candlify V2

**Candlify V2** adalah aplikasi analisis pasar saham Bursa Efek Indonesia (IDX) berbasis Progressive Web App (PWA) yang menggabungkan:
* **Analisis Teknikal Presisi**: Charting profesional bertenaga KLineCharts v9 dengan overlay canvas khusus.
* **Deteksi Mikrostruktur Bandarmologi**: Pelacakan akumulasi dan distribusi *Smart Money* secara real-time berbasis data resmi bursa.
* **Position Sizing & Money Management**: Menghitung alokasi lot dan batas risiko rupiah secara matematis sebelum tombol buy ditekan.

Aplikasi ini dapat diakses melalui browser komputer maupun diinstal sebagai aplikasi native di layar utama (home screen) smartphone Android/iOS tanpa perlu melalui app store.

---

## 2. Navigasi 4 Tab Utama

Di bagian bawah layar (Floating Glass Bottom Navigation), tersedia 4 menu utama yang padat dan responsif satu tangan:

| Tab | Ikon | Fungsi Utama |
|---|:---:|---|
| **Market** | 📊 | **Daily Market Insight** (Foreign Flow BEI, Barometer Breadth, Tren 20H, dan Multi-Broker Radar 1D/5D/20D) lengkap dengan pemilih tanggal bursa (`◀`/`▶`/Date Picker/`Terbaru`). |
| **Screener** | 🎯 | Penyaring 880+ emiten IDX dengan **4 preset inti** (*Pre-Breakout Base V2, Foreign Inflow, Whale Footprint, Breakout 20D*) dan **6 opsi sort**, plus badge **Late +X%** bila harga sudah lari >5% di atas sinyal. |
| **Portfolio** | 💼 | Gabungan **Watchlist** (multi-kategori & age heatmap) dan **Trading Plan** (auto position sizing net-fee, **Portfolio Heat**, & status eksekusi) via segmented switcher `[⭐ Watchlist | 🎯 Plan]`. |
| **Settings** | ⚙️ | Profil modal & risiko per setup, akses **Pusat Panduan**, serta bagian **System Health & Sync** (Data Overview, Kalender Sinkronisasi, Bot Issues 48h, & Upload Master `.xlsx`). |

Tap saham di **Screener**, **Market**, atau **Portfolio** akan membuka **Chart View** secara *full-screen*.

---

## 3. Kamus Tombol & Fitur Chart Interaktif

Saat membuka tab **Chart**, antarmuka terbagi menjadi beberapa area kendali yang dirancang hemat tempat:

### A. Bar Atas (Top Header Controls)
1. **Pilihan Kode Saham (Ticker Bar)**: 
   * Menampilkan kode saham aktif (contoh: `BBRI`, `BALI`).
   * Klik pada kode saham untuk membuka modal pencarian cepat (*Quick Ticker Search*).
2. **Top Stock Switcher Bar (Daftar Saham Horizontal)**:
   * Bar horizontal tepat di atas chart yang dapat di-swipe ke kanan dan kiri.
   * Menampilkan daftar saham pilihan (dari watchlist atau hasil screener) lengkap dengan harga terakhir dan persentase perubahan hari ini.
   * Sekali tap pada salah satu saham, chart langsung berganti secara instan tanpa perlu kembali ke menu screener.
3. **Badge Order Flow Bandar (`🟢 +1.2B • 🌐 +24M • HMB 4.850`)**:
   * **Warna Hijau (`🟢`)**: Smart Money berada dalam fase **Net Akumulasi**.
   * **Warna Merah (`🔴`)**: Smart Money berada dalam fase **Net Distribusi**.
   * **Nominal Flow (`+1.2B` / `-500M`)**: Nilai bersih transaksi Top-3 broker buyer/seller (Miliar / Juta Rupiah).
   * **Flow Asing (`🌐 +24M`)**: Nilai net inflow/outflow investor asing hari ini.
   * **HMB (`HMB Rp 4.850`)**: *Harga Modal Bandar* tertimbang rata-rata kumulatif.
   * *Desain Ramping:* Ikon grafik batang disederhanakan agar seluruh metrik penting muat rapi dalam 1 baris di layar smartphone.
   * *Tips:* Klik badge ini untuk membuka lembar detail Broker Summary & Market Intelligence.
4. **Tombol Bintang ⭐ (Watchlist Action)**:
   * Menandai apakah saham saat ini sudah tersimpan di watchlist.
   * Jika ikon bergaris putih (`☆`): Saham belum ada di watchlist. Sekali klik akan membuka modal penyimpanan.
   * Jika ikon kuning menyala (`⭐`): Saham sudah ada di watchlist. Klik untuk mengubah kategori atau melihat catatan.

### B. Bar Indikator, Auto-Hybrid 1D & Tombol `+ Plan`
1. **Timeframe Dropdown (`1D`, `1W`, `4H`, `1H`, `15m`, `5m`)**:
   * Default timeframe adalah **`1D` (Auto-Hybrid)**: menarik data historis resmi dari Neon PostgreSQL dan otomatis menyambungkan bar hari ini dari Yahoo Finance saat jam bursa (Senin–Jumat $\ge$ 09:00 WIB) bila bar hari ini belum masuk database.
2. **Tombol `+ Plan`**:
   * Membuka kalkulator **Trading Plan** langsung dari Chart dengan *auto-prefill* ticker aktif, harga terkini, saran Stop Loss (memprioritaskan `HMB` bila berada di rentang support dekat, atau -3%), dan TP1 (R:R 1:2).
3. **Indikator Teknikal (`EMA`, `BOLL`, `MACD`, `RSI`, `HMB Line`, `Net Flow`, `Auto SnR`)**:
   * Tersedia lewat sheet `📊 Indikator` beserta pengaturan sensitivitas pivot `SnR`.

---

## 4. Membaca Order Flow & Broker Summary

Ketika badge Order Flow di atas chart diklik, muncul lembar panel interaktif (**Order Flow & Intelligence Bottom Sheet**). Seluruh tampilan dirancang dengan arsitektur **Kanan-Kiri Kompak (Side-by-Side)** yang simetris, baik di desktop maupun layar HP smartphone:

```
┌────────────────────────────────────────────────────────┐
│  Net Flow Bandar  │  Harga Modal (HMB)  │  Rasio Buy/Sell│
├────────────────────────────────────────────────────────┤
│  [======== Buy 51% ========][======== Sell 49% =======]│
├────────────────────────────┬───────────────────────────┤
│ 🌐 Foreign Flow (Kiri)     │ 🐳 Trade Size & Nego (Kanan│
│ Net 1D │ Net 5D │ Net 20D  │ Lot/Trd │ Rerata 20H│ Nego│
├────────────────────────────┼───────────────────────────┤
│ 🟢 TOP BUYERS (Kiri)       │ 🔴 TOP SELLERS (Kanan)    │
│ Broker │ Lot │ Val │ Avg   │ Broker │ Lot │ Val │ Avg  │
└────────────────────────────┴───────────────────────────┘
```

### A. Ringkasan Arus Modal Utama (Top Bar & Ratio)
* **Net Flow Bandar**: Nominal akumulasi/distribusi bersih Top 3 broker penentu arah harga.
* **Harga Modal (HMB)**: Estimasi rata-rata harga beli bandar sebagai level jangkar support dinamis.
* **Rasio Buy / Sell**: Perbandingan visual kekuatan beli versus jual dalam persentase.

### B. Intelijen Pasar Kanan-Kiri (Market Intelligence Strip)
Tepat di bawah rasio buy/sell, terdapat dua kartu berdampingan (kanan-kiri) yang memberikan konfirmasi lapis kedua:
1. **🌐 Foreign Flow (Asing) — Kolom Kiri**:
   * **Net 1D**: Transaksi bersih investor asing hari ini (Inflow/Outflow).
   * **Net 5D & Net 20D**: Akumulasi bergulir 5 hari bursa (~1 minggu) dan 20 hari bursa (~1 bulan) untuk melihat apakah asing sedang konsisten masuk (*inflow*) atau keluar bertahap (*outflow*).
   * **Buy vs Sell Lot**: Detail volume pembelian vs penjualan lot asing secara riil.
2. **🐳 Trade Size & Pasar Nego — Kolom Kanan**:
   * **Lot per Trade (`Lot/Trd`)**: Rata-rata lot per satu kali transaksi (`Volume / Frekuensi / 100`).
   * **Rerata 20H**: Baseline rata-rata lot per transaksi selama 20 hari bursa terakhir.
   * **Badge Whale / Ritel**: 
     * `🐳 Whale (>= 1.5x)`: Transaksi didominasi pemain bermodal jumbo / institusi.
     * `🦐 Ritel (<= 0.75x)`: Transaksi didominasi investor ritel kecil.
     * `Normal`: Pola transaksi reguler berimbang.
   * **Pasar Nego (`Nego`)**: Menampilkan nilai transaksi non-reguler. Jika terjadi crossing signifikan ($\ge \text{Rp } 10\text{ Miliar}$ atau $\ge 1\%$ saham beredar), sistem akan menampilkan tanda peringatan `⚠️ Crossing`.

### C. Tabel Top Buyers vs Top Sellers (Kanan-Kiri)
* **🟢 TOP BUYERS (Kolom Kiri)**: Daftar 5 hingga 10 broker dengan net buy terbesar (Kode Broker, Volume Lot, Nilai Rupiah, dan Harga Rata-rata).
* **🔴 TOP SELLERS (Kolom Kanan)**: Daftar 5 hingga 10 broker dengan net sell terbesar.
* *Keunggulan Desain:* Kolom buyer dan seller selalu berdampingan (tidak menumpuk atas-bawah), sehingga trader dapat langsung membandingkan broker lawan tanding secara seketika tanpa harus scroll.

### D. Multi-Horizon Presets (`1D`, `1W`, `2W`, `1M`, `3M`, `6M`)
* Menghitung ulang seluruh metrik bandarmologi dan foreign flow untuk rentang tanggal yang dipilih secara instan tanpa perlu menekan tombol submit tambahan.

### E. Tab Daily Activity & Broker Flow
* **Tombol Broker Interaktif**: Menampilkan daftar broker aktif yang diurutkan dari broker paling akumulatif di sebelah kiri.
* **Klik Tombol Broker**: Memfilter pergerakan harga dan riwayat beli/jual spesifik hanya untuk broker terpilih.
* **Grafik Aliran Kumulatif (Broker Flow Line)**: Memperlihatkan grafik apakah broker tertentu konsisten menambah posisi (grafik menanjak) atau diam-diam membuang barang saat harga naik (divergence).

---

## 5. Portfolio: Watchlist & Trading Plan (+ Heat)

Tab **Portfolio** menyatukan **Watchlist** dan **Trading Plan** lewat tombol switcher `[⭐ Watchlist | 🎯 Plan]` di header atas:

### A. Watchlist Multi-Kategori & Time-Stop Heatmap
1. **Tab Kategori ("Semua") + Tombol `⚙️`**: Mengelompokkan pantauan multi-kategori tanpa duplikasi kerja, dengan badge **umur pantauan** (*🟢 0–5 hari Fresh, 🟡 6–13 hari Maturing, 🔴 14+ hari Stale*).
2. **Target Entry Highlight (`🎯 Area Beli`)**: Jika harga pasar menyentuh $\pm 2.5\%$ dari Target Entry, teks target otomatis menyala hijau.
3. **Aksi Kartu**: `🎯` (**+ Plan** langsung ke kalkulator), `✏️ Edit` catatan/target/kategori, dan `🗑️ Hapus`.

### B. Trading Plan, Fee IDX & Portfolio Heat
Kalkulator menerapkan *Dual-Constraint Position Sizing* yang sudah memperhitungkan **biaya transaksi IDX** (`Buy 0.15%`, `Sell 0.25%`):
$$\text{Risk / Lembar (Net)} = \text{Entry} \times 1.0015 - \text{SL} \times 0.9975$$
$$\text{Alokasi Lot} = \min\left(\left\lfloor\frac{\text{Maks. Risk Rp}}{\text{Risk / Lembar} \times 100}\right\rfloor,\ \left\lfloor\frac{\text{Modal} \times 20\%}{\text{Entry} \times 100}\right\rfloor\right)$$
* **Portfolio Heat & Sisa Kas**: Bar ringkasan menampilkan persentase total modal yang sedang berisiko di seluruh posisi `HOLDING` + `ANTRI` serta sisa kas tersedia. Jika 1 lot minimal sudah melampaui batas risiko/setup, muncul peringatan **Over-Risk**.
* **Validasi Fraksi Harga BEI (`tick_warning`)**: Memberi penanda bila Entry/SL/TP tidak sejajar dengan fraksi tick resmi IDX.

---

## 6. Screener (4 Preset & 6 Sort)

* **4 Preset Inti**: `🎯 Pre-Breakout Base V2`, `🌐 Foreign Inflow`, `🐳 Whale Footprint`, dan `💥 Breakout High 20D` (semuanya dilindungi filter likuiditas `>= Rp 1 Miliar` & non-FCA).
* **6 Sorting Inti**: `% Chg High`, `Volume High`, `🎯 Skor Sinyal`, `🌐 Net Asing`, `🐳 Whale Ratio`, dan `Market Cap`.
* **Badge `Late +X%`**: Muncul pada preset Pre-Breakout bila harga live sudah naik $> 5\%$ di atas harga sinyal agar trader tidak *chasing* pucuk.

---

## 7. Settings & System Health

1. **Manajemen Risiko Portofolio**: Atur **Total Modal** dan **Toleransi Risiko (%)** per setup yang langsung menyinkronkan kalkulator Trading Plan & Portfolio Heat.
2. **Pusat Panduan & Dokumentasi**: Memuat 2 panduan resmi secara dinamis (termasuk Scorecard Pre-Breakout Live dari Neon DB).
3. **System Health & Sync**: Menampilkan status engine Neon DB, **Data Overview**, **Kalender Sinkronisasi** (tap tanggal aktif untuk langsung membuka Market Insight pada tanggal tersebut), **Bot Issues (48h)**, dan **Upload Master `.xlsx`**.

### Kamus Papan Khusus & Notasi BEI
Tampilan Screener & Watchlist hanya menampilkan badge minor (`AKS`, `EKB`) dan **Notasi Khusus BEI** (`[X]`, `[E]`, `[M]`, `[D]`, `[A]`, `[N]`, `[XD]`, `[XR]`) agar baris emiten bebas noise (`UTM`/`PGM` disembunyikan).

---

## 8. 🚀 Catatan Rilis & Log Pembaruan (Changelog)

### Versi 2.6 — 4-Tab UX Simplification, Auto-Hybrid 1D & Quantitative Engine Sharpening
* 🧭 **4-Tab Layout & Lazy Startup**: Navigasi bawah diringkas menjadi `Market`, `Screener`, `Portfolio` (Watchlist + Trading Plan), dan `Settings` (+ System Health), dengan inisialisasi chart dan fetch tab secara *lazy* saat dibuka.
* ⚡ **Auto-Hybrid `1D` Candlestick**: Data harian otomatis menggabungkan arsip Neon DB dengan candle Yahoo Finance hari ini saat jam bursa tanpa toggle manual.
* 🔬 **Quantitative & Analytics Engine (`lib/metrics.py`)**: Perbaikan perhitungan `U/D Vol Ratio`, *Pocket Pivot*, bobot skor kontinu, hard-gate `ADT20 >= Rp 1M` & non-FCA/notasi toksik, evaluasi `Open T+1` + fee `0.40%` + Structural SL (`Expectancy R`), dan **Portfolio Heat**.
* 🎯 **Screener 4 Preset + `+ Plan` Handoff**: Filter dirampingkan menjadi 4 preset inti + 6 sort + badge `Late +X%`, serta tombol `+ Plan` di Chart header & panel crossing inline.

### Versi 2.5 — Institutional Pre-Breakout V2, Watchlist UX Overhaul & Data Integrity (Oktober 2026)
* ⭐ **Watchlist UX & Time-Stop Heatmap Overhaul**:
  * **Numeric Age Heatmap Badge**: Mengganti teks umur panjang (`1mgg lalu`) menjadi angka hari murni ber-border estetik dengan gradasi warna otomatis (**Hijau `0–5` Fresh $\to$ Kuning `6–13` Maturing $\to$ Merah `14+` Stale**).
  * **Singkatan Kode Papan (`UTM`, `PGM`, `AKS`, `EKB`) & Auto-Hide Kategori**: Menyederhanakan badge papan pencatatan menjadi 3 huruf dan menyembunyikan badge kategori yang redundan saat sedang membuka tab kategori spesifik.
  * **Anti-Offside Flex Layout & Target Entry Highlight**: Mengunci *flexbox truncation* agar tombol aksi (`🎯 ✏️ 🗑️`) tidak pernah keluar jalur di layar smartphone, serta menampilkan indikator inline `🎯 Target Entry` yang menyala hijau saat harga masuk area beli ($\pm 2.5\%$).
* 🎯 **Institutional Pre-Breakout V2 Persistence**: Kelima metrik institusional dari scanner (`dominance`, `aar`, `clv_3d`, `up_down_vol_ratio`, `is_pocket_pivot`) kini tersimpan permanen di tabel `candlify_signals` dan ditampilkan langsung pada badge (`⚡Pivot`, `% Dom`, serta tooltip rincian di Screener).
* 💱 **Akurasi Valuasi VWAP Foreign Flow & Turnover**:
  * Perhitungan nilai rupiah transaksi asing (`foreign_val`) kini menggunakan harga rata-rata tertimbang harian (**VWAP = Value / Volume**) alih-alih sekadar harga penutupan (`close`).
  * Perbaikan bug inflasi $100\times$ pada estimasi *turnover* tabel harga historis dengan memprioritaskan `harga_saham.value` resmi BEI.
  * Perbaikan indikator tanda minus (`-`) pada angka *Net Outflow* asing di kartu *Order Flow* dan *Screener*.
* 🛡️ **Stabilitas Pipeline & Keamanan Data Master**:
  * Perbaikan orkestrasi fallback Layer 1 (Official IDX) ke Layer 2 (Yahoo Finance) di `worker/run.py` dan `worker/pipeline.py` agar bebas duplikasi eksekusi.
  * Perlindungan kolom `Tanggal Pencatatan` (IPO Date) pada `worker/daftar_saham.csv` dan penggunaan *atomic upsert* (`ON CONFLICT DO UPDATE`) saat upload Excel emiten agar `tradeable_shares` & `notasi_khusus` tidak terhapus.
* 🧠 **Konteks HMB di Kalkulator Trading Plan**: Saat menyusun rencana beli pada saham yang sedang aktif di chart, kalkulator *Position Sizing* kini menampilkan informasi referensi **HMB (Harga Modal Bandar)** secara langsung.
* 🗄️ **Indikator Titik Centang Hijau (`✓`) Kalender Database & PWA Offline Docs**: Tanggal pada kalender Database kini menampilkan bulatan centang hijau `✓` di samping angka tanggal ketika data `IDX Official` sudah tersinkronisasi, menjaga kotak kalender tetap ramping 2 baris di layar HP. Service Worker (`candlify-v2-2.5.0`) juga mencache parser Markdown agar buku panduan tetap bisa dibaca saat *offline*.

### Versi 2.4 — Official Market Intelligence & Whale Footprint (Oktober 2026)
* 🌐 **Foreign Flow Multi-Horizon (1D, 5D, 20D)**: Visualisasi akumulasi/distribusi dana asing resmi BEI dengan rincian lot dan nilai rupiah pada bottom sheet Order Flow serta indikator compact (`🌐 +24M`) di chart header.
* 🐳 **Trade Size & Whale Footprint Engine**: Perhitungan otomatis rasio Lot/Trade terhadap rerata baseline 20 hari untuk mendeteksi transaksi agresif Smart Money / Whale (`whale_ratio >= 1.5x`) vs aktivitas ritel receh.
* 🤝 **Deteksi Crossing Pasar Nego**: Filter validasi otomatis transaksi pasar negosiasi skala besar (&ge; Rp 10 Miliar atau &ge; 1% saham beredar) yang sering menjadi sinyal awal crossing kepemilikan institusi.
* ⚡ **Screener Presets Terintegrasi**: Tambahan dua preset strategi bursa baru:
  * **🌐 Foreign Inflow**: Menyaring emiten dengan net buy asing positif terbesar hari ini.
  * **🐳 Whale Footprint**: Menyaring emiten dengan lonjakan trade size (lot per trade) &ge; 1.5x di atas rata-rata historis.
* 🏷️ **Subtle Notasi Khusus BEI**: Tampilan notasi khusus (`[X]`, `[E]`, `[N]`, dll.) disematkan secara elegan dan non-intrusif di samping ticker tanpa modal peringatan pop-up yang mengganggu.
* 📱 **Header Order Flow Badge yang Ramping**: Penghapusan ikon bar chart (`📊`) pada badge atas chart sehingga status flow bandar, flow asing, dan HMB selalu muat satu baris rapi di layar smartphone PWA.
* ⚖️ **Broksum Side-by-Side Symmetrical (Kanan-Kiri)**: Desain 2 kolom permanen untuk seluruh panel Broker Summary (Top Buyers di kiri & Top Sellers di kanan, Foreign Flow di kiri & Whale Trade Size di kanan). Menghilangkan penumpukan atas-bawah pada layar smartphone sehingga perbandingan kekuatan pasar langsung terlihat seketika tanpa perlu scroll.

### Versi 2.3 — All-in-One IDX Engine & Foreign Flow (Oktober 2026)
* 🌐 **All-in-One IDX Trading Engine**: Integrasi langsung API Trading Summary resmi Bursa Efek Indonesia (BEI) via TLS impersonation safari17_0 dengan eksekusi super-cepat (1,3 detik untuk seluruh 963 emiten).
* 💰 **Penyimpanan Data Asing Resmi (Foreign Flow)**: Database kini menyimpan data transaksi asing murni (Foreign Buy, Foreign Sell, Foreign Net), nilai transaksi rupiah (Turnover), dan frekuensi perdagangan.
* 🏛️ **Papan Pencatatan & Notasi Khusus Real-Time**: Deteksi otomatis papan pencatatan (Utama, Pengembangan, Akselerasi, FCA, Ekonomi Baru) dan kode notasi (X, E, M, XD, XR).
* 🚀 **Backfiller Multi-Minggu Cepat**: Script backfiller otomatis mengisi 20 hari bursa (~4 minggu) data resmi BEI dalam hitungan detik untuk kebutuhan analisis rolling 5D & 20D.
* 🗄️ **Kompatibilitas Archiver & Database Monitor**: Auto-archiver dan modul monitor database telah diperbarui penuh mendukung seluruh kolom transaksi baru.

### Versi 2.2 — Rilis Sebelumnya (Oktober 2026)
* ✨ **Pusat Dokumentasi Dinamis**: Seluruh panduan dipecah modular ke dalam file Markdown yang disinkronisasi langsung oleh server secara otomatis.
* 🧹 **Simplifikasi Tab Settings**: Desain ultra-clean dengan segmented switch pills, penghapusan dropdown kategori default yang mubazir, dan ringkasan footer arsitektur minimalis.
* 🛡️ **Eliminasi Watchlist Flicker**: Modal bintang ⭐ kini terbuka bersih tanpa flicker auto-unselect untuk pengalaman pengguna PWA smartphone yang mulus.
* 📊 **Compact Order Flow Badge**: Teks badge chart diperingkas (`📊 🟢 +1.2B • HMB 4.850`) dengan proteksi single-line agar tidak turun ke baris kedua di layar HP.
* 🎛️ **Swipeable Broker Flow Buttons**: Urutan broker diurutkan secara cerdas dengan broker akumulasi teratas di paling kiri.
* ⭐ **Default View "Semua" pada Watchlist**: Tombol "Semua" dipin permanen di sebelah ikon pengaturan kategori, memudahkan navigasi cepat seluruh portofolio pantauan.
* 📅 **Sinkronisasi Kalender Bursa Otomatis**: Integrasi batch downloader kalender bursa konsensus dengan fallback aman terhadap hari libur pasar modal.

---
*Dokumen ini diperbarui secara berkala mengikuti perkembangan dan peningkatan fitur Candlify.*
