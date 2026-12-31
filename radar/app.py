# -*- coding: utf-8 -*-
"""多雷达内容发现工作台后端。支持 AI / 教育 / 机房 三个独立雷达。仅依赖标准库。"""
import json
import shutil
import socket
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import bilibili
import douyin
import extractor
import gov_notice
import platforms

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RADARS_PATH = BASE_DIR / "radars.json"
PORT = 8765
DEFAULT_RADAR = "ai"


def load_radars():
    return json.loads(RADARS_PATH.read_text(encoding="utf-8"))


RADARS = load_radars()

DEFAULT_PLATFORM_CFG = {
    "platforms": list(platforms.DEFAULT_PLATFORMS),
    "pages_per_keyword": 2,
    "max_per_keyword": 20,
    "douyin_scrolls": 6,
    "douyin_headless": False,
    "index_engine": "so360",
    "allow_fallback": True,
}


def radar_home(radar):
    return DATA_DIR / radar


def kb_dir_of(radar):
    return radar_home(radar) / "knowledge"


def items_path_of(radar):
    return radar_home(radar) / "items.json"


def config_path_of(radar):
    return BASE_DIR / f"config_{radar}.json"


def make_state():
    return {
        "status": "idle",
        "login_status": "idle",
        "douyin_logged_in": False,
        "browser_login_status": "idle",
        "logs": [],
        "items": [],
        "extract_results": [],
    }


STATES = {r: make_state() for r in RADARS}
STOPS = {r: threading.Event() for r in RADARS}
GLOBAL_STOP = threading.Event()
LOCK = threading.Lock()


def valid_radar(radar):
    return radar if radar in RADARS else DEFAULT_RADAR


def load_config(radar):
    radar = valid_radar(radar)
    spec = RADARS[radar]
    cfg = {
        "keywords": list(spec.get("keywords", [])),
        "kb_dir": str(kb_dir_of(radar)),
    }
    cfg.update(DEFAULT_PLATFORM_CFG)
    path = config_path_of(radar)
    if path.exists():
        try:
            cfg.update(json.loads(path.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            pass
    return cfg


def save_config(radar, cfg):
    config_path_of(radar).write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
    )


def log(radar, message):
    stamp = time.strftime("%H:%M:%S")
    with LOCK:
        state = STATES[radar]
        state["logs"].append(f"[{stamp}] {message}")
        if len(state["logs"]) > 300:
            state["logs"] = state["logs"][-300:]


def run_search(radar, config):
    radar = valid_radar(radar)
    stop = STOPS[radar]
    stop.clear()
    with LOCK:
        state = STATES[radar]
        state["status"] = "searching"
        state["logs"] = []
        state["extract_results"] = []
    log(radar, f"开始搜索（{RADARS[radar]['name']}）")

    keywords = [k.strip() for k in config.get("keywords", []) if k.strip()]
    selected_platforms = config.get("platforms") or list(platforms.DEFAULT_PLATFORMS)
    all_items = []
    spec = RADARS[radar]
    source_type = spec.get("source")
    max_per = int(config.get("max_per_keyword", 20))
    pages_per = int(config.get("pages_per_keyword", 2))
    index_engine = config.get("index_engine", "so360")
    allow_fallback = bool(config.get("allow_fallback", True))

    if source_type == "gov_edu":
        urls = spec.get("source_urls") or []
        if not urls:
            log(radar, "政策通知雷达未配置 source_urls")
        rows, status = gov_notice.fetch_notices(
            urls,
            max_per_url=max_per,
            progress=lambda m: log(radar, m),
            stop_flag=stop,
        )
        all_items.extend(rows)
        if status != "完成":
            log(radar, f"政务通知状态: {status}")

    for pid in selected_platforms:
        if stop.is_set():
            break
        pname = platforms.platform_name(pid)
        if pid == "bilibili" and source_type != "gov_edu":
            fallback_keywords = []
            for keyword in keywords:
                if stop.is_set():
                    break
                rows = bilibili.search(keyword, pages=pages_per, progress=lambda m: log(radar, m))
                if rows:
                    all_items.extend(rows[:max_per])
                else:
                    fallback_keywords.append(keyword)
            if fallback_keywords and not stop.is_set():
                log(radar, f"B站接口受限，{len(fallback_keywords)} 个关键词改用浏览器通道")
                rows, status = bilibili.search_browser(
                    fallback_keywords, max_per_keyword=max_per, scrolls=2,
                    headless=True, progress=lambda m: log(radar, m), stop_flag=stop,
                )
                all_items.extend(rows)
                if status != "完成":
                    log(radar, f"B站浏览器通道状态: {status}")
        elif pid == "douyin" and source_type != "gov_edu":
            rows, status = douyin.search(
                keywords, max_per_keyword=max_per,
                scrolls=int(config.get("douyin_scrolls", 6)),
                headless=bool(config.get("douyin_headless", False)),
                progress=lambda m: log(radar, m), stop_flag=stop,
            )
            all_items.extend(rows)
            if status != "完成":
                log(radar, f"抖音搜索状态: {status}")
        elif pid not in ("bilibili", "douyin", "gov"):
            log(radar, f"—— 平台：{pname} ——")
            rows, status = platforms.search_platform(
                pid, keywords, max_per_keyword=max_per,
                pages_per_keyword=pages_per, index_engine=index_engine,
                allow_fallback=allow_fallback,
                progress=lambda m: log(radar, m), stop_flag=stop,
            )
            all_items.extend(rows)
            if status != "完成" and not rows:
                log(radar, f"{pname} 状态: {status}")

    seen = set()
    unique = []
    for item in all_items:
        key = item.get("id")
        if not key or key in seen:
            continue
        seen.add(key)
        if item.get("platform") in ("bilibili", "douyin"):
            score, reason = bilibili.score_item(
                item, detail_words=spec.get("detail_words"),
                topic_words=spec.get("topic_words"),
                topic_label=f"{spec.get('name', '主题')}相关",
            )
        else:
            score, reason = platforms.score_generic(
                item, detail_words=spec.get("detail_words"),
                topic_words=spec.get("topic_words"),
                topic_label=f"{spec.get('name', '主题')}相关",
            )
        item["score"] = score
        item["score_reason"] = reason
        item.setdefault("platform_name", platforms.platform_name(item.get("platform")))
        unique.append(item)
    unique.sort(key=lambda x: (-x.get("score", 0), -(x.get("play") or 0)))

    with LOCK:
        state = STATES[radar]
        state["items"] = unique
        state["status"] = "done"
    path = items_path_of(radar)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(unique, ensure_ascii=False, indent=2), encoding="utf-8")
    counts = {}
    for i in unique:
        k = platforms.platform_name(i.get("platform"))
        counts[k] = counts.get(k, 0) + 1
    brief = " / ".join(f"{k} {v}" for k, v in sorted(counts.items(), key=lambda x: -x[1])[:8])
    log(radar, f"搜索完成：共 {len(unique)} 条（{brief or '无'}）")


