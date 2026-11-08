# -*- coding: utf-8 -*-
"""
财报日历服务：财报披露日历 + 业绩快报（营收/利润同比）
- 财报披露日历：disclosure_date（未来披露计划）
- 业绩快报：express（最新报告期，营收/利润及同比增速）
  - 字段映射：revenue=营业收入, n_income=净利润, diluted_eps=EPS,
    yoy_net_profit=净利润同比变化额(元)，需自算百分比
  - 营收同比：express 无此字段，用 fina_indicator.or_yoy 补充（比例值×100）
- 股票名称：MarketService.get_stock_basic 建 ts_code→name 映射补齐
- 内存缓存 30 分钟
"""
import logging
from datetime import datetime, timedelta

import pandas as pd

from app.datasources.tushare_client import ts_client
from app.services.market_service import MarketService
from app.utils.cache import cached

logger = logging.getLogger(__name__)
_TTL = 1800


def _latest_period() -> str:
    """最新已结束报告期（YYYYMMDD）"""
    now = datetime.now()
    y, m = now.year, now.month
    if m <= 3:
        return f"{y - 1}1231"
    if m <= 6:
        return f"{y}0331"
    if m <= 9:
        return f"{y}0630"
    return f"{y}0930"


def _f(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f == f else None


def _fmt_date(s):
    s = str(s)
    return f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) >= 8 else s


def get_calendar() -> dict:
    """返回 {disclosures:[...], expresses:[...], period}"""
    def _calc():
        today = datetime.now()
        # 股票名称映射（披露日历 + 业绩快报共用）
        name_map = {}
        try:
            basic = MarketService.get_stock_basic()
            if basic is not None and not basic.empty:
                name_map = dict(zip(basic["ts_code"], basic["name"]))
        except Exception as e:
            logger.warning("股票名称映射失败: %s", e)

        # ① 财报披露日历（未来 60 天预约披露）
        disclosures = []
        try:
            disc = ts_client.call(
                "disclosure_date",
                start_date=today.strftime("%Y%m%d"),
                end_date=(today + timedelta(days=60)).strftime("%Y%m%d"),
            )
            if disc is not None and not disc.empty:
                disc = disc.sort_values("ann_date")
                for _, r in disc.head(200).iterrows():
                    ts_code = r.get("ts_code")
                    disclosures.append({
                        "ts_code": ts_code,
                        "name": name_map.get(ts_code, ""),
                        "ann_date": _fmt_date(r.get("ann_date")),
                        "end_date": _fmt_date(r.get("end_date")),
                    })
        except Exception as e:
            logger.warning("财报披露日历拉取失败: %s", e)

        # ② 业绩快报（最新报告期）
        period = _latest_period()
        expresses = []
        try:
            exp = ts_client.call("express", period=period)
            if exp is not None and not exp.empty:
                exp = exp.sort_values("ann_date", ascending=False)
                codes = exp["ts_code"].astype(str).tolist()

                # 去年同期报告期（如 20260930 -> 20250930）
                prev_period = f"{int(period[:4]) - 1}{period[4:]}"

                # 营收/净利润同比：逐只调 income（单只+period 才有效，不支持逗号多只）
                # 拿去年同期营收/净利润自算同比（fina_indicator 同比字段单位不统一，
                # express 的 yoy_net_profit 在扭亏时失真，均不可靠）
                prev_rev, prev_profit = {}, {}
                for c in codes:
                    try:
                        fin = ts_client.call("income", ts_code=c, period=prev_period,
                                             fields="ts_code,revenue,n_income")
                        if fin is not None and not fin.empty:
                            r0 = fin.iloc[0]
                            prev_rev[c] = _f(r0.get("revenue"))
                            prev_profit[c] = _f(r0.get("n_income"))
                    except Exception:
                        continue

                def _yoy(cur, prev):
                    if cur is None or prev is None or prev == 0:
                        return None
                    return round((cur - prev) / abs(prev) * 100, 2)

                for _, r in exp.head(200).iterrows():
                    ts_code = r.get("ts_code")
                    revenue = _f(r.get("revenue"))
                    n_income = _f(r.get("n_income"))
                    expresses.append({
                        "ts_code": ts_code,
                        "name": name_map.get(ts_code, ""),
                        "ann_date": _fmt_date(r.get("ann_date")),
                        "revenue": round(revenue / 1e8, 2) if revenue is not None else None,
                        "net_profit": round(n_income / 1e8, 2) if n_income is not None else None,
                        "revenue_yoy": _yoy(revenue, prev_rev.get(ts_code)),
                        "net_profit_yoy": _yoy(n_income, prev_profit.get(ts_code)),
                        "eps": _f(r.get("diluted_eps")),
                    })
        except Exception as e:
            logger.warning("业绩快报拉取失败: %s", e)

        return {"period": period, "disclosures": disclosures,
                "expresses": expresses}

    return cached(("earnings_calendar",), _TTL, _calc)
