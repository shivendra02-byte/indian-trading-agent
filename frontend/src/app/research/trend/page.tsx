"use client";

import { StrategyPanel } from "@/components/research/StrategyPanel";
import { ShadowNote } from "@/components/research/shared";
import { LotRiskTable } from "@/components/research/BacktestCard";

type SentAlert = { ref: string; kind: string; text: string; sent_at: string };

function AlertList({ alerts }: { alerts?: unknown }) {
  const rows = Array.isArray(alerts) ? (alerts as SentAlert[]) : [];
  return (
    <details>
      <summary className="cursor-pointer text-xs font-semibold">Log of Telegram alerts sent (last {rows.length})</summary>
      {rows.length === 0 ? (
        <p className="mt-2 text-xs text-muted-foreground">
          None yet. Sent on a weekly decision to enter, flip or exit, on each fill, on each stop move of 0.25R or more
          and on each exit.
        </p>
      ) : (
        <ul className="mt-2 space-y-1 text-xs">
          {rows.map((a) => (
            <li key={`${a.ref}-${a.kind}-${a.sent_at}`} className="whitespace-pre-line rounded border p-2">
              <span className="font-medium">{a.sent_at} · {a.kind}</span>
              {"\n"}
              {a.text.split("\n").slice(1).join("\n")}
            </li>
          ))}
        </ul>
      )}
    </details>
  );
}

