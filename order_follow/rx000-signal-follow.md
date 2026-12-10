# RX000 signal follow — implementation spec

Write a new order sender that trades **rx000** from the metal-pair signal file. Do not turn the existing rx222 copier into this strategy.

Reviewed on 2026-12-10 from rx000 settlement orders and trades (`public.mom_order_details`, `public.mom_futures_trade_details`) for trading days 2026-12-07 through 2026-12-09, and from 5-minute bars (Sina `InnerFuturesNewService.getFewMinLine`, type 5). The 5-minute stamp is the end of the bucket: the `21:05` bar is 21:00–21:05 and its open is the night-open print. The `14:55` bar is the last day bar into 15:00.

The order sheet already exported for this window is `reports/RX000_orders_2026-12-07_to_2026-12-09.xlsx` (12 orders). Trading day 2026-12-10 was not in the database at 13:58 on 2026-12-10, so Wednesday night and Thursday day are unseen.

## What to build

rx000 follows one cross-metal pair per signal date.

- Universe: SHFE non-ferrous only. CU, AL, ZN, PB, NI, SN. Contract month on every signal so far is `2701`.
- Shape: one long leg and one short leg. Not two longs, not a single outright.
- Open: **21:00:00** on the signal’s calendar date, both legs in the same second.
- Close: **15:00** on the next SHFE day session, both legs in the same second. Hold through the 01:00–09:00 break. Do not flatten at 01:00.
- Account: **rx000**. The manual book we scored is rx000. rx222 is a different account.

Signal text looks like this (lots may be `3.0`):

```text
交易日期： 2026-12-08 多头： 3.0 手 SN2701 空头： 8.0 手 ZN2701
```

`交易日期` is the calendar date of the night open, not the settlement date and not the close date.

### Full signal list in the source file

There is no signal for 2026-12-05, 2026-12-06, or 2026-12-07. A missing date means stay flat through that night.

| 交易日期 | Long | Short | Open (calendar) | Close (next day session) |
|---|---|---|---|---|
| 2026-11-24 | 8 ZN2701 | 13 PB2701 | Mon 11-24 21:00 | Tue 11-25 15:00 |
| 2026-11-25 | 9 AL2701 | 9 NI2701 | Tue 11-25 21:00 | Wed 11-26 15:00 |
| 2026-11-26 | 9 ZN2701 | 3 SN2701 | Wed 11-26 21:00 | Thu 11-27 15:00 |
| 2026-11-27 | 2 CU2701 | 9 ZN2701 | Thu 11-27 21:00 | Fri 11-28 15:00 |
| 2026-11-30 | 8 ZN2701 | 8 NI2701 | Mon 11-30 21:00 | Tue 12-01 15:00 |
| 2026-12-01 | 3 SN2701 | 13 PB2701 | Tue 12-01 21:00 | Wed 12-02 15:00 |
| 2026-12-02 | 9 AL2701 | 13 PB2701 | Wed 12-02 21:00 | Thu 12-03 15:00 |
| 2026-12-03 | 8 ZN2701 | 13 PB2701 | Thu 12-03 21:00 | Fri 12-04 15:00 |
| 2026-12-04 | 8 NI2701 | 3 SN2701 | Fri 12-04 21:00 | **Mon 12-07 15:00** |
| 2026-12-08 | 3 SN2701 | 8 ZN2701 | Tue 12-08 21:00 | Wed 12-09 15:00 |
| 2026-12-09 | 13 PB2701 | 8 ZN2701 | Wed 12-09 21:00 | Thu 12-10 15:00 |
| 2026-12-10 | 13 PB2701 | 2 CU2701 | Thu 12-10 21:00 | Fri 12-11 15:00 |

Weekend rule: Friday 21:00 belongs to Monday’s trading day, and the flat is Monday 15:00. There is no Saturday session. Do not invent a Friday-afternoon close for a Friday-night open.

### Do not catch up

Only arm the open that has not fired yet and whose 21:00 has not passed, and the close of a position this process (or a restart, after querying the book) still holds.

Do not replay November or the missed December signals into the market. A late open at 09:30 or 14:00 is a different trade from the 18-hour pair. If 21:00 has passed and the pair is not on, skip that signal and wait for the next date.

