# -*- coding: utf-8 -*-
"""多平台内容发现适配层。

设计原则：
1. 仅依赖 Python 标准库；浏览器通道按需导入 Playwright。
2. 每个平台返回统一条目结构，与 bilibili.py / douyin.py 兼容。
3. 直连不可达时，可用搜索引擎 site: 定向索引降级，结果明确标注 via=search_index，不伪造数据。
4. 需登录的平台使用持久化 Edge profile，用户扫一次码后自动复用 Cookie。
"""
import hashlib
import html
import json
import re
import ssl
import time
import urllib.parse
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
BROWSER_PROFILE = BASE_DIR / "data" / "browser_profile"

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# ---------------------------------------------------------------------------
# 平台注册表
# channel: native | http | browser | index
# native   = 已有专用模块（bilibili / douyin / gov_notice）
# http     = 标准库直连网页/接口解析
# browser  = Playwright + 持久化 Edge profile（首次需登录/过验证）
# index    = 通过搜索引擎 site: 或关键词定向检索（可覆盖登录墙平台）
# fallback = 直连失败时自动降级到搜索引擎定向索引
# ---------------------------------------------------------------------------
GROUPS = [
    {"id": "video", "name": "视频平台"},
    {"id": "social", "name": "图文社区"},
    {"id": "search", "name": "全网搜索"},
    {"id": "academic", "name": "学术文献"},
    {"id": "market", "name": "二手 / 商品"},
    {"id": "tech", "name": "技术社区"},
    {"id": "edu", "name": "教育官方"},
]

