# -*- coding: utf-8 -*-
"""
24/7 全球财经快讯服务（中英双语）
- 中文源：
  - 主源：东方财富全球财经快讯 stock_info_global_em（实时快讯，7×24 更新）
  - 备源：新浪全球实时财经快讯 stock_info_global_sina
- 英文源：
  - 主源：CNBC Top News RSS（https://www.cnbc.com/id/100003114/device/rss/rss.html）
  - 备源：MarketWatch Top Stories RSS
- 内存缓存 2 分钟（中英各自独立缓存），兼顾实时性与接口友好度；任何一次成功即返回
- lang 参数：zh（默认）/ en
"""
import threading
import time
import xml.etree.ElementTree as ET

from flask import current_app

from app.datasources.web_client import http_get

_CACHE = {"zh": {"items": None, "time": 0, "source": ""},
          "en": {"items": None, "time": 0, "source": ""}}
_CACHE_TTL = 120  # 缓存 2 分钟


class NewsService:
    _lock = threading.Lock()

    @staticmethod
    def get_latest_news(limit: int = 60, lang: str = "zh") -> dict:
        """返回 {source, lang, items:[{title, summary, time, url}]}，按发布时间倒序"""
        lang = "en" if lang == "en" else "zh"
        cache = _CACHE[lang]
        now = time.time()
        if cache["items"] is not None and now - cache["time"] < _CACHE_TTL:
            return {"source": cache["source"], "lang": lang,
                    "items": cache["items"][:limit]}
        with NewsService._lock:
            now = time.time()
            if cache["items"] is not None and now - cache["time"] < _CACHE_TTL:
                return {"source": cache["source"], "lang": lang,
                        "items": cache["items"][:limit]}
            items, source = (NewsService._fetch_en() if lang == "en"
                             else NewsService._fetch())
            if items:
                cache["items"] = items
                cache["source"] = source
                cache["time"] = time.time()
            return {"source": source, "lang": lang,
                    "items": items[:limit] if items else []}

    # ---------- 中文源 ----------
    @staticmethod
    def _fetch():
        # 主源：东方财富全球快讯
        try:
            return NewsService._fetch_em(), "东方财富·全球快讯"
        except Exception as e:
            current_app.logger.warning(f"东方财富快讯失败: {e}")
        # 备源：新浪实时快讯
        try:
            return NewsService._fetch_sina(), "新浪财经·实时快讯"
        except Exception as e:
            current_app.logger.warning(f"新浪快讯失败: {e}")
        # 缓存兜底（过期也先用旧数据，避免开天窗）
        if _CACHE["zh"]["items"]:
            return _CACHE["zh"]["items"], (_CACHE["zh"]["source"] or "缓存") + "（缓存）"
        return [], ""

    @staticmethod
    def _fetch_em() -> list:
        import akshare as ak
        df = ak.stock_info_global_em()
        items = []
        for r in df.itertuples(index=False):
            items.append({
                "title": str(getattr(r, "标题", "") or ""),
                "summary": str(getattr(r, "摘要", "") or ""),
                "time": str(getattr(r, "发布时间", "") or ""),
                "url": str(getattr(r, "链接", "") or ""),
            })
        items.sort(key=lambda x: x["time"], reverse=True)
        return items

    @staticmethod
    def _fetch_sina() -> list:
        import akshare as ak
        df = ak.stock_info_global_sina()
        items = []
        for r in df.itertuples(index=False):
            content = str(getattr(r, "内容", "") or "")
            # 新浪格式：内容以【标题】正文 形式组织
            title = content
            if content.startswith("【"):
                title = content[1:content.index("】")] if "】" in content else content[:30]
            items.append({
                "title": title[:40],
                "summary": content,
                "time": str(getattr(r, "时间", "") or ""),
                "url": "",
            })
        items.sort(key=lambda x: x["time"], reverse=True)
        return items

    # ---------- 英文源 ----------
    @staticmethod
    def _fetch_en():
        # 主源：CNBC Top News RSS
        try:
            items = NewsService._fetch_rss(
                "https://www.cnbc.com/id/100003114/device/rss/rss.html",
                ns={"m": "http://search.cnbc.com/rss/2.0/modules/siteContentMetadata",
                    "content": "http://purl.org/rss/1.0/modules/content/"})
            if items:
                return items, "CNBC·Top News"
        except Exception as e:
            current_app.logger.warning(f"CNBC RSS 失败: {e}")
        # 备源：MarketWatch Top Stories RSS
        try:
            items = NewsService._fetch_rss(
                "https://feeds.content.dowjones.io/public/rss/mw_topstories",
                ns={"content": "http://purl.org/rss/1.0/modules/content/"})
            if items:
                return items, "MarketWatch·Top Stories"
        except Exception as e:
            current_app.logger.warning(f"MarketWatch RSS 失败: {e}")
        # 缓存兜底
        if _CACHE["en"]["items"]:
            return _CACHE["en"]["items"], (_CACHE["en"]["source"] or "缓存") + "（缓存）"
        return [], ""

    @staticmethod
    def _fetch_rss(url: str, ns: dict) -> list:
        """解析标准 RSS 2.0：title / description(summary) / pubDate(time) / link(url)"""
        r = http_get(url, timeout=15)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        items = []
        for it in root.iter("item"):
            title = (it.findtext("title") or "").strip()
            if not title:
                continue
            summary = (it.findtext("description") or "").strip()
            # 去掉 CDATA/HTML 标签，纯文本摘要
            summary = NewsService._strip_html(summary)
            pub = (it.findtext("pubDate") or "").strip()
            link = (it.findtext("link") or "").strip()
            items.append({
                "title": title,
                "summary": summary,
                "time": NewsService._fmt_en_time(pub),
                "url": link,
            })
        return items

    @staticmethod
    def _strip_html(s: str) -> str:
        import re
        s = re.sub(r"<[^>]+>", " ", s or "")
        s = s.replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">") \
             .replace("&quot;", '"').replace("&#39;", "'").replace("&nbsp;", " ")
        return re.sub(r"\s+", " ", s).strip()

    @staticmethod
    def _fmt_en_time(pub: str) -> str:
        """RSS pubDate（如 'Mon, 01 Dec 2026 10:20:00 GMT'）→ '2026-12-01 10:20:00'"""
        from email.utils import parsedate_to_datetime
        try:
            dt = parsedate_to_datetime(pub)
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            return pub
