# -*- coding: utf-8 -*-
"""自选股接口"""
import logging
import threading

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from app.models.favorite_dao import WatchlistDAO
from app.services.hk_service import get_hk_quote
from app.services.market_service import MarketService

logger = logging.getLogger(__name__)

favorite_bp = Blueprint("favorite", __name__, url_prefix="/api/favorite")


_warm_lock = threading.Lock()
_warming = set()   # 正在预热中的港股代码，避免重复起线程


def _warm_hk_quote(code: str):
    """后台线程预热港股报价缓存，避免阻塞响应；同代码去重，防并发重复请求"""
    with _warm_lock:
        if code in _warming:
            return
        _warming.add(code)

    def _run():
        try:
            get_hk_quote(code, blocking=True)
        except Exception as e:
            logger.warning("港股报价预热失败 %s: %s", code, e)
        finally:
            with _warm_lock:
                _warming.discard(code)

    threading.Thread(target=_run, daemon=True).start()


@favorite_bp.route("/list")
@login_required
def list_favorites():
    items = WatchlistDAO.list_by_user(current_user.user_account)
    codes = [i["stock_code"] for i in items]
    hk_codes = [c for c in codes if c.upper().endswith(".HK")]
    a_codes = [c for c in codes if not c.upper().endswith(".HK")]
    quotes = {q["stock_code"]: q for q in MarketService.get_realtime_quotes(a_codes)} if a_codes else {}
    for c in hk_codes:          # 港股走单独行情源（东财单只接口）
        try:
            q = get_hk_quote(c, blocking=False) or {}
        except Exception as e:   # 单只失败不中断整个列表
            logger.warning("港股自选报价失败 %s: %s", c, e)
            q = {}
        if not q:                # 报价缺失（缓存未命中）→ 后台预热，稍后自动补齐
            _warm_hk_quote(c)
        quotes[c] = {
            "stock_code": c,
            "stock_name": q.get("name") or c,
            "trade_date": "",
            "current_price": q.get("price"),
            "pct_change": q.get("pct_change") if q.get("pct_change") is not None else 0.0,
            "high": q.get("high"),
            "low": q.get("low"),
            "source": "akshare" if q else "none",
        }
    data = []
    for i in items:
        q = quotes.get(i["stock_code"], {})
        data.append({
            "stock_code": i["stock_code"],
            "stock_name": i["stock_name"] or q.get("stock_name", i["stock_code"]),
            "current_price": q.get("current_price"),
            "pct_change": q.get("pct_change", 0.0),
            "high": q.get("high"),
            "low": q.get("low"),
            "source": q.get("source", "none"),
        })
    return jsonify({"code": 0, "msg": "成功", "data": data})


@favorite_bp.route("/add", methods=["POST"])
@login_required
def add():
    data = request.get_json(silent=True) or {}
    code = (data.get("stock_code") or "").strip()
    if not code:
        return jsonify({"code": -1, "msg": "请传入股票代码", "data": {}})
    name = data.get("stock_name")
    if not name:
        name = (get_hk_quote(code).get("name") if code.upper().endswith(".HK")
                else MarketService.get_stock_name(code)) or code
    if WatchlistDAO.add(current_user.user_account, code, name):
        if code.upper().endswith(".HK"):
            _warm_hk_quote(code)   # 后台预热港股报价缓存，自选列表下次刷新即显示价格
        return jsonify({"code": 0, "msg": f"{name}({code}) 已加入自选", "data": {}})
    return jsonify({"code": -1, "msg": "该股票已在自选中", "data": {}})


@favorite_bp.route("/remove", methods=["POST"])
@login_required
def remove():
    data = request.get_json(silent=True) or {}
    code = (data.get("stock_code") or "").strip()
    if not code:
        return jsonify({"code": -1, "msg": "请传入股票代码", "data": {}})
    if WatchlistDAO.remove(current_user.user_account, code):
        return jsonify({"code": 0, "msg": "已从自选移除", "data": {}})
    return jsonify({"code": -1, "msg": "该股票不在自选中", "data": {}})