As of the 2026-12-09 settlement, rx000 was flat. Whether Wednesday night (the 2026-12-09 signal) was opened is unknown until the 2026-12-10 statement. Before sending anything, query rx000’s position. If it already holds that pair in the signal size, only schedule the 15:00 flat. If it is flat after 21:00 on that date, do not open late.

## Contract facts

CTP instrument ids on this account are lowercase (`sn2701`, `zn2701`). Exchange id is `SHFE`. Hedge flag on the manual book is speculation (`投机`).

| Product | Yuan per price point per lot | Tick | 1 tick in yuan | 3 ticks in yuan |
|---|---:|---:|---:|---:|
| CU | 5 | 10 | 50 | 150 |
| AL | 5 | 5 | 25 | 75 |
| ZN | 5 | 5 | 25 | 75 |
| PB | 5 | 5 | 25 | 75 |
| NI | 1 | 10 | 10 | 30 |
| SN | 1 | 10 | 10 | 30 |

Open and the next afternoon close are the **same SHFE trading day**. The night session starts that trading day. The flat is close-today (`平今`, `THOST_FTDC_OF_CloseToday`), not close-yesterday and not force-close.

Evidence: on trading day 2026-12-09 the lead open fee was about 3 yuan per lot and the close fee was about 0. That is the close-today schedule. The statement printed the close orders as `强平`. Do not send `THOST_FTDC_OF_ForceClose`. Force-close is a risk action and the exchange can reject it from a normal user. Send open, then close-today.

## What the manual book actually did

Scored window: signals whose open or close falls on 2026-12-07 through 2026-12-10 midday. Settlement clock vs wall clock: a `21:xx` time on settlement date D is the previous business day’s evening. A `14:xx` time on date D is that calendar afternoon.

| Wall clock | Settlement stamp | RX000 | Signal that should have been live |
|---|---|---|---|
| Fri 2026-12-04 21:00:05 and 21:00:15 | 2026-12-07 21:00 | Buy open **6** SN at 307620. Sell open **16** ZN at 23875. Two earlier SN buys at 20:59:49 (3 lots) and 20:59:57 (6 lots), both at 307520, rejected `SHFE:当前状态禁止此项操作`. | Fri night open of **8 NI / 3 SN**, held to Mon 15:00. |
| Mon 2026-12-07 day | 2026-12-07 | No orders. The Friday pair was still on after Monday 15:00. | Flat the NI/SN pair at 15:00. No Monday-night signal exists. |
| Tue 2026-12-08 14:56:52 | 2026-12-08 14:56 | Sell 6 SN at 324810, limit 276090. Buy 16 ZN at 23810, limit 26050. Both fills in the same second. | Nothing to close. The 8 Dec pair should not open until Tue 21:00. |
| Tue 2026-12-08 21:00:09 to 21:00:55 | 2026-12-09 21:00 | Buy 13 PB at 15405 (21:00:09), sell 8 ZN at 23710 (21:00:25), sell another 8 ZN at 23675 (21:00:36), buy another 13 PB at 15410 (21:00:55). Net **long 26 PB, short 16 ZN**. | Open **3 SN / 8 ZN** once. |
| Wed 2026-12-09 14:58:36 | 2026-12-09 14:58 | Sell 26 PB around 15370 (one lot at 15365), limit 14015. Buy 16 ZN at 23670, limit 25890. Same second. | That book should have been the 8 Dec SN/ZN pair, closed at 15:00. The 9 Dec pair should open at Wed 21:00, not already be flat. |
| Wed 2026-12-09 21:00 and Thu 2026-12-10 day | trading day 2026-12-10 | Not in the database yet. | 13 PB / 8 ZN from Wed 21:00 until Thu 15:00. |

Zero of the two completed signals in this window (4 Dec and 8 Dec) were on at 21:00 in the stated contracts and size.

### PnL of the trades they did take

Gross price PnL uses the multipliers above. Fees are the settlement `手续费` summed on those fills.

Friday night to Tuesday 14:56, the wrong pair at 2× the 8 Dec signal:

- Long 6 SN, 307620 → 324810: **+103,140**
- Short 16 ZN, 23875 → 23810: **+5,200**
- Fees about 132. Net about **+108,200**

