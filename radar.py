# -*- coding: utf-8 -*-
"""母层观测 · 边际雷达.

Watch the live Ronghang book, compute the same 边际波动贡献 shares as
风贡时序, and record a crossing when a product or sector goes through
the warning line or comes back. Each event names the account holding
change that moved the share, when that change is what put the book
across the line.
"""
from __future__ import annotations

import json
import logging
import math
import re
import ssl
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path

LOG = logging.getLogger("radar")

MODEL_URL = "https://8.154.33.143/ma/api/mom-analysis/var-sandbox?nocache=1"
DROP_ACCOUNT = "665300200077"
PRODUCT_SOFT = 30.0
PRODUCT_HARD = 50.0
SECTOR_SOFT = 50.0
SECTOR_HARD = 65.0
HYSTERESIS = 0.8
LOOKBACK = 180.0
SAMPLE_KEEP = 720
EVENT_KEEP = 400
TAPE_KEEP = 480
COOLDOWN = 90.0
DUST = 1000
OPTION = re.compile(r"^[A-Za-z]{1,3}\d{3,4}(?:[CP]\d+|-[CP]-\d+)$")
PROD_NAMES = {
    "C": "玉米", "CS": "淀粉", "WH": "强麦", "PM": "普麦", "RR": "粳米", "RI": "早籼稻", "JR": "粳稻", "LR": "晚籼稻",
    "A": "黄大豆1号", "B": "黄大豆2号", "M": "豆粕", "Y": "豆油", "RM": "菜籽粕", "OI": "菜籽油", "RS": "油菜籽", "PK": "花生", "P": "棕榈油",
    "SR": "白糖", "CF": "棉花", "CY": "棉纱", "LG": "原木", "SP": "纸浆", "OP": "双胶纸",
    "AP": "苹果", "CJ": "红枣", "LH": "生猪", "JD": "鸡蛋",
    "AU": "黄金", "AG": "白银", "PT": "铂", "PD": "钯",
    "CU": "沪铜", "BC": "国际铜", "AL": "沪铝", "AO": "氧化铝", "AD": "铝合金", "ZN": "沪锌", "PB": "沪铅", "NI": "沪镍", "SN": "沪锡",
    "LC": "碳酸锂", "PS": "多晶硅", "SI": "工业硅",
    "I": "铁矿石", "SF": "硅铁", "SM": "锰硅", "RB": "螺纹钢", "HC": "热卷", "SS": "不锈钢", "WR": "线材",
    "JM": "焦煤", "J": "煤炭", "ZC": "动力煤", "FG": "玻璃", "BB": "胶合板", "FB": "纤维板",
    "SC": "原油", "FU": "燃料油", "LU": "低硫燃料油", "PG": "液化石油气", "BU": "沥青",
    "TA": "PTA", "EG": "乙二醇", "PF": "短纤", "PR": "瓶片", "PL": "丙烯", "PP": "聚丙烯", "L": "塑料",
    "BZ": "纯苯", "PX": "对二甲苯", "EB": "苯乙烯",
    "RU": "天然橡胶", "BR": "丁二烯橡胶", "NR": "20号胶",
    "SA": "纯碱", "SH": "烧碱", "V": "PVC", "UR": "尿素", "MA": "甲醇",
    "EC": "航运指数",
    "IH": "上证50", "IF": "沪深300", "IC": "中证500", "IM": "中证1000", "MO": "中证1000期权",
    "TS": "2年期国债", "TF": "5年期国债", "T": "10年期国债", "TL": "30年期国债",
}
PROD_SECTOR = {
    "C": "农产", "CS": "农产", "WH": "农产", "PM": "农产", "RR": "农产", "RI": "农产", "JR": "农产", "LR": "农产",
    "A": "农产", "B": "农产", "M": "农产", "Y": "农产", "RM": "农产", "OI": "农产", "RS": "农产", "PK": "农产", "P": "农产",
    "SR": "农产", "CF": "农产", "CY": "农产", "LG": "农产", "SP": "农产", "OP": "农产",
    "AP": "生鲜", "CJ": "生鲜", "LH": "生鲜", "JD": "生鲜",
    "AU": "贵金属", "AG": "贵金属", "PT": "贵金属", "PD": "贵金属",
    "CU": "有色", "BC": "有色", "AL": "有色", "AO": "有色", "AD": "有色", "ZN": "有色", "PB": "有色", "NI": "有色", "SN": "有色",
    "LC": "新能源", "PS": "新能源", "SI": "新能源",
    "I": "黑色", "SF": "黑色", "SM": "黑色", "RB": "黑色", "HC": "黑色", "SS": "黑色", "WR": "黑色",
    "JM": "黑色", "J": "黑色", "ZC": "黑色", "FG": "黑色", "BB": "黑色", "FB": "黑色",
    "SC": "能源化工", "FU": "能源化工", "LU": "能源化工", "PG": "能源化工", "BU": "能源化工",
    "TA": "能源化工", "EG": "能源化工", "PF": "能源化工", "PR": "能源化工", "PL": "能源化工", "PP": "能源化工", "L": "能源化工",
    "BZ": "能源化工", "PX": "能源化工", "EB": "能源化工",
    "RU": "能源化工", "BR": "能源化工", "NR": "能源化工",
    "SA": "能源化工", "SH": "能源化工", "V": "能源化工", "UR": "能源化工", "MA": "能源化工",
    "EC": "航运",
    "IH": "股指", "IF": "股指", "IC": "股指", "IM": "股指", "MO": "股指",
    "TS": "国债", "TF": "国债", "T": "国债", "TL": "国债",
}
GROUPS = ("all", "rc", "rx")
GROUP_LABEL = {"all": "全部", "rc": "RC", "rx": "RX"}

