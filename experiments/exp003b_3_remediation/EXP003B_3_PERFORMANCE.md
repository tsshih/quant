# EXP003B.3 — Controlled Single-Thread Performance & Scalability Benchmark

## 1. Benchmark Methodology & Environment

Each `(N, regime)` cell (`3` universe sizes × `5` data regimes = `15` cells) was measured in an **isolated fresh Python subprocess** with BLAS threads pinned to `1` (`OMP_NUM_THREADS=1`, `OPENBLAS_NUM_THREADS=1`, `MKL_NUM_THREADS=1`, `NUMEXPR_NUM_THREADS=1`, `VECLIB_MAXIMUM_THREADS=1`) so `ru_maxrss` Peak RSS and wall times are strictly uncontaminated.

| Environment Field | Value |
| --- | --- |
| OS | `Linux-6.18.33.2-microsoft-standard-WSL2-x86_64-with-glibc2.39` |
| CPU | `11th Gen Intel(R) Core(TM) i7-1185G7 @ 3.00GHz` (`8` logical cores, benchmark pinned to `1` thread) |
| Python | `3.12.3` |
| NumPy / Pandas | `2.5.5` / `3.1.2` |
| Seed / Lookback | `seed = 42`, `L = 60` sessions (`t_len = 80`) |
| Total Benchmark Time | `22.81s` across all `15` isolated subprocesses |
| Raw JSON | [performance_benchmark_results.json](file:///home/tsshih/mygits/quant/experiments/exp003b_3_remediation/performance_benchmark_results.json) |

Every cell measures **full numerical verification** (`verify_psd=True` via exact `eigvalsh` / `eigh` — never skipping correctness for speed): residualization, unshrunk rolling correlation + PSD repair, shrunk `EWMA_HL10` correlation + PSD check, `O(N^2)` NN-chain average-linkage clustering, and `ClusterLineageTracker.step()`.

---

## 2. Full 15-Cell Timing & Memory Table (`1` BLAS Thread)

| `N` | Regime | Elig / Excl | Resid (s) | Roll Corr (s) | Roll PSD (s) | EWMA Corr (s) | EWMA PSD (s) | Clust (s) | Track (s) | Total (s) | Py Alloc (MiB) | Peak RSS (MiB) | Roll `min_eig` (Raw -> Final) | EWMA `min_eig` (`λ`) |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |
| `200` | `CLEAN` | `200 / 0` | `0.0021` | `0.0004` | `0.0049` | `0.0011` | `0.0008` | `0.0196` | `0.0011` | `0.0300` | `2.28` | `107.39` | `-0.000 -> 0.000` | `0.7024` (`0.7024`) |
| `200` | `MISSING_5PCT` | `200 / 0` | `0.0129` | `0.0012` | `0.0054` | `0.0036` | `0.0013` | `0.0178` | `0.0010` | `0.0433` | `6.37` | `111.93` | `-0.265 -> 0.000` | `0.5900` (`0.7132`) |
| `200` | `MISSING_15PCT` | `184 / 16` | `0.0117` | `0.0014` | `0.0048` | `0.0027` | `0.0010` | `0.0165` | `0.0009` | `0.0390` | `5.46` | `110.80` | `-3.157 -> 0.000` | `0.5390` (`0.7520`) |
| `200` | `HETEROGENEOUS_LISTING` | `188 / 12` | `0.0115` | `0.0011` | `0.0041` | `0.0027` | `0.0007` | `0.0170` | `0.0013` | `0.0384` | `5.68` | `110.94` | `-0.198 -> 0.000` | `0.6942` (`0.7008`) |
| `200` | `TRI_SEGMENT_BREAKS` | `169 / 31` | `0.0114` | `0.0011` | `0.0031` | `0.0025` | `0.0006` | `0.0149` | `0.0012` | `0.0350` | `4.69` | `109.10` | `-0.249 -> 0.000` | `0.7065` (`0.7155`) |
| `1000` | `CLEAN` | `1000 / 0` | `0.0075` | `0.0067` | `0.2864` | `0.0197` | `0.0552` | `0.1259` | `0.0010` | `0.5027` | `42.63` | `174.18` | `-0.000 -> 0.000` | `0.9325` (`0.9325`) |
| `1000` | `MISSING_5PCT` | `1000 / 0` | `0.0166` | `0.0402` | `0.3308` | `0.0676` | `0.0614` | `0.1185` | `0.0011` | `0.6363` | `142.46` | `265.95` | `-1.090 -> 0.000` | `0.8411` (`0.9309`) |
| `1000` | `MISSING_15PCT` | `888 / 112` | `0.0169` | `0.0430` | `0.2342` | `0.0542` | `0.0447` | `0.1001` | `0.0002` | `0.4934` | `112.75` | `232.87` | `-5.100 -> 0.000` | `0.7723` (`0.9329`) |
| `1000` | `HETEROGENEOUS_LISTING` | `933 / 67` | `0.0190` | `0.0389` | `0.2539` | `0.0611` | `0.0451` | `0.1197` | `0.0011` | `0.5396` | `124.27` | `245.47` | `-0.501 -> 0.000` | `0.9264` (`0.9318`) |
| `1000` | `TRI_SEGMENT_BREAKS` | `842 / 158` | `0.0171` | `0.0298` | `0.1870` | `0.0481` | `0.0337` | `0.1014` | `0.0011` | `0.4189` | `101.56` | `220.94` | `-0.662 -> 0.000` | `0.9256` (`0.9320`) |
| `1800` | `CLEAN` | `1800 / 0` | `0.0118` | `0.0281` | `1.8244` | `0.0589` | `0.3814` | `0.3087` | `0.0012` | `2.6147` | `133.03` | `296.72` | `-0.000 -> 0.000` | `0.9305` (`0.9305`) |
| `1800` | `MISSING_5PCT` | `1800 / 0` | `0.0230` | `0.1393` | `1.9327` | `0.2267` | `0.3972` | `0.2876` | `0.0013` | `3.0087` | `455.54` | `598.87` | `-2.020 -> 0.000` | `0.7890` (`0.9294`) |
| `1800` | `MISSING_15PCT` | `1598 / 202` | `0.0202` | `0.1066` | `1.2607` | `0.1850` | `0.2561` | `0.2332` | `0.0002` | `2.0635` | `359.78` | `507.46` | **`-8.937 -> 0.000`** | **`0.6390`** (`0.9278`) |
| `1800` | `HETEROGENEOUS_LISTING` | `1695 / 105` | `0.0218` | `0.1114` | `1.4497` | `0.2030` | `0.2910` | `0.2590` | `0.0011` | `2.3392` | `404.36` | `557.01` | `-0.727 -> 0.000` | `0.9211` (`0.9299`) |
| `1800` | `TRI_SEGMENT_BREAKS` | `1515 / 285` | `0.0184` | `0.0856` | `1.0075` | `0.1451` | `0.2023` | `0.2246` | `0.0012` | `1.6866` | `323.71` | `467.71` | `-0.869 -> 0.000` | `0.9185` (`0.9297`) |

---

## 3. Key Bottleneck & Correctness Observations

1. **Exact PSD repair is mandatory for pairwise-masked unshrunk matrices**: At `N = 1,800` with `15%` missing data, raw pairwise correlation hits `min_raw_eig = -8.937453`. Spectral `eigh` projection restores `min_final_eig = 0.0` cleanly on **15/15** cells.
2. **Shrunk `EWMA_HL10` avoids `eigh` repair altogether**: Across all 15 cells, analytical shrinkage kept `ewma_min_raw_eig >= +0.5390`, so `ewma_was_psd_repaired = False` everywhere — cutting PSD cost by **~5×** (`0.38s` vs `1.82s` at `N=1,800`).
3. **Runtime bottleneck breakdown at `N = 1,800` (`MISSING_5PCT`, `3.01s` total)**:
   - `rolling_psd` (`eigh` repair): `64.2%` (`1.93s`)
   - `ewma_psd` (`eigvalsh` check): `13.2%` (`0.40s`)
   - `clustering` (`O(N^2)` NN-chain): `9.6%` (`0.29s`)
   - `ewma_corr` + `rolling_corr`: `12.2%` (`0.37s`)
   - `residualization` + `tracking`: `0.8%` (`0.02s`)
4. **Memory ceiling**: `Peak RSS = 598.9 MiB` (`N=1,800, MISSING_5PCT`, pairwise-masked intermediate BLAS buffers). Easily runs on a standard workstation with 8+ GiB RAM.
5. **7-Year Backtest Projection (`2019–2025`, `C1 ≈ 1,785` stocks, single core)**:
   - Monthly (`84` snapshots): `~3.5 min` (running *both* estimators with full PSD verification)
   - Weekly (`365` snapshots): `~15 min` single-threaded (or `~4 min` running shrunk `EWMA` alone / across 4 cores).
