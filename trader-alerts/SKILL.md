---
name: trader-alerts
description: >-
  Price Alerts. Rings when a price target, a stop or the opening bell hits:
  above / below / stop rules, percent moves from the previous close, and the
  NYSE opening bell, each ringing once so you are not spammed. Knows NYSE
  hours with the 2026 and 2027 holidays and 1:00 p.m. early closes, fetches
  free delayed quotes (Yahoo chart JSON, Stooq CSV) one ticker at a time, and
  writes trader/prices.json for the other skills. Use when the user says
  "alert me when", "tell me if AAPL hits", "set a stop", "price target",
  "watch my stocks", "is the market open", "when does the market open",
  "get me prices", or to refresh prices before sizing, risk or tax.
argument-hint: "[ticker] [price]"
---

# trader-alerts

Price Alerts watches the numbers so the user does not have to. An alert is
information, never an order: when a stop rings, nothing is sold. If the user
wants to act, the normal path runs (size, risk, their yes).

`${CLAUDE_SKILL_DIR}` below is this skill's folder (where this SKILL.md lives).

```bash
python3 "${CLAUDE_SKILL_DIR}/alerts.py" clock                         # NYSE open or closed, next open
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote AAPL KO --write         # -> trader/prices.json
python3 "${CLAUDE_SKILL_DIR}/alerts.py" quote --holdings --write      # portfolio + targets tickers
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol AAPL --above 350
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol BAC --stop 50 --note "my stop"
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --symbol KO --pct 3
python3 "${CLAUDE_SKILL_DIR}/alerts.py" add --opening-bell
python3 "${CLAUDE_SKILL_DIR}/alerts.py" check                         # exit 0 = something rang
python3 "${CLAUDE_SKILL_DIR}/alerts.py" list
python3 "${CLAUDE_SKILL_DIR}/alerts.py" reset aapl-above-350
```

## What it reads and writes

| file | what |
| --- | --- |
| `trader/alerts.json` | the rules (`alerts.example.json` in this folder) |
| `trader/state/alerts.json` | which rules rang and when, so each rings once |
| `trader/prices.json` | the latest quotes, merged in, for trader-budget, trader-risk, trader-tax and trader-rebalance |

## Rule types

| type | rings when | rings again |
| --- | --- | --- |
| `above` | price at or above `price` | after `reset`, or on its own if `"rearm": true` and the price fell back |
| `below` / `stop` | price at or below `price` | same |
| `pct_move` | moved `pct` percent from the previous close (or `ref`), optional `direction` up or down | once per day at most |
| `opening_bell` | the NYSE is open | once per trading day |

## Quotes

- `yahoo` (default): `query1.finance.yahoo.com/v8/finance/chart/<TICKER>`, an
  unofficial free JSON endpoint, one request per ticker, half a second apart.
- `stooq`: `stooq.com/q/l/?s=aapl.us&f=sd2t2ohlcv&h&e=csv`, Stooq's free CSV.
  It answered 404 when this was written (2026-10-13); the parser stays for
  when it is back. Use `--source stooq` to try it.
- Free quotes are delayed. They are fine for alerts and for checking sizes,
  not for timing an order. The broker's price is the one that fills.
- If both are down, read prices from the broker connector (Alpaca
  `get_stock_snapshot`, IBKR `get_price_snapshot`) and write them into
  `trader/prices.json` as `{"as_of": "...", "prices": {"AAPL": 341.27}}`.

## Setups for a watchlist

```bash
python3 "${CLAUDE_SKILL_DIR}/signals.py" --symbols ALV.DE,AAPL,GC=F     # or --symbols-file, --json, --top 10, --gettex (links in euros)
python3 "${CLAUDE_SKILL_DIR}/report.py" signals.json --html report.html   # mini charts, --lang en or es
```

Read only. It scans Yahoo symbols for two swing rules and one intraday rule (a
break of the first 30 minutes). The market picks the swing rule: `low` buys a
bounce near the 60-day low while the index is under its 200-day average,
`strong` buys a short dip in the strongest 20% of the list while it is above.
`low` sells near the 60-day high and `strong` 3 ATR over it, about 2 to 1
against its stop, so it wins under half the time. Both stop 2.5 ATR under the
low and leave after 60 days at most. The table also shows the VIX, for
information: from 2018 to 2026 `low` made most of its gain with the VIX at 25 or
more and little under it. No rule filters by it.
`strong` ranks the list, so it needs over 50 symbols. Each run backtests the
rules on that same list, after costs. `--top` keeps only setups that can still be entered, `--live`
adds setups from today's unfinished bar, `--json` adds prices in euros.
`--gettex` also reads the gettex bid and ask from the public onvista page. A
swing is then priced at that ask when it is newer than the home quote, and the
expected result drops by the wider spread. Without a match the Yahoo price stays.

