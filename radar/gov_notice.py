# -*- coding: utf-8 -*-
"""政务通知抓取。用 Playwright + 完整反检测参数绕过瑞数 WAF。
仅抓公开通知列表页的标题/日期/链接，不做登录、不改生产系统。"""
import re
import time
from datetime import datetime
from urllib.parse import urljoin

# 从成都市教育局通知列表页提取条目。用 DOM 文本回溯找日期，避免依赖固定 class。
EXTRACT_JS = r"""
() => {
  const out = [];
  const seen = new Set();
  document.querySelectorAll('a[href*="content_"]').forEach(a => {
    const href = a.href || '';
    if (seen.has(href)) return;
    seen.add(href);
    let title = (a.innerText || '').trim().replace(/\s+/g, ' ');
    if (title.length < 6) title = a.getAttribute('title') || title;
    if (!title || title.length < 6) return;

    let date = '';
    let el = a;
    for (let i = 0; i < 5 && el; i++) {
      el = el.parentElement;
      if (!el) break;
      const t = (el.innerText || '').replace(/\s+/g, ' ');
      const m = t.match(/(20\d{2})[-年/.](\d{1,2})[-月/.](\d{1,2})/);
      if (m) {
        date = `${m[1]}-${m[2].padStart(2, '0')}-${m[3].padStart(2, '0')}`;
        break;
      }
    }
    out.push({ title, href, date });
  });
  return out;
}
"""


def parse_pubdate(text):
    match = re.search(r"(20\d{2})-(\d{2})-(\d{2})", text or "")
    if not match:
        return 0
    try:
        return int(datetime(int(match.group(1)), int(match.group(2)), int(match.group(3))).timestamp())
    except ValueError:
        return 0


def fetch_notices(urls, max_per_url=40, progress=None, stop_flag=None):
    """抓取政务通知列表。返回 (条目列表, 状态说明)。"""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return [], "Playwright 未安装"

    results = []
    errors = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(
                channel="msedge",
                headless=False,
                args=[
                    "--disable-blink-features=AutomationControlled",
                    "--disable-web-security",
                    "--no-sandbox",
                ],
            )
            context = browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                ),
                locale="zh-CN",
            )
            page = context.new_page()
            for url in urls:
                if stop_flag and stop_flag.is_set():
                    break
                try:
                    if progress:
                        progress(f"政务通知 打开 {url[:60]}…")
                    response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
                    # 瑞数 WAF 需 JS 挑战后自动重载，最多等 5 轮
                    cards = []
                    for _ in range(5):
                        page.wait_for_timeout(2500)
                        cards = page.evaluate(EXTRACT_JS) or []
                        if cards:
                            break
                    if not cards:
                        errors.append(f"{url} 未取到通知，可能 WAF 拦截或页面改版")
                        continue
                    count = 0
                    for card in cards:
                        if count >= max_per_url:
                            break
                        title = (card.get("title") or "").strip()
                        if len(title) < 6:
                            continue
                        href = urljoin(url, card.get("href") or "")
                        date_text = card.get("date") or ""
                        results.append({
                            "platform": "gov",
                            "id": "gov_" + re.sub(r"[^A-Za-z0-9]", "", href)[-40:],
                            "title": title,
                            "author": "成都市教育局",
                            "description": title,
                            "duration_text": "",
                            "duration_sec": 0,
                            "play": 0,
                            "review": 0,
                            "pubdate": parse_pubdate(date_text),
                            "pubdate_text": date_text,
                            "url": href,
                            "keyword": "政策通知",
                        })
                        count += 1
                    if progress:
                        progress(f"政务通知 抓取 {count} 条")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{url}: {exc}")
                    if progress:
                        progress(f"政务通知失败: {exc}")
                time.sleep(1.0)
            context.close()
            browser.close()
    except Exception as exc:  # noqa: BLE001
        errors.append(f"浏览器启动失败: {exc}")

    status = "完成" if not errors else "；".join(errors[:3])
    return results, status
