#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视频源健康检测脚本。

用法:
    python check.py                 # 使用默认关键词（可在 config.json / 环境变量配置）
    python check.py "我的关键词"     # 命令行覆盖搜索关键词

检测逻辑:
    - 健康检测: 请求 ?ac=videolist，校验返回 JSON 含 list 数组（而非只看 HTTP 200）
    - 搜索检测: 请求 ?ac=videolist&wd=关键词，校验结果并匹配 vod_name
    - 带浏览器 UA、超时、重试、并发控制、全局超时保护
    - 记录响应延迟与返回条数，供 generate.py 做更严格的质量门槛

输出:
    report.md   —— 当前状态表 + 最近7天趋势 + 30天历史数据(JSON)
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import datetime, timezone, timedelta

from common import BASE_DIR, CONFIG_PATH, HISTORY_START, HISTORY_END
from common import load_config, normalize_api, build_url, extract_history
from common import prune_orphan_history

SOURCES_PATH = os.path.join(BASE_DIR, "sources.json")
REPORT_PATH = os.path.join(BASE_DIR, "report.md")

CFG = load_config()
MAX_DAYS = CFG["max_days"]
WARN_STREAK = CFG["warn_streak"]
SEARCH_KEYWORD = sys.argv[1] if len(sys.argv) > 1 else CFG["search_keyword"]
TIMEOUT_MS = CFG["timeout_ms"]
CONCURRENT_LIMIT = CFG["concurrent_limit"]
MAX_RETRY = CFG["max_retry"]
RETRY_DELAY_MS = CFG["retry_delay_ms"]
GLOBAL_TIMEOUT_S = CFG["global_timeout_s"]
MIN_ITEMS = CFG["min_items"]
MAX_LATENCY_MS = CFG["max_latency_ms"]

# 报告时间统一用 Asia/Shanghai（+08:00），不再假装本地时间就是 CST
CST = timezone(timedelta(hours=8))

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)

STATUS_ORDER = {"🚨": 1, "❌": 2, "⚠️": 3, "✅": 4, "🚫": 5}


def http_get_json(url):
    """带浏览器 UA 的 GET，返回 (data, latency_ms)；失败返回 (None, latency_ms)。

    4xx（除 408/429）为永久错误，不重试；5xx / 网络错误 / 超时才重试。
    """
    last_latency = 0
    for attempt in range(1, MAX_RETRY + 1):
        start = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=TIMEOUT_MS / 1000) as resp:
                if resp.status != 200:
                    return None, int((time.monotonic() - start) * 1000)
                data = json.loads(resp.read().decode("utf-8", "ignore"))
                return data, int((time.monotonic() - start) * 1000)
        except urllib.error.HTTPError as exc:
            last_latency = int((time.monotonic() - start) * 1000)
            # 4xx 中 408(超时)/429(限流) 可重试，其余视为永久失败
            if 400 <= exc.code < 500 and exc.code not in (408, 429):
                return None, last_latency
            if attempt < MAX_RETRY:
                time.sleep(RETRY_DELAY_MS / 1000)
        except (urllib.error.URLError, TimeoutError, ValueError, OSError):
            last_latency = int((time.monotonic() - start) * 1000)
            if attempt < MAX_RETRY:
                time.sleep(RETRY_DELAY_MS / 1000)
    return None, last_latency


def health_check(api):
    """健康检测：校验 list 数组 + 返回条数/延迟门槛。返回 (ok, detail)。"""
    url = build_url(api, {"ac": "videolist"})
    data, latency = http_get_json(url)
    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        return False, {"latency_ms": latency, "items": 0}
    items = len(data["list"])
    detail = {"latency_ms": latency, "items": items}
    if MIN_ITEMS and items < MIN_ITEMS:
        return False, detail
    if MAX_LATENCY_MS and latency > MAX_LATENCY_MS:
        return False, detail
    return True, detail


def match_keyword(item, keyword):
    """只在明确的名称字段匹配关键词，不再用整个 JSON dump 兜底（避免误命中）。"""
    if isinstance(item, str):
        return keyword in item
    if isinstance(item, dict):
        return any(
            keyword in str(item.get(field, ""))
            for field in ("vod_name", "name", "title")
        )
    return False


def search_test(api, keyword):
    """搜索检测：校验结果并判断命中。"""
    url = build_url(api, {"ac": "videolist", "wd": keyword})
    data, _ = http_get_json(url)
    if not isinstance(data, dict) or not isinstance(data.get("list"), list):
        return "❌"
    items = data["list"]
    if not items:
        return "无结果"
    return "✅" if any(match_keyword(item, keyword) for item in items) else "不匹配"


