# -*- coding: utf-8 -*-
"""抖音关键词自动搜索。使用 Playwright + 系统 Edge，持久化配置保留登录态。"""
import re
import time
import urllib.parse
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
PROFILE_DIR = BASE_DIR / "data" / "douyin_profile"
# 仅用真正的会话 cookie 判定登录态。
# passport_csrf_token / passport_auth_mix_state 未登录时也存在，不能作为依据。
LOGIN_COOKIES = {"sessionid", "sessionid_ss", "sid_tt", "sid_guardian"}

# 从搜索结果页提取视频卡片。采用通用 DOM 策略，降低对抖音改版的敏感度。
EXTRACT_JS = r"""
() => {
  const out = [];
  const seen = new Set();
  const nodes = document.querySelectorAll('a[href*="/video/"]');
  nodes.forEach(a => {
    const href = a.href || '';
    const m = href.match(/\/video\/(\d+)/);
    if (!m) return;
    const id = m[1];
    if (seen.has(id)) return;
    seen.add(id);

    let title = a.getAttribute('title') || a.getAttribute('aria-label') || '';
    if (!title || title.length < 6) title = (a.innerText || '').trim();
    if (!title || title.length < 6) {
      let el = a;
      for (let i = 0; i < 6 && el; i++) {
        el = el.parentElement;
        if (!el) break;
        const t = (el.innerText || '').trim();
        if (t.length > title.length && t.length < 500) title = t;
      }
    }
    title = title.replace(/\s+/g, ' ').trim().slice(0, 300);

    const block = a.closest('li') || a.parentElement?.parentElement || a;
    const blockText = (block.innerText || '').replace(/\s+/g, ' ').trim();
    const durMatch = blockText.match(/(\d{1,2}:\d{2}(?::\d{2})?)/);
    const duration = durMatch ? durMatch[1] : '';

    let author = '';
    let el = a;
    for (let i = 0; i < 7 && el; i++) {
      el = el.parentElement;
      if (!el) break;
      const cand = el.querySelector('[data-e2e*="user"], [class*="author"], [class*="nickname"], [class*="user-name"]');
      if (cand && (cand.innerText || '').trim()) {
        author = cand.innerText.trim();
        break;
      }
    }

    out.push({
      id: id,
      href: 'https://www.douyin.com/video/' + id,
      title: title,
      author: author.replace(/\s+/g, ' ').slice(0, 80),
      duration: duration,
      blockText: blockText.slice(0, 400)
    });
  });
  return out;
}
"""


def parse_duration(value):
    try:
        parts = [int(p) for p in str(value).split(":")]
        if len(parts) == 2:
            return parts[0] * 60 + parts[1]
        if len(parts) == 3:
            return parts[0] * 3600 + parts[1] * 60 + parts[2]
    except (ValueError, TypeError):
        pass
    return 0


def is_logged_in():
    """检查持久化配置中是否已有抖音登录态。"""
    try:
        from playwright.sync_api import sync_playwright
        if not PROFILE_DIR.exists():
            return False
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR), channel="msedge", headless=True,
            )
            logged = any(c.get("name") in LOGIN_COOKIES for c in ctx.cookies())
            ctx.close()
            return logged
    except Exception:  # noqa: BLE001
        return False


def login(timeout=120, progress=None):
    """打开有头浏览器，等待用户扫码登录，登录态写入持久化配置。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return False, "Playwright 未安装"
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                channel="msedge",
                headless=False,
                viewport={"width": 1440, "height": 900},
                args=["--disable-blink-features=AutomationControlled"],
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto("https://www.douyin.com", wait_until="domcontentloaded", timeout=45000)
            if progress:
                progress("已打开抖音，请在窗口中用手机 APP 扫码登录（最多等待 120 秒）")
            deadline = time.time() + timeout
            while time.time() < deadline:
                if any(c.get("name") in LOGIN_COOKIES for c in ctx.cookies()):
                    page.wait_for_timeout(2000)
                    ctx.close()
                    return True, "登录成功，登录态已保存到本地"
                page.wait_for_timeout(2000)
            ctx.close()
            return False, "登录超时，请重试"
    except Exception as exc:  # noqa: BLE001
        return False, f"登录窗口异常: {exc}"


def search(keywords, max_per_keyword=20, scrolls=6, headless=False, progress=None, stop_flag=None):
    """按关键词搜索抖音视频。
    返回 (条目列表, 状态说明)。
    headless=False 会弹出 Edge 窗口，首次使用可扫码登录，登录态保存在 data/douyin_profile。
    """
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], "Playwright 未安装，请先执行: python -m pip install playwright"

    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    results = []
    errors = []

    try:
        with sync_playwright() as p:
            ctx = p.chromium.launch_persistent_context(
                user_data_dir=str(PROFILE_DIR),
                channel="msedge",
                headless=headless,
                viewport={"width": 1440, "height": 900},
                args=["--disable-blink-features=AutomationControlled"],
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()

            if not any(c.get("name") in LOGIN_COOKIES for c in ctx.cookies()):
                ctx.close()
                return [], "抖音未登录：请先在左侧点击「抖音登录」扫码，登录态会保存在本地"

            for keyword in keywords:
                if stop_flag and stop_flag.is_set():
                    break
                url = "https://www.douyin.com/search/" + urllib.parse.quote(keyword) + "?type=video"
                try:
                    if progress:
                        progress(f"抖音[{keyword}] 打开搜索页…")
                    page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    page.wait_for_timeout(3500)

                    for i in range(scrolls):
                        if stop_flag and stop_flag.is_set():
                            break
                        page.mouse.wheel(0, 2600)
                        page.wait_for_timeout(1100)

                    cards = page.evaluate(EXTRACT_JS) or []
                    count = 0
                    for card in cards:
                        if count >= max_per_keyword:
                            break
                        title = (card.get("title") or "").strip()
                        if len(title) < 6:
                            continue
                        duration = card.get("duration") or ""
                        results.append({
                            "platform": "douyin",
                            "id": f"douyin_{card['id']}",
                            "douyin_id": card["id"],
                            "title": title,
                            "author": card.get("author") or "",
                            "description": (card.get("blockText") or "")[:300],
                            "duration_text": duration,
                            "duration_sec": parse_duration(duration),
                            "play": 0,
                            "review": 0,
                            "pubdate": 0,
                            "url": card.get("href") or f"https://www.douyin.com/video/{card['id']}",
                            "keyword": keyword,
                        })
                        count += 1
                    if progress:
                        progress(f"抖音[{keyword}] 抓取 {count} 条")
                    if not cards:
                        errors.append(f"[{keyword}] 未抓到结果，可能需登录或触发风控")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"[{keyword}] {exc}")
                    if progress:
                        progress(f"抖音[{keyword}] 失败: {exc}")
                time.sleep(1.0)

            ctx.close()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"浏览器启动失败: {exc}")

    status = "完成" if not errors else "；".join(errors[:3])
    return results, status