def run_extract(radar, ids, config):
    radar = valid_radar(radar)
    stop = STOPS[radar]
    stop.clear()
    with LOCK:
        state = STATES[radar]
        state["status"] = "extracting"
        state["logs"] = []
        state["extract_results"] = []
        items_snapshot = list(state["items"])
    index = {it["id"]: it for it in items_snapshot}
    log(radar, f"开始提取 {len(ids)} 条")

    results = []
    kb = config.get("kb_dir") or str(kb_dir_of(radar))
    for seq, item_id in enumerate(ids, 1):
        if stop.is_set():
            log(radar, "提取已被用户停止")
            break
        item = index.get(item_id)
        if not item:
            continue
        log(radar, f"[{seq}/{len(ids)}] 提取：{item.get('title', '')[:40]}")
        ok, message, path = extractor.extract_item(item, kb, progress=lambda m: log(radar, m))
        results.append({
            "id": item_id,
            "title": item.get("title", ""),
            "ok": ok,
            "message": message,
            "path": path,
        })
        with LOCK:
            STATES[radar]["extract_results"] = list(results)

    with LOCK:
        STATES[radar]["status"] = "done"
    success = sum(1 for r in results if r["ok"])
    log(radar, f"提取完成：成功 {success} / {len(results)}，目录：{kb}")


def run_login():
    with LOCK:
        for radar in STATES:
            STATES[radar]["login_status"] = "running"
            STATES[radar]["logs"] = []
    ok, message = douyin.login(progress=lambda m: log(DEFAULT_RADAR, m))
    with LOCK:
        for radar in STATES:
            STATES[radar]["login_status"] = "done" if ok else "fail"
            STATES[radar]["douyin_logged_in"] = ok
    log(DEFAULT_RADAR, message)


