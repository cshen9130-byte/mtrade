# Rohon risk client: where product holdings live

Inspected copy: `D:\融航期货交易平台风控端` (融航期货交易平台风控端, 32-bit).
`rhfk.exe` and `RohonServerRiskControl.exe` are the same file (identical MD5). Package version string in `product.ini` is `2.65.374.10`. Monitor API version string inside `RHMonitorClientApi.dll` is `user monitor api 4.1.2.9 x32`.

The folder in the screenshots (`…\msg\file\2026-12\RX风控端绿色包\风控端`) is the same green client: same executable names, same `config.dat`, same `RHMonitorClientApi.dll` / `rohondb.dll` / `sqlconsole.exe`. The notes below are from the installed copy above.

## Where the holding rows are

The 持仓 grid is not stored in a local holdings table.

Live rows (the 持仓明细 you opened: 合约, 买卖, 今仓, 昨仓, 持仓量, 逐日/逐笔浮盈, 占用保证金, …) are pushed over TCP from the risk server into `rhfk.exe` memory. The client asks for them through `RHMonitorClientApi.dll` and paints them in the 持仓明细 pane. Closing the client drops that snapshot.

What stays on disk is everything around the grid: column layout, contract master, risk thresholds, and a binary contract cache. None of those tables is the position book.

```
risk server
    |  TCP  (front in Config.cfg: protocol / address / port)
    v
RHMonitorClientApi.dll     CRohonMonitorClientApi
    |  OnRspQryInvestorPosition / OnRtnInvestorPosition
    v
rhfk.exe                   in-memory grids
    |                         当前持仓 / 持仓明细 / 持仓汇总
    |-- log_files\            text trace of those callbacks
    |-- config.dat            SQLite via rohondb.dll  (layout + reference, not positions)
    \-- rh_tmp\ins_cache.dat  binary contract cache
```

`Config.cfg` is the front list (`Servers` for the risk server, `MdServers` for market data). `config.ini` is the updater and log-server settings (`[UP]`, `[LOG]`, `[PROFIT]`). `style.dat` is XML for the docking layout.

## RHMonitorClientApi.dll

181 KB. This is the only network API the client uses for accounts, money, orders, trades, and positions.

The executable imports exactly one symbol:

`CRohonMonitorClientApi::CreateRHMonitorClientApi()`

Everything else is a virtual method on that object (the vtable is exported as `??_7CRohonMonitorClientApi@@6B@`, so the other calls do not show up as separate DLL exports). The method names are the log strings compiled into the DLL. Startup log line: `rh_api_init … ins_cache cnt = %d`.

What the DLL actually links:

- `RohonBase.dll` — `Rohon_TcpClientHandler::Connect` / `SendData` / `Close`, timers, logs, queues. The monitor session is a Rohon TCP client, with an optional proxy (`Register proxy server`).
- `WS2_32.dll` — `inet_addr`, `ntohs`.
- `WinDataCollect.dll` (`CTP_GetSystemInfo`) and `HsFutuSystemInfo.dll` (`hundsun_getsysteminfo`) — 穿透式监管 system-info collection at login. It also looks for `KCC_API.dll` and `libcffexdsuserapi.dll`.

Requests the client sends (names from the DLL and from `rhfk.exe` logs):

| Call | Role |
|---|---|
| `RegisterSpi` | Register the callback object. `rhfk` refuses a second instance: "RohonMonitorApi already exist, release it first". |
| `ReqUserLogin` / `ReqUserLogout` | Session. |
| `ReqQryMonitorAccounts` | Account list behind 操作账户 / 资金账户. |
| `ReqQryInvestorMoney` | Equity, margin, risk ratio. |
| `ReqQryInvestorPosition` | Position snapshot. The exe logs a virtual pass and a real pass (`Virtual finish` / `Real finish`). |
| `ReqQryInvestorPositionDetail` | Position detail, including open date. |
| `ReqSubPushInfo` | Subscribe to pushes for one investor (`investorid`, `brokerid`, `accounttype`, `SubInfoType`). |
| `ReqQryPositionLimit` | Position limits. |

