# Traffic cost and live latency

New app features have to keep two goals at once:

1. **Low latency.** While a session is live, 最新价 and the account rows should move on the same fast clock the phone already feels good with.
2. **Low Aliyun traffic cost.** Public outbound from the two ECS servers is billed by the gigabyte. A fast poll is allowed only when each reply stays small.

The current live-book path already does both. Use this note when adding a screen, a poll, a push, or a new payload. Do not start the design from a full-book download on every tick.

## Aliyun rates

These are the rates used for this account. Recheck the bill if Aliyun changes the price.

| Item | Rate | What it means here |
|---|---|---|
| ECS public outbound, CDT bill line `ECS固定公网IP流量费` | **¥0.80 / GB** | This is the live-book cost. Shanghai and Hangzhou are billed separately for their own outbound. |
| Inbound public traffic | not the live-book bill | A phone upload or a login POST is cheap next to the server sending the book back. |
| 10 GB traffic pack, as seen on this account | **¥7.50**, about **¥0.75 / GB** | A pack does not change the design. The job still has to stay small. |
| Monthly target used for this job | **under ¥30** | At ¥0.80/GB that is about **37 GB** of billed outbound for the month. |
| ECS monitor `VPC_PublicIP_InternetOutRate` | about **7% higher** than billed CDT GB | Use the monitor to see a session. Use the CDT bill for money. |

Cost of one repeating download:

```text
GB  ≈ (bytes per reply) × (replies per second) × (seconds open) / 1e9
yuan ≈ GB × 0.80
```

A 100 ms poll is 10 replies a second. Payload size is what decides the bill.

## The two servers

| Host | Role | Traffic that belongs here |
|---|---|---|
| Shanghai `47.102.251.152` | Trading server. Ronghang memory, `live_book_service.py`, HTTPS book, 量化 status and control. | Live tick, contracts, full book, follow record, `/api/quant`. Phone and desktop 服务器 source read this host directly. |
| Hangzhou `8.154.33.143` | Website, login, quant session, app update, settlement and research APIs. | Login, `/api/desk/quant/session`, 净值 history, option open dates, APK update. Older apps may still relay 量化 through Hangzhou. |

The live book used to be pushed from Shanghai to Hangzhou, and the desk then downloaded that copy from Hangzhou. That billed **both** servers for the same book, and it kept sending while no phone or desk was open. The current path is pull-only: a client downloads the book only when it asks, and it asks Shanghai.

## Current live-book method

### What the client asks for

Phone: `mobile/android/assets/core.js`, `book.js`  
Desktop 服务器 source: `desk_source.py`, `win_desk.py`  
Server: `live_book_service.py`

1. Login stays on Hangzhou. The same quant token is then sent to Shanghai.
2. Contract names, multipliers, exchanges, and expiries come **once** from `https://47.102.251.152/api/contracts`. The tick does not carry the 29,000-name map.
3. The first live read is `GET /api/tick?delta=1` with no `as_of`. The server returns the full tick: accounts, positions, fills, orders. Contracts are omitted.
4. Later reads send `as_of=<last book time>&delta=1`.
5. The phone and the desktop 服务器 source poll every **100 ms** while the book is live.
6. After the close book is in hand, both apps stop the tick poll. They keep that close book on screen. Every **60 s** they read the tiny `/api/health` reply. If `as_of` moved, they download the tick once more. If `closed` becomes false, the 100 ms live poll starts again.
7. When the phone app is hidden, `book.js` stops. Closing the app stops the live download. After the close, radar also stops its 4 s Shanghai pull.

Old clients that send only `as_of` still get a full tick when the book moved. New clients must send `delta=1`.

### What the server returns

`_send_book` in `live_book_service.py`:

| Client state | Server reply | Typical size on 2026-12-29 |
|---|---|---|
| No book yet | Full tick, gzip level 6 | about **58 KB** |
| `as_of` matches the current book | `{ok, unchanged, closed, as_of, source}` | about **100 bytes** |
| `delta=1` and `as_of` is still in history | Only changed account fields, changed position fields, and any fill/order list that actually changed | about **1–3 KB** while prices move |
| History no longer has that `as_of`, or the delta would be larger than the full tick | Full tick | about **58 KB** |
| First open, contracts | `/api/contracts`, gzip | about **379 KB**, once per app session |

Delta rules:

- Account identity is `account`.
- Position identity is `account + instrument + side + hedge`.
- A changed row is a patch: identity plus only the fields whose values differ.
- A row that disappeared is listed in `gone` or `gone_accounts`.
- Fills, trades, orders, and local orders are sent in full only when that list changed.
- The client merges patches into the book it already holds. If a delta arrives with no local book, the client drops `as_of` and asks again for a full tick.

