# Where each part of the desk gets its data

设置 → 数据源 chooses the live Ronghang book. 本地 reads this computer. 服务器 reads the Ronghang client on the trading server 47.102.251.152. The rest of the desk stays on the same sources either way.

## Live book: 本地 or 服务器

These screens follow 设置 → 数据源. They show accounts, positions, fills, orders, and the live point on the curves.

| Screen | What it shows |
|---|---|
| 观测 → 主界面, top grid | 操作账户: equity, margin, balance, available |
| 主界面, 当前持仓 | Positions in the chosen Ronghang memory |
| 主界面, 持仓明细 | Position detail derived from that same memory |
| 主界面, 成交明细 | Fills the risk client already has |
| 主界面, 所有报单 and 全部报单 / 已成交 | Orders the risk client already has |
| 主界面, 本地报单 | Local orders from the same client |
| 主界面, 跟随报单 | Which source account an rx222 or rc20 row copied. The trading server publishes that record at `https://47.102.251.152/api/follow` with the same login token as the live book. The server Ronghang order grid usually has no rx222 rows, so this column cannot be rebuilt from 所有报单 on that book. |
| 观测 → 期权 | Option rows from the same client. 成交日期 is the open date on the position-detail row in that memory. The client only keeps that detail for the account it last refreshed, so the other rows take 实际成交日期 from `https://8.154.33.143/ma/api/mom-analysis/option-positions`, the same statement the risk report shows. Any computer that can open the site can read it. The local database is only the fallback when that request fails. A contract the statement does not list was opened after that statement, and the date is the current trading day. |
| 组合VaR, 风贡时序, 板块持仓, 品种持仓, 期权敞口 | The live book from the same source |
| 子层观测 → 净值曲线, last point | 当日盈亏, 保证金, 动态权益 from that live account row |

### 本地

The Ronghang risk client has to be running on **this PC**. The process has to be administrator or it cannot open the client’s memory. The window then stays on “正在读取…” with empty grids. That empty screen is a failed local read. It is not a sign that the trading server has no accounts.

The client path is the one saved under 设置 → 融航路径. The reader is `live_positions.py`, driven by `win_desk.py --scan`.

### 服务器

The trading server **47.102.251.152** also runs Ronghang, in `C:\mom_trading\ronghang`. `live_book_service.py` on that server reads that client’s memory. The phone and the desktop 服务器 source read the live rows at `https://47.102.251.152/api/tick` with the same login token as 量化交易. The first reply is the full tick. Later polls send `as_of` and `delta=1`, and the server returns only the rows that changed. Contract names come once from `https://47.102.251.152/api/contracts`. The full book stays at `/api/book`. 跟随报单 comes from `/api/follow`. A desk does not SSH to the trading server. Aliyun traffic rates, the 100 ms poll, and the rules for new features are in `TRAFFIC.md`.

This mode does not need a local Ronghang client, and it does not need administrator. Contract names come from the server’s `config.dat`.

账户 and 当前持仓 cover the whole server book, and 最新价 keeps moving. 成交明细 and 报单 are thinner. The server Ronghang runs as a Windows service with no window, so the live-book reader cannot press 刷新 for every account. The copier queries rx000, the source accounts, rx222, and rc20, and the live book keeps every 报单 and 成交 those queries wrote today. An account nobody queried still shows money and positions only. A local desk with a Ronghang window can query every account.

Do not invent a second copy of the book from the server’s order service. The live book is Ronghang memory, not `quant_service.py`.

## Trading server: strategy control

量化交易 runs on the Alibaba Cloud Windows server **47.102.251.152** (SSH host `trading-ecs`, files in `C:\mom_trading`). The desk only edits and displays. The server is the only machine that sends these orders.

| Screen | What it does |
|---|---|
| 交易 → 量化交易 → rx000 | Arm, pause, withdraw, and show the follow strategy for rx000 |
| 交易 → 量化交易 → rx222 | Show and control the mirror that copies rx000 onto rx222 |

The service is `quant_service.py` on that server, bound to `127.0.0.1:8771`, kept up by the scheduled task `MomQuantService`. It does not listen on the public IP. A desk does not SSH there. After the 投研系统 login, Hangzhou still issues the quant token at `https://8.154.33.143/api/desk/quant/session`. Status and control then go to Shanghai: `https://47.102.251.152/api/quant`. `live_book_service.py` checks the same login token and forwards the call to the localhost quant service. Status, the signal text, open state, close state, and the fill line all come from that service’s `C:\mom_trading\runtime\state.json`. Older apps may still use the Hangzhou relay at `/api/desk/quant`; new apps do not.

Sending a signal, pausing, resuming, or withdrawing writes to that server. Closing the desk does not cancel an order the server has already accepted. The server still opens at the stored time and still closes at the stored time.

`signal_execute.py` on the server is what logs into Ronghang and sends the pair. `follow_rx000.py` on the server is the rx222 mirror. Both already run there. Do not start a second `quant_service.py` or a second `follow_rx000.py` on this PC. A local copy will trade the same signal again.

This PC may still have a logon task `MomQuantService` that runs `quant_service_watch.ps1` and listens on local port 8771. That process is not the book of record. The quant pages must keep talking to the trading server through `https://47.102.251.152/api/quant`. Do not point them back at `127.0.0.1:8771` on this computer, and do not open an SSH tunnel from this computer to reach the service.

## Do not send an order the server already sent

Read the server’s `open_state` and `close_state` before designing a retry, a restart, or a “sync”.

- `open_state` of `sent` or `already` means the open already went out. Show that status. Do not open the pair again.
- `close_state` of `pending` means the server still intends to close at `close_at`. Leave that schedule alone unless the user asks to withdraw it.
- Restarting the server service reloads `state.json`. It must not place a second open for a run whose open was already sent.

The night of 2026-12-10 is the example. The server filled it at 21:00:02 and recorded it as sent:

- rx000 bought 13 PB2701 at 15645, all 13 filled
- rx000 sold 2 CU2701 at 94190, both filled
- rx222’s mirror on the server copied those orders
- the close stayed scheduled for 2026-12-11 14:55

Showing that run in the quant page means displaying the server’s message (`买 pb2701 13 手，成 13；卖 cu2701 2 手，成 2`) and the pending close. It does not mean submitting the pair again from this PC.

## 子层观测 → 净值曲线

History is the settlement book published at `https://8.154.33.143`: `/ma/api/mom-analysis/equity-curve` for 当日盈亏, 保证金占用, 客户权益 and 名义本金, and `/ma/api/mom-analysis/benchmark` for the 南华指数. Any computer that can open the site can draw the curves. Do not require a local `DATABASE_URL` tunnel for this page.

The last point is the current trading day, and it moves with the live book chosen under 设置 → 数据源. 当日盈亏 for that point is 平盈 + 持盈. 保证金 and 动态权益 are the live account row. Do not freeze it on the last settlement row while that book is open.

## What is not either of those sources

设置 → 更新 checks the desk installer at `https://8.154.33.143`. That host is not the trading server and it does not hold strategy state. The option screen reads 实际成交日期 from that host's option-positions API when Ronghang memory has no open date for the row. A local database tunnel is only the fallback when the site request fails.