PLATFORM_SPECS = {
    # 视频
    "bilibili":    {"name": "B站", "group": "video", "channel": "native", "site": "bilibili.com", "query": {"site": "bilibili.com", "domain": "bilibili.com"}, "note": "API 直连，失败自动降级浏览器"},
    "douyin":      {"name": "抖音", "group": "video", "channel": "native", "site": "douyin.com", "query": {"site": "douyin.com", "domain": "douyin.com"}, "note": "需先扫码登录（独立登录态）"},
    "kuaishou":    {"name": "快手", "group": "video", "channel": "browser", "site": "kuaishou.com", "query": {"site": "kuaishou.com", "domain": "kuaishou.com"}, "fallback": True, "note": "浏览器通道，可登录复用"},
    "channels":    {"name": "微信视频号", "group": "video", "channel": "index", "site": "channels.weixin.qq.com", "query": {"site": "channels.weixin.qq.com", "kw": "微信视频号", "domain": "weixin.qq.com"}, "note": "网页端无开放搜索，走搜索引擎索引"},
    "xigua":       {"name": "西瓜视频", "group": "video", "channel": "index", "site": "ixigua.com", "query": {"site": "ixigua.com", "domain": "ixigua.com"}, "note": "搜索引擎定向索引"},
    "youtube":     {"name": "YouTube", "group": "video", "channel": "index", "site": "youtube.com", "query": {"site": "youtube.com", "domain": "youtube.com"}, "note": "搜索引擎定向索引"},
    # 图文社区
    "xiaohongshu": {"name": "小红书", "group": "social", "channel": "browser", "site": "xiaohongshu.com", "query": {"site": "xiaohongshu.com", "domain": "xiaohongshu.com"}, "alt_kw": "小红书", "fallback": True, "note": "浏览器需登录；网络不通时自动走索引"},
    "zhihu":       {"name": "知乎", "group": "social", "channel": "browser", "site": "zhihu.com", "query": {"site": "zhihu.com", "domain": "zhihu.com"}, "fallback": True, "note": "浏览器需登录；未登录走索引"},
    "weibo":       {"name": "微博", "group": "social", "channel": "browser", "site": "weibo.com", "query": {"site": "weibo.com", "domain": "weibo.com"}, "fallback": True, "note": "浏览器需登录；未登录走索引"},
    "douban":      {"name": "豆瓣", "group": "social", "channel": "http", "site": "douban.com", "query": {"site": "douban.com", "domain": "douban.com"}, "fallback": True, "note": "公开搜索页直连"},
    "wechat":      {"name": "微信公众号", "group": "social", "channel": "index", "site": "mp.weixin.qq.com", "query": {"site": "mp.weixin.qq.com", "domain": "mp.weixin.qq.com"}, "alt_kw": "微信公众号", "note": "360 索引公众号文章"},
    "toutiao":     {"name": "今日头条", "group": "social", "channel": "http", "site": "toutiao.com", "query": {"site": "toutiao.com", "domain": "toutiao.com"}, "fallback": True, "note": "头条搜索直连"},
    "sspai":       {"name": "少数派", "group": "social", "channel": "index", "site": "sspai.com", "query": {"site": "sspai.com", "domain": "sspai.com"}, "note": "搜索引擎定向索引"},
    "tieba":       {"name": "百度贴吧", "group": "social", "channel": "index", "site": "tieba.baidu.com", "query": {"site": "tieba.baidu.com", "domain": "tieba.baidu.com"}, "note": "搜索引擎定向索引"},
    # 全网搜索
    "bing":        {"name": "必应全网", "group": "search", "channel": "http", "site": "cn.bing.com", "query": {}, "note": "公开搜索，覆盖全站内容"},
    "so360":       {"name": "360全网", "group": "search", "channel": "http", "site": "www.so.com", "query": {}, "note": "支持 site: 定向检索"},
    "baidu":       {"name": "百度全网", "group": "search", "channel": "http", "site": "www.baidu.com", "query": {}, "fallback": True, "note": "频繁触发验证码，失败自动降级"},
    # 学术文献
    "cnki":        {"name": "知网", "group": "academic", "channel": "browser", "site": "kns.cnki.net", "query": {"site": "cnki.net", "domain": "cnki.net"}, "fallback": True, "note": "首次需手动过滑块；不通时走索引"},
    "wanfang":     {"name": "万方", "group": "academic", "channel": "browser", "site": "s.wanfangdata.com.cn", "query": {"site": "wanfangdata.com.cn", "domain": "wanfangdata.com.cn"}, "fallback": True, "note": "浏览器通道，可登录复用"},
    "cqvip":       {"name": "维普", "group": "academic", "channel": "index", "site": "qikan.cqvip.com", "query": {"site": "cqvip.com", "domain": "cqvip.com"}, "note": "搜索引擎定向索引"},
    "xueshu":      {"name": "百度学术", "group": "academic", "channel": "index", "site": "xueshu.baidu.com", "query": {"site": "xueshu.baidu.com", "domain": "xueshu.baidu.com"}, "note": "搜索引擎定向索引"},
    "arxiv":       {"name": "arXiv", "group": "academic", "channel": "http", "site": "arxiv.org", "query": {"site": "arxiv.org", "domain": "arxiv.org"}, "fallback": True, "note": "开放 API，英文关键词效果更好"},
    "semantic":    {"name": "Semantic Scholar", "group": "academic", "channel": "http", "site": "semanticscholar.org", "query": {"site": "semanticscholar.org", "domain": "semanticscholar.org"}, "fallback": True, "note": "开放 API，英文关键词效果更好"},
    # 二手 / 商品
    "xianyu":      {"name": "闲鱼", "group": "market", "channel": "browser", "site": "www.goofish.com", "query": {"site": "goofish.com", "kw": "闲鱼", "domain": "goofish.com"}, "alt_kw": "闲鱼", "fallback": True, "note": "浏览器需登录；网络不通时自动走索引"},
    "taobao":      {"name": "淘宝", "group": "market", "channel": "index", "site": "www.taobao.com", "query": {"site": "taobao.com", "domain": "taobao.com"}, "note": "搜索引擎定向索引"},
    "jd":          {"name": "京东", "group": "market", "channel": "index", "site": "www.jd.com", "query": {"site": "jd.com", "domain": "jd.com"}, "note": "搜索引擎定向索引"},
    # 技术社区
    "csdn":        {"name": "CSDN", "group": "tech", "channel": "index", "site": "blog.csdn.net", "query": {"site": "csdn.net", "domain": "csdn.net"}, "note": "搜索引擎定向索引（教程类命中率高）"},
    "juejin":      {"name": "掘金", "group": "tech", "channel": "index", "site": "juejin.cn", "query": {"site": "juejin.cn", "domain": "juejin.cn"}, "note": "搜索引擎定向索引"},
    "github":      {"name": "GitHub", "group": "tech", "channel": "index", "site": "github.com", "query": {"site": "github.com", "domain": "github.com"}, "note": "搜索引擎定向索引"},
    "cnblogs":     {"name": "博客园", "group": "tech", "channel": "index", "site": "www.cnblogs.com", "query": {"site": "cnblogs.com", "domain": "cnblogs.com"}, "note": "搜索引擎定向索引"},
    # 教育官方
    "smartedu":    {"name": "国家中小学智慧教育平台", "group": "edu", "channel": "index", "site": "basic.smartedu.cn", "query": {"site": "smartedu.cn", "domain": "smartedu.cn"}, "note": "搜索引擎定向索引"},
    "xkw":         {"name": "学科网", "group": "edu", "channel": "index", "site": "www.xkw.com", "query": {"site": "xkw.com", "domain": "xkw.com"}, "note": "搜索引擎定向索引"},
    "gov":         {"name": "教育政务官网", "group": "edu", "channel": "native", "site": "edu.chengdu.gov.cn", "query": {"site": "edu.chengdu.gov.cn", "domain": "edu.chengdu.gov.cn"}, "note": "政策通知雷达专用"},
}

