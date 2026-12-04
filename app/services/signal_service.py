# -*- coding: utf-8 -*-
"""
技术指标信号服务：基于已有指标序列，识别买卖信号点
- 复用 IndicatorService.compute_indicators 的指标结果（同一份 K 线/指标数据，零额外请求）
- 信号类型：
  - MACD 金叉（DIF 上穿 DEA，看多）/ 死叉（DIF 下穿 DEA，看空）
  - MA 金叉（MA5 上穿 MA10，看多）/ 死叉（MA5 下穿 MA10，看空）
  - KDJ 超卖金叉（K 上穿 D 且 K<30，看多）/ 超买死叉（K 下穿 D 且 K>70，看空）
- 输出：
  - marks: 每日信号标记（与 K 线逐日对齐），供前端主图 markPoint 标注
  - events: 信号事件列表 [{date, type, name, side}]，供信号面板展示
"""
import numpy as np
import pandas as pd

from app.services.indicator_service import compute_indicators


def _cross(prev_a, prev_b, cur_a, cur_b):
    """返回 a 与 b 是否发生上穿(+1)/下穿(-1)/无(0)"""
    if prev_a is None or prev_b is None or cur_a is None or cur_b is None:
        return 0
    if prev_a <= prev_b and cur_a > cur_b:
        return 1
    if prev_a >= prev_b and cur_a < cur_b:
        return -1
    return 0


def compute_signals(kline: list) -> dict:
    """输入 K 线列表 → {marks:[...], events:[...]}"""
    if not kline:
        return {"marks": [], "events": []}

    ind = compute_indicators(kline)
    n = len(kline)
    dates = [d.get("date", "") for d in kline]

    macd = ind.get("macd", {})
    ma = ind.get("ma", {})
    kdj = ind.get("kdj", {})

    dif, dea = macd.get("dif", []), macd.get("dea", [])
    ma5, ma10 = ma.get("ma5", []), ma.get("ma10", [])
    k, d = kdj.get("k", []), kdj.get("d", [])

    marks = [None] * n       # 每日标记：{signal:'buy'|'sell', name}
    events = []              # 信号事件列表（倒序，最新在前）

    for i in range(1, n):
        sig = None

        # MACD 金叉/死叉
        c = _cross(dif[i-1], dea[i-1], dif[i], dea[i])
        if c == 1:
            sig = ("buy", "MACD金叉")
        elif c == -1:
            sig = ("sell", "MACD死叉")

        # MA 金叉/死叉（与 MACD 同向叠加时保留 MA 信号，MACD 优先）
        if sig is None:
            c = _cross(ma5[i-1], ma10[i-1], ma5[i], ma10[i])
            if c == 1:
                sig = ("buy", "MA金叉")
            elif c == -1:
                sig = ("sell", "MA死叉")

        # KDJ 超卖金叉 / 超买死叉
        if sig is None:
            c = _cross(k[i-1], d[i-1], k[i], d[i])
            if c == 1 and k[i] is not None and k[i] < 30:
                sig = ("buy", "KDJ超卖金叉")
            elif c == -1 and k[i] is not None and k[i] > 70:
                sig = ("sell", "KDJ超买死叉")

        if sig:
            side, name = sig
            marks[i] = {"signal": side, "name": name}
            events.append({"date": dates[i], "type": name, "side": side})

    events.reverse()   # 最新信号在前
    return {"marks": marks, "events": events}
