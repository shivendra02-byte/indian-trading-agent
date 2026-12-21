# NIFTY option buying v2: 5-minute VWAP pullback (shadow)

Status: approved and built 21 Dec 2026 (shadow)
Book: `instruments.nifty_options` (retired 7 Dec 2026). This spec revives it as **shadow only**.
Code: `backend/signals/nifty_options.py`, `backend/options/premium_recorder.py`, `backend/backtest/engine.py` (`run_nifty_options`, `_add_premium_results`), `backend/marketdata/jobs.py`.

---

## 0. Decision needed before any code

The book was retired on 7 Dec 2026 because option buyers pay the volatility premium that the spread book collects. Nothing has disproved that since. This spec brings the book back only to answer one question: **does this setup earn positive premium R after costs, on real recorded premiums?** It stays shadow (in `global.shadow_strategies`, with no AI review and no Telegram) until section 8 says otherwise. The live books chosen on 21 Dec 2026 stay unchanged.

- [x] Approved 21 Dec 2026: `nifty_options` revived as shadow (`enabled: true`, kept in `shadow_strategies`).

---

## 1. What changes, in one table

| Area | Today (retired book) | v2 |
|---|---|---|
| Setups | `opt_vwap_ema`, `opt_orb`, `opt_supertrend` | New `opt_vwap_pullback`. Drop `opt_orb` (ORB retired 14 Dec). Keep the other two as comparison. |
| VWAP | Time-weighted average of the index (`twap`) | Real session VWAP from **NIFTY current-month futures**. TWAP stays as the fallback and for history. |
| Volume | None | Futures bar volume ÷ the **same-time-of-day** median of the last 20 sessions |
| Trend filter | 15m close vs EMA21 | 15m EMA20 > EMA50, EMA20 rising, price on the right side of VWAP |
| Expiry | Nearest | Nearest with **≥ 2 trading days left**, otherwise the next weekly |
| Strike | ATM | ATM. One strike ITM as a test variant. |
| Risk unit | Index points × assumed delta 0.5 | Estimated premium loss at the index stop (section 4), plus a hard premium stop |
| Time stop | None | Variant: exit if +0.5R isn't reached within N bars |
| Partial exit | None | 50% at +1R only when size ≥ 2 lots. Otherwise breakeven at 1R and trail. |
| Costs | Not modelled ("index R") | Full option round-trip costs + slippage in premium R |
| Day limits | 2 signals per setup per day | Per setup: 2 trades/day, stop after 2 losses, −2R daily stop, one open position |

---

## 2. Data

### 2.1 NIFTY futures 5-minute bars (new)
- In `marketdata/jobs.py`, next to the existing `NIFTY 5m` sync entry, add the **active NIFTY future** (from `instruments.py`, which already rolls at ≤ 3 trading days to expiry) on `5minute`, lookback 20.
- Add it to `premium_recorder.record_day()` too, so each day's futures 5-minute bars are stored with the option bars. Expired futures' intraday history can't be downloaded later, so this is the only way to build history for the VWAP and volume rules.
- Store the contract token per bar day so that VWAP never mixes two contracts within a session.

### 2.2 What history each variant can use
| Variant | Needs futures volume? | Backtest history |
|---|---|---|
| A, B (section 6) | No | ~24 months of index 5-minute bars, index R; premium R from 4 Dec 2026 on |
| C, D | Yes | Only days with stored futures bars: the current contracts' life plus everything recorded from now on |

The backtest summary must show how many trades each variant had **with real premiums**. A variant with fewer than 30 premium-priced trades on 15 separate days (the existing `MIN_SAMPLE` / `MIN_DAYS` evidence rule) is reported as "not enough evidence", whatever its index R.

---

## 3. Setup `opt_vwap_pullback` (5-minute signal, 15-minute regime)

All values go in config; the numbers below are starting values, not tuned ones.

### 3.1 Regime (completed 15-minute bars only)
- **Bull:** EMA20 > EMA50, EMA20 rising (EMA20 now > EMA20 three bars ago) and the last 5-minute close > session VWAP.
- **Bear:** the mirror image.
- **Chop (no trade):** the 5-minute close crossed VWAP ≥ `chop_crosses` (4) times in the last 12 bars, **or** |EMA20 − EMA50| < `min_ema_gap_atr` (0.15) × 15-minute ATR14.

### 3.2 Swing points (deterministic)
A pivot low is a 5-minute bar whose low is lower than the lows of the `pivot_left` (2) bars before it and the `pivot_right` (2) bars after it. Pivot highs are the mirror. A pivot exists only once its right-hand bars have closed, so there is no lookahead. The "last higher low" is the most recent pivot low above the pivot low before it.

### 3.3 Long (buy CE)
1. The regime is bull.
2. **Pullback:** within the last `pullback_bars` (6) bars, some bar's low came within `touch_atr` (0.25) × ATR14(5m) of VWAP **or** of EMA20(5m).
3. **Structure held:** no 5-minute close below the last higher low during the pullback.
4. **Trigger:** this bar is bullish (close > open) and closes above the previous bar's high.
5. **Volume (variants C, D):** this bar's futures volume ≥ `vol_mult` (1.2) × the median futures volume of the same 5-minute slot over the last `vol_days` (20) sessions.
6. Signal-bar end between `first_signal` 09:30 and `last_signal` 14:15. No signal on RBI/Budget days, and none on expiry day after `expiry_day_cutoff`.

### 3.4 Short (buy PE)
The exact mirror: bear regime, pullback to VWAP or EMA20 from below, no close above the last lower high, a bearish bar closing below the previous bar's low, same volume rule.

### 3.5 Entry
Fill at the **next bar's open** on the option (premium), plus slippage (section 5). There is no limit order at the signal close in the backtest: a limit fill at the signal close isn't realistic for options and flatters results.

