# -*- coding: utf-8 -*-
"""
港股三大指数服务
- 指数实时行情：新浪 stock_hk_index_spot_sina（免费、稳定，含点位/涨跌额/涨跌幅/高低）
- 成分股列表：
  - 恒生指数 HSI：yfiua 官方成分股静态 JSON（88 只，数据源自恒生指数公司）
  - 恒生科技 HSTECH / 恒生国企 HSCEI：恒生官网免费页仅公开 Top 10，
    完整成分股（30/50 只）需付费数据，故内置官网 Top 10 兜底
- 内存缓存：行情 300s / 成分股 86400s（成分股变动低频，缓存一天）
"""
import logging

import akshare as ak

from app.datasources.web_client import ak_call, http_get
from app.utils.cache import cached

logger = logging.getLogger(__name__)
_QUOTE_TTL = 300
_CONS_TTL = 86400

# 三大指数：新浪代码 -> 展示名
HK_INDEXES = {
    "HSI": "恒生指数",
    "HSTECH": "恒生科技指数",
    "HSCEI": "恒生中国企业指数",
}

# 恒生官网成分股数据源（yfiua 静态 JSON，数据源自恒生指数公司）
_CONS_URL = "https://yfiua.github.io/index-constituents/constituents-{code}.json"

# 恒生科技指数 Top 10 成分股（恒生官网公开数据，HSTECH 共 30 只，免费页仅示 Top 10）
_HSTECH_TOP10 = [
    {"code": "1810.HK", "name": "小米集团-W"},
    {"code": "9999.HK", "name": "网易-S"},
    {"code": "3690.HK", "name": "美团-W"},
    {"code": "9988.HK", "name": "阿里巴巴-W"},
    {"code": "0700.HK", "name": "腾讯控股"},
    {"code": "1211.HK", "name": "比亚迪股份"},
    {"code": "0981.HK", "name": "中芯国际"},
    {"code": "9618.HK", "name": "京东集团-SW"},
    {"code": "0992.HK", "name": "联想集团"},
    {"code": "9888.HK", "name": "百度集团-SW"},
]

# 恒生中国企业指数（国企指数）Top 10 成分股（恒生官网公开数据，HSCEI 共 50 只）
_HSCEI_TOP10 = [
    {"code": "3690.HK", "name": "美团-W"},
    {"code": "9988.HK", "name": "阿里巴巴-W"},
    {"code": "0700.HK", "name": "腾讯控股"},
    {"code": "1810.HK", "name": "小米集团-W"},
    {"code": "9618.HK", "name": "京东集团-SW"},
    {"code": "0999.HK", "name": "网易-S"},
    {"code": "0981.HK", "name": "中芯国际"},
    {"code": "1024.HK", "name": "快手-W"},
    {"code": "1211.HK", "name": "比亚迪股份"},
    {"code": "9888.HK", "name": "百度集团-SW"},
]


def _f(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def get_hk_index_quotes() -> list:
    """三大指数实时行情 [{code,name,price,change,pct_change,open,high,low,prev_close}]"""
    def _calc():
        try:
            df = ak_call(ak.stock_hk_index_spot_sina)
        except Exception as e:
            logger.warning("港股指数实时行情拉取失败: %s", e)
            return []
        if df is None or df.empty:
            return []
        by_code = {str(r.get("代码")): r for _, r in df.iterrows()}
        rows = []
        for code, name in HK_INDEXES.items():
            r = by_code.get(code)
            if r is None:
                continue
            rows.append({
                "code": code,
                "name": str(r.get("名称") or name),
                "price": _f(r.get("最新价")),
                "change": _f(r.get("涨跌额")),
                "pct_change": _f(r.get("涨跌幅")),
                "open": _f(r.get("今开")),
                "high": _f(r.get("最高")),
                "low": _f(r.get("最低")),
                "prev_close": _f(r.get("昨收")),
            })
        return rows

    return cached(("hk_index_quotes",), _QUOTE_TTL, _calc) or []


def _fetch_cons_json(code: str) -> list:
    """从 yfiua 静态 JSON 抓取成分股 [{code,name}]"""
    try:
        resp = http_get(_CONS_URL.format(code=code), timeout=20)
        data = resp.json()
    except Exception as e:
        logger.warning("成分股抓取失败 %s: %s", code, e)
        return []
    out = []
    for item in data or []:
        sym = item.get("Symbol") or item.get("symbol") or ""
        name = item.get("Name") or item.get("name") or ""
        if sym and name:
            out.append({"code": sym, "name": name})
    return out


def get_hk_index_cons(code: str) -> dict:
    """单指数成分股 {code,name,total,constituents:[{code,name}],full:bool}

    HSI 返回完整 88 只（官方）；HSTECH/HSCEI 返回官网公开 Top 10（full=False）。
    """
    code = (code or "").strip().upper()
    if code not in HK_INDEXES:
        return {}

    def _calc():
        if code == "HSI":
            cons = _fetch_cons_json("hsi")
            if cons:
                return {"code": code, "name": HK_INDEXES[code],
                        "total": len(cons), "constituents": cons, "full": True}
        # 恒生科技 / 国企：官网公开 Top 10 兜底
        top = _HSTECH_TOP10 if code == "HSTECH" else _HSCEI_TOP10
        return {"code": code, "name": HK_INDEXES[code],
                "total": len(top), "constituents": top, "full": False}

    return cached(("hk_index_cons", code), _CONS_TTL, _calc)
