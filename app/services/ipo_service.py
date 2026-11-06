# -*- coding: utf-8 -*-
"""
打新股服务：新股申购列表（tushare new_share，需 200 积分）
- upcoming：即将申购 / 申购中 / 已申购待上市（按申购日升序）
- recent：近 30 天已申购新股回顾（按申购日降序，含中签率/冻结资金）
- 内存缓存 30 分钟；接口失败或数据为空时返回空列表，由前端展示空态
- 实测字段（旧版结构）：ts_code/sub_code/name/ipo_date/issue_date/amount/
  market_amount/price/pe/limit_amount/funds/ballot
- 注意：部分数据源 ipo_date 早于 issue_date（实为公告日），
  仅当 ipo_date > issue_date 时才视为有效上市日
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


def _valid_listing(r: dict) -> bool:
    """ipo_date 晚于申购日才视为有效上市日"""
    i, p = r["issue_date"], r["ipo_date"]
    return bool(p and i and p > i)


def _status(r: dict, today: str) -> str:
    issue = r["issue_date"]
    if _valid_listing(r) and r["ipo_date"] < today:
        return "已上市"
    if issue is None:
        return "待上市"
    if issue > today:
        return "待申购"
    return "今日申购" if issue == today else "待上市"


def get_ipo_list() -> dict:
    """返回 {upcoming:[...], recent:[...], update_time}"""
    def _calc():
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        # 向前 150 天覆盖已申购/已上市次新股，向后 60 天覆盖待申购
        start = (now - timedelta(days=150)).strftime("%Y%m%d")
        end = (now + timedelta(days=60)).strftime("%Y%m%d")

        rows = []
        try:
            df = ts_client.call("new_share", start_date=start, end_date=end)
            if df is not None and not df.empty:
                for _, r in df.iterrows():
                    item = {
                        "ts_code": r.get("ts_code"),
                        "sub_code": r.get("sub_code"),
                        "name": r.get("name"),
                        "price": _f(r.get("price")),
                        "pe": _f(r.get("pe")),
                        "amount": _f(r.get("amount")),                # 发行总量（万股）
                        "market_amount": _f(r.get("market_amount")),  # 网上发行量（万股）
                        "limit_amount": _f(r.get("limit_amount")),    # 申购上限/顶格（万股）
                        "funds": _f(r.get("funds")),                  # 冻结资金（万元）
                        "ballot": _f(r.get("ballot")),                # 中签率（%）
                        "issue_date": _fmt_date(r.get("issue_date")),
                        "ipo_date": _fmt_date(r.get("ipo_date")),
                    }
                    item["status"] = _status(item, today)
                    item["listed"] = _valid_listing(item)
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
            key=lambda r: (r["issue_date"] or "9999-99-99", r["ipo_date"] or "9999-99-99"),
        )
        # 近期申购回顾：近 30 天内已过申购日的记录，按申购日降序
        recent_cutoff = (now - timedelta(days=_RECENT_DAYS)).strftime("%Y-%m-%d")
        recent = sorted(
            [r for r in rows if r["issue_date"] and recent_cutoff <= r["issue_date"] < today],
            key=lambda r: r["issue_date"], reverse=True,
        )

        return {"upcoming": upcoming, "recent": recent,
                "update_time": now.strftime("%Y-%m-%d %H:%M")}

    return cached(("ipo_list",), _TTL, _calc)