- Compare `low` with `any_low` and `strong` with `any_strong`, the same trade
  bought on any day. If they are close, the signal adds little: say so.
- Always show the win rate next to the average trade: a rule can win 6 times
  in 10 and still lose money.
- When a rule says NOT TRADABLE, say so first. Never present it as a buy.
- "LATE", "MOVED OVER 1 ATR" and "range not final" mean do not enter now.
- The list is today's names, so the backtest leaves out companies that failed
  and reads better than real life.

## Scalping on request

```bash
python3 "${CLAUDE_SKILL_DIR}/scalp.py" --lang es             # NASDAQ, NASDAQ-FAST, SP500, DAX, DAX-AM, GOLD, SILVER, BRENT
python3 "${CLAUDE_SKILL_DIR}/scalp.py" DAX NVDA SAP.DE       # some of them, or any stock; --json
```

Long and short orders with entry, gain exit and loss exit. The price is the
real-time onvista one or the asset is discarded; the levels come from Yahoo
five-minute bars. An order lives 30 minutes and a trade at most two hours,
never overnight; NASDAQ, GOLD and SILVER may hold until the New York close. NASDAQ
uses the noise area rule, tested on 2016 to 2026: it checks every half hour from
10:00 New York, so run it a few minutes before to get both levels and just after
to confirm. GOLD and SILVER sell short after a big gap down, tested on 2006 to
2026: only from 9:35 to 9:45 New York, about 20 and 12 days a year.
The size column loses the same euros at every stop (0.5% of 10,000 by default;
`--capital` and `--risk` change it) and turns them into the amount to pay for a
knock-out of the usual leverage: recompute it when the real one differs.
DAX buys at 15:35 German time when the day is up by more than a usual daily
change and leaves by 17:30, tested on 2005 to 2026, about 29 days a year.
It also says whether the day before rose or fell (9:00 to 17:30), for
information: 2005 to 2026 it won 61% after a rise and 48% after a fall, but luck
alone gives a gap that wide in 9 of 100 searches like ours, so it filters nothing.
DAX-AM trades the DAX both ways: checks every half hour from 9:30 to 12:00
German time, holds until 21:55, tested on 2007 to 2026, about 40 days a year.
NASDAQ-FAST follows a strong 20-minute impulse on one-minute bars and leaves
within 55 minutes, about 130 trades a year. It is the weakest rule (+0.005% a
trade on 2005 to 2015, +0.034% since): give it as a signal to note down, never
as a trade for real money. "Do not trade" means the rule lost in the check: say so, and
never present that row as a recommendation. "On trial" is the best of
many tries, which luck alone can give: paper trade it first. Run it only when
asked, and again before acting, because a signal ages in minutes.

For "watch it for an hour or two", run it in the background and relay each line:

```bash
python3 "${CLAUDE_SKILL_DIR}/scalp.py" --watch 120 --lang es    # NASDAQ, NASDAQ-FAST, GOLD, SILVER, DAX and DAX-AM, one pass a minute
```

It says when to get ready, when to enter and when to leave, and stays quiet
otherwise. When onvista goes quiet it moves its last price with the ETF, and
the line ends in "ETF": confirm that price elsewhere before acting on it.

### Paper bot: every signal written down

`bot.py` follows all the strategies live without money: it says each entry and
exit, writes them in `trader/state/bot.json` and compares the real result with
the backtest. Use it when the user asks for a bot, a track record or how the
strategies are doing.

```bash
python3 "${CLAUDE_SKILL_DIR}/bot.py" watch --minutes 115 --lang es    # in the background; the six scalping rules
python3 "${CLAUDE_SKILL_DIR}/bot.py" bell --minutes 115 --lang es     # in the background too; ends when there is something to say
python3 "${CLAUDE_SKILL_DIR}/bot.py" swing signals.json --lang es     # after each signals.py --json --gettex run
python3 "${CLAUDE_SKILL_DIR}/bot.py" report --lang es --html day.html
```

