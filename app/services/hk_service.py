# -*- coding: utf-8 -*-
"""
港股行情服务（akshare + 东财公开接口，免费）
- 港股列表：ak.stock_hk_spot()（涨跌幅排序，港股页表格用）
- 单只实时行情：东财 push2 stock/get（个股页头部 / 自选报价）
- 港股日K：ak.stock_hk_hist(前复权) 优先，失败回落 ak.stock_hk_daily
- 港股搜索：东财代码表（支持代码/名称/拼音，仅正股）
- 输出 K 线字段与 A 股 MarketService._fmt_kline 对齐，个股页可直接复用
- 内存缓存 5 分钟（失败负缓存 60 秒，防连打）
"""
import logging
import re
import time

import akshare as ak

from app.datasources.web_client import ak_call, http_get
from app.utils.cache import _store, cached

logger = logging.getLogger(__name__)
_TTL = 300
_NEG_TTL = 60
_HK_SUFFIX = re.compile(r"\.HK$")

_SEARCH_URL = "https://search-codetable.eastmoney.com/codetable/search/web"
_QUOTE_URL = "https://push2.eastmoney.com/api/qt/stock/get"
_TENCENT_QUOTE_URL = "https://qt.gtimg.cn/q=hk{code}"   # 腾讯港股报价（秒级，快于东财）


def _f(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _norm_date(v) -> str:
    """统一日期为 YYYY-MM-DD（akshare 可能给 date/datetime/str/20261024）"""
    if v is None:
        return ""
    s = str(v)[:10]
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:8]}"
    return s


def _normalize_hk(code: str) -> str:
    """'00700.HK' / '700' / '0700' / 'HK.00700' -> '00700'；非法返回 ''"""
    s = str(code or "").strip().upper()
    s = _HK_SUFFIX.sub("", s)
    if s.startswith("HK."):
        s = s[3:]
    elif s.startswith("HK") and s[2:].isdigit():
        s = s[2:]
    s = s.lstrip("0") or s
    return s.zfill(5) if s.isdigit() and 1 <= len(s) <= 5 else ""


# 东财港股全量正股列表（含现价/涨跌幅/市值/PE/PB）
# 字段：f2 现价 f3 涨跌幅 f12 代码 f14 名称 f20 总市值(元) f9 市盈率(动) f23 市净率(PB)
_EM_HK_LIST_URL = "https://push2.eastmoney.com/api/qt/clist/get"


def _em_hk_list() -> list:
    """东财港股全量正股列表（分页拉取约 2620 只），含市值/PE/PB"""
    rows = []
    try:
        pn = 1
        while True:
            resp = http_get(_EM_HK_LIST_URL, params={
                "pn": pn, "pz": 100, "po": 1, "np": 1, "fltt": 2, "invt": 2,
                "fid": "f3", "fs": "m:128+t:3",
                "fields": "f12,f14,f2,f3,f9,f20,f23",
            }, headers={"Referer": "https://quote.eastmoney.com/"}, timeout=20)
            data = (resp.json() or {}).get("data") or {}
            diff = data.get("diff") or []
            if not diff:
                break
            for r in diff:
                code = str(r.get("f12") or "")
                if not code or code.startswith("8"):  # 剔除人民币柜台（8xxxx）
                    continue
                price = _f(r.get("f2"))
                mcap = _f(r.get("f20"))           # 总市值（元）
                rows.append({
                    "code": code,
                    "name": str(r.get("f14") or "").strip() or code,
                    "price": price,
                    "pct": _f(r.get("f3")),
                    "market_cap": round(mcap / 1e8, 2) if mcap is not None else None,  # 亿港元
                    "pe": _f(r.get("f9")),        # 市盈率(动)，负值=亏损
                    "pb": _f(r.get("f23")),       # 市净率
                })
            total = int(data.get("total") or 0)
            if pn * 100 >= total or len(diff) < 100:
                break
            pn += 1
    except Exception as e:
        logger.warning("东财港股全量列表拉取失败: %s", e)
        return rows
    rows.sort(key=lambda x: x["pct"] if x["pct"] is not None else -999, reverse=True)
    return rows


def get_hk_list(blocking: bool = True) -> list:
    """港股实时行情列表（代码/名称/现价/涨跌幅/市值/PE/PB）

    blocking=False（自选列表批量场景）：缓存未命中时直接返回空，
    不触发慢请求，避免阻塞列表接口。
    """
    key = ("hk_list",)
    if not blocking:
        hit = _store.get(key)
        if hit and hit["data"] and time.time() - hit["time"] < _TTL:
            return hit["data"]
        return []

    return cached(key, _TTL, _em_hk_list, neg_ttl=_NEG_TTL)


