# 📖 Strategi Pre-Breakout V2, Bandarmologi & Kinerja

> Metodologi kuantitatif 4-pilar, pembobotan skor kontinu, evaluasi Open T+1 berbasis R-multiple, dan scorecard live Neon DB

<!-- FORENSIC_NOTES_START
2026-10-02|DKHH: Multi-bagger T+2 (+84.1%), base kering di Rp 69 reli 3 hari ke Rp 127.
2026-10-02|BALI: Explosion ARA T+1 (+24.8%), akumulasi YJ masif & ritel net sell.
2026-10-13|RSGK: Explosion T+2 (+32.2%), tiang induk kuat & base konsolidasi tertib.
2026-10-14|RSGK: Konfirmasi pocket pivot, lanjut reli T+1 (+23.6%) ke Rp 1.335.
2026-10-13|IGAR: Setup sangat bersih (DD 0.0%), mulus mencapai target +10.2% di T+3.
2026-10-14|IGAR: Konfirmasi pocket pivot (DD 0.0%), lanjut naik +9.7% ke Rp 520.
2026-10-02|ABDA: [Era V1] Jebakan saham tidur illiquid (ADT Rp 72 Juta), skor 90/100 lalu longsor -24.6%.
2026-10-09|ABDA: [Era V1] Saham tidur tanpa tiang induk & Dominance 0%, tereliminasi total di V2.
2026-10-02|PGUN: [Era V1] Tanpa dominasi bandar (Dom 0%), jebol support -26.7%.
FORENSIC_NOTES_END -->

---

## 1. 🏛️ Arsitektur Bandarmologi Mikrostruktur (`lib/metrics.py` & `lib/bandarmologi.py`)

Candlify menghitung akumulasi institusi secara terukur berbasis **Net-Inventory** per broker, bukan asumsi beli-jual semata:

1. **HMB (Harga Modal Bandar):** VWAP akumulasi bersih (`SUM(BuyVal) / SUM(BuyVol)` untuk top net-buyer yang konsisten mengakumulasi dalam window 20 hari). Nilai HMB menjadi level *anchor support* institusional.
2. **Dominance % & Concentration:** Proporsi net akumulasi Top-3 broker terhadap total volume pasar reguler, dilengkapi rasio konsentrasi Top-5 (`top5_buy_share` / `top5_sell_share`).
3. **Asymmetric Accumulation Ratio (AAR via HHI):** Mengukur asimetri fragmentasi broker pembeli vs penjual menggunakan Herfindahl-Hirschman Index:
   $$\text{AAR} = \frac{\text{HHI}_{\text{Buyer}}}{\text{HHI}_{\text{Seller}}}$$
   Nilai $\text{AAR} \ge 1.5$ menandakan sedikit broker besar menyerap pasokan yang tersebar dari banyak broker ritel.
4. **Distorsi Pasar Nego (`hmb_nego_distorted`):** Jika transaksi *crossing* pasar negosiasi mencapai $\ge \text{Rp } 10\text{ Miliar}$ atau $\ge 1\%$ *tradeable shares*, flag anomali ditampilkan di panel inline **Trade Size & Pasar Nego** agar trader mewaspadai bias broker tunggal (seperti pola *standby buyer repo*).

---

## 2. 🎯 Scanner Pre-Breakout Base V2 (`worker/scanner_bali.py`)

### A. Hard Gates (Eliminasi Noise Sebelum Scoring)
- **Likuiditas Minimum:** `ADT20 >= Rp 1.0 Miliar` per hari agar bebas saham tidur *illiquid* (mitigasi kasus `ABDA`).
- **Kepatuhan Bursa:** Lolos bebas papan Pemantauan Khusus (`FCA`) dan bebas notasi berisiko tinggi (`X`, `E`, `M`, `Y`).
- **Tiang Induk (*Ignition*) & Struktur Base:** Memiliki impulse candle $\ge +5\%$ dengan lonjakan volume $\ge 2\times$ dalam 4–28 hari terakhir, lalu berkonsolidasi ketat di atas MA20 dan *support base*.
- **Dry-Up & Serapan Aktif:** Volume kering ($\le 0.40\times$ VMA20 atau *Pocket Pivot* hingga $0.65\times$ selama bar turun $\ge 0.8\times$ VMA20), `Up/Down Vol >= 1.15`, dan `CLV 3D >= 0.50` (mengabaikan doji dengan pembagi aman).

