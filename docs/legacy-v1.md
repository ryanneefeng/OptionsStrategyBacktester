# Legacy V1 results

These archived results use Yahoo Finance closes, modeled premiums and V1 per-share accounting. The V2 funded portfolios use a different universe, clock and unit of account. See [the original analysis](../ANALYSIS.md).

## Legacy V1 results (ranked by Sharpe)

| Rank | Strategy | Trades | Total PnL | Sharpe | Max Drawdown |
|---|---|---|---|---|---|
| 1 | Long Straddle | 475 | +2301.35 | 1.72 | -54.02 |
| 2 | Collar | 616 | +1080.90 | 1.28 | -293.42 |
| 3 | Long Call | 90 | +194.32 | 1.07 | -43.57 |
| 4 | Covered Call | 616 | +614.22 | 0.43 | -782.65 |
| 5 | Bull Call Spread | 90 | +35.15 | 0.33 | -62.74 |
| 6 | Long Strangle | 128 | +51.53 | 0.17 | -126.39 |
| 7 | Short Straddle | 86 | -307.36 | -0.52 | -463.57 |
| 8 | Cash-Secured Short Put | 613 | -539.49 | -0.76 | -592.72 |
| 9 | Calendar Spread | 544 | -140.02 | -0.82 | -181.94 |
| 10 | Long Put | 86 | -116.65 | -0.93 | -112.86 |
| 11 | Bear Put Spread | 86 | -112.87 | -1.00 | -120.01 |
| 12 | Iron Condor | 86 | -116.81 | -1.03 | -138.37 |



[Long straddle chart](../results/combined/Long_Straddle.png) · [Iron condor chart](../results/combined/Iron_Condor.png)

Run V1 in its original layout with the dependencies from `requirements.txt`. The interactive program fetches prices and can write to `results/`. Use a separate checkout to keep the archived charts intact.

```bash
cd src
python main.py
```