- Start `watch` and `bell` together. Each time `bell` ends, relay its lines at
  once and start it again. When `watch` ends, start it again: it follows its
  open trades on bars for the minutes it missed.
- `bot.py until 20:00` takes no scalping entry after that hour (Madrid). Open
  trades are still followed to their own exit, then `watch` and `bell` end and
  say that the day is over: do not start them again.
- The euros come from the real bid and ask of a knock-out (`KNOCKOUT` in the
  file) at entry and exit. Replace one that was knocked out or has moved far
  from its leverage.
- Report the sample size next to every result. Under about 100 closed trades a
  strategy has shown nothing, good or bad.
- It never places an order, and no result of it is a reason to skip the steps
  of trader-risk and trader-broker.

### Check the day first

Before a watch, and before naming a stock to buy, say in one line how the day
looks:

1. Today's high-importance releases for the US, the euro area and Germany,
   with their local time, from an economic calendar (a connected one, else a
   web search). Say so when neither answers.
2. The VIX, the main indexes and the news that moves the whole market.
3. `/trader-news` for each stock about to be recommended. Open a story before
   using it.

- **Red, do not trade:** a Federal Reserve decision that day, for NASDAQ,
  NASDAQ-FAST, GOLD and SILVER; a closed or half-day market; no live price.
- **Yellow, trade with care:** no new entry from 10 minutes before to 10
  minutes after a high-importance release; VIX at 30 or more; a shock in the
  news. Name the reason.
- **Green:** none of these.

This is caution, not a tested edge. On 2016 to 2026 the NASDAQ rule lost on
the 17 Fed days it traded (-0.29% on average), too few to be sure, and made
money on jobs days and with the VIX over 30. Never say it raises the win rate.

## The NYSE clock

Regular session 9:30 a.m. to 4:00 p.m. New York time, closed on weekends and
on these holidays, from nyse.com/markets/hours-calendars (read 2026-10-13):

- 2026: Jan 1, Jan 19, Feb 16, Apr 3 (Good Friday), May 25, Jun 19, Jul 3
  (Independence Day observed), Sep 7, Nov 26, Dec 25. Early close 1:00 p.m. on
  Nov 27 and Dec 24.
- 2027: Jan 1, Jan 18, Feb 15, Mar 26 (Good Friday), May 31, Jun 18
  (Juneteenth observed), Jul 5 (Independence Day observed), Sep 6, Nov 25,
  Dec 24 (Christmas observed). Early close 1:00 p.m. on Nov 26.

Daylight saving time is worked out in the tool, so it needs no time zone
files. For any other year it says the holiday list is unknown.

## Steps

1. Ask what to watch, in the user's words ("tell me if Apple drops under
   $320"), and add the rule. Confirm it back: ticker, type, level.
2. Run `check` now, and on a schedule if the user wants (a Claude scheduled
   task or cron, every 15 minutes in market hours is plenty). Each run fetches
   only the tickers in the rules and rings each alert once.
3. Tell the user what rang in one line each. If they want to act, send them
   to sizing and `/trader-risk`. Never act for them.

## Example: the reel's portfolio

After the copy portfolio is bought, `add --opening-bell`, `add --symbol AAPL
--above 350`, and `add --symbol BAC --stop 50`. On 2026-10-13 AAPL closed at
$341.27 and BAC at $53.96, so `check` that evening prints "Nothing hit" and
exits 1. At 9:30 the next morning the opening bell rings once.

## What it never does

It never places, cancels or changes an order, never claims a quote is
real time, and never predicts where a price is going.

## Safety

- Education and tooling, not financial advice. An alert is a fact about a price, not a signal to trade.
- Paper trading by default (`"paper": true`). Going live is the user's own decision, in their own config.
- Nothing in this pack places an order except trader-broker, and only when all three hold: trader-risk
  passed that exact order today, the user typed an explicit yes for that one order in the chat, and the
  user clicked Allow once on Claude's own card because the order tool is set to "Needs approval"
  (Customize > Connectors > tool permissions). Never set an order tool to "Always allow".
- No options, margin, short selling or leverage unless the config allows it and the user confirms.
- Broker keys live in environment variables or the Claude Desktop config, never in the chat.