### B. Bobot Skor Kontinu (`calculate_score`, Maksimal 100 Poin)
| Pilar Kuantitatif | Bobot | Komponen Utama |
|---|---:|---|
| **1. Konsolidasi & Kompresi Volatilitas** | **25** | `range_7` ketat (maks 15) + `bbw` sempit (maks 10) secara kontinu |
| **2. Dinamika Volume & Up/Down Ratio** | **20** | Kedalaman `vol_dry` (maks 15) + `up_down_vol_ratio` (maks 5) |
| **3. Smart Money Conviction** | **40** | Kedekatan harga ke `HMB` (maks 18) + `Dominance` (maks 12) + `AAR` (maks 10) — bernilai `0` jika `has_acc = False` |
| **4. Serapan Candle & Pocket Pivot** | **15** | `CLV 3D` penutupan di atas (maks 10) + bonus `Pocket Pivot` (+5) |

---

## 3. 📈 Metodologi Evaluasi & Scorecard Live (`lib/pre_breakout_report.py`)

Untuk menghindari bias eksekusi *hindsight*, evaluasi sinyal ($T+1$ s/d $T+10$ hari bursa) memakai model eksekusi realistis **Open T+1**:

- **Harga Entry Riil:** `Open T+1` (bukan `Close T0`), ditambah biaya transaksi IDX (`ROUND_TRIP_FEE = 0.40%` = Buy `0.15%` + Sell `0.25%`).
- **Structural Stop Loss (`SL`):** `support_base - 1 tick IDX`, diklamp aman di rentang $[0.925, 0.975] \times \text{Open}_{T+1}$ sehingga $-2.5\%$ s/d $-7.5\%$ proporsional terhadap struktur base.
- **Target Berbasis R-Multiple:** `1R = Entry_Net - SL_Net`.
  - 🎯 **HIT (SUPER):** Mencapai $\ge +3.5R$ sebelum menyentuh SL.
  - 🎯 **HIT:** Mencapai $\ge +2.0R$ sebelum menyentuh SL.
  - 🛑 **STOP OUT:** Menyentuh `SL` sebelum target ($T+1$ diprioritaskan konservatif: cek gap/open dulu, lalu jika `Low <= SL` dan `High >= TP` di hari yang sama dianggap `STOP OUT`).
  - ⏳ **RUNNING** / ⚪ **EXPIRED**: Jika belum menyentuh SL/TP hingga $T+10$.
- **Metrik Kualitas Utama:** Selain Win Rate, laporan menghitung **Expectancy (R)** sebagai ekspektasi keuntungan rata-rata per 1 unit risiko.

<!-- LIVE_PRE_BREAKOUT_SCORECARD -->

---

## 4. ⚖️ Ringkasan Evolusi V1 vs V2

| Parameter | Era V1 (Lama) | Era V2 (Institusional & Gate Ketat) |
|---|---|---|
| **Filter Awal** | Tanpa filter `ADT20` & notasi | `ADT20 >= Rp 1M`, non-FCA, non-`X/E/M/Y` |
| **Scoring** | Tangga diskrit kaku, tanpa HHI | Kontinu 100 poin (`has_acc=False -> Smart Money 0`) |
| **Evaluasi** | Entry Close T0, target % statis | Entry `Open T+1`, fee `0.40%`, Structural SL, Expectancy (R) |
| **Sinyal Harian** | 20–32 saham/hari (Stop Out 85.1% pada uji 134 sinyal Okt 2026) | 1–4 sinyal selektif dengan kontrol risiko & support jelas |
