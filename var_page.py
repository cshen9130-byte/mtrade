"""Live VaR sandbox, the same chart as the risk-report 沙盒.

Positions and market value come from the Ronghang client's memory, so the
bars move with the live book. Volatility (20 days) and correlation (252 days)
come from the risk report's model. Freeze holds that book still so a bar can
be dragged without the next quote putting it back.
"""

from __future__ import annotations

import json
import logging
import math
import queue
import ssl
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import tkinter.ttk as ttk
import urllib.request

import app_paths
import live_positions as lp

LOG = logging.getLogger("var_page")

MODEL_URL = "https://8.154.33.143/ma/api/mom-analysis/var-sandbox?nocache=1"
NAV_URL = "https://8.154.33.143/ma/api/mom-analysis/product-nav"
Z_DEFAULT = 1.6449

LONG_BAR = "#60a5fa"
SHORT_BAR = "#f87171"
VAR_ORANGE = "#f97316"
PIE = (
    "#5470c6", "#91cc75", "#fac858", "#73c0de", "#3ba272", "#fc8452",
    "#9a60b4", "#ea7ccc", "#48b0f1", "#70d9a2", "#f7a35c", "#a0d8ef",
    "#c9b4d4", "#7cb5ec", "#f4a460", "#e4d354", "#2b908f", "#b0c4de",
    "#7798bf", "#aaeeee", "#d4e157", "#ffb74d", "#80cbc4", "#ce93d8", "#80deea",
)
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
PROD_CAT = {
    **{code: "商品" for code in PROD_SECTOR if PROD_SECTOR[code] not in ("股指", "国债")},
    "IH": "股指", "IF": "股指", "IC": "股指", "IM": "股指", "MO": "股指",
    "TS": "国债", "TF": "国债", "T": "国债", "TL": "国债",
}
SORTS = (
    ("按边际波动贡献", "marginal"),
    ("按持仓净市值", "mv_abs"),
    ("按市值（多先）", "mv"),
    ("按波动率", "sigma"),
    ("按品种代码", "prod"),
)
SORT_KEY = {label: key for label, key in SORTS}
ACCT_SORTS = (
    ("按账户边际贡献", "marginal"),
    ("按保证金占用", "margin"),
    ("账户名", "name"),
)
ACCT_SORT_KEY = {label: key for label, key in ACCT_SORTS}
MOD_BAR = "#f59e0b"

ROW_H = 32
NAME_W = 196
NUM_W = 274


def js_round(value: float) -> int:
    """Match JavaScript Math.round, which is what the risk report uses."""
    return math.floor(float(value) + 0.5)


def _cache_path():
    return app_paths.data_dir() / "var_model.json"


class RiskModel:
    """Daily vol and correlation. Positions are not part of this object."""

    def __init__(self) -> None:
        self.sigma: dict[str, float] = {}
        self.pairs: dict[tuple[str, str], float] = {}
        self.as_of = ""
        self.net_capital = 0.0
        self.z = Z_DEFAULT
        self.confidence = "95"
        self.vol_days = 20
        self.corr_days = 252
        self.ready = False

    def corr(self, left: str, right: str) -> float:
        if left == right:
            return 1.0
        if left > right:
            left, right = right, left
        return self.pairs.get((left, right), 0.0)

    def confidence_text(self) -> str:
        try:
            return f"{int(self.confidence) / 100:.2f}"
        except ValueError:
            return "0.95"


def _ssl_context():
    return ssl._create_unverified_context()


