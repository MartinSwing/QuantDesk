# -*- coding: utf-8 -*-
"""
打新股服务：新股申购列表（Tushare new_share + stock_basic 关联）

数据源：
- new_share：申购明细（申购日 issue_date、发行价 price、市盈率 pe、发行量、中签率等）
  注意：new_share 的 ipo_date 字段实为「公告日」，并非上市日，不能用于判断上市状态
- stock_basic：股票基础信息，含权威上市日 list_date 与市场分类 market
  （主板/创业板/科创板/北交所）

上市状态判断：以 stock_basic.list_date 为准
- list_date 存在且 <= 今天  → 已上市
- 否则 → 待上市（或待申购/今日申购，按申购日区分）

市场范围：仅保留沪深两市（主板/创业板/科创板），过滤北交所（920xxx.BJ）
"""
import logging
from datetime import datetime, timedelta

from app.datasources.tushare_client import ts_client
from app.utils.cache import cached

logger = logging.getLogger(__name__)
_TTL = 1800          # 缓存 30 分钟
_RECENT_DAYS = 30    # "近期申购回顾"回看窗口
_WAIT_MAX_DAYS = 14  # "待上市"状态最多展示申购后 N 天内的记录（防陈旧数据刷屏）


def _f(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _fmt_date(s):
    s = str(s or "")
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) >= 8 and s != "nan" else (s if s and s != "nan" else None)


def _build_stock_basic_map():
    """ts_code -> {list_date, market}，上市状态 + 市场分类权威来源"""
    m = {}
    try:
        df = ts_client.call("stock_basic", list_status="L",
                            fields="ts_code,name,list_date,market")
        if df is not None and not df.empty:
            for _, r in df.iterrows():
                m[str(r["ts_code"])] = {
                    "list_date": _fmt_date(r.get("list_date")),
                    "market": str(r.get("market") or ""),
                }
    except Exception as e:
        logger.warning("stock_basic 拉取失败: %s", e)
    return m


def get_ipo_list() -> dict:
    """返回 {upcoming:[...], recent:[...], update_time}"""
    def _calc():
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        start = (now - timedelta(days=150)).strftime("%Y%m%d")
        end = (now + timedelta(days=60)).strftime("%Y%m%d")

        # 权威上市状态 + 市场分类
        basic = _build_stock_basic_map()

        rows = []
        try:
            df = ts_client.call("new_share", start_date=start, end_date=end)
            if df is not None and not df.empty:
                for _, r in df.iterrows():
                    ts_code = str(r.get("ts_code") or "")
                    info = basic.get(ts_code, {})
                    market = info.get("market", "")
                    # 过滤北交所：优先按 market 字段，其次按代码前缀 920 / .BJ 后缀兜底
                    is_bj = (market == "北交所"
                             or ts_code.startswith("920")
                             or ts_code.endswith(".BJ"))
                    if is_bj:
                        continue
                    issue_date = _fmt_date(r.get("issue_date"))
                    # 上市状态：出现在 stock_basic 上市列表(L)中即视为已上市
                    # （list_date 在本数据源被污染为申购日，故用集合成员判断更可靠）
                    listed = ts_code in basic
                    item = {
                        "ts_code": ts_code,
                        "sub_code": r.get("sub_code"),
                        "name": r.get("name"),
                        "price": _f(r.get("price")),
                        "pe": _f(r.get("pe")),
                        "amount": _f(r.get("amount")),                # 发行总量（万股）
                        "market_amount": _f(r.get("market_amount")),  # 网上发行量（万股）
                        "limit_amount": _f(r.get("limit_amount")),    # 申购上限/顶格（万股）
                        "funds": _f(r.get("funds")),                  # 冻结资金（万元）
                        "ballot": _f(r.get("ballot")),                # 中签率（%）
                        "issue_date": issue_date,
                        "list_date": info.get("list_date"),            # 上市日（数据源字段）
                        "market": market,
                    }
                    item["listed"] = listed
                    item["status"] = _status(item, today, listed)
                    rows.append(item)
        except Exception as e:
            logger.warning("新股申购列表拉取失败: %s", e)
            return {"upcoming": [], "recent": [], "update_time": now.strftime("%Y-%m-%d %H:%M")}

        # 即将申购/申购中/待上市：按申购日升序；
        # "待上市"仅保留申购后 _WAIT_MAX_DAYS 天内的记录，过滤上市日长期缺失的陈旧数据
        wait_cutoff = (now - timedelta(days=_WAIT_MAX_DAYS)).strftime("%Y-%m-%d")
        upcoming = sorted(
            [r for r in rows
             if r["status"] in ("待申购", "今日申购")
             or (r["status"] == "待上市" and (r["issue_date"] or "") >= wait_cutoff)],
            key=lambda r: (r["issue_date"] or "9999-99-99", r["list_date"] or "9999-99-99"),
        )
        # 近期申购回顾：近 30 天内已过申购日的记录，按申购日降序（含已上市）
        recent_cutoff = (now - timedelta(days=_RECENT_DAYS)).strftime("%Y-%m-%d")
        recent = sorted(
            [r for r in rows if r["issue_date"] and recent_cutoff <= r["issue_date"] < today],
            key=lambda r: r["issue_date"], reverse=True,
        )

        return {"upcoming": upcoming, "recent": recent,
                "update_time": now.strftime("%Y-%m-%d %H:%M")}

    return cached(("ipo_list",), _TTL, _calc)


def _status(r: dict, today: str, listed: bool) -> str:
    """状态：已上市 > 今日申购 > 待申购 > 待上市"""
    if listed:
        return "已上市"
    issue = r["issue_date"]
    if issue is None:
        return "待申购"   # 公告已发但申购日未定，视为待申购
    if issue > today:
        return "待申购"
    return "今日申购" if issue == today else "待上市"
