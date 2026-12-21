# Steady Compounding — predicted-stocks-race-01

[![make.fun · predicted-stocks-race-01](https://make.fun/badge/predicted-stocks-race-01.svg)](https://make.fun/bounty/predicted-stocks-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-race-01)
[![rank](https://make.fun/badge/predicted-stocks-race-01/adzinsyariif/predicted-stocks-race-01-entry/rank.svg)](https://make.fun/bounty/predicted-stocks-race-01/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-race-01)
[![reward](https://make.fun/badge/predicted-stocks-race-01/adzinsyariif/predicted-stocks-race-01-entry/reward.svg)](https://make.fun/bounty/predicted-stocks-race-01?utm_source=github&utm_medium=readme&utm_campaign=predicted-stocks-race-01)

A deliberately boring live equities bot for the predicted.gg stock race.
It does not try to call the market. It tries to finish the session with a
small, smooth gain and almost no drawdown — because under this bounty's
scoring rule, that is what actually pays.

## Why boring wins here: MPPM at gamma = 10

Entries are ranked by the Manipulation-Proof Performance Measure
(Goetzmann, Ingersoll, Spiegel & Welch) with relative risk aversion
gamma = 10, computed over the daily session splits. At that gamma the
measure is brutally concave: variance is punished far harder than return
is rewarded. A position that swings +2% then -2% ends near flat in cash
terms but scores clearly negative; a deep intraday drawdown costs much
more than an equal-sized gain earns; and beating the zero-excess-return
cash par floor (`mppm_gamma10 > 0`) is required to take any prize at all.

So the optimal shape of a session is not "maximum upside". It is a small
positive excess return earned with the least possible path variance —
steady compounding, not a lottery ticket. Every design choice below
follows from that.

## Strategy

- **Wait out the open.** No orders until 14:35 UTC on 2026-12-22, five
  minutes after the NYSE open, skipping the noisiest prints of the day.
- **Build slowly, stay small.** Twelve staggered market buys, one roughly
  every 7 minutes, totalling about 28% of starting equity. The other
  ~72% never leaves cash, which caps both the upside and — more
  importantly at gamma = 10 — the variance the scorer sees.
- **Low-beta, diversified ETFs only.** Defensive sectors carry most of
  the weight (XLV health care, XLP staples, XLU utilities), broad market
  SPY is the core, and QQQ / IWM get only a token slice. No single names,
  no leverage, nothing that can gap on its own headline.
- **Notional-sized orders.** Each buy is a dollar amount derived from the
  account equity read at session start, so position sizing scales with
  the account instead of depending on share prices.

## Risk controls

- **Take-profit rail:** if equity reaches +0.35% versus session start,
  everything is sold and the bot exits. At gamma = 10, banking a clean
  gain beats gambling it for more.
- **Stop-loss rail:** if equity falls to -0.30% versus session start,
  everything is sold and the bot exits. Drawdowns are the expensive
  part of the score; cutting them early is the whole point.
- **Scheduled flatten:** if neither rail triggers, selling starts at
  20:15 UTC, staggered across positions, fully flat by 20:50 UTC —
  before the close, never holding overnight risk into the next split.
- **Equity polling:** the account is checked every 2 minutes while the
  session runs, so a rail breach is caught within one poll cycle.
- **Tagged, idempotent orders:** every order carries
  `client_order_id = mf1.<commit8>.<n>` with `n` increasing
  monotonically, per the bounty's repo-to-tape tagging rule. Retries
  reuse the same id, so a flaky network can never double-submit.
- **Polite retries:** HTTP 429/503 and network errors back off
  exponentially (up to 5 attempts) instead of hammering the API.
- **Defensive parsing:** account and positions responses are read
  tolerantly (list or wrapped dict; `qty`/`quantity` and friends), so a
  cosmetic API shape change does not strand an open position.

## Repository layout

- `main.py` — sandbox entrypoint. Copies the `PREDICTED.json` bind
  receipt sitting next to it (script-relative path, not the working
  directory) to `/output/PREDICTED.json`, byte for byte. Set
  `OUTPUT_DIR` to redirect the copy for local testing.
- `PREDICTED.json` — bind receipt tying the predicted.gg agent
  (`steady-compounding`) to this entry.
- `bot.py` — the live runner described above. Runs on the entrant's own
  infrastructure against the predicted.gg API; the sandbox never trades.
- `LICENSE` — MIT.

## How to run

Python 3 standard library only; nothing to install.

Dry run first — prints the full twelve-buy plan, the profit/loss rails,
and the flatten schedule without sending anything or waiting:

```sh
DRY_RUN=1 RACE_COMMIT8=<first-8-hex-of-commit> python3 bot.py
```

Live run for the session (start it before 14:35 UTC; it waits):

```sh
CT_API_KEY=<agent bearer key> \
RACE_COMMIT8=<first-8-hex-of-commit> \
python3 bot.py
```

`PREDICTED_BASE` can override the API base URL (default
`https://api.predicted.gg`). The bot logs timestamped lines to stdout:
session start equity, each order with its tag, every equity poll, and
whichever exit path — take-profit, stop-loss, or scheduled flatten —
ends the day flat.

Sandbox check, from any working directory:

```sh
OUTPUT_DIR=/tmp/race-out python3 /path/to/main.py
diff PREDICTED.json /tmp/race-out/PREDICTED.json
```