def _spot_row(sym: str, blocking: bool = True) -> dict:
    """从列表缓存里查单只（已停牌/不在列表则为空）"""
    for r in get_hk_list(blocking=blocking):
        if r["code"] == sym:
            return r
    return {}


def _quote_from_tencent(sym: str) -> dict:
    """腾讯 qt.gtimg.cn 港股报价（快源，约 2 秒）→ 标准 quote 结构；失败返回空

    字段（~ 分隔）：[1]名称 [2]代码 [3]现价 [4]昨收 [5]今开 [6]成交量(股)
    [31]涨跌额 [32]涨跌幅 [33]最高 [34]最低 [37]成交额(港元)
    """
    try:
        resp = http_get(_TENCENT_QUOTE_URL.format(code=sym), timeout=5)
        txt = resp.text
    except Exception as e:
        logger.warning("腾讯港股报价失败 %s: %s", sym, e)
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
        "code": parts[2] or sym,
        "name": parts[1] or sym,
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


def get_hk_quote(symbol: str, blocking: bool = True) -> dict:
    """单只港股实时行情（腾讯 qt.gtimg 优先，东财单只接口兜底，再回落列表缓存）

    blocking=False（自选列表等批量场景）：缓存未命中时直接返回空，
    不发起慢网络请求，避免串行阻塞整个列表接口；报价由后续刷新补齐。
    """
    sym = _normalize_hk(symbol)
    if not sym:
        return {}
    key = ("hk_quote", sym)
    if not blocking:
        hit = _store.get(key)
        if hit and hit["data"] and time.time() - hit["time"] < 60:
            return hit["data"]
        # 单只缓存未命中：兜底查港股列表缓存（快数据源，缓存命中毫秒级）
        row = _spot_row(sym, blocking=False)
        if row:
            return {
                "code": row["code"],
                "name": row["name"],
                "price": row["price"],
                "pre_close": row["prev_close"],
                "change": None,
                "pct_change": row["pct"],
                "open": row["open"],
                "high": row["high"],
                "low": row["low"],
            }
        return {}          # 均未命中：不阻塞，快速返回空

    def _calc():
        q = _quote_from_tencent(sym)      # 快源优先（约 2 秒）
        if q:
            return q
        try:                              # 兜底：东财单只接口
            resp = http_get(_QUOTE_URL, params={
                "secid": f"116.{sym}", "fltt": 2, "invt": 2,
                "fields": "f43,f44,f45,f46,f47,f48,f57,f58,f60,f168,f169,f170",
            }, timeout=10)
            d = (resp.json() or {}).get("data") or {}
        except Exception as e:
            logger.warning("港股单只行情失败 %s: %s", sym, e)
            d = {}
        if not d or d.get("f43") in (None, "-"):
            row = _spot_row(sym)
            if not row:
                return {}
            d = {"f57": sym, "f58": row["name"], "f43": row["price"], "f44": row["high"],
                 "f45": row["low"], "f46": row["open"], "f60": row["prev_close"],
                 "f170": row["pct"]}
        price, pre = _f(d.get("f43")), _f(d.get("f60"))
        vol, amt = _f(d.get("f47")), _f(d.get("f48"))
        high, low = _f(d.get("f44")), _f(d.get("f45"))
        return {
            "code": d.get("f57") or sym,
            "name": d.get("f58") or sym,
            "price": price,
            "pre_close": pre,
            "change": _f(d.get("f169")),
            "pct_change": _f(d.get("f170")),
            "open": _f(d.get("f46")),
            "high": high,
            "low": low,
            "volume_wan": round(vol / 1e4, 2) if vol is not None else None,
            "amount_yi": round(amt / 1e8, 2) if amt is not None else None,
            "turnover": _f(d.get("f168")),
            "amplitude": round((high - low) / pre * 100, 2) if high is not None and low is not None and pre else None,
        }

    return cached(key, 60, _calc, neg_ttl=_NEG_TTL)


