# -*- coding: utf-8 -*-
"""
首页仪表盘聚合服务
- 一次性返回首页 Dashboard 所需的全部数据，减少前端多次请求：
  - market_breadth：全市场涨跌家数 / 成交额合计 / 涨跌停家数（由 ScreenerService 全市场快照聚合）
  - indexes：核心指数概览（复用 MarketService.get_index_overview）
  - regime：市场状态识别（趋势上行/下行/震荡 + 波动率，复用 regime_service.detect）
  - sentiment：涨停/炸板/跌停情绪（复用 MarketHotService.get_sentiment）
- 各子数据源独立缓存、各自降级，任一失败不影响其它模块返回
"""
import logging

from app.services.market_service import MarketService
from app.services.regime_service import detect as detect_regime
from app.services.market_hot_service import MarketHotService
from app.services.screener_service import ScreenerService

logger = logging.getLogger(__name__)


def get_dashboard() -> dict:
    """聚合首页仪表盘数据，返回 {breadth, indexes, regime, sentiment}"""
    result = {
        "breadth": None,
        "indexes": [],
        "regime": None,
        "sentiment": None,
    }

    # ① 市场宽度：涨跌家数 / 成交额 / 涨跌停（复用全市场快照）
    try:
        universe = ScreenerService.get_universe()
        rows = universe.get("rows") or []
        if rows:
            up = sum(1 for r in rows if (r.get("pct") or 0) > 0)
            down = sum(1 for r in rows if (r.get("pct") or 0) < 0)
            flat = len(rows) - up - down
            total_amt = round(sum((r.get("amount") or 0) for r in rows), 2)  # 亿
            # 涨跌停按 A 股 10%/20% 主板规则粗略统计：|pct|>=9.8 视为涨停/跌停
            limit_up = sum(1 for r in rows if (r.get("pct") or 0) >= 9.8)
            limit_down = sum(1 for r in rows if (r.get("pct") or 0) <= -9.8)
            result["breadth"] = {
                "trade_date": universe.get("trade_date"),
                "up": up,
                "down": down,
                "flat": flat,
                "total": len(rows),
                "limit_up": limit_up,
                "limit_down": limit_down,
                "total_amount_yi": total_amt,
            }
    except Exception as e:
        logger.warning("市场宽度聚合失败: %s", e)

    # ② 核心指数概览
    try:
        result["indexes"] = MarketService.get_index_overview()
    except Exception as e:
        logger.warning("指数概览拉取失败: %s", e)

    # ③ 市场状态识别
    try:
        result["regime"] = detect_regime()
    except Exception as e:
        logger.warning("市场状态识别失败: %s", e)

    # ④ 涨停/炸板/跌停情绪
    try:
        result["sentiment"] = MarketHotService.get_sentiment()
    except Exception as e:
        logger.warning("市场情绪拉取失败: %s", e)

    return result