Position callbacks, and the fields the log format prints:

- `OnRspQryInvestorPosition` — query result. Logged fields: investor, broker, instrument, direction, hedge flag, volume, today volume, margin, price by volume, price, frozen volume, entry type, TAS volume, combination volume, combination margin.
- `OnRtnInvestorPosition` — later push of the same shape. The exe keeps two books and logs `Add new Virtual` vs `Add new Real` (操作账户 vs 资金账户).
- `OnRspQryInvestorPositionDetail` — per-fill detail (`Opendate`).

The same DLL also carries the other monitor traffic the window shows, but those are not the holdings store: `OnRtnOrder`, `OnRtnTrade`, `OnRtnInvestorMoney`, `OnRtnAccountGroupMoney`, `OnRtnRiskNotice`, `OnRtnMarketRisk`, `OnRspQryOrder`, `OnRspQryTrade`, `OnRspOrderInsert`, `OnRspOrderAction`. Order and trade structs are size-checked (`OnRtnOrder size error`, `OnRtnTrade size error`) and the DLL logs `receive unknown monitor position data` when a position payload does not match the version it knows (`OldApi` / `NewApi`).

`rhfk.exe` is the SPI. Views named in the exe: `CPositionTrialView`, `CRealPosFloatMonitorView`, `CRealTradeMonitorView`. Menu actions logged there include `MainFrm Check Position`, `AccountInfo Vew Click Select Position`, and `Close Position`.

## rohondb.dll

486 KB. One export: `CreateRohonDB`. RTTI class inside: `CTradeServerDB`.

It is SQLite 3, compiled in. Evidence: the `SQLite format 3` header string, `sqlite_master`, the standard SQLite error strings, and the Win32 VFS calls (`CreateFile`, `CreateFileMapping`, `LockFileEx`, `MapViewOfFile`). It does not import ODBC, OLE DB, or a SQL Server client. The "TradeServer" class name is the wrapper; on this client the file it opens is local.

`rhfk.exe` does not static-link this DLL. It `LoadLibrary`s `rohondb.dll`, resolves `CreateRohonDB`, and opens `config.dat`. Failures it logs: `Cannot find rohondb.dll`, `Cannot open configDB`, `Create configDB fail`.

Embedded SQLite shell commands (implemented in this DLL, used by `sqlconsole.exe`): `.databases`, `.dump`, `.schema`, `.tables`, `.indices`, `.import`, `.mode`, `.read`, `.timeout`.

`config.dat` on this machine is a plain SQLite file (`SQLite format 3` header, about 4.0 MB, `verinfo.dbversion = 143`). It opened without a key. There is no position, order, or trade table.

Tables that exist, and what they are for:

| Table | Rows here | What it holds |
|---|---|---|
| `lists`, `listscolumns`, `panes` | 24 / 369 / 23 | Grid fonts and column layout. This is the on-disk form of the screens you saw. |
| `Instrument` | 29911 | Contract master: name, product, price tick, multiplier, exchange, expiry, option fields, update time. |
| `FuturesCompany` | 153 | Broker id and name. |
| `address`, `Stockaddress`, `mdinfo` | 1 each | Saved risk-server and market-data endpoints. `mdinfo` also has a saved user and password column. |
| `cookiedata` | 1 | Remembered login id. |
| `riskconfig`, `riskmessage`, `riskProductconfig`, `riskTrialconfig`, `MoneyRiskItem`, `TryRiskMarginConfig`, `TryRiskPriceConfig` | small or empty | Local risk lines and what-if margin/price config. |
| `AccountStopProfit`, `AccountSort`, `RealAccountremark`, `VirtualAccountremark`, `BatchAccount`, `BatchRealAccount`, `VirAccount` | remarks only | Local notes and grouping. Not positions. |
| `closetime` | 4 | Session close clock for SHFE, DCE, CZCE, CFFEX. |
| `orderRef` | 1 | Last order-ref counter. |
| `systemconfig`, `windowposition`, `SOUNDTIP`, `verinfo` | small | UI prefs, window rectangle, sounds, schema version. |

