# -*- coding: utf-8 -*-
"""
可转债行情服务（akshare + 腾讯公开接口，免费）
- 全量实时行情：ak.bond_zh_hs_cov_spot（326 只，代码/名称/现价/涨跌/开高低/昨收）
- 单只实时报价：腾讯 qt.gtimg.cn（约 1-2 秒，快源），失败回落全量列表缓存
- 可转债日K：ak.bond_zh_hs_cov_daily（date/open/high/low/close/volume）
- 可转债搜索：全量列表缓存内匹配（代码/名称）
- 代码归一为 6 位数字（沪 11xxxx / 深 12xxxx），前端统一 "110077" 无后缀
- 输出 K 线字段与 A 股 _fmt_kline 对齐，个股页可直接复用
- 内存缓存 5 分钟（失败负缓存 60 秒，防连打）
"""
import logging
import time

import akshare as ak

from app.datasources.web_client import ak_call, http_get
from app.utils.cache import _store, cached

logger = logging.getLogger(__name__)
_TTL = 300
_NEG_TTL = 60

_TENCENT_QUOTE_URL = "https://qt.gtimg.cn/q={sym}"


def _f(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _norm_date(v) -> str:
    """统一日期为 YYYY-MM-DD"""
    if v is None:
        return ""
    s = str(v)[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _is_cb(code: str) -> bool:
    """判断是否为可转债代码（沪 11xxxx / 深 12xxxx 的 6 位数字）"""
    s = str(code or "").strip()
    return bool(s.isdigit() and len(s) == 6 and s[:2] in ("11", "12"))


def normalize_cb(code: str) -> str:
    """'110077' / 'sh110077' → '110077'；非可转债（非 11/12 开头 6 位数字）返回 ''"""
    s = str(code or "").strip().lower()
    # 去掉可能的前缀 sh/sz/bj
    if s[:2] in ("sh", "sz", "bj") and s[2:].isdigit():
        s = s[2:]
    return s if _is_cb(s) else ""


def _tencent_sym(code: str) -> str:
    """6 位数字 → 腾讯证券代码（11xxxx→sh，12xxxx→sz）"""
    c = normalize_cb(code)
    if not c:
        return ""
    return ("sh" if c.startswith("11") else "sz") + c


def get_cb_list(blocking: bool = True) -> list:
    """全量可转债实时行情（代码/名称/现价/涨跌额/涨跌幅/开高低/昨收）"""
    key = ("cb_list",)
    if not blocking:
        hit = _store.get(key)
        if hit and hit["data"] and time.time() - hit["time"] < _TTL:
            return hit["data"]
        return []

    def _calc():
        try:
            df = ak_call(ak.bond_zh_hs_cov_spot)
        except Exception as e:
            logger.warning("可转债行情拉取失败: %s", e)
            return []
        if df is None or df.empty:
            return []
        rows = []
        for _, r in df.iterrows():
            code = str(r.get("code") or "").strip()
            if not _is_cb(code):
                continue
            rows.append({
                "code": code,
                "name": str(r.get("name") or "").strip(),
                "price": _f(r.get("trade")),
                "change": _f(r.get("pricechange")),
                "pct": _f(r.get("changepercent")),
                "pre_close": _f(r.get("settlement")),
                "open": _f(r.get("open")),
                "high": _f(r.get("high")),
                "low": _f(r.get("low")),
                "volume": _f(r.get("volume")),
                "amount": _f(r.get("amount")),
            })
        return rows

    return cached(key, _TTL, _calc, neg_ttl=_NEG_TTL)


def _spot_row(code: str, blocking: bool = True) -> dict:
    """从列表缓存里查单只可转债"""
    c = normalize_cb(code)
    for r in get_cb_list(blocking=blocking):
        if r["code"] == c:
            return r
    return {}


def _quote_from_tencent(code: str) -> dict:
    """腾讯 qt.gtimg.cn 可转债报价（快源）→ 标准 quote 结构；失败返回空"""
    sym = _tencent_sym(code)
    if not sym:
        return {}
    try:
        resp = http_get(_TENCENT_QUOTE_URL.format(sym=sym), timeout=5)
        txt = resp.text
    except Exception as e:
        logger.warning("腾讯可转债报价失败 %s: %s", code, e)
        return {}
    if '="' not in txt:
        return {}
    parts = txt.split('="')[1].rstrip('";\n').split("~")
    if len(parts) < 35 or not parts[2]:
        return {}
    price, pre = _f(parts[3]), _f(parts[4])
    high, low = _f(parts[33]), _f(parts[34])
    vol, amt = _f(parts[6]), _f(parts[37])
    return {
        "code": parts[2] or code,
        "name": parts[1] or code,
        "price": price,
        "pre_close": pre,
        "change": _f(parts[31]),
        "pct_change": _f(parts[32]),
        "open": _f(parts[5]),
        "high": high,
        "low": low,
        "volume_wan": round(vol / 1e4, 2) if vol is not None else None,
        "amount_yi": round(amt / 1e8, 2) if amt is not None else None,
        "amplitude": round((high - low) / pre * 100, 2) if high is not None and low is not None and pre else None,
    }


def get_cb_quote(code: str, blocking: bool = True) -> dict:
    """单只可转债实时行情（腾讯快源优先，失败回落列表缓存）

    blocking=False（自选列表批量场景）：缓存未命中时直接返回空，不阻塞。
    """
    c = normalize_cb(code)
    if not c:
        return {}
    key = ("cb_quote", c)
    if not blocking:
        hit = _store.get(key)
        if hit and hit["data"] and time.time() - hit["time"] < 60:
            return hit["data"]
        row = _spot_row(c, blocking=False)
        if row:
            return {
                "code": row["code"], "name": row["name"],
                "price": row["price"], "pre_close": row["pre_close"],
                "change": row["change"], "pct_change": row["pct"],
                "open": row["open"], "high": row["high"], "low": row["low"],
            }
        return {}

    def _calc():
        q = _quote_from_tencent(c)
        if q:
            return q
        row = _spot_row(c)
        if not row:
            return {}
        return {
            "code": row["code"], "name": row["name"],
            "price": row["price"], "pre_close": row["pre_close"],
            "change": row["change"], "pct_change": row["pct"],
            "open": row["open"], "high": row["high"], "low": row["low"],
        }

    return cached(key, 60, _calc, neg_ttl=_NEG_TTL)


def get_cb_kline(code: str, days: int = 250,
                 start_date=None, end_date=None) -> list:
    """可转债日K；传 start_date/end_date 按区间取，否则最近 days 根"""
    c = normalize_cb(code)
    if not c:
        return []

    def _calc():
        sym = _tencent_sym(c)
        if not sym:
            return []
        try:
            df = ak_call(ak.bond_zh_hs_cov_daily, symbol=sym)
        except Exception as e:
            logger.warning("可转债日线失败 %s: %s", c, e)
            return []
        if df is None or df.empty:
            return []
        out, prev_close = [], None
        for _, r in df.iterrows():
            close = _f(r.get("close"))
            if close is None:
                continue
            pre = prev_close
            change = round(close - pre, 3) if pre else None
            pct = round((close / pre - 1) * 100, 2) if pre else None
            vol = _f(r.get("volume"))
            out.append({
                "date": _norm_date(r.get("date")),
                "open": _f(r.get("open")),
                "high": _f(r.get("high")),
                "low": _f(r.get("low")),
                "close": close,
                "change": change,
                "pct_change": pct,
                "volume": round(vol / 1e4, 2) if vol is not None else None,   # 万手
                "amount": None,
            })
            prev_close = close
        if start_date and end_date:
            s, e = str(start_date)[:10], str(end_date)[:10]
            return [k for k in out if s <= k["date"] <= e]
        return out[-days:]

    key = ("cb_kline", c, days, str(start_date or ""), str(end_date or ""))
    return cached(key, _TTL, _calc, neg_ttl=_NEG_TTL)


def get_cb_detail(code: str) -> dict:
    """个股页头部：实时行情 + 52 周高低"""
    c = normalize_cb(code)
    if not c:
        return {}
    q = get_cb_quote(c)
    kline = get_cb_kline(c, 250)
    last = kline[-1] if kline else {}

    price = q.get("price") if q.get("price") is not None else last.get("close")
    pre_close = q.get("pre_close")
    if pre_close is None and len(kline) >= 2:
        pre_close = kline[-2]["close"]
    change = q.get("change")
    if change is None and price is not None and pre_close:
        change = round(price - pre_close, 3)
    pct = q.get("pct_change")
    if pct is None and change is not None and pre_close:
        pct = round(change / pre_close * 100, 2)

    highs = [k["high"] for k in kline if k.get("high") is not None]
    lows = [k["low"] for k in kline if k.get("low") is not None]
    return {
        "stock_code": c,
        "stock_name": q.get("name") or c,
        "market": "CB",
        "currency": "CNY",
        "trade_date": last.get("date") or "",
        "price": price,
        "change": change,
        "pct_change": pct,
        "open": q.get("open") if q.get("open") is not None else last.get("open"),
        "high": q.get("high") if q.get("high") is not None else last.get("high"),
        "low": q.get("low") if q.get("low") is not None else last.get("low"),
        "pre_close": pre_close,
        "volume_wan": q.get("volume_wan") if q.get("volume_wan") is not None else last.get("volume"),
        "amount_yi": q.get("amount_yi") if q.get("amount_yi") is not None else last.get("amount"),
        "amplitude": q.get("amplitude"),
        "high_52w": max(highs) if highs else None,
        "low_52w": min(lows) if lows else None,
    }


def search_cb(keyword: str, limit: int = 10) -> list:
    """可转债搜索（列表缓存内匹配代码/名称），返回字段与 A 股 search_stocks 对齐"""
    kw = (keyword or "").strip()
    if not kw:
        return []
    kw_l = kw.lower()
    out = []
    for r in get_cb_list():
        if kw_l in r["code"].lower() or kw_l in r["name"].lower():
            out.append({
                "ts_code": r["code"],
                "symbol": r["code"],
                "name": r["name"],
                "area": "",
                "industry": "可转债",
                "market": "CB",
                "list_date": "",
            })
        if len(out) >= limit:
            break
    return out