The server keeps a short in-memory history so a poll that is a few ticks behind can still get a delta:

- `HISTORY_KEEP = 8` seconds
- `HISTORY_MAX = 120` snapshots
- History is recorded when the book is merged, restored, heartbeat-stamped, or replaced by settlement.

The gzip of the current full tick is built as soon as the book moves. The GET then writes bytes that are already packed. That keeps the 100 ms poll cheap on the server as well as on the wire.

### Close and sleep

The book is frozen when the calendar is shut, or when Ronghang rows have not changed for 20 seconds.

Calendar shut windows:

- Sunday
- Saturday after 03:00
- A listed holiday after 03:00
- Weekday 15:05–20:55
- Weekday 03:00–08:55
- Night session after midnight stays open until 03:00

While the book is closed, the recorded close stays on the server. Settlement marks can still move `as_of` for a while after 15:05. The apps do not keep a live poll for that. They read `/api/health`, and they download the tick again only when that `as_of` changed. The last complete book is also written to disk, so a restart can serve the recorded close without inventing a new live stream.

Heartbeat may stamp `as_of` every 5 seconds while the session is live, so a desk can see that the server is still reading. That produces a small delta or unchanged reply. It does not resend the full tick.

## Measured sample

On 2026-12-29 the phone app 2.2.1 was open for about 10 minutes, 11:05–11:15 CST, during the live morning session.

| Measure | Value |
|---|---|
| Shanghai quiet background, no phone | about **0.38 MB / minute**, **0.05 Mbit/s** |
| Shanghai while the phone was open | about **0.57 MB / minute** |
| Extra Shanghai traffic for that sample | about **2.5 MB** |
| Extra cost at ¥0.80/GB | about **¥0.002** |
| Steady extra rate while 主界面 stayed open | about **12 MB / hour** |
| Hangzhou during the same morning | already about **6 MB / minute** for the website |

From that live rate, one phone left on 主界面 through trading sessions stays far under ¥30 a month. A 10-minute look is a few fen. The old full-tick poll, about 77 KB ten times a second, was on the order of **¥180** a month for one phone in day sessions alone.

## Design rules for a new feature

Keep the 100 ms live clock. Save money by sending less on each reply.

1. **Ask only while someone is looking.** A screen that is hidden, or an app that is in the background, stops its poll. The server does not push the book to Hangzhou or to a client that did not ask.
2. **Read the live book and 量化 status from Shanghai.** Login and research pages stay on Hangzhou. Do not copy the live tick or the quant runs through Hangzhou, and do not make the phone download the same book from both hosts.
3. **Send a static map once.** Contract names, settlement history, VaR sandbox, and other slow tables are fetched on open, then reused. They do not ride on the 100 ms tick. 跟随报单 is the same kind of slow table: the desk reads `/api/follow` every 5 seconds, and that reply carries only the copier links and the lots each follower book still holds.
4. **Keep the live payload to rows that move.** Accounts, positions, and 最新价 belong on `/api/tick`. A new live field should be a small patch on the same delta, keyed the same way as the current rows.
5. **Use `as_of` and `delta=1`.** If nothing changed, return `unchanged`. If a few prices changed, return those patches. Fall back to a full snapshot only when the client has no book, or when history cannot rebuild the delta.
6. **Freeze when the market is shut.** After the close, download the recorded book once, then stop the tick poll. A 60 s health check is enough to catch a later settlement stamp or the next session. Do not keep a live-rate download of a book that is no longer moving.
7. **Compress the wire format.** Live JSON stays gzipped. Tick gzip is level 6. The client must send `Accept-Encoding: gzip` and read `Content-Encoding`.
8. **Count both servers.** A Hangzhou page that reloads a large JSON every second is a traffic feature, even if the Shanghai tick stays small. Measure Shanghai and Hangzhou outbound separately.
9. **Measure before keeping a faster poll.** Record `VPC_PublicIP_InternetOutRate` on both instances, with the app closed and then with the new screen open. Convert billed GB at ¥0.80. A feature that needs a full snapshot on every tick has to show that the month still fits under 37 GB.

## Checklist before shipping a new poll or payload

- Which host sends the bytes, Shanghai or Hangzhou?
- Does the reply go out only when a client asks?
- Is the first reply allowed to be large, and are later replies deltas or `unchanged`?
- Does a static table stay off the live tick?
- Does the live screen keep the 100 ms clock?
- Does the poll stop when the screen or the app is hidden?
- After the close, does the client download the close book once and then leave only a rare health check?
- What is the measured extra MB per hour, and the monthly yuan at ¥0.80/GB?

If those answers match the current tick path, the new feature can stay fast and cheap without redesigning the book from the beginning.