def _get_json(url: str, timeout: float) -> dict:
    request = urllib.request.Request(url, headers={"User-Agent": "mom-live"})
    with urllib.request.urlopen(request, context=_ssl_context(), timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def _model_from_payload(sandbox: dict, nav: dict | None) -> RiskModel:
    products = sandbox.get("products") or []
    matrix = sandbox.get("corrMatrix") or []
    model = RiskModel()
    model.as_of = str(sandbox.get("date") or "")
    model.z = float(sandbox.get("zScore") or Z_DEFAULT)
    model.confidence = str(sandbox.get("confidence") or "95")
    model.vol_days = int(sandbox.get("volDays") or 20)
    model.corr_days = int(sandbox.get("corrDays") or 252)
    codes = []
    for product in products:
        code = str(product.get("prod") or "")
        if not code:
            continue
        model.sigma[code] = float(product.get("sigma") or 0.0)
        codes.append(code)
    for i, left in enumerate(codes):
        row = matrix[i] if i < len(matrix) else []
        for j in range(i + 1, len(codes)):
            if j >= len(row):
                continue
            value = float(row[j] or 0.0)
            if not value:
                continue
            right = codes[j]
            key = (left, right) if left < right else (right, left)
            model.pairs[key] = value
    rows = (nav or {}).get("data") or []
    if rows and isinstance(rows[-1], dict):
        model.net_capital = float(rows[-1].get("cumCapital") or 0.0)
    model.ready = bool(model.sigma)
    return model


def fetch_model() -> RiskModel:
    sandbox = _get_json(MODEL_URL, 50)
    if not sandbox.get("ok"):
        raise RuntimeError(sandbox.get("error") or "var sandbox failed")
    nav = _get_json(NAV_URL, 25)
    model = _model_from_payload(sandbox, nav)
    if not model.ready:
        raise RuntimeError("var sandbox had no products")
    return model


def load_cached_model() -> RiskModel | None:
    path = _cache_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if payload.get("version") != 1:
        return None
    model = RiskModel()
    model.as_of = str(payload.get("as_of") or "")
    model.z = float(payload.get("z") or Z_DEFAULT)
    model.confidence = str(payload.get("confidence") or "95")
    model.vol_days = int(payload.get("vol_days") or 20)
    model.corr_days = int(payload.get("corr_days") or 252)
    model.net_capital = float(payload.get("net_capital") or 0.0)
    model.sigma = {str(key): float(value) for key, value in (payload.get("sigma") or {}).items()}
    for left, right, value in payload.get("pairs") or []:
        a, b = str(left), str(right)
        if a > b:
            a, b = b, a
        model.pairs[(a, b)] = float(value)
    model.ready = bool(model.sigma)
    return model if model.ready else None


def save_model(model: RiskModel) -> None:
    payload = {
        "version": 1,
        "as_of": model.as_of,
        "z": model.z,
        "confidence": model.confidence,
        "vol_days": model.vol_days,
        "corr_days": model.corr_days,
        "net_capital": model.net_capital,
        "sigma": model.sigma,
        "pairs": [[a, b, value] for (a, b), value in model.pairs.items()],
    }
    path = _cache_path()
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    temp.replace(path)


def _signed_position(row: dict) -> tuple[str, float, float] | None:
    """Product code, signed market value, signed lots. Options stay out."""
    instrument = row.get("instrument") or ""
    if not instrument or lp._is_option(instrument):
        return None
    product = lp.product_of(instrument).upper()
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
        if last > 0 and mult > 0 and volume:
            value = last * mult * volume
    return product, sign * value, sign * volume


def live_book(positions: list[dict]) -> list[dict]:
    """Net futures by product. Options stay out, the same cut as the sandbox API."""
    totals: dict[str, dict] = {}
    for row in positions:
        signed = _signed_position(row)
        if signed is None:
            continue
        product, mv, lots = signed
        slot = totals.setdefault(product, {"mv": 0.0, "lots": 0.0})
        slot["mv"] += mv
        slot["lots"] += lots
    book = []
    for product, slot in totals.items():
        mv = js_round(slot["mv"])
        if abs(mv) <= 1000:
            continue
        lots = js_round(slot["lots"])
        lot_mv = abs(mv) / abs(lots) if lots else float(abs(mv))
        book.append({"prod": product, "mv": mv, "lots": lots, "lot_mv": lot_mv})
    book.sort(key=lambda item: abs(item["mv"]), reverse=True)
    return book


def live_accounts(positions: list[dict]) -> list[dict]:
    """One row per account: margin, and each product's signed market value.

    Same cut as the risk-report sandbox. Accounts with 1,000 or less of
    margin are left out. A multiple on the row scales that account's
    product values inside the portfolio.
    """
    margins: dict[str, float] = {}
    contribs: dict[str, dict[str, float]] = {}
    for row in positions:
        signed = _signed_position(row)
        if signed is None:
            continue
        account = str(row.get("account") or "").strip()
        if not account:
            continue
        product, mv, _lots = signed
        bucket = contribs.setdefault(account, {})
        bucket[product] = bucket.get(product, 0.0) + mv
        margins[account] = margins.get(account, 0.0) + float(row.get("margin") or 0)
    accounts = []
    for account, used in margins.items():
        if used <= 1000:
            continue
        parts = []
        for product, mv in contribs.get(account, {}).items():
            rounded = js_round(mv)
            if rounded:
                parts.append({"prod": product, "mv": rounded})
        parts.sort(key=lambda item: abs(item["mv"]), reverse=True)
        accounts.append({"account": account, "margin": js_round(used), "contribs": parts})
    accounts.sort(key=lambda item: item["margin"], reverse=True)
    return accounts


def scaled_book(book: list[dict], accounts: list[dict], mults: dict[str, float]) -> list[dict]:
    """Product book after each account's multiple. 1× leaves the book as it is."""
    active = any(abs(mults.get(row["account"], 1.0) - 1.0) > 0.001 for row in accounts)
    if not active:
        return [dict(row) for row in book]
    totals: dict[str, float] = {}
    seen: set[str] = set()
    for acct in accounts:
        mult = mults.get(acct["account"], 1.0)
        for part in acct["contribs"]:
            prod = part["prod"]
            seen.add(prod)
            totals[prod] = totals.get(prod, 0.0) + part["mv"] * mult
    scaled = []
    for row in book:
        item = dict(row)
        if row["prod"] in seen:
            mv = js_round(totals.get(row["prod"], 0.0))
            lot = float(item.get("lot_mv") or 0)
            item["mv"] = mv
            item["lots"] = js_round(mv / lot) if lot else item["lots"]
        scaled.append(item)
    return scaled


def account_shares(
    accounts: list[dict],
    weights: dict[str, float],
    totals: dict[str, float] | None = None,
) -> dict[str, float]:
    """Each account's piece of product marginal risk, split by |market value|."""
    if totals is None:
        totals = {}
        for acct in accounts:
            for part in acct["contribs"]:
                totals[part["prod"]] = totals.get(part["prod"], 0.0) + abs(part["mv"])
    scores: dict[str, float] = {}
    for acct in accounts:
        score = 0.0
        for part in acct["contribs"]:
            total = totals.get(part["prod"], 0.0)
            if total > 0:
                score += abs(part["mv"]) / total * weights.get(part["prod"], 0.0)
        scores[acct["account"]] = score
    return scores


def sort_accounts(accounts: list[dict], how: str, scores: dict[str, float]) -> list[dict]:
    rows = list(accounts)
    if how == "margin":
        rows.sort(key=lambda row: row["margin"], reverse=True)
    elif how == "name":
        rows.sort(key=lambda row: row["account"].upper())
    else:
        rows.sort(key=lambda row: scores.get(row["account"], 0.0), reverse=True)
    return rows


def _account_label(account: str) -> str:
    text = account.strip()
    return text.upper() if text.isascii() else text


def _mult_text(mult: float) -> str:
    rounded = round(mult * 10) / 10
    if abs(rounded - round(rounded)) < 1e-9:
        return f"{int(round(rounded))}×"
    return f"{rounded:.1f}×"


def marginal_abs(rows: list[dict], model: RiskModel) -> list[float]:
    """|dv_i * (Corr dv)_i|, the pie weight on the risk report."""
    codes = [row["prod"] for row in rows]
    dv = [model.sigma.get(code, 0.0) * row["mv"] for code, row in zip(codes, rows)]
    weights = []
    for i, code in enumerate(codes):
        if dv[i] == 0:
            weights.append(0.0)
            continue
        cov = 0.0
        for j, other in enumerate(codes):
            cov += dv[j] * model.corr(code, other)
        weights.append(abs(dv[i] * cov))
    return weights


def portfolio_var(rows: list[dict], model: RiskModel) -> int:
    codes = [row["prod"] for row in rows]
    dv = [model.sigma.get(code, 0.0) * row["mv"] for code, row in zip(codes, rows)]
    variance = 0.0
    for i, code in enumerate(codes):
        if dv[i] == 0:
            continue
        for j, other in enumerate(codes):
            if dv[j] == 0:
                continue
            variance += dv[i] * dv[j] * model.corr(code, other)
    if variance <= 0:
        return 0
    return js_round(model.z * math.sqrt(variance))


def _component_vars(positions: list[dict], model: RiskModel) -> tuple[dict[str, float], dict[int, float]] | None:
    """Euler yuan shares of the live portfolio 1-day VaR, by account and by row.

    Same cut as the sandbox: futures only, and a product whose net market
    value rounds to 1,000 or less is left out. A product's piece is split
    across accounts, then across that account's rows of the product, so the
    rows of one account add up to the account. A negative number reduces the book.
    None when the model is not ready. Keys of the row map are id(row).
    """
    if not model.ready:
        return None
    by_acct: dict[str, dict[str, float]] = {}
    # id(row) -> (account, product, signed market value). One row is one contract.
    by_pos: dict[int, tuple[str, str, float]] = {}
    net: dict[str, float] = {}
    for row in positions:
        signed = _signed_position(row)
        if signed is None:
            continue
        product, mv, _lots = signed
        account = str(row.get("account") or "").strip()
        if not account:
            continue
        bucket = by_acct.setdefault(account, {})
        bucket[product] = bucket.get(product, 0.0) + mv
        by_pos[id(row)] = (account, product, mv)
        net[product] = net.get(product, 0.0) + mv

    products: list[tuple[str, int]] = []
    for product, mv in net.items():
        rounded = js_round(mv)
        if abs(rounded) <= 1000:
            continue
        products.append((product, rounded))
    accounts = {account: 0.0 for account in by_acct}
    rows = {key: 0.0 for key in by_pos}
    if not products:
        return accounts, rows

    codes = [code for code, _mv in products]
    net_mv = {code: mv for code, mv in products}
    dv = [model.sigma.get(code, 0.0) * net_mv[code] for code in codes]
    cov = [0.0] * len(codes)
    variance = 0.0
    for i, code in enumerate(codes):
        if dv[i] == 0:
            continue
        for j, other in enumerate(codes):
            if dv[j] == 0:
                continue
            term = dv[j] * model.corr(code, other)
            cov[i] += term
            variance += dv[i] * term
    if variance <= 0:
        return accounts, rows

    def split_rows(account: str, code: str, account_piece: float) -> None:
        parts: list[tuple[int, int]] = []
        for key, (owner, product, mv) in by_pos.items():
            if owner != account or product != code:
                continue
            rounded = js_round(mv)
            if rounded:
                parts.append((key, rounded))
        part_sum = sum(value for _key, value in parts)
        if part_sum == 0:
            owned = [
                key for key, (owner, product, mv) in by_pos.items()
                if owner == account and product == code and mv
            ]
            if owned:
                winner = max(owned, key=lambda key: abs(by_pos[key][2]))
                rows[winner] += account_piece
            return
        for key, rounded in parts:
            rows[key] += account_piece * (rounded / part_sum)

    sigma = math.sqrt(variance)
    for i, code in enumerate(codes):
        if dv[i] == 0:
            continue
        piece = model.z * dv[i] * cov[i] / sigma
        parts: list[tuple[str, int]] = []
        for account, bucket in by_acct.items():
            rounded = js_round(bucket.get(code, 0.0))
            if rounded:
                parts.append((account, rounded))
        part_sum = sum(value for _account, value in parts)
        if part_sum == 0:
            winner = max(by_acct, key=lambda account: abs(by_acct[account].get(code, 0.0)))
            if by_acct[winner].get(code, 0.0):
                accounts[winner] += piece
                split_rows(winner, code, piece)
            continue
        for account, rounded in parts:
            account_piece = piece * (rounded / part_sum)
            accounts[account] += account_piece
            split_rows(account, code, account_piece)
    return accounts, rows


def account_component_vars(positions: list[dict], model: RiskModel) -> dict[str, float]:
    """Each account's yuan share of the live portfolio 1-day VaR."""
    found = _component_vars(positions, model)
    if found is None:
        return {}
    accounts, _rows = found
    return accounts


def position_component_vars(positions: list[dict], model: RiskModel) -> dict[int, float]:
    """Each 当前持仓 row's yuan share of the live portfolio 1-day VaR.

    Keyed by id(row). Rows of one account add up to that account's VaR.
    """
    found = _component_vars(positions, model)
    if found is None:
        return {}
    _accounts, rows = found
    return rows


def own_component_vars(positions: list[dict], model: RiskModel) -> tuple[dict[str, float], dict[int, float]]:
    """Same Euler split as `_component_vars`, with each account as the portfolio.

    An account's value is that account's standalone 1-day VaR. A row's value
    is its share of its own account, so the rows of one account add up to
    the account. Keys of the row map are id(row). Empty maps when the model
    is not ready.
    """
    accounts: dict[str, float] = {}
    rows: dict[int, float] = {}
    if not model.ready:
        return accounts, rows
    grouped: dict[str, list[dict]] = {}
    for row in positions:
        account = str(row.get("account") or "").strip()
        if not account:
            continue
        grouped.setdefault(account, []).append(row)
    for account, book in grouped.items():
        found = _component_vars(book, model)
        if found is None:
            continue
        acct_values, row_values = found
        accounts[account] = float(acct_values.get(account, 0.0))
        rows.update(row_values)
    return accounts, rows


def component_shares(values: dict[str, float], accounts: list[str]) -> dict[str, float]:
    """var / sum(var) as a fraction. Shown to 0.01%, the rows add to 100%."""
    picked = [float(values.get(name, 0.0)) for name in accounts]
    total = math.fsum(picked)
    if not accounts or total == 0:
        return {name: 0.0 for name in accounts}
    scaled = [value / total * 10000.0 for value in picked]
    floors = [math.floor(item + 1e-9) for item in scaled]
    fracs = [item - base for item, base in zip(scaled, floors)]
    leftover = 10000 - sum(floors)
    if abs(leftover) > len(picked):
        return {name: value / total for name, value in zip(accounts, picked)}
    if leftover > 0:
        order = sorted(range(len(picked)), key=lambda i: (fracs[i], abs(picked[i])), reverse=True)
        for step in range(leftover):
            floors[order[step % len(order)]] += 1
    elif leftover < 0:
        order = sorted(range(len(picked)), key=lambda i: (fracs[i], abs(picked[i])))
        for step in range(-leftover):
            floors[order[step % len(order)]] -= 1
    return {accounts[i]: floors[i] / 10000.0 for i in range(len(accounts))}


def sort_codes(rows: list[dict], how: str, model: RiskModel) -> list[str]:
    ordered = list(rows)
    if how == "mv":
        ordered.sort(key=lambda row: row["mv"], reverse=True)
    elif how == "sigma":
        ordered.sort(key=lambda row: model.sigma.get(row["prod"], 0.0), reverse=True)
    elif how == "prod":
        ordered.sort(key=lambda row: row["prod"])
    elif how == "marginal":
        weights = marginal_abs(ordered, model)
        ranked = sorted(range(len(ordered)), key=lambda index: weights[index], reverse=True)
        ordered = [ordered[index] for index in ranked]
    else:
        ordered.sort(key=lambda row: abs(row["mv"]), reverse=True)
    return [row["prod"] for row in ordered]


def _comma(value: float) -> str:
    return f"{js_round(value):,}"


class PieView(tk.Canvas):
    def __init__(self, master, title: str, palette: dict, override: str = "", override_color: str = ""):
        super().__init__(master, bg=palette["PANEL"], highlightthickness=1, highlightbackground=palette["LINE"], bd=0)
        self.title = title
        self.palette = palette
        self.override = override
        self.override_color = override_color
        self.slices: list[tuple[str, float]] = []
        self._names: tuple[str, ...] = ()
        self._scroll = 0.0
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self._title_font = tkfont.Font(family="Microsoft YaHei UI", size=9, weight="bold")
        self.bind("<Configure>", lambda _event: self._render())
        self.bind("<MouseWheel>", self._wheel)
        self.bind("<Enter>", self._take_focus)
        self.configure(takefocus=True)

    def _take_focus(self, _event=None) -> None:
        # A filter menu has the grab while it is open. Taking focus here
        # makes Windows treat the pointer as outside, and the menu closes.
        try:
            if self.grab_current() is not None:
                return
        except tk.TclError:
            return
        self.focus_set()

    def apply_theme(self, palette: dict) -> None:
        self.palette = palette
        self.configure(bg=palette["PANEL"], highlightbackground=palette["LINE"])
        self._render()

    def show(self, slices: list[tuple[str, float]]) -> None:
        fresh = [(name, value) for name, value in slices if value > 0]
        fresh.sort(key=lambda item: item[1], reverse=True)
        names = tuple(name for name, _value in fresh)
        if names != self._names:
            self._names = names
            self._scroll = 0.0
        self.slices = fresh
        self._render()

    def _wedge(self, cx: float, cy: float, radius: float, start: float, extent: float, color: str) -> None:
        span = abs(extent)
        if span < 0.05 or radius < 1:
            return
        steps = max(1, int(span / 3))
        points = [cx, cy]
        for step in range(steps + 1):
            deg = start + extent * (step / steps)
            rad = math.radians(deg)
            points.append(cx + radius * math.cos(rad))
            points.append(cy - radius * math.sin(rad))
        self.create_polygon(points, fill=color, outline=color)

    def _wheel(self, event) -> None:
        self._scroll -= (event.delta / 120) * 22
        self._render()

    def _render(self) -> None:
        self.delete("all")
        colors = self.palette
        width = max(self.winfo_width(), 10)
        height = max(self.winfo_height(), 10)
        self.create_text(10, 8, text=self.title, anchor="nw", fill=colors["INK"], font=self._title_font)
        if not self.slices:
            self.create_text(width / 2, height / 2, text="暂无", fill=colors["MUTED"], font=self._font)
            return
        total = sum(value for _name, value in self.slices)
        top = 30
        legend_x = max(width * 0.52, 150)
        radius = min((legend_x - 24) / 2, (height - top - 16) / 2, 120)
        radius = max(radius, 36)
        cx = 16 + radius
        cy = top + (height - top) / 2
        # Windows GDI turns a very thin pieslice into a full ellipse, so a
        # small product paints over the whole chart. A polygon wedge does not.
        angle = 90.0
        for index, (name, value) in enumerate(self.slices):
            extent = 360.0 * value / total
            color = self.override_color if name == self.override else PIE[index % len(PIE)]
            self._wedge(cx, cy, radius, angle, -extent, color)
            angle -= extent
        row_h = 18
        legend_h = height - top - 8
        block_h = len(self.slices) * row_h
        # A short legend, such as the sector pie, sits beside the pie.
        # A long one stays at the top and scrolls.
        if block_h <= legend_h:
            legend_top = top + (legend_h - block_h) / 2
            self._scroll = 0.0
            max_scroll = 0
        else:
            legend_top = top
            visible = max(int(legend_h / row_h), 1)
            max_scroll = max(len(self.slices) - visible, 0) * row_h
            self._scroll = min(max(self._scroll, 0.0), max_scroll)
        for index, (name, value) in enumerate(self.slices):
            y = legend_top + index * row_h - self._scroll
            if y < legend_top - row_h or y > height - 8:
                continue
            color = self.override_color if name == self.override else PIE[index % len(PIE)]
            pct = value / total * 100
            self.create_oval(legend_x, y + 4, legend_x + 9, y + 13, fill=color, outline=color)
            self.create_text(
                legend_x + 14, y + 8, text=f"{name}, {pct:.2f}%",
                anchor="w", fill=colors["INK"], font=self._font,
            )
        if max_scroll > 0:
            track_x = width - 8
            thumb_h = max(18, legend_h * visible / len(self.slices))
            span = max(legend_h - thumb_h, 1)
            thumb_y = legend_top + span * (self._scroll / max_scroll)
            self.create_rectangle(track_x, thumb_y, track_x + 4, thumb_y + thumb_h, fill=colors["MUTED"], outline="")


class VarPage(tk.Frame):
    def __init__(self, master, palette: dict, start_model: bool = True, on_model=None):
        super().__init__(master, bg=palette["BG"])
        self.palette = dict(palette)
        self.on_model = on_model
        self.model = load_cached_model() or RiskModel()
        self._book: list[dict] = []
        self._live: list[dict] = []
        self._basis: list[dict] = []
        self._accounts: list[dict] = []
        self._live_accounts: list[dict] = []
        self._acct_mult: dict[str, float] = {}
        self._acct_scores: dict[str, float] = {}
        self._acct_members: tuple = ()
        self._desk_accounts = 0
        self._group = "all"
        self._view_mode = "product"
        self._order: list[str] = []
        self._book_key: tuple = ()
        self._basis_codes: tuple = ()
        self._basis_at = 0.0
        self._order_dirty = True
        self._frozen = False
        self._locked_scale: float | None = None
        self._ready = False
        self._hit_prod = ""
        self._scroll_to_hit = False
        self._mute = False
        self._drag = None
        self._hint_until = 0.0
        self._hint_text = ""
        self._hits: list[tuple] = []
        self._bar_box = (NAME_W, NAME_W + 120)
        self._list_width = 0
        self._model_error = ""
        self._inbox: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._fonts()
        self._build()
        if start_model:
            threading.Thread(target=self._model_worker, name="var-model", daemon=True).start()
            self.after(400, self._drain_model)

    def _fonts(self) -> None:
        self._font = tkfont.Font(family="Microsoft YaHei UI", size=9)
        self._small = tkfont.Font(family="Microsoft YaHei UI", size=8)
        self._bold = tkfont.Font(family="Microsoft YaHei UI", size=9, weight="bold")
        self._title_font = tkfont.Font(family="Microsoft YaHei UI", size=12, weight="bold")
        self._num = tkfont.Font(family="Consolas", size=10)
        self._num_small = tkfont.Font(family="Consolas", size=9)

    def _build(self) -> None:
        colors = self.palette
        head = tk.Frame(self, bg=colors["BAR"])
        head.pack(fill="x")
        strip = tk.Frame(head, bg=colors["TEAL"], width=3)
        strip.pack(side="left", fill="y")
        self._strip = strip
        titles = tk.Frame(head, bg=colors["BAR"])
        titles.pack(side="left", fill="x", expand=True, padx=10, pady=8)
        self._title = tk.Label(titles, text="VaR沙盒", bg=colors["BAR"], fg=colors["INK"], font=self._title_font)
        self._title.pack(anchor="w")
        self._subtitle = tk.Label(titles, text="", bg=colors["BAR"], fg=colors["MUTED"], font=self._font)
        self._subtitle.pack(anchor="w")
        self._model_label = tk.Label(titles, text="", bg=colors["BAR"], fg=colors["MUTED"], font=self._small)
        self._model_label.pack(anchor="w", pady=(2, 0))
        self._freeze_btn = tk.Button(
            head, text="冻结", command=self._toggle_freeze,
            relief="flat", bd=0, padx=16, pady=6, cursor="hand2", font=self._bold,
        )
        self._freeze_btn.pack(side="right", padx=12, pady=8)
        self._view_box = tk.Frame(head, bg=colors["LINE"], padx=1, pady=1)
        self._view_box.pack(side="right", padx=(0, 4), pady=10)
        self._view_prod = tk.Button(
            self._view_box, text="按品种", command=lambda: self._set_view("product"),
            relief="flat", bd=0, padx=12, pady=4, cursor="hand2", font=self._bold,
        )
        self._view_acct = tk.Button(
            self._view_box, text="按账户", command=lambda: self._set_view("account"),
            relief="flat", bd=0, padx=12, pady=4, cursor="hand2", font=self._font,
        )
        self._view_prod.pack(side="left")
        self._view_acct.pack(side="left", padx=(1, 0))
        self._head = head
        self._titles = titles

        self._paned = tk.PanedWindow(self, orient="horizontal", sashwidth=8, bg=colors["BG"], bd=0, sashrelief="flat")
        self._paned.pack(fill="both", expand=True, padx=8, pady=8)

        left = tk.Frame(self._paned, bg=colors["PANEL"], highlightthickness=1, highlightbackground=colors["LINE"])
        right = tk.Frame(self._paned, bg=colors["BG"])
        self._paned.add(left, stretch="always", minsize=560)
        self._paned.add(right, stretch="always", minsize=340)
        self._left = left
        self._right = right

        tools = tk.Frame(left, bg=colors["PANEL"])
        tools.pack(fill="x", padx=8, pady=(8, 4))
        self._tools = tools
        self._query = tk.StringVar()
        self._query_label = tk.Label(tools, text="品种", bg=colors["PANEL"], fg=colors["MUTED"], font=self._font)
        self._query_label.pack(side="left", padx=(0, 4))
        self._search = tk.Entry(
            tools, textvariable=self._query, width=16, font=self._font,
            bg=colors["FIELD"], fg=colors["INK"], insertbackground=colors["TEAL"],
            relief="flat", highlightthickness=1, highlightbackground=colors["LINE"], highlightcolor=colors["TEAL"],
        )
        self._search.pack(side="left", ipady=3)
        self._search.bind("<Return>", lambda _event: self._search_product())
        self._search.bind("<KeyRelease>", self._query_typed)
        self._search_btn = self._tool_button(tools, "搜索", self._search_product)
        self._reset_btn = self._tool_button(tools, "重置为默认", self._reset)
        self._sort = tk.StringVar(value=SORTS[0][0])
        self._cat = tk.StringVar(value="全部")
        self._sector = tk.StringVar(value="全部")
        self._dir = tk.StringVar(value="全部")
        self._acct_sort = tk.StringVar(value=ACCT_SORTS[0][0])
        self._product_tools = tk.Frame(tools, bg=colors["PANEL"])
        self._product_tools.pack(side="left")
        self._account_tools = tk.Frame(tools, bg=colors["PANEL"])
        self._menus: list[tk.Menu] = []
        self._picker_shells: list[tk.Frame] = []
        self._picker_inners: list[tk.Frame] = []
        self._picker_values: list[tk.Label] = []
        self._picker_arrows: list[tk.Label] = []
        self._picker(self._product_tools, "排序", self._sort, [label for label, _key in SORTS], 16)
        self._picker(self._product_tools, "类别", self._cat, ["全部", "商品", "股指", "国债"], 6)
        self._sector_menu = self._picker(self._product_tools, "板块", self._sector, ["全部"], 8)
        self._picker(self._product_tools, "方向", self._dir, ["全部", "多", "空"], 4)
        self._picker(self._account_tools, "排序", self._acct_sort, [label for label, _key in ACCT_SORTS], 16)
        for variable in (self._sort, self._cat, self._sector, self._dir):
            variable.trace_add("write", self._filters_changed)
        self._acct_sort.trace_add("write", self._account_sort_changed)

        grid = tk.Frame(left, bg=colors["PANEL"])
        grid.pack(fill="both", expand=True, padx=8, pady=(0, 4))
        self._grid = grid
        self._list = tk.Canvas(grid, bg=colors["PANEL"], highlightthickness=0, bd=0)
        self._vsb = ttk.Scrollbar(grid, orient="vertical", command=self._list.yview)
        self._hsb = ttk.Scrollbar(grid, orient="horizontal", command=self._list.xview)
        self._list.configure(yscrollcommand=self._vsb.set, xscrollcommand=self._hsb.set)
        self._list.grid(row=0, column=0, sticky="nsew")
        self._vsb.grid(row=0, column=1, sticky="ns")
        self._hsb.grid(row=1, column=0, sticky="ew")
        self._hsb.grid_remove()
        grid.grid_rowconfigure(0, weight=1)
        grid.grid_columnconfigure(0, weight=1)
        self._list.bind("<Configure>", self._on_list_resize)
        self._list.bind("<Button-1>", self._press)
        self._list.bind("<B1-Motion>", self._drag_move)
        self._list.bind("<ButtonRelease-1>", self._drag_end)
        self._list.bind("<Motion>", self._hover)
        self._list.bind("<MouseWheel>", self._list_wheel)
        self._list.bind("<Enter>", self._focus_list)
        self._list.configure(takefocus=True)

        foot = tk.Frame(left, bg=colors["PANEL"])
        foot.pack(fill="x", padx=12, pady=(0, 10))
        self._foot = foot
        self._net_label = tk.Label(foot, text="", bg=colors["PANEL"], fg=colors["MUTED"], font=self._font, anchor="w")
        self._net_label.pack(anchor="w")
        var_row = tk.Frame(foot, bg=colors["PANEL"])
        var_row.pack(anchor="w", fill="x")
        self._var_row = var_row
        self._var_prefix = tk.Label(var_row, text="", bg=colors["PANEL"], fg=colors["MUTED"], font=self._font)
        self._var_prefix.pack(side="left")
        self._var_value = tk.Label(var_row, text="", bg=colors["PANEL"], fg=VAR_ORANGE, font=self._bold)
        self._var_value.pack(side="left")
        self._capital_label = tk.Label(foot, text="", bg=colors["PANEL"], fg=colors["MUTED"], font=self._font, anchor="w")
        self._capital_label.pack(anchor="w")

        self._prod_pie = PieView(right, "品种边际波动贡献占比(%)（沙盒持仓）", colors, override=_prod_label("IM"), override_color="#ef4444")
        self._sector_pie = PieView(right, "板块边际波动贡献占比(%)（沙盒持仓）", colors, override="股指", override_color="#ef4444")
        self._prod_pie.pack(fill="both", expand=True)
        self._sector_pie.pack(fill="both", expand=True, pady=(8, 0))
        self._paint_freeze()
        self._paint_view()
        self._paint_status()

    def _tool_button(self, parent, text: str, command) -> tk.Button:
        colors = self.palette
        button = tk.Button(
            parent, text=text, command=command, relief="flat", bd=0, padx=10, pady=2,
            bg=colors["FIELD"], fg=colors["INK"], activebackground=colors["PICK"],
            activeforeground=colors["INK"], cursor="hand2", font=self._font,
            highlightthickness=1, highlightbackground=colors["LINE"],
        )
        button.pack(side="left", padx=(6, 0))
        return button

    def _picker(self, parent, caption: str, variable: tk.StringVar, values: list[str], width: int) -> tk.Menu:
        """A caption and a menu. Posted after the click, or Windows closes it."""
        colors = self.palette
        tk.Label(parent, text=caption, bg=colors["PANEL"], fg=colors["MUTED"], font=self._font).pack(side="left", padx=(10, 4))
        shell = tk.Frame(parent, bg=colors["LINE"], padx=1, pady=1, cursor="hand2")
        shell.pack(side="left")
        inner = tk.Frame(shell, bg=colors["FIELD"], cursor="hand2")
        inner.pack()
        value = tk.Label(
            inner, textvariable=variable, width=width, anchor="w",
            bg=colors["FIELD"], fg=colors["INK"], font=self._font, padx=6, pady=2, cursor="hand2",
        )
        arrow = tk.Label(
            inner, text="▾", bg=colors["FIELD"], fg=colors["MUTED"],
            font=self._small, padx=4, cursor="hand2",
        )
        value.pack(side="left")
        arrow.pack(side="left")
        menu = tk.Menu(shell, tearoff=0)
        self._set_menu(menu, variable, values)
        self._menus.append(menu)
        self._picker_shells.append(shell)
        self._picker_inners.append(inner)
        self._picker_values.append(value)
        self._picker_arrows.append(arrow)
        for widget in (shell, inner, value, arrow):
            widget.bind("<Button-1>", lambda _event, button=shell, pop=menu: self._post_menu(button, pop))
        return menu

    def _set_menu(self, menu: tk.Menu, variable: tk.StringVar, values: list[str]) -> None:
        menu.delete(0, "end")
        for item in values:
            menu.add_command(label=item, command=lambda chosen=item, var=variable: self._pick(var, chosen))
        self._paint_menu(menu)

    def _pick(self, variable: tk.StringVar, value: str) -> None:
        if variable.get() != value:
            variable.set(value)

    def _paint_menu(self, menu: tk.Menu) -> None:
        colors = self.palette
        menu.configure(
            bg=colors["PANEL"], fg=colors["INK"],
            activebackground=colors["PICK"], activeforeground=colors["INK"],
            bd=0, font=self._font,
        )

    def _post_menu(self, button: tk.Frame, menu: tk.Menu) -> None:
        # The mouse-up of this click is still queued. Posting now makes
        # Windows treat that release as a click outside, and the list vanishes.
        self.after_idle(lambda: self._post_menu_now(button, menu))

    def _post_menu_now(self, button: tk.Frame, menu: tk.Menu) -> None:
        try:
            if not button.winfo_exists() or menu.index("end") is None:
                return
            menu.tk_popup(button.winfo_rootx(), button.winfo_rooty() + button.winfo_height())
        except tk.TclError:
            return
        finally:
            try:
                menu.grab_release()
            except tk.TclError:
                pass

    def _focus_list(self, _event=None) -> None:
        try:
            if self.grab_current() is not None:
                return
        except tk.TclError:
            return
        self._list.focus_set()

    def notify_shown(self) -> None:
        self.after(60, self._place_sash)
        self.after(80, self._redraw)

    def _place_sash(self) -> None:
        width = self._paned.winfo_width()
        if width > 200:
            self._paned.sash_place(0, max(width - 460, 560), 0)

    def shutdown(self) -> None:
        self._stop.set()
        self._drag = None
        try:
            self._list.grab_release()
        except tk.TclError:
            pass

    def apply_theme(self, palette: dict) -> None:
        self.palette = dict(palette)
        colors = self.palette
        self.configure(bg=colors["BG"])
        self._paned.configure(bg=colors["BG"])
        self._head.configure(bg=colors["BAR"])
        self._titles.configure(bg=colors["BAR"])
        self._strip.configure(bg=colors["TEAL"])
        self._title.configure(bg=colors["BAR"], fg=colors["INK"])
        self._subtitle.configure(bg=colors["BAR"], fg=colors["MUTED"])
        self._model_label.configure(bg=colors["BAR"], fg=colors["MUTED"])
        self._left.configure(bg=colors["PANEL"], highlightbackground=colors["LINE"])
        self._right.configure(bg=colors["BG"])
        self._tools.configure(bg=colors["PANEL"])
        self._grid.configure(bg=colors["PANEL"])
        self._list.configure(bg=colors["PANEL"])
        self._foot.configure(bg=colors["PANEL"])
        self._var_row.configure(bg=colors["PANEL"])
        for label in (self._net_label, self._var_prefix, self._capital_label):
            label.configure(bg=colors["PANEL"], fg=colors["MUTED"])
        self._var_value.configure(bg=colors["PANEL"])
        self._search.configure(
            bg=colors["FIELD"], fg=colors["INK"], insertbackground=colors["TEAL"],
            highlightbackground=colors["LINE"], highlightcolor=colors["TEAL"],
        )
        for button in (self._search_btn, self._reset_btn):
            button.configure(
                bg=colors["FIELD"], fg=colors["INK"], activebackground=colors["PICK"],
                activeforeground=colors["INK"], highlightbackground=colors["LINE"],
            )
        self._paint_tools()
        self._prod_pie.apply_theme(colors)
        self._sector_pie.apply_theme(colors)
        self._paint_freeze()
        self._paint_view()
        self._redraw()

    def feed(self, positions: list[dict], ready: bool = False, account_count: int = 0, group: str = "all") -> None:
        """Replace the sandbox with the latest memory book, unless it is frozen.

        A new RC/RX choice drops the freeze. The frozen book was the other set of accounts.
        """
        became_ready = ready and not self._ready
        self._ready = ready
        group = group if group in ("rc", "rx") else "all"
        switched = group != self._group
        self._group = group
        if switched and self._frozen:
            self._frozen = False
            self._paint_freeze()
        self._desk_accounts = account_count
        book = live_book(positions)
        accounts = live_accounts(positions)
        self._live = book
        self._live_accounts = accounts
        if self._frozen:
            return
        key = (
            tuple((row["prod"], row["mv"], row["lots"]) for row in book),
            tuple(
                (row["account"], row["margin"], tuple((part["prod"], part["mv"]) for part in row["contribs"]))
                for row in accounts
            ),
        )
        if key == self._book_key:
            if became_ready and self.winfo_ismapped():
                self._redraw()
            return
        self._book = [dict(row) for row in book]
        self._book_key = key
        self._take_accounts(accounts)
        self._sync_basis()
        if self.winfo_ismapped():
            self._redraw()

    def _model_worker(self) -> None:
        while not self._stop.is_set():
            try:
                model = fetch_model()
                save_model(model)
                self._inbox.put(model)
                LOG.info("var model %s products %s", model.as_of, len(model.sigma))
                wait = 30 * 60
            except Exception as exc:
                LOG.warning("var model: %s", exc)
                self._inbox.put(exc)
                wait = 60
            if self._stop.wait(wait):
                return

    def _drain_model(self) -> None:
        latest = None
        error = ""
        try:
            while True:
                item = self._inbox.get_nowait()
                if isinstance(item, RiskModel):
                    latest = item
                    error = ""
                elif isinstance(item, Exception):
                    error = str(item)
        except queue.Empty:
            pass
        if latest is not None:
            self.model = latest
            self._model_error = ""
            self._order_dirty = True
            self._refresh_account_scores()
            if not self._frozen:
                self._sync_basis(force=True)
            if self.on_model is not None:
                try:
                    self.on_model()
                except Exception:
                    LOG.exception("on_model")
            if self.winfo_ismapped():
                self._redraw()
            else:
                self._paint_status()
        elif error and not self.model.ready:
            self._model_error = error
            self._paint_status()
        if not self._stop.is_set():
            self.after(500, self._drain_model)

    def _toggle_freeze(self) -> None:
        if not self._frozen:
            self._frozen = True
            self._basis = [dict(row) for row in self._book]
            self._basis_codes = tuple(sorted(row["prod"] for row in self._basis))
            self._order_dirty = True
            self._sync_basis(force=True)
            self._locked_scale = self._bar_scale()
            self._refresh_sectors()
        else:
            self._frozen = False
            self._locked_scale = None
            self._drag = None
            self._book = [dict(row) for row in self._live]
            self._take_accounts(self._live_accounts)
            self._book_key = (
                tuple((row["prod"], row["mv"], row["lots"]) for row in self._book),
                tuple(
                    (row["account"], row["margin"], tuple((part["prod"], part["mv"]) for part in row["contribs"]))
                    for row in self._accounts
                ),
            )
            self._order_dirty = True
            self._sync_basis(force=True)
        self._paint_freeze()
        self._redraw()

    def _reset(self) -> None:
        self._mute = True
        try:
            self._sort.set(SORTS[0][0])
            self._cat.set("全部")
            self._sector.set("全部")
            self._dir.set("全部")
            self._acct_sort.set(ACCT_SORTS[0][0])
            self._query.set("")
        finally:
            self._mute = False
        self._hit_prod = ""
        self._acct_mult.clear()
        if self._frozen and self._basis:
            self._book = [dict(row) for row in self._basis]
        self._order_dirty = True
        self._sync_basis(force=True)
        self._redraw()

    def _account_sort_changed(self, *_args) -> None:
        if self._mute or self._view_mode != "account":
            return
        if self.winfo_ismapped():
            self._redraw()

    def _query_typed(self, _event) -> None:
        if self._mute:
            return
        if self._view_mode == "product":
            self._hit_prod = ""
        if self.winfo_ismapped():
            self._redraw()

    def _set_view(self, mode: str) -> None:
        if mode == self._view_mode:
            return
        self._drag = None
        try:
            self._list.grab_release()
        except tk.TclError:
            pass
        self._list.configure(cursor="")
        self._view_mode = mode
        self._mute = True
        try:
            self._query.set("")
        finally:
            self._mute = False
        self._hit_prod = ""
        self._scroll_to_hit = False
        self._order_dirty = True
        if mode == "product":
            self._sync_basis(force=True)
        self._paint_view()
        if self.winfo_ismapped():
            self._redraw()

    def _filters_changed(self, *_args) -> None:
        if self._mute:
            return
        self._order_dirty = True
        self._sync_basis(force=True)
        if self.winfo_ismapped():
            self._redraw()

    def _sync_basis(self, force: bool = False) -> None:
        how = SORT_KEY.get(self._sort.get(), "marginal")
        if self._frozen:
            if force or self._order_dirty or not self._order:
                self._order = sort_codes(self._basis or self._book, how, self.model)
                self._order_dirty = False
            return
        now = time.time()
        membership = tuple(sorted(row["prod"] for row in self._book))
        due = (
            force
            or self._order_dirty
            or not self._basis
            or membership != self._basis_codes
            or now - self._basis_at >= 8
        )
        if not due:
            return
        self._basis = [dict(row) for row in self._book]
        self._basis_codes = membership
        self._basis_at = now
        self._order_dirty = False
        self._order = sort_codes(self._basis, how, self.model)
        self._refresh_sectors()

    def _refresh_sectors(self) -> None:
        found = []
        seen = set()
        for row in self._basis or self._book:
            sector = PROD_SECTOR.get(row["prod"], "其他")
            if sector not in seen:
                seen.add(sector)
                found.append(sector)
        found.sort()
        values = ["全部", *found]
        self._set_menu(self._sector_menu, self._sector, values)
        if self._sector.get() not in values:
            self._mute = True
            self._sector.set("全部")
            self._mute = False
            self._order_dirty = True

    def _product_filtered(self) -> bool:
        return (
            self._cat.get() != "全部"
            or self._sector.get() != "全部"
            or self._dir.get() != "全部"
            or bool(self._query.get().strip())
        )

    def _query_match(self, row: dict) -> bool:
        raw = self._query.get().strip()
        if not raw:
            return True
        key = raw.upper()
        label = _prod_label(row["prod"])
        return key in row["prod"].upper() or raw in label or key in label.upper()

    def _keeps(self, row: dict) -> bool:
        if not self._query_match(row):
            return False
        category = self._cat.get()
        if category != "全部" and PROD_CAT.get(row["prod"], "其他") != category:
            return False
        sector = self._sector.get()
        if sector != "全部" and PROD_SECTOR.get(row["prod"], "其他") != sector:
            return False
        direction = self._dir.get()
        if direction == "多" and row["mv"] <= 0:
            return False
        if direction == "空" and row["mv"] >= 0:
            return False
        return True

    def _visible(self) -> list[dict]:
        book = {row["prod"]: row for row in self._book}
        basis = {row["prod"]: row for row in self._basis}
        rows = []
        seen = set()
        for code in self._order:
            current = book.get(code)
            base = basis.get(code) or current
            if current is None or base is None:
                continue
            probe = base if self._frozen else current
            if self._keeps(probe):
                rows.append(current)
                seen.add(code)
        for row in self._book:
            if row["prod"] in seen:
                continue
            probe = basis.get(row["prod"], row) if self._frozen else row
            if self._keeps(probe):
                rows.append(row)
        return rows

    def _bar_scale(self) -> float:
        if self._frozen and self._locked_scale:
            return self._locked_scale
        source = self._basis or self._book
        return max((abs(row["mv"]) for row in source), default=1) or 1

    def _search_product(self) -> None:
        if self._view_mode == "account":
            self._scroll_to_hit = bool(self._query.get().strip())
            self._redraw()
            return
        raw = self._query.get().strip()
        key = raw.upper()
        self._hit_prod = ""
        if key or raw:
            for row in self._visible():
                name = PROD_NAMES.get(row["prod"], "")
                if key in row["prod"] or raw in name or key in name.upper():
                    self._hit_prod = row["prod"]
                    break
        self._scroll_to_hit = bool(self._hit_prod)
        self._redraw()

    def _paint_freeze(self) -> None:
        colors = self.palette
        if self._frozen:
            self._title.configure(text="VaR沙盒 — 已冻结")
            self._freeze_btn.configure(
                text="恢复实时", bg=colors["GOLD"], fg="#1c1408",
                activebackground=colors["GOLD"], activeforeground="#1c1408",
            )
        else:
            self._title.configure(text="VaR沙盒 — 实时")
            self._freeze_btn.configure(
                text="冻结", bg=colors["FIELD"], fg=colors["INK"],
                activebackground=colors["PICK"], activeforeground=colors["INK"],
            )

    def _hint(self, text: str) -> None:
        self._hint_text = text
        self._hint_until = time.time() + 4
        self._subtitle.configure(text=text)

    def _paint_status(self) -> None:
        if time.time() < self._hint_until:
            self._subtitle.configure(text=self._hint_text)
        elif self._view_mode == "account":
            shown = len(self._accounts)
            if self._desk_accounts > shown:
                count = f"{shown} 户有期货持仓，账户表共 {self._desk_accounts} 户。"
            else:
                count = f"{shown} 户有期货持仓。"
            self._subtitle.configure(
                text=count + "条是保证金，所以不怎么动。右侧净市值和下面的 VaR 随融航行情变。",
            )
        elif self._frozen:
            self._subtitle.configure(text="已冻结，可以拖动圆点或用加减改手数。再点「恢复实时」回到融航持仓。")
        elif not self._ready and not self._book:
            self._subtitle.configure(text="正在读取融航内存…")
        else:
            self._subtitle.configure(text="持仓和市值随融航内存浮动。要拖动条，先点「冻结」。")
        model = self.model
        if model.ready:
            missing = [row["prod"] for row in self._book if row["prod"] not in model.sigma]
            note = f"波动{model.vol_days}日 · 相关{model.corr_days}日 · 模型 {model.as_of or '—'}"
            if missing:
                note += f" · {len(missing)} 个品种无波动率"
        elif self._model_error:
            note = "波动模型暂不可用，条仍显示持仓"
        else:
            note = "正在读取波动和相关…"
        self._model_label.configure(text=note)

    def _paint_footer(self, rows: list[dict], var_value: int) -> None:
        filtered = self._view_mode != "account" and self._product_filtered()
        net = sum(row["mv"] for row in rows)
        suffix = "（当前筛选）" if filtered else ""
        self._net_label.configure(text=f"组合净市值{suffix}： {_comma(net)}")
        model = self.model
        if model.ready:
            prefix = f"1日VaR（置信度={model.confidence_text()}，z={model.z:.4f}）： "
            shown = _comma(var_value)
        elif self._book:
            prefix = "1日VaR： "
            shown = "等待波动模型"
        else:
            prefix = "1日VaR： "
            shown = "—"
        self._var_prefix.configure(text=prefix)
        self._var_value.configure(text=shown, fg=VAR_ORANGE if model.ready else self.palette["MUTED"])
        capital = model.net_capital
        if capital > 0 and model.ready:
            share = var_value / capital * 100
            self._capital_label.configure(
                text=f"VaR占组合累计净资本比例（累计净资本：{_comma(capital)}）： {share:.2f}%"
            )
        else:
            self._capital_label.configure(text="")

    def _redraw(self) -> None:
        if not self.winfo_exists():
            return
        if self._view_mode == "account":
            book = self._scenario_book()
            weights = self._risk(book, book)
            self._paint_status()
            self._draw_accounts(book, weights)
            self._draw_pies(book, weights)
            var_rows = self._with_sigma(book)
            self._paint_footer(book, portfolio_var(var_rows, self.model) if self.model.ready else 0)
            return
        rows = self._visible()
        weights = self._risk(rows)
        self._paint_status()
        self._draw_list(rows)
        self._draw_pies(rows, weights)
        var_rows = self._with_sigma(rows)
        self._paint_footer(rows, portfolio_var(var_rows, self.model) if self.model.ready else 0)

    def _with_sigma(self, rows: list[dict]) -> list[dict]:
        tagged = []
        for row in rows:
            item = dict(row)
            item["sigma"] = self.model.sigma.get(row["prod"], 0.0)
            tagged.append(item)
        return tagged

    def _risk(self, rows: list[dict], book: list[dict] | None = None) -> dict[str, float]:
        """Marginal weight of each visible product against the sandbox book."""
        source = self._book if book is None else book
        if not self.model.ready or not source:
            return {}
        full = self._with_sigma(source)
        weights = marginal_abs(full, self.model)
        by_code = {row["prod"]: weight for row, weight in zip(full, weights)}
        return {row["prod"]: by_code.get(row["prod"], 0.0) for row in rows}

    def _copy_accounts(self, accounts: list[dict]) -> list[dict]:
        return [
            {
                "account": row["account"],
                "margin": row["margin"],
                "contribs": [dict(part) for part in row["contribs"]],
            }
            for row in accounts
        ]

    def _take_accounts(self, accounts: list[dict]) -> None:
        self._accounts = self._copy_accounts(accounts)
        members = tuple(sorted(row["account"] for row in self._accounts))
        if members != self._acct_members or not self._acct_scores:
            self._acct_members = members
            self._refresh_account_scores()

    def _refresh_account_scores(self) -> None:
        weights: dict[str, float] = {}
        if self.model.ready and self._book:
            full = self._with_sigma(self._book)
            raw = marginal_abs(full, self.model)
            weights = {row["prod"]: value for row, value in zip(full, raw)}
        self._acct_scores = account_shares(self._accounts, weights)

    def _scenario_book(self) -> list[dict]:
        return scaled_book(self._book, self._accounts, self._acct_mult)

    def _visible_accounts(self) -> list[dict]:
        query = self._query.get().strip().upper()
        rows = [row for row in self._accounts if not query or query in row["account"].upper()]
        how = ACCT_SORT_KEY.get(self._acct_sort.get(), "marginal")
        return sort_accounts(rows, how, self._acct_scores)

    def _set_mult(self, account: str, mult: float) -> None:
        mult = min(5.0, max(0.0, mult))
        if abs(mult - 1.0) < 1e-9:
            self._acct_mult.pop(account, None)
        else:
            self._acct_mult[account] = mult
        self._redraw()

    def _paint_tools(self) -> None:
        colors = self.palette
        for frame in (self._tools, self._product_tools, self._account_tools):
            frame.configure(bg=colors["PANEL"])
            for child in frame.winfo_children():
                if isinstance(child, tk.Label):
                    child.configure(bg=colors["PANEL"], fg=colors["MUTED"])
        self._query_label.configure(bg=colors["PANEL"], fg=colors["MUTED"])
        for shell in self._picker_shells:
            shell.configure(bg=colors["LINE"])
        for inner in self._picker_inners:
            inner.configure(bg=colors["FIELD"])
        for value in self._picker_values:
            value.configure(bg=colors["FIELD"], fg=colors["INK"])
        for arrow in self._picker_arrows:
            arrow.configure(bg=colors["FIELD"], fg=colors["MUTED"])
        for menu in self._menus:
            self._paint_menu(menu)

    def _paint_view(self) -> None:
        colors = self.palette
        account = self._view_mode == "account"
        self._view_box.configure(bg=colors["LINE"])
        if account:
            self._product_tools.pack_forget()
            self._account_tools.pack(side="left")
            self._query_label.configure(text="账户")
        else:
            self._account_tools.pack_forget()
            self._product_tools.pack(side="left")
            self._query_label.configure(text="品种")
        picked = dict(bg=colors["INK"], fg=colors["PANEL"], activebackground=colors["INK"], activeforeground=colors["PANEL"])
        idle = dict(bg=colors["FIELD"], fg=colors["MUTED"], activebackground=colors["PICK"], activeforeground=colors["INK"])
        self._view_prod.configure(**(idle if account else picked), font=self._font if account else self._bold)
        self._view_acct.configure(**(picked if account else idle), font=self._bold if account else self._font)

    def _on_list_resize(self, event) -> None:
        if event.width < 10 or event.width == self._list_width or self._drag:
            return
        self._list_width = event.width
        if self._view_mode == "account":
            book = self._scenario_book()
            self._draw_accounts(book, self._risk(book, book))
        else:
            self._draw_list(self._visible())

    def _draw_list(self, rows: list[dict]) -> None:
        canvas = self._list
        y0 = canvas.yview()[0] if canvas.winfo_height() > 1 else 0
        canvas.delete("all")
        self._hits = []
        colors = self.palette
        width = max(canvas.winfo_width(), 10)
        need = NAME_W + 140 + NUM_W
        if width >= need:
            content_w = width
            self._hsb.grid_remove()
        else:
            content_w = need
            self._hsb.grid(row=1, column=0, sticky="ew")
        bar_right = content_w - NUM_W
        bar_left = NAME_W
        self._bar_box = (bar_left, bar_right)
        scale = self._bar_scale()
        if not rows:
            if not self._ready and not self._book:
                message = "正在读取融航…"
            elif self._product_filtered():
                message = "没有符合筛选的品种"
            else:
                message = "暂无期货持仓"
            canvas.create_text(16, 24, text=message, anchor="w", fill=colors["MUTED"], font=self._font)
            canvas.configure(scrollregion=(0, 0, content_w, 48))
            return
        for index, row in enumerate(rows):
            top = index * ROW_H
            mid = top + ROW_H / 2
            background = colors["PICK"] if row["prod"] == self._hit_prod else colors["ROW_ALT"] if index % 2 else colors["ROW"]
            canvas.create_rectangle(0, top, content_w, top + ROW_H, fill=background, outline="")
            self._draw_name(canvas, 8, mid, index, row)
            self._draw_bar(canvas, bar_left, bar_right, mid, row, scale)
            self._draw_editors(canvas, bar_right, top, row)
        height = max(len(rows) * ROW_H, 1)
        canvas.configure(scrollregion=(0, 0, content_w, height))
        if self._scroll_to_hit and self._hit_prod:
            for index, row in enumerate(rows):
                if row["prod"] == self._hit_prod:
                    canvas.yview_moveto(index * ROW_H / height)
                    break
            self._scroll_to_hit = False
        else:
            canvas.yview_moveto(y0)

    def _draw_accounts(self, book: list[dict], weights: dict[str, float]) -> None:
        canvas = self._list
        y0 = canvas.yview()[0] if canvas.winfo_height() > 1 else 0
        canvas.delete("all")
        self._hits = []
        colors = self.palette
        width = max(canvas.winfo_width(), 10)
        name_w = 248
        num_w = 340
        need = name_w + 140 + num_w
        if width >= need:
            content_w = width
            self._hsb.grid_remove()
        else:
            content_w = need
            self._hsb.grid(row=1, column=0, sticky="ew")
        bar_right = content_w - num_w
        bar_left = name_w
        self._bar_box = (bar_left, bar_right)
        rows = self._visible_accounts()
        if not rows:
            if self._query.get().strip():
                message = "没有符合筛选的账户"
            elif not self._ready:
                message = "正在读取融航…"
            else:
                message = "暂无账户保证金"
            canvas.create_text(16, 24, text=message, anchor="w", fill=colors["MUTED"], font=self._font)
            canvas.configure(scrollregion=(0, 0, content_w, 48))
            return
        scaled_abs = {row["prod"]: abs(row["mv"]) for row in book}
        live = account_shares(self._accounts, weights, scaled_abs)
        live_total = sum(live.values())
        scale = max((row["margin"] for row in self._accounts), default=1) or 1
        for index, row in enumerate(rows):
            top = index * ROW_H
            mid = top + ROW_H / 2
            share = live.get(row["account"], 0.0)
            background = colors["ROW_ALT"] if index % 2 else colors["ROW"]
            canvas.create_rectangle(0, top, content_w, top + ROW_H, fill=background, outline="")
            self._draw_account_name(canvas, 8, mid, index, row, share, live_total)
            self._draw_account_bar(canvas, bar_left, bar_right, mid, row, scale)
            self._draw_account_editors(canvas, bar_right, top, row)
        height = max(len(rows) * ROW_H, 1)
        canvas.configure(scrollregion=(0, 0, content_w, height))
        if self._scroll_to_hit:
            canvas.yview_moveto(0)
            self._scroll_to_hit = False
        else:
            canvas.yview_moveto(y0)

    def _draw_account_name(self, canvas, x, mid, index, row, share, total) -> None:
        colors = self.palette
        prefix = f"{index + 1:02d}账户："
        canvas.create_text(x, mid, text=prefix, anchor="w", fill=colors["MUTED"], font=self._small)
        x += self._small.measure(prefix) + 2
        label = _account_label(row["account"])
        canvas.create_text(x, mid, text=label, anchor="w", fill=colors["INK"], font=self._bold)
        x += self._bold.measure(label)
        if share > 0 and total > 0:
            canvas.create_text(
                x, mid, text=f" 边际{share / total * 100:.1f}%",
                anchor="w", fill=VAR_ORANGE, font=self._small,
            )

    def _draw_account_bar(self, canvas, left, right, mid, row, scale) -> None:
        colors = self.palette
        if right - left < 8:
            return
        mult = self._acct_mult.get(row["account"], 1.0)
        width = right - left
        scaled = row["margin"] * mult
        pct = min(scaled / (scale * 3), 1) if scale else 0
        length = pct * width
        modified = abs(mult - 1) > 0.05
        color = MOD_BAR if modified else LONG_BAR
        canvas.create_rectangle(left, mid - 4, right, mid + 4, fill=colors["BAR"], outline="")
        if length > 0:
            canvas.create_rectangle(left, mid - 4, left + length, mid + 4, fill=color, outline="")
        mark = left + width / 3
        canvas.create_line(mark, mid - 12, mark, mid + 12, fill=colors["MUTED"])
        handle_x = left + length
        canvas.create_oval(handle_x - 6, mid - 6, handle_x + 6, mid + 6, fill=colors["PANEL"], outline=color, width=2)
        self._hits.append((handle_x - 10, mid - 12, handle_x + 10, mid + 12, "mult-handle", row["account"]))

    def _draw_account_editors(self, canvas, origin, top, row) -> None:
        colors = self.palette
        mid = top + ROW_H / 2
        mult = self._acct_mult.get(row["account"], 1.0)
        modified = abs(mult - 1) > 0.05
        ink = "#d97706" if modified else colors["INK"]
        x = origin + 8
        mult_label = _mult_text(mult)
        canvas.create_text(x, mid, text=mult_label, anchor="w", fill=ink, font=self._bold)
        x += self._bold.measure(mult_label) + 6
        net = js_round(sum(part["mv"] for part in row["contribs"]) * mult)
        net_label = f"净{_comma(net)}"
        net_color = LONG_BAR if net > 0 else SHORT_BAR if net < 0 else colors["MUTED"]
        canvas.create_text(x, mid, text=net_label, anchor="w", fill=net_color, font=self._num_small)
        x += self._num_small.measure(net_label) + 8
        margin_label = f"保{_comma(row['margin'] * mult)}"
        canvas.create_text(x, mid, text=margin_label, anchor="w", fill=colors["MUTED"], font=self._num_small)
        x += self._num_small.measure(margin_label) + 8
        x = self._step_button(canvas, x, top, "−", "mult-", row["account"], colors["FIELD"], colors["INK"])
        self._step_button(canvas, x + 2, top, "+", "mult+", row["account"], colors["FIELD"], colors["INK"])

    def _draw_name(self, canvas: tk.Canvas, x: float, mid: float, index: int, row: dict) -> None:
        colors = self.palette
        prefix = f"{index + 1:02d}品种："
        canvas.create_text(x, mid, text=prefix, anchor="w", fill=colors["MUTED"], font=self._small)
        x += self._small.measure(prefix) + 2
        canvas.create_text(x, mid, text=row["prod"], anchor="w", fill=colors["INK"], font=self._bold)
        x += self._bold.measure(row["prod"])
        name = PROD_NAMES.get(row["prod"], "")
        if name:
            canvas.create_text(x, mid, text=f"（{name}）", anchor="w", fill=colors["MUTED"], font=self._small)

    def _draw_bar(self, canvas: tk.Canvas, left: float, right: float, mid: float, row: dict, scale: float) -> None:
        colors = self.palette
        mv = row["mv"]
        if right - left < 8:
            return
        half = (right - left) * 0.47
        center = left + (right - left) / 2
        length = min(abs(mv) / scale, 1) * half if scale else 0
        if mv > 0 and length > 0:
            canvas.create_rectangle(center, mid - 4, center + length, mid + 4, fill=LONG_BAR, outline="")
        elif mv < 0 and length > 0:
            canvas.create_rectangle(center - length, mid - 4, center, mid + 4, fill=SHORT_BAR, outline="")
        canvas.create_line(center, mid - 12, center, mid + 12, fill=colors["MUTED"])
        if mv != 0 or self._frozen:
            handle_x = center + (length if mv >= 0 else -length)
            color = LONG_BAR if mv >= 0 else SHORT_BAR
            if mv == 0:
                color = colors["MUTED"]
            canvas.create_oval(handle_x - 6, mid - 6, handle_x + 6, mid + 6, fill=colors["PANEL"], outline=color, width=2)
            self._hits.append((handle_x - 10, mid - 12, handle_x + 10, mid + 12, "handle", row["prod"]))

    def _draw_editors(self, canvas: tk.Canvas, origin: float, top: float, row: dict) -> None:
        colors = self.palette
        mid = top + ROW_H / 2
        active = self._frozen
        ink = colors["INK"] if active else colors["MUTED"]
        field = colors["FIELD"] if active else colors["BAR"]
        x = origin + 8
        canvas.create_text(x + 92, mid, text=_comma(row["mv"]), anchor="e", fill=ink, font=self._num_small)
        x += 100
        x = self._step_button(canvas, x, top, "−", "mv-", row["prod"], field, ink)
        x = self._step_button(canvas, x + 2, top, "+", "mv+", row["prod"], field, ink)
        x += 6
        canvas.create_text(x, mid, text="手数", anchor="w", fill=colors["MUTED"], font=self._small)
        x += 36
        canvas.create_text(x + 40, mid, text=f"{row['lots']:,}", anchor="e", fill=ink, font=self._num_small)
        x += 46
        x = self._step_button(canvas, x, top, "−", "lot-", row["prod"], field, ink)
        self._step_button(canvas, x + 2, top, "+", "lot+", row["prod"], field, ink)

    def _step_button(self, canvas, x, top, text, kind, prod, field, ink) -> float:
        colors = self.palette
        y1 = top + 7
        y2 = top + ROW_H - 7
        canvas.create_rectangle(x, y1, x + 16, y2, fill=field, outline=colors["LINE"])
        canvas.create_text(x + 8, (y1 + y2) / 2, text=text, fill=ink, font=self._small)
        self._hits.append((x, top, x + 16, top + ROW_H, kind, prod))
        return x + 16

    def _list_wheel(self, event) -> None:
        self._list.yview_scroll(int(-event.delta / 120) * 3, "units")

    def _hit_at(self, x: float, y: float):
        for x1, y1, x2, y2, kind, prod in self._hits:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return kind, prod
        return None

    def _press(self, event) -> None:
        hit = self._hit_at(self._list.canvasx(event.x), self._list.canvasy(event.y))
        if hit is None:
            return
        kind, prod = hit
        if kind == "mult-handle":
            row = self._account_row(prod)
            if row is None:
                return
            self._drag = {
                "mode": "acct",
                "account": prod,
                "x": event.x_root,
                "mult": self._acct_mult.get(prod, 1.0),
                "width": self._bar_box[1] - self._bar_box[0],
            }
            self._list.configure(cursor="sb_h_double_arrow")
            self._list.grab_set()
            return
        if kind in ("mult-", "mult+"):
            self._nudge_mult(prod, kind)
            return
        if not self._frozen:
            self._hint("请先点右上角「冻结」，再拖动或改手数。")
            return
        if kind == "handle":
            row = self._row(prod)
            if row is None:
                return
            self._drag = {
                "prod": prod,
                "x": event.x_root,
                "mv": row["mv"],
                "lot": row["lot_mv"],
                "scale": self._bar_scale(),
            }
            self._list.configure(cursor="sb_h_double_arrow")
            self._list.grab_set()
            return
        self._nudge(prod, kind)

    def _drag_move(self, event) -> None:
        drag = self._drag
        if not drag:
            return
        if drag.get("mode") == "acct":
            width = drag["width"]
            if width < 1:
                return
            delta = ((event.x_root - drag["x"]) / (width * 0.9)) * 3
            mult = min(5.0, max(0.0, drag["mult"] + delta))
            mult = round(mult * 10) / 10
            if abs(mult - self._acct_mult.get(drag["account"], 1.0)) < 1e-9 and (
                mult == 1.0 or drag["account"] in self._acct_mult
            ):
                return
            self._set_mult(drag["account"], mult)
            return
        half = (self._bar_box[1] - self._bar_box[0]) * 0.47
        if half < 1:
            return
        raw = drag["mv"] + ((event.x_root - drag["x"]) / half) * drag["scale"]
        lot = drag["lot"]
        if lot:
            lots = js_round(raw / lot)
            mv = js_round(lots * lot)
        else:
            lots = 0
            mv = js_round(raw)
        self._write(drag["prod"], mv, lots)

    def _drag_end(self, _event) -> None:
        if not self._drag:
            return
        self._drag = None
        try:
            self._list.grab_release()
        except tk.TclError:
            pass
        self._list.configure(cursor="")

    def _hover(self, event) -> None:
        if self._drag:
            return
        hit = self._hit_at(self._list.canvasx(event.x), self._list.canvasy(event.y))
        account_hit = bool(hit) and str(hit[0]).startswith("mult")
        if hit and hit[0] in ("handle", "mult-handle") and (self._frozen or account_hit):
            cursor = "sb_h_double_arrow"
        elif hit and (self._frozen or account_hit):
            cursor = "hand2"
        else:
            cursor = ""
        if str(self._list.cget("cursor")) != cursor:
            self._list.configure(cursor=cursor)

    def _nudge_mult(self, account: str, kind: str) -> None:
        current = self._acct_mult.get(account, 1.0)
        step = 1 if kind == "mult+" else -1
        self._set_mult(account, float(max(0, min(5, js_round(current) + step))))

    def _account_row(self, account: str) -> dict | None:
        for row in self._accounts:
            if row["account"] == account:
                return row
        return None

    def _nudge(self, prod: str, kind: str) -> None:
        row = self._row(prod)
        if row is None:
            return
        if kind in ("mv-", "mv+"):
            step = self._mv_step(prod)
            mv = row["mv"] + (step if kind == "mv+" else -step)
            lot = row["lot_mv"]
            lots = js_round(mv / lot) if lot else row["lots"]
            self._write(prod, mv, lots)
            return
        lots = row["lots"] + (1 if kind == "lot+" else -1)
        mv = js_round(lots * row["lot_mv"]) if row["lot_mv"] else row["mv"]
        self._write(prod, mv, lots)

    def _mv_step(self, prod: str) -> int:
        source = self._basis or self._book
        for row in source:
            if row["prod"] == prod:
                return max(js_round(abs(row["mv"]) / 10), 1)
        return 1

    def _row(self, prod: str) -> dict | None:
        for row in self._book:
            if row["prod"] == prod:
                return row
        return None

    def _write(self, prod: str, mv: int, lots: int) -> None:
        for row in self._book:
            if row["prod"] == prod:
                row["mv"] = int(mv)
                row["lots"] = int(lots)
                break
        self._redraw()

    def _draw_pies(self, rows: list[dict], weights: dict[str, float]) -> None:
        products = []
        sectors: dict[str, float] = {}
        for row in rows:
            weight = weights.get(row["prod"], 0.0)
            if weight <= 0:
                continue
            products.append((_prod_label(row["prod"]), weight))
            sector = PROD_SECTOR.get(row["prod"], "其他")
            sectors[sector] = sectors.get(sector, 0.0) + weight
        self._prod_pie.show(products)
        self._sector_pie.show(list(sectors.items()))


def _prod_label(code: str) -> str:
    name = PROD_NAMES.get(code, "")
    return f"{code}（{name}）" if name else code
