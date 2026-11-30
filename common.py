#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""公共工具：URL 拼接、配置读取、历史数据解析、API 规范化。

被 check.py / generate.py / add.py / dedupe.py 共用，避免逻辑漂移。
"""
import json
import os
import urllib.parse

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

# report.md 中历史数据的专用标记，避免与正文中的 ```json 混淆
HISTORY_START = "<!-- HISTORY_JSON_START -->"
HISTORY_END = "<!-- HISTORY_JSON_END -->"

DEFAULTS = {
    "search_keyword": "独自等待",
    "timeout_ms": 10000,
    "concurrent_limit": 10,
    "max_retry": 3,
    "retry_delay_ms": 500,
    "max_days": 30,
    "warn_streak": 3,
    "global_timeout_s": 300,
    "min_items": 0,        # 0 = 不启用"返回条数"门槛
    "max_latency_ms": 0,   # 0 = 不启用"响应延迟"门槛
    "require_search_pass": False,
    "prune_history": True,  # 是否清理历史中已从 sources.json 删除的源
}

# 环境变量覆盖映射（优先级高于 config.json）
ENV_MAP = {
    "search_keyword": "MOONTV_SEARCH_KEYWORD",
    "timeout_ms": "MOONTV_TIMEOUT_MS",
    "concurrent_limit": "MOONTV_CONCURRENT_LIMIT",
    "max_retry": "MOONTV_MAX_RETRY",
    "retry_delay_ms": "MOONTV_RETRY_DELAY_MS",
    "max_days": "MOONTV_MAX_DAYS",
    "warn_streak": "MOONTV_WARN_STREAK",
    "global_timeout_s": "MOONTV_GLOBAL_TIMEOUT_S",
    "min_items": "MOONTV_MIN_ITEMS",
    "max_latency_ms": "MOONTV_MAX_LATENCY_MS",
    "require_search_pass": "MOONTV_REQUIRE_SEARCH_PASS",
    "prune_history": "MOONTV_PRUNE_HISTORY",
}

BOOL_KEYS = {"require_search_pass", "prune_history"}
INT_KEYS = {
    "timeout_ms", "concurrent_limit", "max_retry", "retry_delay_ms",
    "max_days", "warn_streak", "global_timeout_s", "min_items", "max_latency_ms",
}


def load_config():
    """配置优先级：环境变量 > config.json > 内置默认值。"""
    cfg = dict(DEFAULTS)
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                user = json.load(f)
            if isinstance(user, dict):
                for k, v in user.items():
                    if k in cfg:
                        cfg[k] = v
        except (OSError, ValueError):
            pass
    for key, env in ENV_MAP.items():
        if env in os.environ:
            raw = os.environ[env]
            try:
                if key in BOOL_KEYS:
                    cfg[key] = raw.strip().lower() in ("1", "true", "yes", "on")
                elif key in INT_KEYS:
                    cfg[key] = int(raw)
                else:
                    cfg[key] = raw
            except ValueError:
                pass
    # 边界保护：防止配置把并发/重试调成 0 或负数
    for key in ("timeout_ms", "concurrent_limit", "max_retry", "max_days",
                "warn_streak", "global_timeout_s"):
        cfg[key] = max(1, int(cfg[key]))
    cfg["retry_delay_ms"] = max(0, int(cfg["retry_delay_ms"]))
    for key in ("min_items", "max_latency_ms"):
        cfg[key] = max(0, int(cfg[key]))
    cfg["require_search_pass"] = bool(cfg["require_search_pass"])
    cfg["search_keyword"] = str(cfg["search_keyword"])
    return cfg


def normalize_api(url):
    """用于比较的规范化：去首尾空白、去末尾斜杠。"""
    return str(url or "").strip().rstrip("/")


def build_url(api, params):
    """在 api 上追加查询参数，正确处理 api 中已有的 query（避免双问号）。

    params 可为 dict 或 [(k, v), ...]。
    """
    parts = urllib.parse.urlsplit(api)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if hasattr(params, "items"):
        params = list(params.items())
    params = [(str(k), str(v)) for k, v in params]
    for k, v in params:
        # 同名参数覆盖，避免重复
        query = [(qk, qv) for qk, qv in query if qk != k]
        query.append((k, v))
    return urllib.parse.urlunsplit((
        parts.scheme, parts.netloc, parts.path,
        urllib.parse.urlencode(query), parts.fragment,
    ))


def extract_history(text):
    """从 report.md 文本中健壮提取历史 JSON 数组；失败返回 None。

    优先使用专用标记；找不到时回退到最后一个 ```json 围栏（向后兼容旧报告）。
    """
    if not text:
        return None
    if HISTORY_START in text and HISTORY_END in text:
        block = text.split(HISTORY_START, 1)[1].split(HISTORY_END, 1)[0].strip()
        if block.startswith("```json"):
            block = block[len("```json"):].strip()
        if block.endswith("```"):
            block = block[:-3].strip()
        try:
            data = json.loads(block)
            return data if isinstance(data, list) else None
        except ValueError:
            return None
    marker = "```json\n"
    if marker not in text:
        return None
    block = text.split(marker)[-1].split("\n```", 1)[0]
    try:
        data = json.loads(block)
        return data if isinstance(data, list) else None
    except ValueError:
        return None


def prune_orphan_history(history, alive_keys, alive_apis):
    """清理历史中已从 sources.json 删除的源记录。

    alive_keys / alive_apis 是当前存活源的 key 与规范化后的 api 集合。
    一条历史记录只要 key 命中或 api 命中其一就保留（兼容旧数据只有 api 的情况）。

    安全阀：alive_keys 与 alive_apis 同时为空时直接原样返回，避免配置读空
    导致历史被整体清光。

    返回 (清理后的 history, 删除条数)。
    纯函数，不修改入参。
    """
    if not alive_keys and not alive_apis:
        return history, 0

    removed = 0
    cleaned = []
    for day in history:
        if not isinstance(day, dict):
            cleaned.append(day)
            continue
        rows = day.get("results", [])
        kept = []
        for row in rows:
            if not isinstance(row, dict):
                kept.append(row)
                continue
            key = row.get("key")
            api = normalize_api(row.get("api"))
            if (key and key in alive_keys) or (api and api in alive_apis):
                kept.append(row)
            else:
                removed += 1
        new_day = dict(day)
        new_day["results"] = kept
        cleaned.append(new_day)
    return cleaned, removed