The 4 Dec signal, marked from the Friday 21:05-bar open to the Monday 14:55-bar close, would have been about **−24,170**: long 8 NI from 117720 to 116780 (−7,520) and short 3 SN from 307620 to 313170 (−16,650). The profit was a different trade.

Tuesday night to Wednesday 14:58, 2× the 9 Dec signal, one night early:

- Long 26 PB. 13 at 15405 and 13 at 15410, average 15407.5. Exit 25 lots at 15370 and 1 at 15365. Settlement close PnL **−4,900**
- Short 16 ZN. 8 at 23710 and 8 at 23675, average 23692.5. Exit 16 at 23670. Settlement close PnL **+1,800**
- Gross **−3,100**. Fees about 100.

The 8 Dec signal over its own window (Tue 21:05 open to Wed 14:55 close) would have been about **−11,020**: long 3 SN from 322230 to 318090 (−12,420) and short 8 ZN from 23710 to 23675 (+1,400).

The 9 Dec signal was still inside its hold at 11:30 on Thursday. Marked from the Wednesday 21:05 open (PB 15410, ZN 23765) to the 11:30 bars (PB 15585, ZN 23695), the **stated** size of 13 and 8 was about **+14,200** and the 15:00 close had not happened. That number is a benchmark, not rx000’s PnL. rx000 had already flattened a double-size version of this pair on Wednesday afternoon.

## Slippage, measured

First tickets at the open often matched the 21:00–21:05 open print. The money was lost on a second ticket, on a leg that waited, and on close limits with no price cap.

| Fill | Benchmark | Slip |
|---|---|---|
| Fri SN buy 6 at 307620, 21:00:05 | 21:05-bar open 307620 | 0. The 20:59 orders at 307520 never traded. |
| Fri ZN sell 16 at 23875, 21:00:15 | 21:05-bar open 23905 | 30 points worse on a short. 30 × 5 × 16 = **2,400 yuan**. 10 seconds after the tin leg. |
| Tue PB buy 13 at 15405, 21:00:09 | 21:05-bar open 15405 | 0 |
| Tue ZN sell 8 at 23710, 21:00:25 | 21:05-bar open 23710 | 0 |
| Tue ZN sell another 8 at 23675, 21:00:36 | First clip 23710 | 35 points worse. 35 × 5 × 8 = **1,400 yuan**. |
| Tue PB buy another 13 at 15410, 21:00:55 | First clip 15405 | 1 tick. 5 × 5 × 13 = **325 yuan**. |
| Tue 14:56 SN sell 6 at 324810, limit 276090 | 14:55-bar close 324980 | 170 points. 170 × 1 × 6 = **1,020 yuan**. The 14:50 bar closed 325780, about 970 points higher still. |
| Tue 14:56 ZN buy 16 at 23810, limit 26050 | 14:55-bar open and close 23800 | 10 points. 10 × 5 × 16 = **800 yuan**. |
| Wed 14:58 PB sell, 25 at 15370 and 1 at 15365, limit 14015 | 14:55-bar close 15375 | About **675 yuan**. |
| Wed 14:58 ZN buy 16 at 23670, limit 25890 | 14:55-bar close 23675 | 5 points better, about 400 yuan saved. The limit was 2,220 points through the market, so the price was the book, not the limit. |

Execution slip on the placed trades is on the order of **6,000 yuan**. Fees are about 100–200 yuan per round trip. Doubling the size, and trading the wrong pair on the wrong night, moves thousands to tens of thousands. Fix size and clock first. Then cap the cross.

The close limits (276090 vs a 324810 fill, 14015 vs 15370, 26050 vs 23810, 25890 vs 23670) are uncapped marketable limits. They guarantee a fill and remove any protection if the book gaps.

## Execution rules

