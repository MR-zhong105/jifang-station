# -*- coding: utf-8 -*-
"""把勾选条目提取为本地 Markdown 知识库文件。"""
import json
import re
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

import bilibili
import platforms

BASE_DIR = Path(__file__).resolve().parent

IPHONE_UA = ("Mozilla/5.0 (iPhone; CPU iPhone OS 16_6 like Mac OS X) "
             "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.6 Mobile/15E148 Safari/604.1")


def safe_filename(text, max_len=60):
    text = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", text or "untitled").strip(" ._")
    return (text[:max_len] or "untitled")


def yaml_quote(text):
    return json.dumps(str(text or ""), ensure_ascii=False)


def fetch_douyin_caption(douyin_id):
    """从抖音分享页提取视频文案（非逐字字幕）。失败返回 (None, 原因)。"""
    try:
        url = f"https://www.iesdouyin.com/share/video/{douyin_id}/"
        req = urllib.request.Request(url, headers={"User-Agent": IPHONE_UA})
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
        match = re.search(r'"desc"\s*:\s*"((?:\\.|[^"\\])*)"', raw)
        if match:
            try:
                caption = json.loads('"' + match.group(1) + '"')
            except json.JSONDecodeError:
                caption = match.group(1)
            caption = re.sub(r"#{1,}[^\s]+", "", caption or "").strip()
            caption = re.sub(r"@[\u4e00-\u9fa5\w\-]+", "", caption).strip()
            if caption:
                return caption, "视频文案（分享页，非逐字字幕）"
        title_match = re.search(r"<title[^>]*>(.*?)</title>", raw, re.S)
        if title_match:
            title = re.sub(r"<[^>]+>", "", title_match.group(1)).strip()
            if title:
                return title, "分享页标题（未取到字幕）"
        return None, "分享页未返回可用文案，可能触发风控"
    except Exception as exc:  # noqa: BLE001
        return None, f"抖音文案抓取失败: {exc}"


def fetch_bili_fallback(bvid):
    """无字幕时的降级内容：视频简介 + 分P目录 + 高赞评论。"""
    try:
        detail = json.loads(bilibili.http_get(
            f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
        ))
        data = detail.get("data") or {}
        aid = data.get("aid")
        parts = []

        desc = (data.get("desc") or "").strip()
        if desc:
            parts.append("【视频简介】\n" + desc)

        pages = data.get("pages") or []
        if len(pages) > 1:
            lines = [f"P{p.get('page')}. {p.get('part') or ''}" for p in pages[:60]]
            parts.append("【分P目录】\n" + "\n".join(lines))

        if aid:
            try:
                reply = json.loads(bilibili.http_get(
                    f"https://api.bilibili.com/x/v2/reply/main?type=1&oid={aid}&mode=3&next=0&ps=20"
                ))
                rows = (reply.get("data") or {}).get("replies") or []
                if rows:
                    lines = []
                    for i, row in enumerate(rows[:20], 1):
                        msg = (row.get("content") or {}).get("message") or ""
                        like = row.get("like") or 0
                        lines.append(f"{i}. [{like}赞] {msg.strip()}")
                    parts.append("【高赞评论】\n" + "\n".join(lines))
            except Exception:  # noqa: BLE001
                pass

        if not parts:
            return None, "无字幕且无简介/评论"
        return "\n\n".join(parts), "元数据摘要（简介+分P+高赞评论，非逐字稿）"
    except Exception as exc:  # noqa: BLE001
        return None, f"降级抓取失败: {exc}"


def fetch_gov_article(url):
    """抓政务通知正文。瑞数 WAF 需浏览器反检测，复用 gov_notice 的启动参数。"""
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch(
                channel="msedge", headless=False,
                args=["--disable-blink-features=AutomationControlled", "--disable-web-security", "--no-sandbox"],
            )
            ctx = browser.new_context(
                user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"),
                locale="zh-CN",
            )
            page = ctx.new_page()
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
            text = ""
            for _ in range(5):
                page.wait_for_timeout(2200)
                for sel in (".TRS_Editor", ".article-content", "#content", ".content"):
                    loc = page.locator(sel)
                    if loc.count():
                        text = (loc.first.inner_text() or "").strip()
                        if len(text) > 200:
                            break
                if len(text) > 200:
                    break
            if len(text) < 100:
                body = page.locator("body")
                if body.count():
                    text = (body.inner_text() or "").strip()
            ctx.close()
            browser.close()
        if not text or len(text) < 50:
            return None, "正文抓取失败，可能 WAF 拦截"
        return text[:20000], "通知正文（官网）"
    except Exception as exc:  # noqa: BLE001
        return None, f"正文抓取失败: {exc}"


