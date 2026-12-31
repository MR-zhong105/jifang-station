# -*- coding: utf-8 -*-
"""B站关键词发现 + 字幕抓取。仅依赖 Python 标准库。"""
import html
import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36")

# 判定"讲得详细"的标题特征
DETAIL_WORDS = [
    "教程", "详解", "实战", "完整", "从零", "入门", "手把手", "系列", "精通",
    "全攻略", "系统", "保姆级", "一文", "超详细", "全流程", "手把手教学",
    "零基础", "深度", "拆解", "保姆", "一步步", "梳理", "总结", "合集",
]
# AI 主题命中词
TOPIC_WORDS = [
    "mcp", "ai", "知识库", "rag", "agent", "提示词", "cursor", "claude",
    "工具", "大模型", "llm", "工作流", "coze", "dify", "n8n", "obsidian",
    "knowledge", "prompt", "知识管理", "自动化",
]


def http_get(url, referer=None, timeout=20):
    # 实测：B站接口对 Referer / Accept 等附加头敏感，带上会返回 412。
    # 仅保留 User-Agent 可稳定访问搜索、详情、字幕接口。
    # referer 参数保留是为了兼容调用方，实际不再发送。
    headers = {"User-Agent": UA}
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def strip_tags(text):
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).strip()


def parse_duration(value):
    """B站搜索返回 'MM:SS' 或 'HH:MM:SS'，统一转为秒。"""
    try:
        parts = [int(p) for p in str(value).split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except (ValueError, TypeError):
        pass
    return 0


def format_duration(seconds):
    seconds = int(seconds or 0)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def search(keyword, pages=2, order="totalrank", progress=None):
    """按关键词搜索B站视频，返回标准化条目列表。
    progress: 可选回调 fn(message)
    """
    collected = []
    for page in range(1, pages + 1):
        url = (
            "https://api.bilibili.com/x/web-interface/search/type"
            "?search_type=video&keyword=" + urllib.parse.quote(keyword)
            + f"&page={page}&order={order}"
        )
        try:
            payload = json.loads(http_get(url, referer="https://www.bilibili.com/"))
            if payload.get("code") != 0:
                if progress:
                    progress(f"B站[{keyword}] 第{page}页返回异常: {payload.get('message')}")
                continue
            rows = (payload.get("data") or {}).get("result") or []
            for row in rows:
                bvid = row.get("bvid")
                if not bvid:
                    continue
                collected.append({
                    "platform": "bilibili",
                    "id": f"bili_{bvid}",
                    "bvid": bvid,
                    "title": strip_tags(row.get("title")),
                    "author": row.get("author") or "",
                    "description": strip_tags(row.get("description")),
                    "duration_text": row.get("duration") or "",
                    "duration_sec": parse_duration(row.get("duration")),
                    "play": row.get("play") or 0,
                    "review": row.get("review") or 0,
                    "pubdate": row.get("pubdate") or 0,
                    "url": f"https://www.bilibili.com/video/{bvid}/",
                    "keyword": keyword,
                })
            if progress:
                progress(f"B站[{keyword}] 第{page}页: {len(rows)} 条")
        except Exception as exc:  # noqa: BLE001 - 单页失败不影响整体
            if progress:
                progress(f"B站[{keyword}] 第{page}页失败: {exc}")
        time.sleep(0.5)  # 控制请求频率，避免触发风控
    return collected


def score_item(item, detail_words=None, topic_words=None, topic_label="主题相关"):
    """详细度评分：时长/标题特征/简介/热度/主题命中。返回 (分数, 依据)。
    detail_words / topic_words 可由各雷达自定义，不传则用 AI 雷达默认词库。
    """
    detail_words = detail_words or DETAIL_WORDS
    topic_words = topic_words or TOPIC_WORDS
    score = 0
    reasons = []

    seconds = item.get("duration_sec", 0)
    if seconds >= 1200:
        score += 4
        reasons.append("时长≥20分钟")
    elif seconds >= 600:
        score += 3
        reasons.append("时长≥10分钟")
    elif seconds >= 300:
        score += 2
        reasons.append("时长≥5分钟")
    elif seconds >= 120:
        score += 1
        reasons.append("时长≥2分钟")

    title = (item.get("title") or "").lower()
    hits = [w for w in detail_words if w.lower() in title]
    if hits:
        bonus = min(len(hits), 3)
        score += bonus
        reasons.append("详细特征:" + "/".join(hits[:3]))

    desc_len = len(item.get("description") or "")
    if desc_len >= 200:
        score += 2
        reasons.append("简介详实")
    elif desc_len >= 100:
        score += 1
        reasons.append("简介较详")

    play = item.get("play") or 0
    if play >= 1000000:
        score += 2
        reasons.append("高播放")
    elif play >= 100000:
        score += 1
        reasons.append("有一定播放")

    haystack = (title + " " + (item.get("description") or "").lower())
    if any(w in haystack for w in topic_words):
        score += 1
        reasons.append(topic_label)

    return score, "；".join(reasons)


def get_cid(bvid):
    """通过 bvid 获取 cid。"""
    url = f"https://api.bilibili.com/x/web-interface/view?bvid={bvid}"
    payload = json.loads(http_get(url, referer="https://www.bilibili.com/"))
    if payload.get("code") != 0:
        raise RuntimeError(f"获取视频详情失败: {payload.get('message')}")
    return (payload.get("data") or {}).get("cid")


def fetch_subtitle(bvid, cid=None, progress=None):
    """抓取B站字幕。返回 (字幕文本, 说明)。无字幕返回 (None, 原因)。"""
    try:
        if not cid:
            cid = get_cid(bvid)
        if not cid:
            return None, "无法获取cid"

        referer = f"https://www.bilibili.com/video/{bvid}"
        subtitle_list = []
        for endpoint in (
            f"https://api.bilibili.com/x/player/wbi/v2?bvid={bvid}&cid={cid}",
            f"https://api.bilibili.com/x/player/v2?bvid={bvid}&cid={cid}",
        ):
            try:
                payload = json.loads(http_get(endpoint, referer=referer))
                subtitle_list = ((payload.get("data") or {}).get("subtitle") or {}).get("subtitles") or []
                if subtitle_list:
                    break
            except Exception as exc:  # noqa: BLE001
                if progress:
                    progress(f"字幕接口尝试失败: {exc}")
        if not subtitle_list:
            return None, "该视频无可用字幕（可能需要大会员或UP主未上传）"

        chosen = next((s for s in subtitle_list if "zh" in (s.get("lan") or "").lower()), subtitle_list[0])
        sub_url = chosen.get("subtitle_url") or ""
        if sub_url.startswith("//"):
            sub_url = "https:" + sub_url
        if not sub_url:
            return None, "字幕地址为空"

        payload = json.loads(http_get(sub_url, referer=referer))
        lines = []
        for row in payload.get("body") or []:
            content = (row.get("content") or "").strip()
            if content:
                lines.append(content)
        if not lines:
            return None, "字幕内容为空"
        return "\n".join(lines), f"字幕({chosen.get('lan') or '中文'})，共{len(lines)}行"
    except Exception as exc:  # noqa: BLE001
        return None, f"字幕抓取失败: {exc}"


# ---------- 浏览器降级通道：API 被风控时从搜索页直接提取 ----------

BILI_SEARCH_JS = r"""
() => {
  const out = [];
  const seen = new Set();
  document.querySelectorAll('.bili-video-card').forEach(card => {
    const a = card.querySelector('a[href*="/video/BV"]');
    if (!a) return;
    const m = a.href.match(/\/video\/(BV\w+)/);
    if (!m || seen.has(m[1])) return;
    seen.add(m[1]);
    const title = (card.querySelector('.bili-video-card__info--tit')?.innerText || '').replace(/\s+/g, ' ').trim();
    const author = (card.querySelector('.bili-video-card__info--author')?.innerText || '').trim();
    const duration = (card.querySelector('.bili-video-card__stats__duration')?.innerText || '').trim();
    const playText = (card.querySelector('.bili-video-card__stats--item')?.innerText || '').trim();
    out.push({ bvid: m[1], title, author, duration, playText, url: a.href });
  });
  return out;
}
"""


def parse_play_text(text):
    """解析 '2.7万' / '44.2万' / '1,234' 为整数。"""
    text = (text or "").strip()
    if not text:
        return 0
    try:
        if "万" in text:
            return int(float(text.replace("万", "")) * 10000)
        return int(text.replace(",", ""))
    except ValueError:
        return 0


def search_browser(keywords, max_per_keyword=30, scrolls=2, headless=True, progress=None, stop_flag=None):
    """API 被风控时的降级方案：用浏览器打开B站搜索页提取卡片。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], "Playwright 未安装，无法使用浏览器降级通道"

    profile = Path(__file__).resolve().parent / "data" / "bili_profile"
    profile.mkdir(parents=True, exist_ok=True)
    results = []
    errors = []

    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(profile),
                channel="msedge",
                headless=headless,
                viewport={"width": 1440, "height": 900},
                args=["--disable-blink-features=AutomationControlled"],
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            for keyword in keywords:
                if stop_flag and stop_flag.is_set():
                    break
                try:
                    url = "https://search.bilibili.com/all?keyword=" + urllib.parse.quote(keyword)
                    if progress:
                        progress(f"B站浏览器[{keyword}] 打开搜索页…")
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(2500)
                    for _ in range(scrolls):
                        if stop_flag and stop_flag.is_set():
                            break
                        page.mouse.wheel(0, 2400)
                        page.wait_for_timeout(900)
                    cards = page.evaluate(BILI_SEARCH_JS) or []
                    count = 0
                    for card in cards:
                        if count >= max_per_keyword:
                            break
                        title = (card.get("title") or "").strip()
                        if len(title) < 6:
                            continue
                        duration = card.get("duration") or ""
                        results.append({
                            "platform": "bilibili",
                            "id": f"bili_{card['bvid']}",
                            "bvid": card["bvid"],
                            "title": title,
                            "author": card.get("author") or "",
                            "description": title,
                            "duration_text": duration,
                            "duration_sec": parse_duration(duration),
                            "play": parse_play_text(card.get("playText")),
                            "review": 0,
                            "pubdate": 0,
                            "url": card.get("url") or f"https://www.bilibili.com/video/{card['bvid']}/",
                            "keyword": keyword,
                            "source": "browser",
                        })
                        count += 1
                    if progress:
                        progress(f"B站浏览器[{keyword}] 抓取 {count} 条")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"[{keyword}] {exc}")
                    if progress:
                        progress(f"B站浏览器[{keyword}] 失败: {exc}")
                time.sleep(0.8)
            ctx.close()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"浏览器启动失败: {exc}")

    status = "完成" if not errors else "；".join(errors[:3])
    return results, status