_lock = threading.Lock()
_cond = threading.Condition(_lock)
_store: Path | None = None
_model = {"ready": False, "as_of": "", "sigma": {}, "pairs": {}, "loaded_at": 0.0}
_state = {
    "seq": 0,
    "events": [],
    "samples": {group: [] for group in GROUPS},
    "armed": {group: {} for group in GROUPS},
    "now": {group: None for group in GROUPS},
    "tape": {group: {"t": [], "stamps": [], "products": {}, "sectors": {}} for group in GROUPS},
    "last_fire": {},
    "model_error": "",
}


def js_round(value: float) -> int:
    return math.floor(float(value) + 0.5)


def _round2(value: float) -> float:
    return js_round(value * 100) / 100


def product_of(instrument: str) -> str:
    end = 0
    text = instrument or ""
    while end < len(text) and text[end].isalpha():
        end += 1
    return text[:end].upper()


def is_option(instrument: str) -> bool:
    return bool(OPTION.match(instrument or ""))


def product_label(code: str) -> str:
    name = PROD_NAMES.get(code)
    return f"{code} {name}" if name else code


def sector_of(code: str) -> str:
    return PROD_SECTOR.get(code, "其他")


def _ssl():
    return ssl._create_unverified_context()


def load_model(force: bool = False) -> bool:
    now = time.time()
    if _model["ready"] and not force and now - float(_model.get("loaded_at") or 0) < 30 * 60:
        return True
    try:
        request = urllib.request.Request(MODEL_URL, headers={"User-Agent": "mom-live-radar/1", "Accept": "application/json"})
        with urllib.request.urlopen(request, context=_ssl(), timeout=40) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:
        _state["model_error"] = str(exc) or "组合VaR模型没有取到"
        LOG.exception("radar model")
        return bool(_model["ready"])
    products = payload.get("products") or []
    matrix = payload.get("corrMatrix") or []
    sigma = {}
    codes = []
    for product in products:
        code = str(product.get("prod") or "")
        if not code:
            continue
        sigma[code] = float(product.get("sigma") or 0)
        codes.append(code)
    pairs = {}
    for i, left in enumerate(codes):
        row = matrix[i] if i < len(matrix) else []
        for j in range(i + 1, len(codes)):
            value = float(row[j] or 0) if j < len(row) else 0.0
            if not value:
                continue
            right = codes[j]
            key = (left, right) if left < right else (right, left)
            pairs[key] = value
    if not sigma:
        _state["model_error"] = "组合VaR模型没有品种"
        return bool(_model["ready"])
    _model["sigma"] = sigma
    _model["pairs"] = pairs
    _model["as_of"] = str(payload.get("date") or "")
    _model["ready"] = True
    _model["loaded_at"] = now
    _state["model_error"] = ""
    return True


def _corr(left: str, right: str) -> float:
    if left == right:
        return 1.0
    if left > right:
        left, right = right, left
    return float(_model["pairs"].get((left, right), 0.0))