def build_markdown(item, content, source_type, note=""):
    plat = item.get("platform")
    platform = item.get("platform_name") or platforms.platform_name(plat) or plat or "未知"
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    # 优先用搜索阶段已算好的评分（各雷达词库不同），避免用默认词库重算导致失真
    score = item.get("score")
    if score is None:
        score, _ = bilibili.score_item(item)
    is_gov = plat == "gov"
    duration = ("发布日期：" + (item.get("pubdate_text") or "未知")) if is_gov else (
        item.get("duration_text") or bilibili.format_duration(item.get("duration_sec", 0))
    )
    meta_label = "发布" if is_gov else "时长"

    lines = [
        "---",
        f"title: {yaml_quote(item.get('title'))}",
        f"author: {yaml_quote(item.get('author'))}",
        f"platform: {platform}",
        f"url: {yaml_quote(item.get('url'))}",
        f"duration: {yaml_quote(duration)}",
        f"keyword: {yaml_quote(item.get('keyword'))}",
        f"score: {score}",
        f"source_type: {yaml_quote(source_type)}",
        f"extracted_at: {yaml_quote(now)}",
        "---",
        "",
        f"# {item.get('title', '')}",
        "",
        f"> 平台：{platform} ｜ 作者：{item.get('author') or '未知'} ｜ {meta_label}：{duration} ｜ 详细度评分：{score}",
        f"> 原链接：{item.get('url', '')}",
        "",
    ]
    if note:
        lines += [f"> 说明：{note}", ""]
    lines += ["## 正文", "", content or "（无内容）", ""]
    return "\n".join(lines)


def extract_item(item, kb_dir, progress=None):
    """提取单个条目，返回 (是否成功, 说明, 文件路径)。"""
    kb = Path(kb_dir)
    kb.mkdir(parents=True, exist_ok=True)

    plat = item.get("platform")
    if plat == "gov":
        content, source_type = fetch_gov_article(item.get("url") or "")
        if not content:
            return False, source_type, ""
        note = f"发布日期：{item.get('pubdate_text') or '未知'}｜来源：成都市教育局官网"
    elif plat == "bilibili":
        content, source_type = bilibili.fetch_subtitle(
            item.get("bvid"), progress=progress
        )
        if not content:
            subtitle_reason = source_type
            content, source_type = fetch_bili_fallback(item.get("bvid"))
            if not content:
                return False, f"{subtitle_reason}；{source_type}", ""
            note = f"未获取到字幕（{subtitle_reason}），以下为元数据摘要，非逐字稿。"
        else:
            note = ""
    elif plat == "douyin":
        content, source_type = fetch_douyin_caption(item.get("douyin_id", ""))
        if not content:
            return False, source_type, ""
        note = "抖音当前仅能提取分享页文案；如需逐字稿请用音频转录方式。"
    else:
        url = item.get("url") or ""
        content, source_type = platforms.fetch_page_content(url, progress=progress)
        if not content:
            desc = (item.get("description") or "").strip()
            if len(desc) >= 40:
                content = f"【标题】{item.get('title', '')}\n【来源】{item.get('platform_name') or plat}\n【链接】{url}\n\n【搜索摘要】\n{desc}"
                source_type = "搜索摘要（正文抓取受限）"
                note = f"来源方式：{item.get('via_note') or '搜索引擎索引'}；正文站点需登录或拦截，以下为搜索摘要。"
            else:
                return False, source_type, ""
        else:
            note = f"来源方式：{item.get('via_note') or '平台直连'}"

    filename = f"{item.get('platform')}_{safe_filename(item.get('title'))}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.md"
    target = kb / filename
    markdown = build_markdown(item, content, source_type, note)
    target.write_text(markdown, encoding="utf-8")
    return True, f"{source_type}，{len(content)}字", str(target)