DEFAULT_PLATFORMS = ["bilibili", "douyin"]

# URL 域名 -> 平台，用于给全网搜索结果自动标注来源平台
DOMAIN_MAP = [
    ("xiaohongshu.com", "xiaohongshu"), ("xhslink.com", "xiaohongshu"),
    ("zhihu.com", "zhihu"), ("weibo.com", "weibo"), ("weibo.cn", "weibo"),
    ("douban.com", "douban"), ("mp.weixin.qq.com", "wechat"),
    ("channels.weixin.qq.com", "channels"), ("toutiao.com", "toutiao"),
    ("ixigua.com", "xigua"), ("sspai.com", "sspai"), ("tieba.baidu.com", "tieba"),
    ("bilibili.com", "bilibili"), ("douyin.com", "douyin"), ("iesdouyin.com", "douyin"),
    ("kuaishou.com", "kuaishou"), ("youtube.com", "youtube"), ("youtu.be", "youtube"),
    ("cnki.net", "cnki"), ("wanfangdata.com.cn", "wanfang"), ("cqvip.com", "cqvip"),
    ("xueshu.baidu.com", "xueshu"), ("arxiv.org", "arxiv"), ("semanticscholar.org", "semantic"),
    ("goofish.com", "xianyu"), ("2.taobao.com", "xianyu"), ("taobao.com", "taobao"), ("jd.com", "jd"),
    ("csdn.net", "csdn"), ("juejin.cn", "juejin"), ("github.com", "github"), ("cnblogs.com", "cnblogs"),
    ("smartedu.cn", "smartedu"), ("xkw.com", "xkw"), ("edu.chengdu.gov.cn", "gov"),
]


def platform_name(key):
    spec = PLATFORM_SPECS.get(key)
    return spec["name"] if spec else (key or "未知")


def detect_platform(url):
    u = (url or "").lower()
    for domain, key in DOMAIN_MAP:
        if domain in u:
            return key
    return ""


def make_id(platform, url, title):
    raw = f"{platform}|{url}|{title}".encode("utf-8", errors="ignore")
    return f"{platform}_{hashlib.md5(raw).hexdigest()[:16]}"


def normalize_item(platform, title, url, author="", description="", play=0,
                   pubdate_text="", keyword="", via="direct", via_note=""):
    title = html.unescape(re.sub(r"<[^>]+>", "", title or "")).strip()
    description = html.unescape(re.sub(r"<[^>]+>", "", description or "")).strip()
    detected = detect_platform(url)
    final_platform = platform or detected or "web"
    return {
        "platform": final_platform,
        "platform_name": platform_name(final_platform) if final_platform in PLATFORM_SPECS else (detected or "全网"),
        "id": make_id(final_platform, url, title),
        "title": title,
        "author": (author or "").strip(),
        "description": description,
        "duration_text": "",
        "duration_sec": 0,
        "play": int(play or 0),
        "review": 0,
        "pubdate": 0,
        "pubdate_text": pubdate_text or "",
        "url": url or "",
        "keyword": keyword or "",
        "via": via,
        "via_note": via_note,
    }


def http_get(url, timeout=15, referer=None, verify_ssl=True):
    headers = {"User-Agent": UA, "Accept-Language": "zh-CN,zh;q=0.9"}
    if referer:
        headers["Referer"] = referer
    req = urllib.request.Request(url, headers=headers)
    ctx = None if verify_ssl else ssl._create_unverified_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
        return resp.read().decode("utf-8", errors="replace")


def strip_tags(text):
    return html.unescape(re.sub(r"<[^>]+>", " ", text or "")).strip()


def parse_count(text):
    """解析 '2.3万' / '1.2k' / '3,400' 为整数。"""
    text = (text or "").strip().lower().replace(",", "")
    m = re.search(r"(\d+(?:\.\d+)?)\s*([万亿k])?", text)
    if not m:
        return 0
    try:
        val = float(m.group(1))
    except ValueError:
        return 0
    unit = m.group(2)
    if unit == "万":
        return int(val * 10000)
    if unit == "亿":
        return int(val * 100000000)
    if unit == "k":
        return int(val * 1000)
    return int(val)


# ---------------------------------------------------------------------------
# 评分：适配图文 / 论文 / 商品 / 问答（视频仍用 bilibili.score_item）
# ---------------------------------------------------------------------------
GENERIC_DETAIL_WORDS = [
    "教程", "详解", "实战", "完整", "从零", "入门", "手把手", "系列", "精通",
    "全攻略", "系统", "保姆级", "一文", "超详细", "全流程", "零基础", "拆解",
    "合集", "指南", "经验", "总结", "梳理", "清单", "避坑", "实测", "模板",
    "论文", "综述", "研究", "报告", "教案", "课件", "真题", "解读", "步骤",
]