def _kline_from_em(sym: str) -> list:
    """东财前复权日线：自带涨跌额/涨跌幅/振幅/换手率/成交额（量:股, 额:港元）"""
    try:
        df = ak_call(ak.stock_hk_hist, symbol=sym, period="daily", adjust="qfq")
    except Exception as e:
        logger.warning("港股东财日线不可用 %s: %s", sym, e)
        return []
    if df is None or df.empty:
        return []
    out, prev_close = [], None
    for _, r in df.iterrows():
        close = _f(r.get("收盘"))
        if close is None:
            continue
        pre = _f(r.get("昨收")) or prev_close
        change = _f(r.get("涨跌额"))
        pct = _f(r.get("涨跌幅"))
        if change is None and pre:
            change = round(close - pre, 3)
        if pct is None and pre:
            pct = round((close / pre - 1) * 100, 2)
        vol, amt = _f(r.get("成交量")), _f(r.get("成交额"))
        out.append({
            "date": _norm_date(r.get("日期")),
            "open": _f(r.get("开盘")),
            "high": _f(r.get("最高")),
            "low": _f(r.get("最低")),
            "close": close,
            "change": round(change, 3) if change is not None else None,
            "pct_change": pct,
            "volume": round(vol / 1e4, 2) if vol is not None else None,   # 万股
            "amount": round(amt / 1e8, 2) if amt is not None else None,   # 亿港元
            "amplitude": _f(r.get("振幅")),
            "turnover": _f(r.get("换手率")),
        })
        prev_close = close
    return out


def _kline_from_sina(sym: str) -> list:
    """新浪不复权日线（兜底）：无成交额，涨跌由相邻收盘推算，量:股"""
    try:
        df = ak_call(ak.stock_hk_daily, symbol=sym, adjust="")
    except Exception as e:
        logger.warning("港股新浪日线不可用 %s: %s", sym, e)
        return []
    if df is None or df.empty:
        return []
    out, prev_close = [], None
    for _, r in df.iterrows():
        close = _f(r.get("close"))
        if close is None:
            continue
        change = round(close - prev_close, 3) if prev_close else None
        pct = round((close / prev_close - 1) * 100, 2) if prev_close else None
        vol = _f(r.get("volume"))
        out.append({
            "date": _norm_date(r.get("date")),
            "open": _f(r.get("open")),
            "high": _f(r.get("high")),
            "low": _f(r.get("low")),
            "close": close,
            "change": change,
            "pct_change": pct,
            "volume": round(vol / 1e4, 2) if vol is not None else None,
            "amount": None,
        })
        prev_close = close
    return out


def get_hk_kline(symbol: str, days: int = 250,
                 start_date=None, end_date=None) -> list:
    """港股日K；symbol 兼容 00700 / 700 / 00700.HK
    传 start_date/end_date（YYYY-MM-DD）时按区间取，否则取最近 days 根"""
    sym = _normalize_hk(symbol)
    if not sym:
        return []

    def _calc():
        kline = _kline_from_em(sym) or _kline_from_sina(sym)
        if not kline:
            return []
        if start_date and end_date:
            s, e = str(start_date)[:10], str(end_date)[:10]
            return [k for k in kline if s <= k["date"] <= e]
        return kline[-days:]

    key = ("hk_kline", sym, days, str(start_date or ""), str(end_date or ""))
    return cached(key, _TTL, _calc, neg_ttl=_NEG_TTL)


def get_hk_detail(symbol: str) -> dict:
    """个股页头部：实时行情 + 52 周高低"""
    sym = _normalize_hk(symbol)
    if not sym:
        return {}
    q = get_hk_quote(sym)
    kline = get_hk_kline(sym, 250)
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
        "stock_code": f"{sym}.HK",
        "stock_name": q.get("name") or sym,
        "market": "HK",
        "currency": "HKD",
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
        "amplitude": q.get("amplitude") if q.get("amplitude") is not None else last.get("amplitude"),
        "turnover": q.get("turnover") if q.get("turnover") is not None else last.get("turnover"),
        "high_52w": max(highs) if highs else None,
        "low_52w": min(lows) if lows else None,
    }


def search_hk(keyword: str, limit: int = 10) -> list:
    """港股搜索（东财代码表：代码/名称/拼音），返回字段与 A 股 search_stocks 对齐
    仅保留正股（smallType=3），剔除人民币柜台（8xxxx）与窝轮/牛熊证"""
    kw = (keyword or "").strip()
    if not kw:
        return []

    def _calc():
        try:
            resp = http_get(_SEARCH_URL, params={
                "client": "web", "keyword": kw, "pageIndex": 1, "pageSize": 20,
            }, timeout=10)
            rows = (resp.json() or {}).get("result") or []
        except Exception as e:
            logger.warning("港股搜索失败 %s: %s", kw, e)
            return []
        out = []
        for r in rows:
            code = str(r.get("code") or "")
            if r.get("market") != 116 or r.get("smallType") != 3:
                continue
            if code.startswith("8"):      # 人民币柜台（如 80700 腾讯-R）
                continue
            out.append({
                "ts_code": f"{code}.HK",
                "symbol": code,
                "name": r.get("shortName") or code,
                "area": "香港",
                "industry": "港股",
                "market": "HK",
                "list_date": "",
            })
        return out[:limit]

    return cached(("hk_search", kw.lower(), limit), 600, _calc, neg_ttl=_NEG_TTL) or []
