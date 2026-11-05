# -*- coding: utf-8 -*-
"""自选股接口"""
import logging
import threading

from flask import Blueprint, jsonify, request
from flask_login import current_user, login_required

from app.models.favorite_dao import WatchlistDAO
from app.services.cb_service import get_cb_quote, normalize_cb
from app.services.hk_service import get_hk_quote
from app.services.market_service import MarketService

logger = logging.getLogger(__name__)

favorite_bp = Blueprint("favorite", __name__, url_prefix="/api/favorite")


_warm_lock = threading.Lock()
_warming = set()   # 正在预热中的港股/可转债代码，避免重复起线程


def _warm_quote(fn, code: str):
    """后台线程预热报价缓存，避免阻塞响应；同代码去重，防并发重复请求"""
    with _warm_lock:
        if code in _warming:
            return
        _warming.add(code)

    def _run():
        try:
            fn(code, blocking=True)
        except Exception as e:
            logger.warning("报价预热失败 %s: %s", code, e)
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
    cb_codes = [c for c in codes if normalize_cb(c)]
    a_codes = [c for c in codes if not c.upper().endswith(".HK") and not normalize_cb(c)]
    quotes = {q["stock_code"]: q for q in MarketService.get_realtime_quotes(a_codes)} if a_codes else {}

    for c in hk_codes:          # 港股走港股行情源
        try:
            q = get_hk_quote(c, blocking=False) or {}
        except Exception as e:
            logger.warning("港股自选报价失败 %s: %s", c, e)
            q = {}
        if not q:
            _warm_quote(get_hk_quote, c)
        quotes[c] = _build_quote(c, q)

    for c in cb_codes:          # 可转债走可转债行情源
        try:
            q = get_cb_quote(c, blocking=False) or {}
        except Exception as e:
            logger.warning("可转债自选报价失败 %s: %s", c, e)
            q = {}
        if not q:
            _warm_quote(get_cb_quote, c)
        quotes[c] = _build_quote(c, q)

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


def _build_quote(code: str, q: dict) -> dict:
    """把 quote 统一成自选列表字段结构"""
    return {
        "stock_code": code,
        "stock_name": q.get("name") or code,
        "trade_date": "",
        "current_price": q.get("price"),
        "pct_change": q.get("pct_change") if q.get("pct_change") is not None else 0.0,
        "high": q.get("high"),
        "low": q.get("low"),
        "source": "akshare" if q else "none",
    }


@favorite_bp.route("/add", methods=["POST"])
@login_required
def add():
    data = request.get_json(silent=True) or {}
    code = (data.get("stock_code") or "").strip()
    if not code:
        return jsonify({"code": -1, "msg": "请传入股票代码", "data": {}})
    name = data.get("stock_name")
    if not name:
        if code.upper().endswith(".HK"):
            name = get_hk_quote(code).get("name") or code
        elif normalize_cb(code):
            name = get_cb_quote(code).get("name") or code
        else:
            name = MarketService.get_stock_name(code) or code
    if WatchlistDAO.add(current_user.user_account, code, name):
        if code.upper().endswith(".HK"):
            _warm_quote(get_hk_quote, code)
        elif normalize_cb(code):
            _warm_quote(get_cb_quote, code)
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
