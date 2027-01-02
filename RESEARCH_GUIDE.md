# RESEARCH_GUIDE.md — Quantitative Universe, 6-Bot Capital & Kaggle Guide

> Consolidated canonical quantitative reference.
> - Active EC2 deployments & milestones: [PROJECT_STATE.md](./PROJECT_STATE.md)
> - Codebase map & guardrails: [AGENTS.md](./AGENTS.md)
> - Audited deep reports: [SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md](./data/research_results/kaggle_six_bots_20261229/SIX_BOTS_WITHDRAWAL_DEEP_AUDIT.md) · [HIGH_WR_DEEP_AUDIT.md](./data/research_results/kaggle_high_wr_20261230/HIGH_WR_DEEP_AUDIT.md) · [PAPER2_UPGRADE_AUDIT.md](./data/research_results/kaggle_ultra_wr_20261231/PAPER2_UPGRADE_AUDIT.md)

---

## 1. Key Empirical Findings

1. **Resolution & Calibration:** Polymarket 5m BTC markets resolve `"Up"` iff the `[240s, 300s]` **Chainlink 60s TWAP** `>= priceToBeat (K)`. `platt_a = 0.8727` + `RollingEWMAVol` + realistic delay eliminated legacy `0.89–0.91` Martingale bleed, and Polymarket's dynamic 5m fee is `shares * 0.05 * p * (1 - p)` (`POLYMARKET_5M_CRYPTO_FEE_COEFF = 0.05`, maker `0%`).
2. **Exit & Chop Filtering (`ER_120s`, `VR_q4`, `R46`, `R62`):**
   - `R54_PersistedBidStop <= $0.30` and `SpotAdv50` cut average loss ROI (`-67%` to `-89%`), **but** triggered false exits on eventual winners, lowering PF and failing the 35% MC DD gate (`40%–60%` DD).
   - `ER_120s >= 0.20` (`R18`) kept `M08` profitable across Dev (`95.97%` WR), though late-Dec OOS slumped to `88.64%` (`10` losses, `29.16%` Bot 6 MC ruin).
3. **Notebook 08 (`kaggle_six_bots_20261229`, `6,501`w / `22.6`d):**
   - Proved **`1L_MidStop`** is essential for split/sprint Bots (`0.64%` Bot 6 ruin / `$22.38` p05 floor vs `2.65%` / `$7.06` under `NoStop` and `11.45%` / `$0.62` under `2L_MidStop`).
   - Selected **`Bot 6` (`33/67` `4w` Ratchet) + `W35`** (`$209.55` 22.6d wealth, `$106.57` withdrawn, `0.85%` 30d ruin) and **`Bot 4` (`20/80` `4w` Ratchet) + `W35`** (`$123.13` 30d MC wealth, **`0.01%` ruin**) over high-ruin `Bot 2` (`50/50` `8w`, `9.94%–17.95%` ruin) and over-chopped `Paper2 M05` (`89.95%–98.60%` ruin).
4. **Notebook 09 (`kaggle_high_wr_20261230`, `6,869`w / `25`d):**
   - Diagnosed `M08`'s `20` losses (`65%` entered at `< 0.88`, `75%` at `< 0.90`, `30%` at `variance_ratio_q4 < 0.98`, `30%` `Down` ticks with `persistent_side_sec == 0.0`).
   - **#1 Certified Tier-A Winner (`>= 85%` M08 trades, score `75.07`):** **`M39__R55_VR__Hold`** / **`M39__R55_VR__R62_TwapGuard`** — **`288` trades (`85.71%` of M08)**, **`97.22%` Full WR / `98.33%` OOS WR (`59W:1L`) / `4.61` OOS PF**, **`$185.24`** Bot 6 30d MC median wealth (`$78.91` withdrawn, **`0.02%` ruin**, `87.54%` green days) and **`0.00%` Bot 4 ruin** (`$77.31` wealth).
   - **Fixed `R60` & `M45` (`obi_top3` Bug):** Repaired `rule_evaluator.py` & `advanced_models.py` to read `BookMetrics.obi_top3` (`[0, 1]` -> `[-1, 1]`), unlocking book-supported shields (`R60`/`R66`/`M50`).
