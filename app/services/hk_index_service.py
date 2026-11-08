# -*- coding: utf-8 -*-
"""
港股三大指数服务
- 指数实时行情：直连新浪 hq.sinajs.cn（免费、稳定，含点位/涨跌额/涨跌幅/高低）
  注：不调用 akshare 的 stock_hk_index_spot_sina，因其内部用裸 requests.get，
  在本机会触发 certifi CA 证书路径失效（TLS 握手失败）；改用 web_client.http_get
  （trust_env=False + 系统有效 CA）直连，并自行解析返回字段。
- 成分股列表：
  - 恒生指数 HSI：yfiua 官方成分股静态 JSON（88 只，数据源自恒生指数公司）
  - 恒生科技 HSTECH / 恒生国企 HSCEI：恒生官网免费页仅公开 Top 10，
    完整成分股（30/50 只）需付费数据，故内置官网 Top 10 兜底
- 内存缓存：行情 300s / 成分股 86400s（成分股变动低频，缓存一天）
"""
import logging
import re

from app.datasources.web_client import http_get
from app.services.hk_service import get_hk_list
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

# 新浪港股指数实时行情接口（hkHSI / hkHSTECH / hkHSCEI）
_SINA_QUOTE_URL = "https://hq.sinajs.cn/rn=mtf2t&list=hkHSI,hkHSTECH,hkHSCEI"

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


def _parse_sina(text: str) -> list:
    """解析新浪 hq.sinajs.cn 返回文本，提取三大指数行情

    每行格式：var hq_str_hkHSI="HSI,名称,今开,昨收,最高,最低,最新价,涨跌额,涨跌幅,...";
    字段下标：0代码 1名称 2今开 3昨收 4最高 5最低 6最新价 7涨跌额 8涨跌幅
    """
    rows = []
    for m in re.finditer(r'hq_str_hk(\w+)="([^"]*)"', text):
        code = m.group(1)
        if code not in HK_INDEXES:
            continue
        parts = m.group(2).split(",")
        if len(parts) < 9:
            continue
        rows.append({
            "code": code,
            "name": parts[1] or HK_INDEXES[code],
            "price": _f(parts[6]),
            "change": _f(parts[7]),
            "pct_change": _f(parts[8]),
            "open": _f(parts[2]),
            "high": _f(parts[4]),
            "low": _f(parts[5]),
            "prev_close": _f(parts[3]),
        })
    return rows


def get_hk_index_quotes() -> list:
    """三大指数实时行情 [{code,name,price,change,pct_change,open,high,low,prev_close}]"""
    def _calc():
        try:
            resp = http_get(_SINA_QUOTE_URL,
                            headers={"Referer": "https://vip.stock.finance.sina.com.cn/"},
                            timeout=10)
            resp.encoding = "gb18030"
            rows = _parse_sina(resp.text)
        except Exception as e:
            logger.warning("港股指数实时行情拉取失败: %s", e)
            return []
        if not rows:
            return []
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
    """单指数成分股 {code,name,total,constituents:[{code,name,price,pct,market_cap,pe,pb}],full:bool}

    HSI 返回完整 88 只（官方）；HSTECH/HSCEI 返回官网公开 Top 10（full=False）。
    每只成分股通过港股行情列表（东财全量，含市值/PE/PB）补全实时行情与估值字段。
    """
    code = (code or "").strip().upper()
    if code not in HK_INDEXES:
        return {}

    def _calc():
        if code == "HSI":
            cons = _fetch_cons_json("hsi")
            if not cons:
                cons = _HSTECH_TOP10   # 兜底：避免接口异常时为空
            full = True
        else:
            cons = _HSTECH_TOP10 if code == "HSTECH" else _HSCEI_TOP10
            full = False

        # 用港股行情列表补全市值/PE/PB（强制拉取，确保成分股有完整估值字段）
        quote_map = {}
        for r in get_hk_list() or []:
            quote_map[r["code"]] = r
        enriched = []
        for c in cons:
            sym = _normalize(c["code"])
            q = quote_map.get(sym, {})
            enriched.append({
                "code": sym or c["code"],
                "name": q.get("name") or c["name"],   # 优先港股列表里的中文名
                "price": q.get("price"),
                "pct": q.get("pct"),
                "market_cap": q.get("market_cap"),
                "pe": q.get("pe"),
                "pb": q.get("pb"),
            })
        enriched.sort(key=lambda x: x["pct"] if x["pct"] is not None else -999, reverse=True)
        return {"code": code, "name": HK_INDEXES[code],
                "total": len(enriched), "constituents": enriched, "full": full}

    return cached(("hk_index_cons", code), 300, _calc)


def _normalize(code: str) -> str:
    """'1810.HK'/'0700' -> '01810'/'00700'"""
    s = str(code or "").strip().upper().replace(".HK", "")
    s = s.lstrip("0") or s
    return s.zfill(5) if s.isdigit() else s
