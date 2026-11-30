#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 sources.json 生成健康版订阅。

用法:
    python check.py      # 先检测，生成 report.md
    python generate.py   # 再生成 dist/healthy.json 与 dist/healthy.txt

说明:
    sources.json 本身即完整订阅配置，可直接作为 JSON 订阅地址使用。
    healthy 版读取 report.md 最近一次检测结果，只保留检测通过的源。
    检测失败的源自动从 healthy 订阅中消失，恢复后自动回来。
    sources.json 始终保留全部源，不因检测失败而删除。

    健康门槛（config.json / 环境变量 MOONTV_* 可配）：
    - require_search_pass: 是否要求搜索也命中
    - min_items / max_latency_ms: 返回条数下限 / 响应延迟上限（0 表示不启用）
"""
import json
import os

from common import BASE_DIR, load_config, extract_history

SOURCES_PATH = os.path.join(BASE_DIR, "sources.json")
REPORT_PATH = os.path.join(BASE_DIR, "report.md")
DIST_DIR = os.path.join(BASE_DIR, "dist")

CFG = load_config()
CACHE_TIME_KEY = "cache_time"
SITES_KEY = "api_site"
REQUIRE_SEARCH_PASS = CFG["require_search_pass"]
MIN_ITEMS = CFG["min_items"]
MAX_LATENCY_MS = CFG["max_latency_ms"]

B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def load_sources():
    with open(SOURCES_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_latest_results():
    """读取 report.md 中最近一次检测结果，返回 {key: 结果}；无数据返回 None。"""
    if not os.path.exists(REPORT_PATH):
        return None
    with open(REPORT_PATH, "r", encoding="utf-8") as f:
        history = extract_history(f.read())
    if not history:
        return None
    latest = history[-1].get("results", [])
    results = {}
    for row in latest:
        if "api" not in row:
            continue
        results[row.get("key") or row["api"]] = row
    return results


def base58_encode(data):
    """Bitcoin 字母表 Base58 编码，输出与 bs58.encode 一致。"""
    n = int.from_bytes(data, "big")
    encoded = ""
    while n > 0:
        n, rem = divmod(n, 58)
        encoded = B58_ALPHABET[rem] + encoded
    leading_zeros = len(data) - len(data.lstrip(b"\x00"))
    return "1" * leading_zeros + encoded


def write_variant(name, config):
    """写出 JSON 文件及对应的 Base58 订阅文件。"""
    raw = json.dumps(config, ensure_ascii=False, indent=2).encode("utf-8")
    with open(os.path.join(DIST_DIR, f"{name}.json"), "wb") as f:
        f.write(raw)
    with open(os.path.join(DIST_DIR, f"{name}.txt"), "w", encoding="utf-8") as f:
        f.write(base58_encode(raw))


def is_healthy(result):
    """根据配置门槛判断单条检测结果是否算健康。"""
    if not result or not result.get("success"):
        return False
    if REQUIRE_SEARCH_PASS and result.get("searchStatus") != "✅":
        return False
    if MIN_ITEMS and result.get("items", 0) < MIN_ITEMS:
        return False
    if MAX_LATENCY_MS and result.get("latency_ms", 0) > MAX_LATENCY_MS:
        return False
    return True


def main():
    cfg = load_sources()
    cache_time = cfg.get(CACHE_TIME_KEY, 3600)
    api_site = cfg.get(SITES_KEY, {})

    latest = load_latest_results()
    if latest is None:
        print("⚠️ 未找到检测报告，跳过 healthy 生成（请先运行 python check.py）")
        return

    healthy = {}
    for key, src in api_site.items():
        result = latest.get(key) or latest.get(src.get("api"))
        if is_healthy(result):
            healthy[key] = src

    os.makedirs(DIST_DIR, exist_ok=True)
    write_variant("healthy", {CACHE_TIME_KEY: cache_time, SITES_KEY: healthy})

    dropped = len(api_site) - len(healthy)
    print(f"✅ sources.json 共 {len(api_site)} 个源")
    print(f"   - dist/healthy.json / healthy.txt  健康版 {len(healthy)} 个源（剔除检测失败 {dropped} 个）")
    print(f"   - 门槛: require_search_pass={REQUIRE_SEARCH_PASS}, "
          f"min_items={MIN_ITEMS}, max_latency_ms={MAX_LATENCY_MS}")


if __name__ == "__main__":
    main()