5. **Notebook 10 (`kaggle_ultra_wr_20261231`, `7,067`w / `25`d) — Pure Hold Live Promotion:**
   - **`M39__R55_VR_DeepBook__Hold` (Promoted Live):** `251` trades (`85.1%` of M39), **`98.01%` Full WR (`246W:5L`) / `100.00%` OOS WR (`37W:0L`)**, `99.00` OOS PF, `21G:4R`, **`$182.25` `$50`-cap Bot 6 W35 wealth**, `$216.81` 30d MC median, **`0.00%` ruin**. Adding `R66_DeepBookSupport` (`Top2 >= $25`, `OBI >= 0.42`, `Spd <= 2c`) pushed WR past `98%` and eliminated thin-book exit slippage risk by using **Pure Hold**.
   - **Top Non-`M39` Challengers (`0.00%` Ruin -> `/paper/` & `/paper1/`):** **`M49__R55_VR__Hold`** (`96.97%` WR, `23G:3R`, `$51.22` Bot 6 W35) and **`M38__R55_VR_Basis__Hold`** (`95.90%` WR, `20G:5R`, `$122.65` Bot 6 W35). Incumbent `M08_ER20_R46P50` dropped to `87.95%` OOS WR (`21.83%` NB10 Bot 6 ruin).
6. **Live Blind-Spot Forensic Observation (`2027-01-02` `btc-updown-5m-1798843800` · Candidate Next-Run Hypothesis):**
   - **Trap Pattern:** Chainlink spot hovered near/just below strike (`K=$47,519.24`, `Down` priced `0.92 -> 0.96`), **while 60s TWAP was still `+$7.71` to `+$9.84` above `K`** and **Binance spot traded `+$22` to `+$102.7` above Chainlink (`+$24 -> +$105` above `K`)** before Chainlink chased Binance up to settle `Up` (`finalPrice=$47,517.94 > priceToBeat=$47,510.63`).
   - **How Each Model Reacted:** `Paper` (`M49` TWAP blend) and `Paper 1` (`M38 + R65_Basis >= $15` guard) skipped the window completely (`0` attempts). `Paper 2` (`M39 + R55_VR + R62`, no `R66`/`R65`) chased retry `@ 0.960` at `t+257.4s` and settled `-$8.79` (`1L_MidStop` triggered; `bn` spiked in last `<20s` after `TRAILING_PROB_MIN_REM_SEC=20.0` locked out exits). `Live` (`M39 + R66_DeepBook + Hold`) fired at `t+253.5s` (`@ 0.920`, missed via CLOB `FAK` `no orders found to match` timing luck), then **`R66 DeepBook` blocked the `257s` retry** (`$394–$949` Down ask walls collapsed `obi_top3` to `0.09–0.15 < 0.42`).
   - **Action Trigger for Future Kaggle Notebook 11+:** If `Live` (`M39 + R66_DeepBook`) takes a real loss on this same **`Binance - Chainlink >= $15` divergence / TWAP-lag** setup, benchmark layering **`R65_BasisDivergenceBlock` onto `M39 + R55 + VR + R66_DeepBook`** (`M39__R55_VR_DeepBook_Basis__Hold`) against `M39 + R66_DeepBook` alone (checking WR gain vs trade-count reduction).

---

## 2. Six-Bot Proportional Capital & Withdrawal Framework

All proportional split bots rescale `Active = % of Total` (floored at `$1.00`, capped at `active_cap_usd` `$25` / `$50`) on every sweep and `00:00 IST` rollover (`roll_fraction = 0.985` in live/paper Bot 6 cells + `4`-win `+40%` ratchet sweep):