---

## 4. Stop, sizing and exits

### 4.1 Index stop (decides whether the trade is wrong)
- Long: below the pullback's lowest low − `stop_buffer_atr` (0.1) × ATR14(5m). Short: the mirror.
- Skip if the stop distance > `max_stop_atr` (1.5) × ATR14(5m), or < `min_stop_atr` (0.4) × ATR14(5m) (widen to the minimum in that case).

### 4.2 Premium risk (decides the size)
- `est_premium_risk` = |entry − stop| × delta at entry. Delta comes from `options/black76.py` using the option's last price as IV input; fall back to 0.5 only if that fails.
- **Hard premium stop:** exit if the premium falls `max_premium_loss_pct` (35%) below the fill, whichever stop comes first.
- **1R = the smaller of** `est_premium_risk` and the hard-stop distance, per unit.
- Size: lots = floor(risk budget ÷ (1R × lot size)), with the risk budget = `risk_pct` (0.5%) of capital in shadow. If that gives 0 lots, journal it as `skipped: size 0` (don't round up).

### 4.3 Exits, first one wins
| Event | Action |
|---|---|
| Index stop or hard premium stop | Exit all |
| Premium +1R | If lots ≥ 2: book 50%. In every case move the stop to breakeven + estimated round-trip costs. |
| After +1R | Trail on the index: 1.5 × ATR14(5m) behind the best close (same style as the futures books) |
| Premium +2R | Exit what's left (variant: keep trailing instead) |
| 5-minute close back through EMA20 against the trade, after +1R | Exit what's left |
| Time stop (variant) | If +0.5R isn't reached within `time_stop_bars` (6 = 30 min), exit |
| Bar ending 15:15 | Exit all, always. Options never go overnight; the futures-book rule of 9 Dec doesn't apply here. |

### 4.4 Day limits (per setup book)
One open position at a time · at most 2 trades a day · stop for the day after 2 losses in a row or at −2R realised.

---

## 5. Costs (applied to every premium-R result)

As built: the repo's existing option cost model (`instruments.option_spreads.research.costs`, used by
`spread_research.cost_points()`: 0.5 point slippage a side for NIFTY, ₹20 per order, STT on the sell
premium by date, exchange charges, GST, stamp, SEBI) prices every v2 trade. `pullback.slippage_points`
overrides the slippage (e.g. 1.0 as a variant). Report gross premium R, cost R and net premium R side by side.

---

## 6. Backtest grid (Rule Backtest, segment `nifty_options_proxy` revived)

| Variant | Entry rule | Volume | 15m regime |
|---|---|---|---|
| A | VWAP pullback + price trigger | off | EMA20/50 |
| B | EMA20 pullback + price trigger | off | EMA20/50 |
| C | VWAP pullback + price trigger | on | off (VWAP side only) |
| D | VWAP pullback + price trigger | on | EMA20/50 |

Each variant runs **with and without the time stop**, giving 8 books. The existing `opt_vwap_ema` and `opt_supertrend` stay as reference rows.

Report per book: trades · separate days · win % · avg index R · **avg net premium R** · profit factor (net) · max drawdown (R) · longest losing streak · trades per month. Then split each book by:
- CE vs PE
- days to expiry at entry: 2, 3–4, 5+
- entry time: before 11:00, 11:00–13:00, after 13:00
- NIFTY daily regime (`market_context.nifty_regime_on()`)
- India VIX tercile

Also report the share of trades where the index trade won but the option trade lost money. That number shows the theta and IV cost directly.

Out-of-sample: tune nothing on the last 3 months of index history. Premium-priced results are forward data and are never tuned on.

---

## 7. Journal, pages, post-mortem

- Journal segment `nifty_options`, `extra` adds: `setup_variant`, `vwap_source` (futures / twap), `vol_ratio`, `dte`, `delta_at_entry`, `iv_at_entry`, `premium_fill`, `premium_r_gross`, `cost_r`, `premium_r_net`, `exit_reason` (adds `premium_stop`, `time_stop`, `ema_exit`).
- `/nifty-options` page: one card per variant with the section 6 stats. The existing "Real option premiums" card adds a line for futures bars recorded.
- Weekly post-mortem: these books stay in the `shadow_strategies` book.
- Tests: extend `tests/test_nifty_options.py` (pivot rule with no lookahead, same-slot volume baseline, expiry ≥ 2 days, size-0 skip, partial only at ≥ 2 lots, 15:15 exit) and `tests/test_premium_recorder.py` (futures bars stored, no contract mixing on roll day).

---

## 8. Going live (later, separate approval)

Only a variant that meets **all** of these goes to the AI panel and Telegram, through a PR you approve, as with Auto-Tune:
1. ≥ 30 premium-priced trades on ≥ 15 separate days (existing evidence rule).
2. Avg net premium R > 0 and net profit factor ≥ 1.2.
3. Positive in both CE and PE, or the losing side switched off.
4. The live shadow record sits inside the backtest's range (`live_vs_backtest()`).

Until then it uses no AI reviews and sends no alerts.

---

## 9. Build order (one PR)

1. Futures 5-minute sync and recording (2.1). This starts building history straight away.
2. `opt_vwap_pullback`, pivots, regime, volume baseline (3).
3. Premium sizing, hard stop, exits, day limits (4).
4. Costs block (5).
5. Backtest grid and report (6).
6. Journal fields, page cards, tests (7).
7. Config: `enabled: true`, `setups: [opt_vwap_pullback, opt_vwap_ema, opt_supertrend]`, still in `shadow_strategies`. Update the retired note on `decision_engine.yaml` line 144 and the CLAUDE.md entry.