`listscolumns` where `listid = 8` is the 持仓明细 header, in the same order as the screenshot:

合约ID, 买卖, 逐日浮盈, 逐笔浮盈, 今仓, 持仓市值, 昨仓, 持仓量, 占用保证金, 冻结持仓, 逐日开仓均价, 逐笔开仓均价, 市场持仓量, 持仓占比, 投机, 套保, Delta, Gamma, Theta, Vega, 合约名, 持仓成本, …

Pane names stored in `panes` (these are window titles, not data tables): 操作账户, 资金账户, 当前持仓, 持仓明细, 操作账户持仓汇总, 资金账户持仓汇总, 持仓筛选, 产品, 成交明细, 所有报单, 本地报单.

`rhfk` reads the contract master back with:

`select instrumentname, productname, PriceTick, volumemul, ExchangeID, … from instrument where productname != 'time'`

and the what-if prices with `select Instrument, PriceType, Price from TryRiskPriceConfig`.

A second cache sits beside the database: `rh_tmp\ins_cache.dat` (about 11.4 MB). It is not SQLite. The first record is a fixed layout starting with a contract id (`AP612`) and an exchange id (`CZCE`). The monitor DLL logs the count at init (`ins_cache cnt`).

## sqlconsole.exe

152 KB console program (`GetCommandLineA`, `GetStdHandle`). `rhfk.exe` never loads it and does not mention its name. `product.ini` ships it as its own update item (`installmethod=1`), separate from the main client zip.

It has the same entry the exe uses: `LoadLibrary` / `GetProcAddress` and the string `CreateRohonDB`. The SQL text for building and upgrading the local database is compiled into this exe, not into `rohondb.dll`. That script:

1. Creates the base tables (`verinfo`, `Instrument`, `lists`, `listscolumns`, `panes`, `address`, `cookiedata`, `riskconfig`, `closetime`, `FuturesCompany`, …).
2. Reads `select dbversion from verinfo`.
3. Applies `ALTER TABLE` / `INSERT` steps until the schema matches the client. The file on disk is at version 143. Failures are logged as `Execute Sql fail`.
4. Talks to the file through `CreateRohonDB`, so the interactive SQLite commands (`.tables`, `.schema`, `.dump`) come from `rohondb.dll`.

So `sqlconsole.exe` is the schema tool for `config.dat`. It is not the path that fills 持仓明细.

## Other files that look like data and are not the book

| Path | What it is |
|---|---|
| `MarginRate.csv`, `Marginrate.xlsx` | Static margin-rate sheets. |
| `Order_AMS.csv`, `Order.xlsx` | Static order templates. |
| `contract.xml` | Shipped contract reference. |
| `FuturesCompany.ini`, `Holiday.ini` | Shipped broker list and holiday calendar. |
| `log_files\` | Runtime trace. Position callbacks are written here as text. This is a log, not a database. |
| `product.ini` | Update manifest for this install. The changelog in it is about 持仓筛选, 分组持仓显示, 导出持仓检查记录, 主动持仓检查. |

## Short map

| Question | Answer |
|---|---|
| Who holds the live 持仓 rows? | The risk server, then `rhfk.exe` memory after `OnRspQryInvestorPosition` / `OnRtnInvestorPosition`. |
| Which DLL fetches them? | `RHMonitorClientApi.dll`, created by `CreateRHMonitorClientApi`, over the TCP front in `Config.cfg`. |
| Which file is the local database? | `config.dat`, opened with `CreateRohonDB` from `rohondb.dll`. SQLite, schema version 143. |
| Is there a position table in it? | No. Closest objects are `listscolumns` (the 持仓明细 column layout) and `Instrument` (contract master). |
| What is `sqlconsole.exe`? | Standalone console that migrates that SQLite file. The running client does not call it. |
| Where is a stale copy of a contract list? | `rh_tmp\ins_cache.dat`. |