| Bot ID | Architecture | Active / Vault Split | Win / Sweep Rule | Loss Guard | Current Role in Fleet (`$20` Live + `$20` Shadows) |
|---|---|---:|---|---|---|
| **Bot 1 · Baseline** | `C11 + C08` Kelly | `~10.5%` / `0%` Vault | Smooth EMA scaling | `C08` `0.5x` EMA, `NoStop` | Retired from Live after 3-cell dismantle (`2027-01-01`) |
| **Bot 2 · `50/50` Loop** | `8w` Sprint Loop | `50%` / `50%` | Rolls to `2.0x` (`8w`) | `1L_MidStop` | Retired (`9.94%–17.95%` ruin) |
| **Bot 3 · `25/75` Loop** | `8w` Sprint Loop | `25%` / `75%` | Rolls to `2.0x` (`8w`) | `1L_MidStop` | Intermediate benchmarked variant |
| **Bot 4 · `20/80` Ratchet** | `4w` Ratchet | `20%` / `80%` | Sweeps every **`4` wins (`+40%`)** | **`1L_MidStop`** | Benchmarked backup (`0.00–0.01%` ruin, `$94.31` on M39+R66) |
| **Bot 5 · `30%+C08`** | Half-Kelly | `30%` / `0%` Vault | Smooth Kelly + `C08` | `1L_MidStop` / `2L` | Benchmarked in Notebook 08 (`$209.95` 30d MC) |
| **Bot 6 · `33/67` Ratchet** | `4w` Ratchet | `33.3%` / `66.7%` | Sweeps every **`4` wins (`+40%`)** | **`1L_MidStop`** | Deployed across **all 4 runners**: **`live`** (`$20`/`$50` cap, `M39+R66`), **`paper`** (`$20`/`$50` cap, `M49`), **`paper1`** (`$20`/`$50` cap, `M38+R65`), & **`paper2`** (`$20`/`$25` cap, `M39+R62`) |

- **Daily Profit Skim (`W35`):** At `00:00 IST`, withdraws `35%` of positive IST-day profit whenever `equity >= floor` (`$20.00` in Live Bot 6), keeping `65%` compounding; sub-`$2.00` skims accrue cleanly until Bridge minimum `$2.00` is met.

---

## 3. Research Universe (`polybot/research/`)

Implemented across `models.py`, `rules.py`, `compounding.py`, `compatibility.py`, `composer.py`:

### A. Models (`M01–M52`)
- **`M01–M15` (Brownian & Core Anchors):** `M01_B0` .. `M07_E35_Z13`, **`M08_087_095`** (`220–285s`, `0.87–0.95`, `edge>=2.5%`, `z>=1.3`), `M09_088_094`, `M10_Z16`, `M11..M15`.
- **`M16–M36` (Microstructure / ML / Tight Late-Window):** `M16_StudentT`, `M17_ParkinsonRange`, `M18_OUMeanRev`, `M19_MomentumDrift`, `M20_OrderbookMicroprice`, `M21_OnlineLogistic`, `M22_BetaBinomial`, `M23_KalmanBasisLead`, `M24_HawkesOrderflow`, `M25_RegimeMixture`, `M26_ChangepointVol`, `M27_CornishFisher`, `M28_TWAPBridgeVol`, `M29_NetUtilitySpread`, `M30_StackedMeta`, `M31` *(retired)*, `M32..M36` *(late-window variants; `M33`/`M36` retired)*.
- **`M37–M46` (High-WR & Volume Upgrade Models, Notebook 09):** `M37_TwapLockLate88`, `M38_StrictConsensus88` (`min(P_cl, P_kf)`, `[0.88, 0.95]`, `z>=1.40`), **`M39_HighConv90_96`** (`220–285s`, `[0.90, 0.96]`, `edge>=2.0%`, `z>=1.50`), `M40_UltraSafe91_97`, `M41_ChanVolBridge87`, `M42_StudentT_Cons88`, `M43_WideVolTrend86`, `M44_DualTwapAnchor87`, `M45_MicroBook88`, `M46_M08_Refined88`.
- **`M47–M52` (Ultra-WR `>= 98.5%` & Dynamic Profit Models, Notebook 10):** `M47_TrueTwapBridge90` (partial `[240s, t]` TWAP + changepoint vol + Kalman lead), `M48_ChangepointTwap90` (Student-t `nu=5` + worst-case vol), **`M49_DualBandAlphaKelly`** (`[0.90, 0.965]` early -> unlocks `[0.875, 0.965]` when `[240s, t]` TWAP/ER/VR/vel lock), `M50_ConsensusMicro90`, `M51_LockedTwapVault91` (`248–285s` locked TWAP), `M52_DynamicStackHighWR` (causal online ensemble).