def report_positions(positions: list) -> list:
    kept = []
    for row in positions or []:
        account = str(row.get("account") or "")
        broker = str(row.get("broker") or "")
        text = account + broker
        upper = text.upper()
        if "GUOXIN" in upper or "GUOSEN" in upper or "国信" in text:
            continue
        if account.strip() == DROP_ACCOUNT:
            continue
        instrument = str(row.get("instrument") or "")
        if "&" in instrument or instrument.count("-") >= 2:
            continue
        kept.append(row)
    return kept


def in_group(account: str, group: str) -> bool:
    name = str(account or "").strip().lower()
    if group in ("rc", "rx"):
        return name.startswith(group)
    return True


def signed_position(row: dict, mults: dict | None = None) -> tuple[str, float, float] | None:
    instrument = str(row.get("instrument") or "")
    if not instrument or is_option(instrument):
        return None
    product = product_of(instrument)
    if not product:
        return None
    side = row.get("side")
    sign = 1 if side == "买" else -1 if side == "卖" else 0
    if not sign:
        return None
    volume = float(row.get("volume") or 0)
    value = float(row.get("market_value") or 0)
    if value <= 0:
        last = float(row.get("last_price") or 0)
        mult = float(row.get("mult") or 0)
        if not mult and mults:
            mult = float(mults.get(instrument) or 0)
        if last > 0 and mult > 0 and volume:
            value = last * mult * volume
    return product, sign * value, sign * volume


def live_book_from_accounts(acct_mv: dict[str, dict[str, float]]) -> list[dict]:
    totals: dict[str, float] = {}
    for products in acct_mv.values():
        for product, mv in products.items():
            totals[product] = totals.get(product, 0.0) + mv
    book = []
    for product, mv in totals.items():
        rounded = js_round(mv)
        if abs(rounded) <= DUST:
            continue
        book.append({"prod": product, "mv": rounded})
    book.sort(key=lambda item: abs(item["mv"]), reverse=True)
    return book


def snapshot_shares(book: list[dict]) -> dict | None:
    if not book or not _model["ready"]:
        return None
    codes = [row["prod"] for row in book]
    dv = [float(_model["sigma"].get(code, 0.0)) * row["mv"] for code, row in zip(codes, book)]
    weights = []
    for i, code in enumerate(codes):
        if dv[i] == 0:
            weights.append(0.0)
            continue
        cov = 0.0
        for j, other in enumerate(codes):
            cov += dv[j] * _corr(code, other)
        weights.append(abs(dv[i] * cov))
    product: dict[str, float] = {}
    sector: dict[str, float] = {}
    total = 0.0
    for row, weight in zip(book, weights):
        if weight < 1:
            continue
        code = row["prod"]
        product[code] = product.get(code, 0.0) + weight
        name = sector_of(code)
        sector[name] = sector.get(name, 0.0) + weight
        total += weight
    if total <= 0:
        return {"product": {}, "sector": {}, "maxProduct": 0.0, "maxSector": 0.0}
    shares_p = {code: _round2(weight / total * 100) for code, weight in product.items()}
    shares_s = {name: _round2(weight / total * 100) for name, weight in sector.items()}
    return {
        "product": shares_p,
        "sector": shares_s,
        "maxProduct": max(shares_p.values(), default=0.0),
        "maxSector": max(shares_s.values(), default=0.0),
    }


def _holdings(positions: list, group: str, mults: dict | None) -> dict:
    acct_mv: dict[str, dict[str, float]] = {}
    acct_lots: dict[str, dict[str, float]] = {}
    for row in report_positions(positions):
        account = str(row.get("account") or "").strip()
        if not account or not in_group(account, group):
            continue
        signed = signed_position(row, mults)
        if signed is None:
            continue
        product, mv, lots = signed
        bucket_mv = acct_mv.setdefault(account, {})
        bucket_lots = acct_lots.setdefault(account, {})
        bucket_mv[product] = bucket_mv.get(product, 0.0) + mv
        bucket_lots[product] = bucket_lots.get(product, 0.0) + lots
    return {"mv": acct_mv, "lots": acct_lots}


def _lines_for(kind: str) -> tuple[tuple[str, float], ...]:
    if kind == "product":
        return (("soft", PRODUCT_SOFT), ("hard", PRODUCT_HARD))
    return (("soft", SECTOR_SOFT), ("hard", SECTOR_HARD))