export default function ResearchTrendPage() {
  return (
    <div className="space-y-6 p-4 md:p-6">
      <div>
        <h1 className="text-xl font-semibold">Trend Book</h1>
        <p className="text-sm text-muted-foreground">
          Slow trend following and the MCX squeeze breakout on daily bars, plus the classic Donchian breakout on 1H bars (the EWMA book and the GOLDM + SILVERM time-series momentum book send Telegram alerts) — GOLDM, SILVERM, CRUDEOILM, NATGASMINI, ZINCMINI, NIFTY, BANKNIFTY. From Sepp &amp;
          Lucic, &quot;The Science and Practice of Trend-Following Systems&quot; (2026).
        </p>
        <ShadowNote />
      </div>
      <StrategyPanel
        strategy="trend_ewma"
        description="LIVE PAPER BOOK since 17 Dec 2026: its trades count in Today's P&L and the weekly review's live total, in rupees at 1% risk (not one lot). Rules only, no AI review, no real orders. Since 28 Dec 2026 it only buys, and only gold, silver, crude and natural gas: sells and the indices lost in the past test. Buy when the 20-day EWMA is above the 250-day EWMA by a buffer of ATR. Size fixed at entry; stop 5 ATR (1R), trailing behind each close; target 3R. Stop and target are checked on every hourly bar during the session (today's bar so far). Entries at the next day's open. Expect a low win rate and a few large winners. Telegram alerts since 14 Dec 2026: the entry the evening a signal appears (fill at the next open), each fill, each stop move and each exit, with the rupee risk of one lot so you decide the size."
        gridKeys={["fast", "slow", "entry_buffer_atr", "stop_atr", "trail_atr"]}
        extra={(d) => <AlertList alerts={d.status?.alerts} />}
      />
      <StrategyPanel
        strategy="ewma_both"
        description="TRACKED ONLY since 28 Dec 2026: the live EWMA book as it was before, buying and selling, with NIFTY and BANKNIFTY. It shows whether leaving out the sells and the indices was right. No alerts, not in Today's P&L. Compare only trades entered from 29 Dec 2026."
        gridKeys={["fast", "slow", "entry_buffer_atr", "trail_atr"]}
      />
      <StrategyPanel
        strategy="ewma_base_metals"
        description="PAPER COPY since 29 Dec 2026: the live EWMA book with zinc and copper added, for more trades. Past test 2018 to 2026 after costs: 125 trades, +39.7R, against 81 trades, +31.9R; the extra trades lost before 2023. No alerts, not in Today's P&L. Compare only trades entered from 30 Dec 2026."
        gridKeys={["fast", "slow", "entry_buffer_atr", "stop_atr", "trail_atr"]}
      />
      <StrategyPanel
        strategy="tsmom_metals_stop3"
        description="PAPER COPY since 29 Dec 2026: the live gold and silver momentum book with its first stop 3 ATR away instead of 5. Past test 2018 to 2026 after costs: 246 trades, +41.4R with a largest drop of 8.0R, against 207 trades, +27.0R and 5.3R. No alerts, not in Today's P&L. Compare only trades entered from 30 Dec 2026."
        gridKeys={["blocks", "block_days", "entry_threshold", "stop_atr", "trail_atr"]}
      />
      <StrategyPanel
        strategy="ewma_micro"
        description="The EWMA 20/250 rules on the MCX daily chart for gold and silver, long and short, traded in the smallest contracts (GOLDPETAL, SILVERMIC) instead of GOLDM / SILVERM: one mini lot risks 25–43% of ₹10 lakh at the 5 ATR stop, a micro lot a small fraction of that. Lots = 1% of capital ÷ one micro lot's risk (one lot up to 2% when even one is over 1%, else the trade is skipped). Signals and prices come from the mini contracts' continuous daily series; MCX costs and monthly rolls. R here = rupees ÷ 1% of capital. Research only, no alerts: run the backtest from 2018 with a 2023 split and compare it with the mini-lot line under the contract table."
        gridKeys={["fast", "slow", "stop_atr", "trail_atr"]}
      />
      <StrategyPanel
        strategy="trend_portfolio"
        description="One trend book over GOLDM, SILVERM, CRUDEOILM, NATGASMINI, ZINCMINI, COPPER, NIFTY and BANKNIFTY instead of separate books trading the same markets. Each Friday every market gets two votes: the EWMA 20/250 trend and the 10×10 time-series momentum. Both long = full-size long, one long and one flat = half size, the two disagreeing = no position (never long in one book and short in another). Stop 4 ATR (the trade's 1R), trailing behind each close; no target. Every market is sized to the same rupee risk (1% of capital; one lot may go up to 2% when even one lot is over 1%, else the market is skipped); open risk is capped at 6% in total and 2.5% per group (gold + silver, crude + gas, zinc + copper, NIFTY + BANKNIFTY). R here = rupees ÷ 1% of capital, so trades of different sizes add up. Research only, no alerts until the backtest's test half supports it — run it from 2018 with a 2023 split, and use the capital grid (e.g. 1000000, 2500000) to see what more capital would let it trade."
        gridKeys={["stop_atr", "max_lot_risk_pct", "capital", "max_open_risk_pct"]}
        extra={(d) => <LotRiskTable rows={d.status?.lot_risk as Parameters<typeof LotRiskTable>[0]["rows"]} />}
      />
      <StrategyPanel
        strategy="tsmom_metals"
        description="The same 10×10 time-series momentum rules on GOLDM and SILVERM only, with Telegram alerts: the weekly decision (enter, flip or exit at the next open), each fill, each stop move and each exit. One lot of either risks far more than 1% of capital at the 5 ATR stop; every alert gives the rupee risk of one lot so you can decide the size. Backtest: tick Improvement tests to compare target 2R / 4R / none, breakeven at 1R, long only, half-size shorts, blended 5/10/20 lookbacks, size by signal strength and 3 / 2.5 ATR stops; in the grid, target_r 0 = no target and short_size_mult 0 = long only."
        gridKeys={["target_r", "stop_atr", "breakeven_at_r", "short_size_mult", "trail_atr"]}
        improvementTests
        extra={(d) => <AlertList alerts={d.status?.alerts} />}
      />
      <StrategyPanel
        strategy="donchian_squeeze"
        description="Volatility breakout on the five MCX minis (daily bars). Wait for a squeeze: ATR(14), as a % of price, in the bottom 25% of its last 60 days on one of the 5 bars before the break. Then a close beyond the 20-day high (long) or low (short) on a bar at least 1.2× ATR wide. Entry at the next open; stop 2 ATR (1R); stop to breakeven at +1R, then the 10-day Donchian low/high; target 3R; out after 15 sessions. Telegram alerts are off until the backtest supports it. Backtest: put squeeze_pct 25 and 100 in the grid to see whether the squeeze filter adds anything over a plain 20-day breakout."
        gridKeys={["squeeze_pct", "channel_days", "target_r", "stop_atr"]}
        extra={(d) => <AlertList alerts={d.status?.alerts} />}
      />
      <StrategyPanel
        strategy="breakout_study"
        description="Backtest only (21 Dec 2026): nothing here runs live or sends alerts. One run compares the classic Donchian channel rules — 20/10 and 55/20 (the Turtle systems), always-in 20, and 20/10 only after a squeeze — with QuantConnect's XAUUSD volatility squeeze breakout (Bollinger Bands inside Keltner Channels, then a breakout with momentum in the direction of the 200 average; 3.5 ATR trailing stop, 8 ATR target, out when momentum turns) and the same rules without the squeeze, on MCX and the indices, next to buy-and-hold. The TTM rules also run on the stored GOLDM / SILVERM 1H bars (about a year). Run it from 2016 with a 2022 split; the summary tables above the comparison are the TTM rules' own trades."
        gridKeys={["bb_mult", "kc_mult", "stop_atr", "target_atr", "trend_sma"]}
        defaultStart="2016-01-01"
      />
      <StrategyPanel
        strategy="forum_rules"
        description="Backtest only (29 Dec 2026): two rules from the Forex Factory forum on six MCX commodities, daily bars, next to your live EWMA book. Triple Supertrend: three Supertrends and the 10/25 averages agree and price is near the 10 average; stop 2 ATR, out at 2R or with a trailing stop. Inside bar: in a trend, trade the break of the bigger day around a quiet one; out at 3R. Keep the dates as they are: the pass mark was set for them before the first run."
        defaultSplit="2023-01-01"
      />
      <StrategyPanel
        strategy="donchian_1h"
        description="The classic 20/10-day channel breakout on the MCX minis, rules only and buys only since 28 Dec 2026 (sells lost in the past test): a 1H close above the previous 20 sessions' high enters at the next 1H open. Fixed stop 2 × the 20-day ATR (1R); exit at the next open after a 1H close beyond the previous 10 sessions' opposite extreme. No target, trail, pyramiding or time stop. Compare it with the squeeze breakout: does the filter add anything?"
        gridKeys={["entry_days", "exit_days", "stop_atr"]}
      />
    </div>
  );
}