### B. Rules (`R01–R68`) & Compounding (`C01–C11`)
- **Core Confirmations (`R01–R54`):** `R01_End245`, `R04_Floor087`, `R07_TwapLead`, `R11_SprdDepth`, `R18_KamaEfficiency` (`ER_120s >= 0.20`), `R22_ZScoreOverextCap`, `R31_OFIAlignment`, `R46_TrailingProbStop`, `R48_ConfidenceTierMultiplier`, `R50_RollingWinRateThrottle`, `R54_PersistedBidStop`.
- **High-WR / Anti-Chop / TWAP Rules (`R55–R62`, Notebook 09):**
  - **`R55_AdaptiveER_TwapLock`:** Requires `ER_120s >= 0.20` early, OR unlocks (`ER >= 0.13`) when `t >= 255s`, `twap_locked_alpha >= 0.25`, and `twap_partial_lead_usd >= $10`.
  - **`R56_VarianceRatioTrend`:** Blocks mean-reverting chop (`variance_ratio_q4 >= 0.98`).
  - `R57_SidePersistence15s`, `R58_JumpCooldown20s`, `R59_DualSpotTwapAgree`, `R60_BookImbalanceAlign` *(`obi_top3` repaired)*, `R61_TwapLeadStrength`.
  - **`R62_TwapGuardedR46Exit`:** Keeps catastrophic `R46 P<=0.50 (1.5s)` exit early, but suppresses false-alarm exits once `[240s, t]` settlement TWAP is strongly locked (`twap_locked_alpha >= 0.20` and `twap_z >= 0.40`).
- **Ultra-WR Anti-Loss Rules (`R63–R68`, Notebook 10):** `R63_MomentumDecayBlock` (blocks collapsing vel/ROC/OFI), `R64_VolExpansionBlock`, `R65_BasisDivergenceBlock` (blocks near-strike `bn_spot` divergence), `R66_DeepBookSupport` (`top2_ask_usd >= $25`, `obi_top3 >= 0.42`), `R67_AntiWhipsawShield`, `R68_TwapVelocityGuardExit` (`R62` + fast pre-240s collapse rescue).
- **Compounding (`C01–C11`):** `C04_Vault`, `C07_InverseRiskBudget`, `C11_RegimeFilteredKelly`, plus overlays `C08_EquityEMAOverlay`, `C10_DailyRiskCapOverlay`.

---

## 4. Kaggle Workflow (`kaggle/notebooks/`)

- **Secrets:** `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `S3_ARCHIVE_BUCKET` (`alphora-polymarket-btc-archive`), `AWS_REGION` (`eu-west-1`) with Internet On + attached `polymarket-btc-5m-parquet-v6` & refreshed `polybot` repo (`RUN_MODE="weekend_incremental"` streams new S3 `.tar.gz` windows using parallel ETL transfers + multi-core precompute + `1,200`-window chunked streaming `< 3 GB` RAM).
- **Notebooks:**
  - `05_unified_research_pipeline.ipynb` — Weekly discovery & 10k-path MC (`unified_runner.py`).
  - `06_paper_vs_challengers_benchmark.ipynb` — Tournament head-to-head.
  - `07_live_paper_exit_and_er_ablation.ipynb` — Exits & Kaufman `ER_120s` sweep (`exit_and_er_benchmark.py`).
  - `08_six_bots_withdrawal_benchmark.ipynb` — All 6 Bots × loss guards × caps × W35/W50/Ladder (`six_bots_withdrawal_benchmark.py`).
  - `09_high_wr_volume_upgrade.ipynb` — `M08` loss forensics + `M37–M46 × R55–R62` inside Bot 6 & Bot 4 (`high_wr_upgrade_benchmark.py`).
  - `10_ultra_wr_fast_benchmark.ipynb` — `M08` + `M39` loss forensics, `M47–M52 × R63–R68` (`>= 98.5%` WR target vs `/paper2/` `M39`), Bot 6/4/6H (`$20` seed, `$25/$50` caps), fast parallel ETL & `< 3 GB` chunked streaming (`ultra_wr_benchmark.py`).
- **Pull Lightweight Results Locally (`--light` default):**
  ```bash
  python scripts/fetch_kaggle_results.py --run-id <export_run_id>
  ```
