"""Read the running Ronghang risk client and publish the live book.

The desk scanner and the trading-server live-book service both use this.
Each publish is the same JSON object the desk already paints from.
"""

from __future__ import annotations

import ctypes
import json
import logging
import sys
import time

import live_positions as lp

_sink = None


def set_sink(sink) -> None:
    """Send publishes to ``sink(payload)``. None restores the scanner stdout."""
    global _sink
    _sink = sink


def emit(
    accounts: list[dict],
    positions: list[dict] | None,
    elapsed: float,
    fills: list[dict] | None = None,
    trades: list[dict] | None = None,
    orders: list[dict] | None = None,
    local_orders: list[dict] | None = None,
) -> None:
    def plain(row: dict) -> dict:
        return {key: value for key, value in row.items() if not str(key).startswith("_")}

    payload = {
        "accounts": [plain(row) for row in accounts],
        "elapsed": elapsed,
    }
    # Account money, and the 合计 持盈, is published before the position walk.
    # Leaving positions out keeps that paint on the account grid.
    if positions is not None:
        payload["positions"] = [plain(row) for row in positions]
    # Fills change when a trade opens or closes. The fast tick only moves 最新价,
    # which the desk already has on the position rows, so this stays off that path.
    if fills is not None:
        payload["fills"] = [plain(row) for row in fills]
    if trades is not None:
        payload["trades"] = [plain(row) for row in trades]
    if orders is not None:
        payload["orders"] = [plain(row) for row in orders]
    if local_orders is not None:
        payload["local_orders"] = [plain(row) for row in local_orders]
    if _sink is not None:
        _sink(payload)
        return
    # The frozen scanner's text stdout uses the system code page. Chinese such
    # as 买 then arrives as replacement diamonds. Write UTF-8 bytes instead.
    line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        sys.stdout.buffer.write(line)
        sys.stdout.buffer.flush()
    except BrokenPipeError:
        raise SystemExit(0)


def scan_once() -> None:
    """Locate every row, then reread those records several times a second."""
    pid = lp.find_pid()
    logging.info("scan client %s pid %s", lp.find_client(), pid)
    handle = lp.kernel32.OpenProcess(0x0410, False, pid)
    if not handle:
        raise SystemExit(f"无法读取融航进程（错误 {ctypes.get_last_error()}）。请用管理员身份运行。")
    try:
        need_details = True
        kept: dict = {}
        current_accounts: list = []
        current_positions: list = []
        last_tick = 0.0

        def pump(accounts: list) -> None:
            nonlocal last_tick
            now = time.perf_counter()
            if not accounts or now - last_tick < 0.05:
                return
            last_tick = now
            started = time.perf_counter()
            lp.retick_accounts(handle, accounts)
            emit(accounts, None, time.perf_counter() - started)
            lp.retick_positions(handle, current_positions)
            emit(accounts, current_positions, time.perf_counter() - started)

        def publish_deals(trades, orders, local_orders, elapsed: float) -> None:
            counted: dict[str, int] = {}
            for row in trades:
                counted[row["account"]] = counted.get(row["account"], 0) + 1
            logging.info("deals %s trades %s orders %s", len(trades), len(orders), counted)
            emit(
                current_accounts, current_positions, elapsed,
                None, trades, orders, local_orders,
            )

        def on_deals(trades, orders, local_orders) -> None:
            # This book is from the image just read. Skip an empty one so a
            # scan that started before Ronghang loaded 成交明细 cannot blank
            # rows a later read already showed.
            if not current_accounts or not (trades or orders or local_orders):
                return
            publish_deals(trades, orders, local_orders, 0.0)

        loaded_orders = False
        while True:
            try:
                if lp.find_pid() != pid:
                    raise SystemExit("融航风控端已重新打开")
            except SystemExit:
                raise
            except Exception:
                raise SystemExit("融航风控端没有打开")
            started = time.perf_counter()
            accounts, positions, fills, trades, orders, local_orders = lp.snapshot(
                handle, with_details=need_details, pump=pump, live_accounts=current_accounts,
                on_deals=on_deals,
            )
            if need_details:
                kept = lp.remember_prices(positions)
            else:
                lp.restore_prices(positions, kept)
            current_accounts = accounts
            current_positions = positions
            counted: dict[str, int] = {}
            for row in trades:
                counted[row["account"]] = counted.get(row["account"], 0) + 1
            logging.info(
                "located %s fills %s trades %s orders %s local %s",
                len(fills), len(trades), len(orders), len(local_orders), counted,
            )
            # Publish the located book first. The P&L reread can sit on the
            # monitor logs, and the desk should not wait on that for the first paint.
            emit(accounts, positions, time.perf_counter() - started, fills, trades, orders, local_orders)
            lp.retick(handle, accounts, positions)
            emit(accounts, positions, time.perf_counter() - started, fills, trades, orders, local_orders)
            if not loaded_orders:
                # First pass asks the risk client for every account. Later
                # passes only ask again when that account's money shows a new
                # fill or a new working order.
                loaded_orders = True
                logging.info("order load begin")

                def pull() -> None:
                    pulled_trades, pulled_orders, pulled_local = lp.pack_deals({}, {}, {})
                    publish_deals(pulled_trades, pulled_orders, pulled_local, 0.0)

                lp.load_missing_orders(on_progress=pull)
                logging.info("order load end")
                started = time.perf_counter()
                trades, orders, local_orders = lp.deal_book(
                    handle, pump=pump, live_accounts=accounts,
                )
                publish_deals(trades, orders, local_orders, time.perf_counter() - started)
                lp.retick(handle, accounts, positions)
                lp.accounts_to_refresh(accounts, baseline=True)
            deadline = time.perf_counter() + 60
            # Ronghang keeps 成交明细 only for the account it last queried.
            # Keep rereading that book through the pause. One look used to
            # leave the grid on 无成交 until the next full scan.
            deals_at = time.perf_counter()
            moved = False
            while time.perf_counter() < deadline:
                if time.perf_counter() >= deals_at:
                    started = time.perf_counter()
                    trades, orders, local_orders = lp.deal_book(
                        handle, pump=pump, live_accounts=accounts,
                    )
                    publish_deals(trades, orders, local_orders, time.perf_counter() - started)
                    due = lp.accounts_to_refresh(accounts)
                    if due:
                        ok = bool(lp.load_missing_orders(due[:1], force=True))
                        lp.note_order_refresh(due[0], ok=ok)
                        started = time.perf_counter()
                        trades, orders, local_orders = lp.deal_book(
                            handle, pump=pump, live_accounts=accounts,
                        )
                        publish_deals(trades, orders, local_orders, time.perf_counter() - started)
                    deals_at = time.perf_counter() + 2
                    continue
                started = time.perf_counter()
                try:
                    if lp.find_pid() != pid:
                        raise SystemExit("融航风控端已重新打开")
                except SystemExit:
                    raise
                except Exception:
                    raise SystemExit("融航风控端没有打开")
                if not lp.retick_accounts(handle, accounts):
                    moved = True
                    break
                emit(accounts, None, time.perf_counter() - started)
                if not lp.retick_positions(handle, positions):
                    moved = True
                    break
                elapsed = time.perf_counter() - started
                emit(accounts, positions, elapsed)
                pause = 0.05 - elapsed
                if pause > 0:
                    time.sleep(pause)
            need_details = moved
    finally:
        lp.kernel32.CloseHandle(handle)