def score_generic(item, detail_words=None, topic_words=None, topic_label="主题相关"):
    detail_words = detail_words or GENERIC_DETAIL_WORDS
    topic_words = topic_words or []
    score = 0
    reasons = []
    title = (item.get("title") or "").lower()
    desc = (item.get("description") or "").lower()

    hits = [w for w in detail_words if w.lower() in title]
    if hits:
        score += min(len(hits), 3)
        reasons.append("详细特征:" + "/".join(hits[:3]))

    if len(item.get("description") or "") >= 160:
        score += 2
        reasons.append("摘要详实")
    elif len(item.get("description") or "") >= 60:
        score += 1
        reasons.append("有摘要")

    play = item.get("play") or 0
    if play >= 100000:
        score += 2
        reasons.append("高热度")
    elif play >= 10000:
        score += 1
        reasons.append("有一定热度")

    if any(w.lower() in (title + " " + desc) for w in topic_words):
        score += 1
        reasons.append(topic_label)

    if item.get("via") == "direct":
        reasons.append("直连")
    elif item.get("via") == "search_index":
        reasons.append("搜索索引")
    return score, "；".join(reasons)


# ---------------------------------------------------------------------------
# 搜索引擎解析（必应 / 360 / 百度 / 头条 / 豆瓣 / arXiv / Semantic Scholar）
# ---------------------------------------------------------------------------
def _bing_parse(raw, keyword, target_platform=""):
    out = []
    blocks = re.findall(r'<li class="b_algo"[^>]*>(.*?)</li>', raw, re.S)
    for block in blocks:
        m = re.search(r'<h2[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        url = html.unescape(m.group(1))
        title = strip_tags(m.group(2))
        if not title or len(title) < 4 or not url.startswith("http"):
            continue
        cap = re.search(r'<p[^>]*>(.*?)</p>', block, re.S)
        desc = strip_tags(cap.group(1)) if cap else ""
        plat = target_platform or detect_platform(url)
        out.append(normalize_item(
            plat, title, url, description=desc, keyword=keyword,
            via="search_index", via_note="必应索引",
        ))
    return out


_REDIRECT_CACHE = {}


def _so360_parse(raw, keyword, target_platform="", resolve_redirect=True, limit=12):
    out = []
    blocks = re.findall(r'<li class="res-list[^"]*"[^>]*>(.*?)</li>', raw, re.S)
    if not blocks:
        blocks = re.findall(r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', raw, re.S)
        for href, title in blocks:
            out.append((html.unescape(href), strip_tags(title), ""))
    else:
        for block in blocks:
            m = re.search(r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
            if not m:
                continue
            desc_m = re.search(r'<p class="res-desc[^"]*"[^>]*>(.*?)</p>', block, re.S)
            out.append((html.unescape(m.group(1)), strip_tags(m.group(2)), strip_tags(desc_m.group(1)) if desc_m else ""))
    items = []
    for url, title, desc in out[:limit]:
        if not title or len(title) < 4:
            continue
        if "www.so.com/link?" in url and resolve_redirect:
            original = url
            if original in _REDIRECT_CACHE:
                url = _REDIRECT_CACHE[original]
            else:
                try:
                    page = http_get(original, timeout=8)
                    real = re.search(r'window\.location\.replace\("([^"]+)"\)', page)
                    if real:
                        url = real.group(1)
                    _REDIRECT_CACHE[original] = url
                except Exception:  # noqa: BLE001
                    pass
        plat = target_platform or detect_platform(url)
        items.append(normalize_item(
            plat, title, url, description=desc, keyword=keyword,
            via="search_index", via_note="360搜索索引",
        ))
    return items


def _baidu_parse(raw, keyword, target_platform=""):
    out = []
    blocks = re.findall(r'<div class="result c-container[^"]*"[^>]*>(.*?)</div>\s*</div>', raw, re.S)
    if not blocks:
        blocks = re.findall(r'<div[^>]*class="[^"]*c-container[^"]*"[^>]*>(.*?)</div>', raw, re.S)
    for block in blocks:
        m = re.search(r'<h3[^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block, re.S)
        if not m:
            continue
        url = html.unescape(m.group(1))
        if "baidu.com/link?" in url:
            continue  # 百度跳转链接不便于还原，跳过
        title = strip_tags(m.group(2))
        if len(title) < 4:
            continue
        cap = re.search(r'class="[^"]*(?:content-right|c-abstract)[^"]*"[^>]*>(.*?)</div>', block, re.S)
        desc = strip_tags(cap.group(1)) if cap else ""
        plat = target_platform or detect_platform(url)
        out.append(normalize_item(plat, title, url, description=desc, keyword=keyword,
                                  via="search_index", via_note="百度索引"))
    return out


def search_engine(keyword, engine="bing", site=None, pages=1, target_platform="", progress=None):
    """通用搜索引擎检索。engine: bing | so360 | baidu。"""
    collected = []
    for page in range(1, pages + 1):
        q = keyword
        if site:
            q = f"site:{site} {keyword}"
        try:
            if engine == "so360":
                url = "https://www.so.com/s?q=" + urllib.parse.quote(q) + f"&pn={page}"
                raw = http_get(url, timeout=18)
                if "安全验证码" in raw[:2000]:
                    raise RuntimeError("360 触发验证码")
                rows = _so360_parse(raw, keyword, target_platform)
            elif engine == "baidu":
                url = "https://www.baidu.com/s?wd=" + urllib.parse.quote(q) + f"&pn={(page - 1) * 10}"
                raw = http_get(url, timeout=15)
                if "安全验证码" in raw[:2000]:
                    raise RuntimeError("百度触发验证码")
                rows = _baidu_parse(raw, keyword, target_platform)
            else:
                first = (page - 1) * 10 + 1
                url = "https://cn.bing.com/search?q=" + urllib.parse.quote(q) + f"&first={first}"
                raw = http_get(url, timeout=18)
                rows = _bing_parse(raw, keyword, target_platform)
            collected.extend(rows)
            if progress:
                progress(f"{engine.upper()}[{keyword}] 第{page}页: {len(rows)} 条")
        except Exception as exc:  # noqa: BLE001
            if progress:
                progress(f"{engine.upper()}[{keyword}] 失败: {exc}")
            break
        time.sleep(0.4)
    return collected


# ---------------------------------------------------------------------------
# 直连 HTTP 平台适配器
# ---------------------------------------------------------------------------
def search_arxiv(keyword, pages=1, progress=None):
    out = []
    for page in range(1, pages + 1):
        try:
            url = ("https://export.arxiv.org/api/query?search_query=all:"
                   + urllib.parse.quote(keyword) + f"&start={(page - 1) * 20}&max_results=20")
            raw = http_get(url, timeout=20, verify_ssl=False)
            entries = re.findall(r"<entry>(.*?)</entry>", raw, re.S)
            for e in entries:
                t = re.search(r"<title>(.*?)</title>", e, re.S)
                u = re.search(r"<id>(.*?)</id>", e, re.S)
                s = re.search(r"<summary>(.*?)</summary>", e, re.S)
                pub = re.search(r"<published>(.*?)</published>", e, re.S)
                if not (t and u):
                    continue
                out.append(normalize_item(
                    "arxiv", strip_tags(t.group(1)), u.group(1).strip(),
                    description=strip_tags(s.group(1)) if s else "",
                    pubdate_text=(pub.group(1)[:10] if pub else ""),
                    keyword=keyword, via="direct", via_note="arXiv 开放 API",
                ))
            if progress:
                progress(f"arXiv[{keyword}] 第{page}页: {len(entries)} 条")
        except Exception as exc:  # noqa: BLE001
            if progress:
                progress(f"arXiv[{keyword}] 失败: {exc}")
            break
    return out


def search_semantic(keyword, pages=1, progress=None):
    out = []
    try:
        url = ("https://api.semanticscholar.org/graph/v1/paper/search?query="
               + urllib.parse.quote(keyword) + "&limit=20&fields=title,url,abstract,year,authors,venue,citationCount")
        payload = json.loads(http_get(url, timeout=20))
        for row in payload.get("data") or []:
            authors = ", ".join(a.get("name", "") for a in (row.get("authors") or [])[:3])
            out.append(normalize_item(
                "semantic", row.get("title") or "", row.get("url") or "",
                author=authors, description=row.get("abstract") or "",
                play=row.get("citationCount") or 0,
                pubdate_text=str(row.get("year") or ""),
                keyword=keyword, via="direct", via_note="Semantic Scholar API",
            ))
        if progress:
            progress(f"Semantic Scholar[{keyword}]: {len(out)} 条")
    except Exception as exc:  # noqa: BLE001
        if progress:
            progress(f"Semantic Scholar[{keyword}] 失败: {exc}")
    return out


def search_douban(keyword, pages=1, progress=None):
    out = []
    for page in range(1, pages + 1):
        try:
            url = "https://www.douban.com/search?cat=1001&q=" + urllib.parse.quote(keyword) + f"&start={(page - 1) * 20}"
            raw = http_get(url, timeout=15, referer="https://www.douban.com/")
            blocks = re.findall(r'<div class="result">(.*?)</div>\s*</div>', raw, re.S)
            if not blocks:
                blocks = re.split(r'<div class="result">', raw)[1:]
            count = 0
            for b in blocks:
                m = re.search(r'<h3>.*?<a[^>]*href="([^"]+)"[^>]*>(.*?)</a>', b, re.S)
                if not m:
                    continue
                href = html.unescape(m.group(1))
                if "douban.com/link2/" in href:
                    qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
                    href = (qs.get("url") or [href])[0]
                p = re.search(r"<p>(.*?)</p>", b, re.S)
                cast = re.search(r'class="subject-cast">(.*?)</span>', b, re.S)
                out.append(normalize_item(
                    "douban", strip_tags(m.group(2)), href,
                    author=strip_tags(cast.group(1)) if cast else "",
                    description=strip_tags(p.group(1)) if p else "",
                    keyword=keyword, via="direct", via_note="豆瓣公开搜索",
                ))
                count += 1
            if progress:
                progress(f"豆瓣[{keyword}] 第{page}页: {count} 条")
        except Exception as exc:  # noqa: BLE001
            if progress:
                progress(f"豆瓣[{keyword}] 失败: {exc}")
            break
    return out


# ---------------------------------------------------------------------------
# 浏览器通道（Playwright + 持久化 Edge profile）
# ---------------------------------------------------------------------------
BROWSER_SEARCH_JS = {
    "xiaohongshu": r"""() => {
      const out = [];
      document.querySelectorAll('a[href*="/explore/"], a[href*="/search_result/"]').forEach(a => {
        const t = (a.innerText || a.getAttribute('title') || '').replace(/\s+/g,' ').trim();
        const href = a.href || '';
        if (t.length >= 4 && href.includes('/explore/'))
          out.push({title:t, url:href, author:(a.closest('[class*="note"]')?.innerText||'').split('\n').pop().trim()});
      });
      return out;
    }""",
    "xianyu": r"""() => {
      const out = [];
      document.querySelectorAll('a[href*="item.htm"], a[href*="/item?"]').forEach(a => {
        const box = a.closest('[class*="item"], [class*="card"]') || a.parentElement;
        const t = (a.innerText || a.getAttribute('title') || '').replace(/\s+/g,' ').trim();
        if (t.length >= 4) out.push({title:t, url:a.href, desc:(box?.innerText||'').slice(0,300)});
      });
      return out;
    }""",
    "zhihu": r"""() => {
      const out = [];
      document.querySelectorAll('a[href*="/question/"], a[href*="/article/"]').forEach(a => {
        const t = (a.innerText || '').replace(/\s+/g,' ').trim();
        if (t.length >= 6) out.push({title:t, url:a.href});
      });
      return out;
    }""",
    "cnki": r"""() => {
      const out = [];
      document.querySelectorAll('a[href*="dbcode="], a[href*="detail"], .result-table-list a').forEach(a => {
        const t = (a.innerText || a.getAttribute('title') || '').replace(/\s+/g,' ').trim();
        if (t.length >= 6) out.push({title:t, url:a.href});
      });
      return out;
    }""",
    "wanfang": r"""() => {
      const out = [];
      document.querySelectorAll('a[href*="periodical"], a[href*="thesis"], a[href*="detail"], a[target="_blank"]').forEach(a => {
        const t = (a.innerText || a.getAttribute('title') || '').replace(/\s+/g,' ').trim();
        if (t.length >= 8 && a.href.includes('wanfangdata')) out.push({title:t, url:a.href});
      });
      return out;
    }""",
    "weibo": r"""() => {
      const out = [];
      document.querySelectorAll('a[href*="/detail/"], .card-wrap a[href*="weibo.com"]').forEach(a => {
        const t = (a.innerText || '').replace(/\s+/g,' ').trim();
        if (t.length >= 6) out.push({title:t, url:a.href});
      });
      return out;
    }""",
    "kuaishou": r"""() => {
      const out = [];
      document.querySelectorAll('a[href*="/short-video/"], a[href*="/video/"]').forEach(a => {
        const t = (a.innerText || a.getAttribute('title') || '').replace(/\s+/g,' ').trim();
        if (t.length >= 4) out.push({title:t, url:a.href});
      });
      return out;
    }""",
}

SEARCH_URLS = {
    "xiaohongshu": "https://www.xiaohongshu.com/search_result?keyword={q}",
    "xianyu": "https://www.goofish.com/search?q={q}",
    "zhihu": "https://www.zhihu.com/search?type=content&q={q}",
    "cnki": "https://kns.cnki.net/kns8s/defaultresult/index?kw={q}",
    "wanfang": "https://s.wanfangdata.com.cn/paper?q={q}",
    "weibo": "https://s.weibo.com/weibo?q={q}",
    "kuaishou": "https://www.kuaishou.com/search/video?searchKey={q}",
}


def browser_status():
    """返回浏览器 profile 是否已创建。"""
    return BROWSER_PROFILE.exists() and any(BROWSER_PROFILE.iterdir())


def open_browser_login(urls=None, progress=None):
    """打开持久化浏览器，供用户登录小红书/闲鱼/知乎/知网等，登录态自动保存。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False, "Playwright 未安装"

    BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
    targets = urls or [
        "https://www.xiaohongshu.com/",
        "https://www.goofish.com/",
        "https://www.zhihu.com/",
        "https://kns.cnki.net/",
    ]
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(BROWSER_PROFILE), channel="msedge", headless=False,
                viewport={"width": 1440, "height": 900},
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            for u in targets:
                try:
                    page.goto(u, wait_until="domcontentloaded", timeout=20000)
                    if progress:
                        progress(f"已打开 {u}")
                except Exception as exc:  # noqa: BLE001
                    if progress:
                        progress(f"打开 {u} 失败: {exc}")
            if progress:
                progress("请在窗口中完成登录/验证，完成后直接关闭窗口即可，Cookie 已保存。")
            # 等待用户手动关闭窗口（最长 5 分钟）
            deadline = time.time() + 300
            while time.time() < deadline:
                try:
                    if not ctx.pages:
                        break
                    ctx.pages[0].wait_for_timeout(1000)
                    if ctx.pages[0].is_closed():
                        break
                except Exception:  # noqa: BLE001
                    break
                time.sleep(1)
            ctx.close()
        return True, "登录态已保存到本地浏览器配置"
    except Exception as exc:  # noqa: BLE001
        return False, f"浏览器登录失败: {exc}"


def browser_search(platform, keyword, wait_sec=4, progress=None, stop_flag=None):
    """浏览器直连搜索。返回 (条目列表, 状态说明)。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], "Playwright 未安装"

    tpl = SEARCH_URLS.get(platform)
    js = BROWSER_SEARCH_JS.get(platform)
    if not tpl or not js:
        return [], f"{platform_name(platform)} 无浏览器提取规则"

    BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
    out = []
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(BROWSER_PROFILE), channel="msedge", headless=False,
                viewport={"width": 1440, "height": 900},
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            url = tpl.format(q=urllib.parse.quote(keyword))
            if progress:
                progress(f"{platform_name(platform)}[{keyword}] 浏览器打开搜索页…")
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=12000)
            except Exception as exc:  # noqa: BLE001
                ctx.close()
                return [], f"网络不可达: {str(exc)[:80]}"
            page.wait_for_timeout(wait_sec * 1000)
            if stop_flag and stop_flag.is_set():
                ctx.close()
                return [], "已停止"
            raw_rows = page.evaluate(js) or []
            seen = set()
            for r in raw_rows:
                title = (r.get("title") or "").strip()
                link = (r.get("url") or "").strip()
                if not title or not link or link in seen:
                    continue
                seen.add(link)
                out.append(normalize_item(
                    platform, title, link,
                    author=r.get("author", ""), description=r.get("desc", ""),
                    keyword=keyword, via="browser", via_note=f"{platform_name(platform)}浏览器直连",
                ))
            title_now = page.title() or ""
            ctx.close()
            if not out:
                return [], f"未取到条目（页面：{title_now[:30]}，可能需要登录或过验证）"
            if progress:
                progress(f"{platform_name(platform)}[{keyword}] 浏览器直连 {len(out)} 条")
            return out, "完成"
    except Exception as exc:  # noqa: BLE001
        return [], f"浏览器通道失败: {str(exc)[:100]}"


# ---------------------------------------------------------------------------
# 统一入口：按平台配置自动选择直连 / 浏览器 / 索引降级
# ---------------------------------------------------------------------------
def index_search_for_platform(spec, keyword, engine="so360", pages=1, progress=None):
    """平台定向索引：先 site: 精确检索，空结果时可选关键词补充，并明确标注来源。"""
    q = spec.get("query") or {}
    domain = q.get("domain") or ""
    platform = next((k for k, v in PLATFORM_SPECS.items() if v is spec), "")
    rows = search_engine(keyword, engine=engine, site=q.get("site"),
                         pages=pages, target_platform=platform or domain, progress=progress)
    if domain:
        rows = [r for r in rows if domain in (r.get("url") or "").lower()]
    for r in rows:
        r["platform"] = platform or r.get("platform")
        r["platform_name"] = spec["name"]
        r["via"] = "search_index"
        r["via_note"] = f"{spec['name']}站点索引" if domain else f"{spec['name']}索引"
    if rows or not spec.get("alt_kw"):
        return rows
    alt = spec["alt_kw"]
    if progress:
        progress(f"{spec['name']} 站点索引无结果，改用「{alt} + 关键词」检索…")
    extra = search_engine(f"{alt} {keyword}", engine=engine, pages=1, progress=progress)
    kept = []
    for r in extra:
        text = (r.get("title") or "") + " " + (r.get("description") or "")
        if alt in text or (domain and domain in (r.get("url") or "").lower()):
            r["platform"] = platform or r.get("platform")
            r["platform_name"] = spec["name"]
            r["via"] = "search_index"
            r["via_note"] = f"关键词索引（提及{alt}，非站内直连/非站内商品）"
            kept.append(r)
    return kept


def search_platform(platform, keywords, max_per_keyword=20, pages_per_keyword=1,
                    index_engine="so360", allow_fallback=True, progress=None, stop_flag=None):
    """返回 (条目列表, 状态说明)。"""
    spec = PLATFORM_SPECS.get(platform)
    if not spec:
        return [], f"未知平台: {platform}"
    channel = spec["channel"]
    q = spec.get("query") or {}
    out = []
    errors = []
    via_counts = {}
    browser_unavailable = False

    for keyword in keywords:
        if stop_flag and stop_flag.is_set():
            break
        rows = []
        note = ""
        if channel == "http":
            if platform == "arxiv":
                rows = search_arxiv(keyword, pages=pages_per_keyword, progress=progress)
            elif platform == "semantic":
                rows = search_semantic(keyword, pages=pages_per_keyword, progress=progress)
            elif platform == "douban":
                rows = search_douban(keyword, pages=pages_per_keyword, progress=progress)
            elif platform in ("bing", "so360", "baidu"):
                rows = search_engine(keyword, engine=platform, pages=pages_per_keyword, progress=progress)
            if not rows:
                note = f"{spec['name']}直连无结果"
        elif channel == "browser":
            if browser_unavailable:
                if allow_fallback and spec.get("fallback"):
                    rows = index_search_for_platform(spec, keyword, engine=index_engine, progress=progress)
                    note = "直连不可用，已降级为搜索索引"
            else:
                rows, status = browser_search(platform, keyword, progress=progress, stop_flag=stop_flag)
                if status != "完成":
                    errors.append(status)
                    if progress:
                        progress(f"{spec['name']}: {status}")
                if not rows:
                    browser_unavailable = True
                    if allow_fallback and spec.get("fallback"):
                        if progress:
                            progress(f"{spec['name']} 直连不可用，改用搜索引擎定向索引…")
                        rows = index_search_for_platform(spec, keyword, engine=index_engine, progress=progress)
                        note = "直连不可用，已降级为搜索索引"
        elif channel == "index":
            rows = index_search_for_platform(
                spec, keyword, engine=index_engine, pages=pages_per_keyword, progress=progress
            )

        for r in rows[:max_per_keyword]:
            if r.get("id") not in {x.get("id") for x in out}:
                out.append(r)
                via_counts[r.get("via", "direct")] = via_counts.get(r.get("via", "direct"), 0) + 1
        if note and progress:
            progress(f"{spec['name']}[{keyword}]: {note}")

    if errors:
        status = "；".join(dict.fromkeys(errors))[:200]
    elif not out:
        status = "无结果"
    else:
        status = "完成"
    return out, status


SKIP_BROWSER_DOMAINS = ("xiaohongshu.com", "goofish.com", "kns.cnki.net", "s.weibo.com", "zhihu.com")


def fetch_page_content(url, progress=None):
    """通用正文提取：先 HTTP，失败或被 JS 拦截时用浏览器。返回 (正文, 说明)。"""
    try:
        raw = http_get(url, timeout=12)
        text = _html_to_text(raw)
        if len(text) >= 120:
            return text[:20000], "网页正文（直连）"
    except Exception:  # noqa: BLE001
        pass
    if any(d in (url or "").lower() for d in SKIP_BROWSER_DOMAINS):
        return None, "目标站点需登录或网络受限，改用搜索摘要"
    try:
        from playwright.sync_api import sync_playwright
        BROWSER_PROFILE.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(BROWSER_PROFILE), channel="msedge", headless=True,
                args=["--disable-blink-features=AutomationControlled", "--no-sandbox"],
            )
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=15000)
            page.wait_for_timeout(1500)
            text = (page.locator("article, main, .content, #content, .article, body").first.inner_text()
                    if page.locator("body").count() else "")
            ctx.close()
        if text and len(text.strip()) >= 80:
            return text.strip()[:20000], "网页正文（浏览器）"
    except Exception as exc:  # noqa: BLE001
        return None, f"正文抓取失败: {str(exc)[:100]}"
    return None, "正文抓取失败（站点需登录或反爬拦截）"


def _html_to_text(raw):
    raw = re.sub(r"<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw, flags=re.S | re.I)
    m = re.search(r"<(article|main)[^>]*>(.*?)</\1>", raw, re.S | re.I)
    body = m.group(2) if m else raw
    body = re.sub(r"<(br|p|div|li|h[1-6]|tr)[^>]*>", "\n", body, flags=re.I)
    text = strip_tags(body)
    lines = [re.sub(r"\s+", " ", x).strip() for x in text.split("\n")]
    return "\n".join(x for x in lines if len(x) >= 2)