def _share_of(snap: dict, kind: str, name: str) -> float:
    table = snap.get("product") if kind == "product" else snap.get("sector")
    return float((table or {}).get(name) or 0.0)


def _armed_key(kind: str, name: str, level: str) -> str:
    return f"{kind}|{name}|{level}"


def _clock(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%H:%M:%S")


def _day_clock(stamp: float) -> str:
    return datetime.fromtimestamp(stamp).strftime("%m-%d %H:%M:%S")


def _products_for(kind: str, name: str, before: dict, after: dict) -> set[str]:
    if kind == "product":
        return {name}
    codes = set()
    for hold in (before.get("hold") or {}, after.get("hold") or {}):
        for products in (hold.get("mv") or {}).values():
            for code in products:
                if sector_of(code) == name:
                    codes.add(code)
    return codes


def _lot_map(hold: dict, account: str) -> dict:
    return ((hold.get("lots") or {}).get(account) or {})


def _mv_map(hold: dict, account: str) -> dict:
    return ((hold.get("mv") or {}).get(account) or {})


def _any_lot_change(before: dict, after: dict) -> bool:
    before_hold = before.get("hold") or {}
    after_hold = after.get("hold") or {}
    accounts = set(before_hold.get("lots") or {}) | set(after_hold.get("lots") or {})
    for account in accounts:
        names_before = _lot_map(before_hold, account)
        names_after = _lot_map(after_hold, account)
        for product in set(names_before) | set(names_after):
            if abs(float(names_after.get(product) or 0) - float(names_before.get(product) or 0)) >= 0.5:
                return True
    return False


def _account_deltas(kind: str, name: str, before: dict, after: dict) -> list[dict]:
    products = _products_for(kind, name, before, after)
    before_hold = before.get("hold") or {}
    after_hold = after.get("hold") or {}
    accounts = set(before_hold.get("lots") or {}) | set(after_hold.get("lots") or {})
    rows = []
    for account in accounts:
        lots_before = 0.0
        lots_after = 0.0
        mv_before = 0.0
        mv_after = 0.0
        any_lots = 0.0
        names_before = _lot_map(before_hold, account)
        names_after = _lot_map(after_hold, account)
        for product in set(names_before) | set(names_after):
            delta = float(names_after.get(product) or 0) - float(names_before.get(product) or 0)
            any_lots += abs(delta)
        for product in products:
            lots_before += float(names_before.get(product) or 0)
            lots_after += float(names_after.get(product) or 0)
            mv_before += float(_mv_map(before_hold, account).get(product) or 0)
            mv_after += float(_mv_map(after_hold, account).get(product) or 0)
        lots_delta = lots_after - lots_before
        mv_delta = mv_after - mv_before
        if abs(lots_delta) < 0.5 and abs(mv_delta) < 5000 and any_lots < 0.5:
            continue
        moved = []
        for product in set(names_before) | set(names_after):
            delta = float(names_after.get(product) or 0) - float(names_before.get(product) or 0)
            if abs(delta) >= 0.5:
                moved.append({"prod": product, "lots_delta": js_round(delta)})
        moved.sort(key=lambda item: abs(item["lots_delta"]), reverse=True)
        rows.append({
            "account": account,
            "lots_before": js_round(lots_before),
            "lots_after": js_round(lots_after),
            "lots_delta": js_round(lots_delta if abs(lots_delta) >= 0.5 else (moved[0]["lots_delta"] if moved else 0)),
            "mv_before": js_round(mv_before),
            "mv_after": js_round(mv_after),
            "mv_delta": js_round(mv_delta),
            "moved": moved[:6],
        })
    rows.sort(key=lambda item: abs(item["lots_delta"]) * 1_000_000 + abs(item["mv_delta"]), reverse=True)
    return rows


def _undo_share(kind: str, name: str, after: dict, account: str) -> float | None:
    hold_mv = {acct: dict(parts) for acct, parts in ((after.get("hold") or {}).get("mv") or {}).items()}
    before_mv = ((after.get("base") or {}).get("mv") or {}).get(account) or {}
    if before_mv:
        hold_mv[account] = dict(before_mv)
    else:
        hold_mv.pop(account, None)
    snap = snapshot_shares(live_book_from_accounts(hold_mv))
    if snap is None:
        return None
    return _share_of(snap, kind, name)


def _lookback_sample(group: str, now: float) -> dict | None:
    samples = _state["samples"].get(group) or []
    if not samples:
        return None
    chosen = samples[0]
    for sample in samples:
        if now - float(sample.get("t") or 0) <= LOOKBACK:
            chosen = sample
            break
        chosen = sample
    return chosen


def _cause_text(event: dict) -> str:
    label = event.get("label") or event.get("name")
    group = GROUP_LABEL.get(event.get("group") or "all", "")
    action = "越过" if event.get("action") == "cross_up" else "回到线下"
    line = event.get("line")
    before = event.get("before")
    after = event.get("after")
    accounts = event.get("accounts") or []
    lead = accounts[0] if accounts else None
    prefix = f"{event.get('clock')} {group} "
    move = f"{label} 风贡 {before:.1f}% → {after:.1f}%，{action} {line:.0f}%"
    if lead and abs(lead.get("lots_delta") or 0) >= 1:
        moved = (lead.get("moved") or [{}])[0]
        prod = moved.get("prod") or event.get("name")
        prod_label = product_label(prod) if event.get("kind") == "sector" or moved.get("prod") else label
        lots_before = lead.get("lots_before") or 0
        lots_delta = lead.get("lots_delta") or 0
        if moved:
            lots_delta = moved.get("lots_delta") or lots_delta
        if lots_delta > 0 and lots_before >= 0:
            verb = "加多/开多"
        elif lots_delta < 0 and lots_before <= 0:
            verb = "加空/开空"
        elif lots_delta < 0:
            verb = "减多/平多"
        else:
            verb = "减空/平空"
        who = str(lead.get("account") or "").upper()
        return f"{prefix}{who} {verb} {prod_label} {lots_delta:+.0f}手，组合 {move}"
    if event.get("cause") == "price":
        return f"{prefix}价格变动推动组合{move}"
    return f"{prefix}组合{move}"


def _notify_worthy(event: dict) -> bool:
    if event.get("level") == "hard":
        return True
    if event.get("action") == "cross_up":
        return True
    return False


def _record_event(event: dict) -> None:
    _state["seq"] = int(_state.get("seq") or 0) + 1
    event["seq"] = _state["seq"]
    event["id"] = f"{int(event['t'])}-{event['seq']}"
    event["notify"] = _notify_worthy(event)
    event["summary"] = _cause_text(event)
    _state["events"].append(event)
    if len(_state["events"]) > EVENT_KEEP:
        _state["events"] = _state["events"][-EVENT_KEEP:]
    _save_locked()
    if event["notify"]:
        _cond.notify_all()
    LOG.info("radar %s", event["summary"])


def _detect_group(group: str, sample: dict) -> None:
    prev_samples = _state["samples"].get(group) or []
    if not prev_samples:
        armed = {}
        snap = sample["snap"]
        for kind in ("product", "sector"):
            table = snap.get("product") if kind == "product" else snap.get("sector")
            for name, share in (table or {}).items():
                for level, line in _lines_for(kind):
                    armed[_armed_key(kind, name, level)] = share >= line
        _state["armed"][group] = armed
        return
    prev = prev_samples[-1]
    lookback = _lookback_sample(group, sample["t"]) or prev
    base = prev
    if not _any_lot_change(prev, sample):
        base = lookback
    sample["base"] = {"mv": (base.get("hold") or {}).get("mv") or {}, "lots": (base.get("hold") or {}).get("lots") or {}}
    armed = _state["armed"].setdefault(group, {})
    names = {"product": set(), "sector": set()}
    for snap in (prev["snap"], sample["snap"]):
        names["product"].update((snap.get("product") or {}).keys())
        names["sector"].update((snap.get("sector") or {}).keys())
    for kind in ("product", "sector"):
        for name in names[kind]:
            before = _share_of(prev["snap"], kind, name)
            after = _share_of(sample["snap"], kind, name)
            for level, line in _lines_for(kind):
                key = _armed_key(kind, name, level)
                was = bool(armed.get(key))
                if not was and after >= line:
                    action = "cross_up"
                    armed[key] = True
                elif was and after < line - HYSTERESIS:
                    action = "cross_down"
                    armed[key] = False
                else:
                    if after >= line:
                        armed[key] = True
                    continue
                fire_key = f"{group}|{key}|{action}"
                last = float(_state["last_fire"].get(fire_key) or 0)
                if sample["t"] - last < COOLDOWN:
                    continue
                _state["last_fire"][fire_key] = sample["t"]
                probe_before = dict(base)
                probe_before["snap"] = base.get("snap") or prev["snap"]
                accounts = _account_deltas(kind, name, probe_before, sample)
                for row in accounts:
                    undone = _undo_share(kind, name, sample, row["account"])
                    row["share_if_undone"] = None if undone is None else _round2(undone)
                    if action == "cross_up":
                        row["caused"] = undone is not None and undone < line
                    else:
                        row["caused"] = undone is not None and undone >= line
                lot_moved = any(abs(row.get("lots_delta") or 0) >= 1 for row in accounts)
                if lot_moved and any(row.get("caused") for row in accounts):
                    cause = "holding"
                elif lot_moved:
                    cause = "mixed"
                else:
                    cause = "price"
                label = product_label(name) if kind == "product" else name
                event = {
                    "t": sample["t"],
                    "clock": _clock(sample["t"]),
                    "when": _day_clock(sample["t"]),
                    "group": group,
                    "kind": kind,
                    "name": name,
                    "label": label,
                    "action": action,
                    "level": level,
                    "line": line,
                    "before": _round2(before),
                    "after": _round2(after),
                    "cause": cause,
                    "accounts": accounts[:8],
                }
                _record_event(event)


def _push_tape(group: str, sample: dict) -> None:
    tape = _state["tape"][group]
    stamp = sample["t"]
    minute = datetime.fromtimestamp(stamp).strftime("%H:%M")
    if tape["stamps"] and datetime.fromtimestamp(tape["stamps"][-1]).strftime("%H:%M") == minute:
        tape["stamps"][-1] = stamp
        tape["t"][-1] = minute
        replace = True
    else:
        tape["stamps"].append(stamp)
        tape["t"].append(minute)
        replace = False
    snap = sample["snap"]
    watch_p = set()
    watch_s = set()
    for event in _state["events"]:
        if event.get("group") != group:
            continue
        if event.get("kind") == "product":
            watch_p.add(event.get("name"))
        else:
            watch_s.add(event.get("name"))
    for code, share in (snap.get("product") or {}).items():
        if share >= 20:
            watch_p.add(code)
    for name, share in (snap.get("sector") or {}).items():
        if share >= 35:
            watch_s.add(name)
    for code in watch_p:
        series = tape["products"].setdefault(code, [0.0] * (len(tape["t"]) - 1))
        value = float((snap.get("product") or {}).get(code) or 0)
        if replace and series:
            series[-1] = value
        else:
            while len(series) < len(tape["t"]) - 1:
                series.append(0.0)
            series.append(value)
    for name in watch_s:
        series = tape["sectors"].setdefault(name, [0.0] * (len(tape["t"]) - 1))
        value = float((snap.get("sector") or {}).get(name) or 0)
        if replace and series:
            series[-1] = value
        else:
            while len(series) < len(tape["t"]) - 1:
                series.append(0.0)
            series.append(value)
    if len(tape["t"]) > TAPE_KEEP:
        cut = len(tape["t"]) - TAPE_KEEP
        tape["t"] = tape["t"][cut:]
        tape["stamps"] = tape["stamps"][cut:]
        for table in (tape["products"], tape["sectors"]):
            for key, series in list(table.items()):
                table[key] = series[cut:]
                if not any(table[key]):
                    table.pop(key, None)


def _save_locked() -> None:
    if _store is None:
        return
    payload = {
        "seq": _state["seq"],
        "events": _state["events"][-EVENT_KEEP:],
        "armed": _state["armed"],
        "last_fire": _state["last_fire"],
    }
    path = _store / "radar_events.json"
    tmp = path.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        LOG.exception("radar save")


def start(store_dir: Path) -> None:
    global _store
    _store = Path(store_dir)
    _store.mkdir(parents=True, exist_ok=True)
    path = _store / "radar_events.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        payload = {}
    with _lock:
        _state["seq"] = int(payload.get("seq") or 0)
        _state["events"] = list(payload.get("events") or [])[-EVENT_KEEP:]
        armed = payload.get("armed") or {}
        for group in GROUPS:
            _state["armed"][group] = dict(armed.get(group) or {})
        _state["last_fire"] = dict(payload.get("last_fire") or {})
    load_model(force=True)


def observe(book: dict) -> None:
    if not book or not book.get("ok"):
        return
    if not load_model():
        return
    positions = list(book.get("positions") or [])
    contracts = book.get("contracts") or {}
    mults = contracts.get("mults") or {}
    now = time.time()
    with _lock:
        for group in GROUPS:
            hold = _holdings(positions, group, mults)
            snap = snapshot_shares(live_book_from_accounts(hold["mv"]))
            if snap is None:
                continue
            sample = {"t": now, "as_of": float(book.get("as_of") or now), "snap": snap, "hold": hold}
            _detect_group(group, sample)
            samples = _state["samples"][group]
            samples.append(sample)
            if len(samples) > SAMPLE_KEEP:
                del samples[: len(samples) - SAMPLE_KEEP]
            _state["now"][group] = {
                "product": snap["product"],
                "sector": snap["sector"],
                "maxProduct": snap["maxProduct"],
                "maxSector": snap["maxSector"],
                "as_of": sample["as_of"],
            }
            _push_tape(group, sample)


def _above(group: str) -> list[dict]:
    now = _state["now"].get(group) or {}
    rows = []
    for code, share in (now.get("product") or {}).items():
        if share >= PRODUCT_SOFT:
            rows.append({
                "kind": "product",
                "name": code,
                "label": product_label(code),
                "share": share,
                "line": PRODUCT_HARD if share >= PRODUCT_HARD else PRODUCT_SOFT,
                "level": "hard" if share >= PRODUCT_HARD else "soft",
            })
    for name, share in (now.get("sector") or {}).items():
        if share >= SECTOR_SOFT:
            rows.append({
                "kind": "sector",
                "name": name,
                "label": name,
                "share": share,
                "line": SECTOR_HARD if share >= SECTOR_HARD else SECTOR_SOFT,
                "level": "hard" if share >= SECTOR_HARD else "soft",
            })
    rows.sort(key=lambda item: item["share"], reverse=True)
    return rows


def payload(group: str = "all", after: int = 0) -> dict:
    group = group if group in GROUPS else "all"
    with _lock:
        events = [event for event in _state["events"] if event.get("group") == group]
        if after:
            fresh = [event for event in _state["events"] if int(event.get("seq") or 0) > after]
        else:
            fresh = events[-80:]
        now = dict(_state["now"].get(group) or {})
        tape = _state["tape"].get(group) or {"t": [], "stamps": [], "products": {}, "sectors": {}}
        return {
            "ok": True,
            "seq": int(_state.get("seq") or 0),
            "group": group,
            "model_as_of": _model.get("as_of") or "",
            "model_error": _state.get("model_error") or "",
            "now": now,
            "above": _above(group),
            "events": events[-80:],
            "fresh": fresh[-40:],
            "tape": {
                "t": list(tape.get("t") or []),
                "products": {key: list(values) for key, values in (tape.get("products") or {}).items()},
                "sectors": {key: list(values) for key, values in (tape.get("sectors") or {}).items()},
            },
            "lines": {
                "product_soft": PRODUCT_SOFT,
                "product_hard": PRODUCT_HARD,
                "sector_soft": SECTOR_SOFT,
                "sector_hard": SECTOR_HARD,
            },
        }


def wait_notify(after: int, timeout: float = 45.0) -> dict:
    deadline = time.time() + max(1.0, timeout)
    with _cond:
        while True:
            events = [
                event for event in _state["events"]
                if int(event.get("seq") or 0) > after and event.get("notify")
            ]
            if events:
                return {"ok": True, "seq": int(_state.get("seq") or 0), "events": events[-10:]}
            remaining = deadline - time.time()
            if remaining <= 0:
                return {"ok": True, "seq": int(_state.get("seq") or 0), "events": [], "unchanged": True}
            _cond.wait(remaining)


def reset_for_test() -> None:
    with _lock:
        _state["seq"] = 0
        _state["events"] = []
        _state["samples"] = {group: [] for group in GROUPS}
        _state["armed"] = {group: {} for group in GROUPS}
        _state["now"] = {group: None for group in GROUPS}
        _state["tape"] = {group: {"t": [], "stamps": [], "products": {}, "sectors": {}} for group in GROUPS}
        _state["last_fire"] = {}