def warn_duplicates():
    """检测 sources.json 中重复的 api 并提示。"""
    from dedupe import find_duplicates
    with open(SOURCES_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    dups = find_duplicates(cfg.get("api_site", {}))
    if dups:
        print(f"⚠️ 检测到 {len(dups)} 个重复 api，建议运行 python dedupe.py 查看详情")


def load_sources():
    with open(SOURCES_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    return [
        {
            "key": k,
            "name": s.get("name", k),
            "api": s.get("api", ""),
            "detail": s.get("detail", "-"),
            "disabled": bool(s.get("disabled", False)),
            "adult": bool(s.get("adult", False)),
        }
        for k, s in cfg.get("api_site", {}).items()
    ]


def load_history():
    """从 report.md 中健壮提取历史检测数据(JSON)。"""
    if not os.path.exists(REPORT_PATH):
        return []
    with open(REPORT_PATH, "r", encoding="utf-8") as f:
        return extract_history(f.read()) or []


def log(msg):
    """实时输出（CI 日志需要 flush 才能流式可见）。"""
    print(msg, flush=True)


def format_result_line(idx, total, r):
    """把单条检测结果格式化成一行日志。"""
    prefix = f"[{idx:>2}/{total}]"
    if r["disabled"]:
        return f"{prefix} 🚫 {r['name']}  已禁用，跳过检测"
    if not r["success"]:
        return (f"{prefix} ❌ {r['name']}  健康检测失败"
                f"（{r['searchStatus']}）")
    # 健康通过：按搜索状态选图标 ✅ / ⚠️
    icon = "✅" if r["searchStatus"] == "✅" else "⚠️"
    return (f"{prefix} {icon} {r['name']}  延迟 {r['latency_ms']}ms · "
            f"返回 {r['items']} 条 · 搜索 {r['searchStatus']}")


def run_checks(sources, keyword):
    """并发执行全部源的健康 + 搜索检测，逐条实时输出进度。"""
    def task(src):
        if src["disabled"]:
            return {**src, "success": False, "searchStatus": "无法搜索",
                    "latency_ms": 0, "items": 0}
        ok, detail = health_check(src["api"])
        search = search_test(src["api"], keyword)
        return {**src, "success": ok, "searchStatus": search,
                "latency_ms": detail["latency_ms"], "items": detail["items"]}

    total = len(sources)
    results = {}
    futures = {}
    idx = 0

    with ThreadPoolExecutor(max_workers=CONCURRENT_LIMIT) as pool:
        try:
            for src in sources:
                futures[pool.submit(task, src)] = src

            # 逐条完成即打印，保证 CI 日志实时可见
            for fut in as_completed(futures, timeout=GLOBAL_TIMEOUT_S):
                src = futures[fut]
                try:
                    r = fut.result()
                except Exception as exc:
                    r = {**src, "success": False, "searchStatus": str(exc),
                         "latency_ms": 0, "items": 0}
                results[src["key"]] = r
                idx += 1
                log(format_result_line(idx, total, r))

        except FuturesTimeoutError:
            log(f"⚠️ 全局超时 {GLOBAL_TIMEOUT_S}s，未完成的源记为失败")
        except Exception as exc:
            log(f"⚠️ 检测过程异常: {exc}")
        finally:
            # 兜底：未完成/被取消的源补一条日志，避免静默丢失
            for fut, src in futures.items():
                if src["key"] in results:
                    continue
                fut.cancel()
                r = {**src, "success": False, "searchStatus": "全局超时",
                     "latency_ms": 0, "items": 0}
                results[src["key"]] = r
                idx += 1
                log(format_result_line(idx, total, r))

    return results


def find_history_row(day, src):
    """在历史记录中查找某个源：优先按 key，旧数据回退到 api。"""
    rows = day.get("results", [])
    key = src.get("key")
    if key:
        row = next((x for x in rows if x.get("key") == key), None)
        if row is not None:
            return row
    return next((x for x in rows if x.get("api") == src["api"]), None)


def compute_stats(sources, history, today_results):
    """汇总状态、成功率、趋势与最终状态标记。"""
    stats = {}
    for src in sources:
        key = src["key"]
        st = {
            "key": key, "name": src["name"], "api": src["api"],
            "detail": src["detail"], "disabled": src["disabled"],
            "ok": 0, "fail": 0, "trend": "", "searchStatus": "-",
            "status": "❌", "latency_ms": 0, "items": 0,
        }

        if not src["disabled"]:
            for day in history:
                row = find_history_row(day, src)
                if row is None:
                    continue
                if row.get("success"):
                    st["ok"] += 1
                else:
                    st["fail"] += 1

            streak = 0
            for day in reversed(history):
                row = find_history_row(day, src)
                if row is None or row.get("success"):
                    break
                streak += 1

            total = st["ok"] + st["fail"]
            st["successRate"] = f"{st['ok'] / total * 100:.1f}%" if total else "-"
            recent = history[-7:]
            st["trend"] = "".join(
                "✅" if (find_history_row(d, src) or {}).get("success") else "❌"
                for d in recent
            )
        else:
            st["successRate"] = "-"
            st["trend"] = "🚫" * min(len(history[-7:]), 7)

        latest = today_results.get(key)
        if latest:
            st["searchStatus"] = latest.get("searchStatus", "-")
            st["latency_ms"] = latest.get("latency_ms", 0)
            st["items"] = latest.get("items", 0)

        if src["disabled"]:
            st["status"] = "🚫"
        elif streak >= WARN_STREAK:
            st["status"] = "🚨"
        elif not latest or not latest["success"]:
            st["status"] = "❌"
        elif latest["searchStatus"] == "✅":
            st["status"] = "✅"
        else:
            st["status"] = "⚠️"

        stats[key] = st
    return stats


def _success_rate_value(stat):
    """成功率转数字，用于表格按成功率从低到高排序；'-'（已禁用，无数据）排最后。"""
    try:
        return float(str(stat["successRate"]).rstrip("%"))
    except (TypeError, ValueError):
        return float("inf")


def write_report(history, stats, keyword, now_str):
    """生成 report.md。历史数据用专用标记包裹，防止解析歧义。"""
    lines = [
        "# 源接口健康检测报告",
        "",
        f"最近更新时间：{now_str}",
        "",
        f"**总源数:** {len(stats)} | **检测关键词:** {keyword}",
        "",
        "| 状态 | 资源名称 | 地址 | API | 搜索功能 | 延迟(ms) | 返回条数 | 成功次数 | 失败次数 | 成功率 | 最近7天趋势 |",
        "|------|---------|-----|-----|---------|---------:|---------:|---------:|--------:|-------:|--------------|",
    ]
    for s in sorted(stats.values(), key=_success_rate_value):
        detail = f"[Link]({s['detail']})" if str(s["detail"]).startswith("http") else s["detail"]
        api = f"[Link]({s['api']})"
        lines.append(
            f"| {s['status']} | {s['name']} | {detail} | {api} | {s['searchStatus']} "
            f"| {s['latency_ms']} | {s['items']} | {s['ok']} | {s['fail']} "
            f"| {s['successRate']} | {s['trend']} |"
        )
    lines += [
        "",
        "<details>",
        "<summary>📜 点击展开查看历史检测数据 (JSON)</summary>",
        "",
        HISTORY_START,
        "",
        "```json",
        json.dumps(history, ensure_ascii=False, indent=2),
        "```",
        "",
        HISTORY_END,
        "</details>",
        "",
    ]
    with open(REPORT_PATH, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    start_ts = time.monotonic()
    warn_duplicates()
    sources = load_sources()
    enabled = sum(1 for s in sources if not s["disabled"])
    log(f"⏳ 正在检测 {len(sources)} 个源（关键词: {SEARCH_KEYWORD}，"
        f"并发 {CONCURRENT_LIMIT}，超时 {TIMEOUT_MS}ms，重试 {MAX_RETRY} 次）...")
    if enabled != len(sources):
        log(f"   其中 {len(sources) - enabled} 个已禁用，跳过检测")
    log("")

    today_results = run_checks(sources, SEARCH_KEYWORD)

    history = load_history()
    today_record = {
        "date": datetime.now(CST).strftime("%Y-%m-%d"),
        "keyword": SEARCH_KEYWORD,
        "results": [
            {
                "key": r.get("key"), "api": r["api"], "name": r["name"],
                "success": r["success"], "searchStatus": r.get("searchStatus", "-"),
                "latency_ms": r.get("latency_ms", 0), "items": r.get("items", 0),
            }
            for r in today_results.values()
        ],
    }
    history.append(today_record)
    if len(history) > MAX_DAYS:
        history = history[-MAX_DAYS:]

    # 清理已从 sources.json 删除的源的孤儿历史记录（在统计之前，避免污染趋势）
    if CFG["prune_history"]:
        alive_keys = {s["key"] for s in sources}
        alive_apis = {normalize_api(s["api"]) for s in sources if s["api"]}
        history, pruned = prune_orphan_history(history, alive_keys, alive_apis)
        if pruned:
            log(f"🧹 已清理 {pruned} 条孤儿历史记录（源已从 sources.json 删除）")

    stats = compute_stats(sources, history, today_results)

    now_str = datetime.now(CST).strftime("%Y-%m-%d %H:%M") + " CST"
    write_report(history, stats, SEARCH_KEYWORD, now_str)

    ok = sum(1 for s in stats.values() if s["status"] == "✅")
    warn = sum(1 for s in stats.values() if s["status"] == "⚠️")
    bad = sum(1 for s in stats.values() if s["status"] in ("❌", "🚨"))
    skip = sum(1 for s in stats.values() if s["status"] == "🚫")
    elapsed = time.monotonic() - start_ts

    log("")
    log("─" * 60)
    log(f"📄 报告已生成: {REPORT_PATH}")
    log(f"📊 统计: ✅ {ok} | ⚠️ {warn} | ❌/🚨 {bad}"
        + (f" | 🚫 {skip}" if skip else ""))
    log(f"⏱️ 总耗时: {elapsed:.1f}s（并发 {CONCURRENT_LIMIT}）")


if __name__ == "__main__":
    main()