def run_browser_login():
    with LOCK:
        for radar in STATES:
            STATES[radar]["browser_login_status"] = "running"
    ok, message = platforms.open_browser_login(
        progress=lambda m: log(DEFAULT_RADAR, "[通用登录] " + m)
    )
    with LOCK:
        for radar in STATES:
            STATES[radar]["browser_login_status"] = "done" if ok else "fail"
    log(DEFAULT_RADAR, "[通用登录] " + message)


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, payload, content_type="application/json; charset=utf-8"):
        body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except BrokenPipeError:
            pass

    def _body(self):
        try:
            length = int(self.headers.get("Content-Length", 0))
            return json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except Exception:  # noqa: BLE001
            return {}

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)
        radar = valid_radar((params.get("radar") or [DEFAULT_RADAR])[0])

        if path == "/":
            target = BASE_DIR / "index.html"
            self._send(200, target.read_text(encoding="utf-8").encode("utf-8"), "text/html; charset=utf-8")
        elif path == "/api/radars":
            self._send(200, [
                {"id": rid, "name": spec.get("name"), "icon": spec.get("icon"),
                 "description": spec.get("description")}
                for rid, spec in RADARS.items()
            ])
        elif path == "/api/platforms":
            self._send(200, {
                "groups": platforms.GROUPS,
                "platforms": [{"id": k, **v} for k, v in platforms.PLATFORM_SPECS.items()],
                "browser_profile_ready": platforms.browser_status(),
            })
        elif path == "/api/config":
            self._send(200, load_config(radar))
        elif path == "/api/status":
            with LOCK:
                state = STATES[radar]
                snapshot = {
                    "status": state["status"],
                    "login_status": state["login_status"],
                    "douyin_logged_in": state["douyin_logged_in"],
                    "browser_login_status": state["browser_login_status"],
                    "logs": list(state["logs"]),
                    "extract_results": list(state["extract_results"]),
                    "item_count": len(state["items"]),
                }
            self._send(200, snapshot)
        elif path == "/api/items":
            with LOCK:
                self._send(200, list(STATES[radar]["items"]))
        elif path == "/api/knowledge":
            kb = Path(load_config(radar).get("kb_dir") or kb_dir_of(radar))
            files = []
            if kb.exists():
                for f in sorted(kb.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)[:100]:
                    files.append({"name": f.name, "path": str(f), "size": f.stat().st_size})
            self._send(200, files)
        elif path == "/favicon.ico":
            self._send(204, b"")
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        parsed = urlparse(self.path)
        path = parsed.path
        params = parse_qs(parsed.query)
        radar = valid_radar((params.get("radar") or [DEFAULT_RADAR])[0])
        payload = self._body()

        if path == "/api/config":
            cfg = load_config(radar)
            cfg.update(payload)
            save_config(radar, cfg)
            self._send(200, {"ok": True, "config": cfg})
        elif path == "/api/search":
            cfg = load_config(radar)
            if payload.get("config"):
                cfg.update(payload["config"])
                save_config(radar, cfg)
            threading.Thread(target=run_search, args=(radar, cfg), daemon=True).start()
            self._send(200, {"ok": True})
        elif path == "/api/extract":
            ids = payload.get("ids") or []
            cfg = load_config(radar)
            threading.Thread(target=run_extract, args=(radar, ids, cfg), daemon=True).start()
            self._send(200, {"ok": True})
        elif path == "/api/douyin-login":
            threading.Thread(target=run_login, daemon=True).start()
            self._send(200, {"ok": True})
        elif path == "/api/browser-login":
            threading.Thread(target=run_browser_login, daemon=True).start()
            self._send(200, {"ok": True})
        elif path == "/api/stop":
            STOPS[radar].set()
            GLOBAL_STOP.set()
            self._send(200, {"ok": True})
        elif path == "/api/clear":
            with LOCK:
                state = STATES[radar]
                state["items"] = []
                state["extract_results"] = []
                state["logs"] = []
            path_items = items_path_of(radar)
            if path_items.exists():
                path_items.unlink()
            self._send(200, {"ok": True})
        else:
            self._send(404, {"error": "not found"})

    def log_message(self, fmt, *args):
        pass


def migrate_legacy():
    """把旧版 AI 雷达数据迁移到 data/ai/，避免用户已有结果丢失。"""
    legacy_items = DATA_DIR / "items.json"
    legacy_kb = DATA_DIR / "knowledge"
    target_items = items_path_of(DEFAULT_RADAR)
    target_kb = kb_dir_of(DEFAULT_RADAR)
    if legacy_items.exists() and not target_items.exists():
        target_items.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(legacy_items), str(target_items))
    if legacy_kb.exists():
        target_kb.mkdir(parents=True, exist_ok=True)  # 必须先建目录再迁移
        for f in legacy_kb.glob("*.md"):
            if not (target_kb / f.name).exists():
                shutil.move(str(f), str(target_kb / f.name))


def _port_in_use(port):
    """检测端口是否已被监听，避免重复启动导致端口冲突。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(0.5)
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


def main():
    if _port_in_use(PORT):
        # 服务已在运行（例如手动启动过），只打开网页，不重复起服务
        webbrowser.open(f"http://127.0.0.1:{PORT}")
        return
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    migrate_legacy()
    for radar in RADARS:
        kb_dir_of(radar).mkdir(parents=True, exist_ok=True)
        path = items_path_of(radar)
        if path.exists():
            try:
                STATES[radar]["items"] = json.loads(path.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                STATES[radar]["items"] = []
    logged = douyin.is_logged_in()
    for radar in STATES:
        STATES[radar]["douyin_logged_in"] = logged
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"多雷达工作台已启动: http://127.0.0.1:{PORT}")
    for rid, spec in RADARS.items():
        print(f"  - {spec['name']} ({rid}): {kb_dir_of(rid)}")
    threading.Timer(1.2, lambda: webbrowser.open(f"http://127.0.0.1:{PORT}")).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("已停止")


if __name__ == "__main__":
    main()