1. **One order per leg per signal date.** Identity is `(signal date, instrument, side, open-or-close)`. If that leg is already filled for the full signal quantity, or a working order already covers the remainder, send nothing. A second click 30–50 seconds later is how 3 became 6, 8 became 16, and 13 became 26.
2. **Do not send before 21:00:00.** The 20:59:49 and 20:59:57 tin orders were rejected with `当前状态禁止此项操作`. Wait until the night session is open, then send both legs.
3. **Both legs in the same second.** The manual opens were 10 seconds apart on Friday and 46 seconds apart on Tuesday. Closes were already simultaneous. Match the close behavior on the open.
4. **Naked-leg rule.** If one leg is rejected or still unfilled after 3 seconds, do not send the signal again. Cancel the working leg. If the other leg has any fill, flatten that fill immediately with the same cross cap. Do not carry one leg through the 01:00 break.
5. **Cross 1 tick, hard cap 3 ticks from the touch at send time.** Buy at min(ask, last) plus 1 tick, or the last trade plus 1 tick when the ask is missing. Sell at max(bid, last) minus 1 tick. Never price off a stale manual limit. If the first order is not filled, amend or replace once, one more tick, and stop at 3 ticks from the original touch. Three passive ticks is the wrong side of this book: on 8 lots of zinc that “saving” is 600 yuan, and the chased second clip already cost 1,400.
6. **Close at 14:59:50–15:00:00**, same cross and the same 3-tick cap, both legs together, `平今`, quantity = min(signal lots, current position). The Tuesday flat at 14:56 was four minutes early, into a falling tin market.
7. **Skip nights with no signal.** After Monday’s flat there is no Monday 21:00 order. The next open is Tuesday 21:00.
8. **Restart safe.** On startup, query positions and today’s orders. Rebuild the identity set from fills. Do not re-open a leg that is already on.

Order shape that already works on this front (`d:\coding\mom_trading_server\follow_rx000.py`, `Trader.send`): limit, GFD, any-volume, speculation, `IsAutoSuspend=0`, not force-close. Keep that shape. Change price, offset, quantity, and when it is sent.

## What not to reuse

`d:\coding\mom_trading_server\follow_rx000.py` watches the Ronghang risk client for **rx000** and copies those orders onto **rx222**, three ticks more passive (`TICKS = 3` in `better_price`: buys lower, sells higher). Startup self-check: sell 93880 with tick 10 becomes 93910, buy 15425 with tick 5 becomes 15410. That process is a mirror, not the signal strategy.

- Do not add the signal schedule into that copier.
- Do not point this strategy at rx222. `C:\mom_trading\congfig_rx222.txt` is the rx222 trade config. rx000 needs its own front, broker, user, and password. If that config is missing, stop and ask. Do not guess, and do not write passwords into this file or into git.
- If the rx222 copier is left running, it will mirror rx000’s new signal orders three ticks worse and can double the firm’s exposure. Leave it stopped unless someone explicitly asks for a mirror.
- Ronghang live login on 2026-12-09 for rx222 returned `交易核心未初始化` after a successful app authenticate. See `d:\coding\mom_trading_server\how-we-connected.md`. rx000’s manual client did trade, so the account itself can order. An API session still has to pass 看穿式 terminal collection. On 2026-12-04 21:04 a close was rejected with `资金账户80051112未上报终端信息，禁止报单`, and a retry at 21:05 filled. Use the Ronghang CTP build (`openctp-ctp==6.7.2.8` under `D:\coding\ronghang_ctp_connection\.venv312`, with `WinDataCollect.dll`), not the stock SimNow library, for the live front.

## Acceptance checks

Use the December rows above as regression cases for the scheduler and the idempotency key. Do not send them.

- Signal `3 SN / 8 ZN` produces two orders, 3 and 8, and a repeated read of the same signal produces no third order.
- An order timestamped 20:59:59 is not sent. The first legal send is 21:00:00 or later, and both legs share that second.
- Friday 2026-12-04 schedules the flat at Monday 2026-12-07 15:00. It does not schedule Saturday, and it does not schedule a Friday 15:00 flat of a position that was opened Friday night.
- A calendar date with no signal produces no night order.
- Close offset is close-today. Quantity cannot exceed the position queried from the counter.
- No limit is more than 3 ticks from the touch captured at send time. A limit such as 276090 against a 324000 market must be rejected by the pricer.
- If the short leg is still working 3 seconds after the long leg fills, the long leg is flattened and the short order is cancelled.
- Historical signals with an open time already in the past are logged and skipped.
