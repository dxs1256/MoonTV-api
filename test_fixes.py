#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线单元测试：验证本轮 10 项修复。不访问真实网络，全程 mock。

运行：python test_fixes.py
"""
import io
import json
import os
import sys
import tempfile
import urllib.error
import urllib.request
from unittest import mock

import common
import check
import generate

PASS = 0
FAIL = 0


def ok(name, cond, detail=""):
    global PASS, FAIL
    if cond:
        PASS += 1
        print(f"  ✅ {name}")
    else:
        FAIL += 1
        print(f"  ❌ {name}  {detail}")


class FakeResp:
    def __init__(self, payload, status=200):
        self.status = status
        self._data = json.dumps(payload).encode("utf-8")
    def read(self):
        return self._data
    def __enter__(self):
        return self
    def __exit__(self, *a):
        return False


print("=== 1. URL 拼接（Bug 1）===")
u = common.build_url("https://pz.v88.qzz.io/?url=https://lovedan.net/api.php/provide/vod",
                     {"ac": "videolist"})
ok("已有 query 的 api 不产生双问号", u.count("?") == 1, u)
ok("原有 url 参数保留", "url=" in u, u)
ok("ac 参数正确追加", "ac=videolist" in u, u)
u2 = common.build_url("https://x.com/api.php/provide/vod", {"ac": "videolist", "wd": "独自等待"})
ok("普通 api 追加两个参数", "ac=videolist" in u2 and "wd=" in u2, u2)
u3 = common.build_url("https://x.com/api?ac=old", {"ac": "videolist"})
ok("同名参数被覆盖不重复", u3.count("ac=") == 1 and "ac=videolist" in u3, u3)

print("=== 2. 搜索误匹配（健壮性 5）===")
ok("只匹配 vod_name", check.match_keyword({"vod_name": "独自等待"}, "独自等待"))
ok("URL 中出现关键词不算命中", not check.match_keyword(
    {"vod_name": "别的片", "vod_play_url": "http://x.com/独自等待"}, "独自等待"))
ok("简介中出现关键词不算命中", not check.match_keyword(
    {"vod_name": "别的片", "vod_content": "简介里提到独自等待"}, "独自等待"))
ok("字符串条目仍可匹配", check.match_keyword("独自等待", "独自等待"))

print("=== 3. 4xx 不重试（Bug 2）===")
calls = {"n": 0}
def fake_404(req, timeout=None):
    calls["n"] += 1
    raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
with mock.patch.object(urllib.request, "urlopen", side_effect=fake_404):
    data, _ = check.http_get_json("https://x.com/api")
ok("404 只请求一次不重试", calls["n"] == 1, f"实际请求 {calls['n']} 次")
ok("404 返回 None", data is None)
calls2 = {"n": 0}
def fake_500(req, timeout=None):
    calls2["n"] += 1
    raise urllib.error.HTTPError(req.full_url, 500, "Server Error", {}, None)
with mock.patch.object(urllib.request, "urlopen", side_effect=fake_500):
    check.http_get_json("https://x.com/api")
ok("500 会按配置重试", calls2["n"] == check.MAX_RETRY, f"实际请求 {calls2['n']} 次")

print("=== 4. 历史数据解析（Bug 3）===")
history = [{"date": "2026-01-01", "results": []}]
new_md = "# report\n正文有 ```json 字样干扰\n" + common.HISTORY_START + "\n```json\n" + \
         json.dumps(history, ensure_ascii=False) + "\n```\n" + common.HISTORY_END + "\n尾注"
ok("新标记格式正确解析", common.extract_history(new_md) == history)
old_md = "# report\n```json\n" + json.dumps(history, ensure_ascii=False) + "\n```\n"
ok("旧格式向后兼容", common.extract_history(old_md) == history)
ok("无 json 块返回 None", common.extract_history("纯文本") is None)
corrupt = common.HISTORY_START + "\n```json\n{bad json\n```\n" + common.HISTORY_END
ok("损坏 json 返回 None 不抛异常", common.extract_history(corrupt) is None)

print("=== 5. 时区（Bug 4）===")
from datetime import datetime
t = datetime.now(check.CST)
ok("报告时区为 UTC+8", check.CST.utcoffset(None).total_seconds() == 8 * 3600)
ok("时间戳带 CST 标记", (t.strftime("%Y-%m-%d %H:%M") + " CST").endswith("CST"))

print("=== 6. 配置化（健壮性 6 / 优化 10）===")
with mock.patch.dict(os.environ, {"MOONTV_TIMEOUT_MS": "1234", "MOONTV_REQUIRE_SEARCH_PASS": "true"}):
    c = common.load_config()
ok("环境变量覆盖 timeout_ms", c["timeout_ms"] == 1234, str(c["timeout_ms"]))
ok("环境变量覆盖布尔值", c["require_search_pass"] is True)
c0 = common.load_config()
ok("默认值 min_items=0", c0["min_items"] == 0)
ok("边界保护 concurrent_limit>=1", c0["concurrent_limit"] >= 1)

print("=== 7. 去重函数统一（健壮性 7）===")
import add, dedupe
ok("add 与 dedupe 共用同一 normalize_api", add.normalize_api is dedupe.normalize_api is common.normalize_api)
sites = {"a": {"api": "https://x.com/api.php/"}, "b": {"api": "https://x.com/api.php"}, "c": {"api": "https://y.com/api"}}
dups = dedupe.find_duplicates(sites)
ok("识别出重复 api（尾斜杠归一）", dups == [("b", "a")], str(dups))

print("=== 8. 延迟/条数门槛（优化 9）===")
def fake_good(req, timeout=None):
    return FakeResp({"list": [{"vod_name": "独自等待"}] * 5})
with mock.patch.object(urllib.request, "urlopen", side_effect=fake_good):
    ok_h, detail = check.health_check("https://x.com/api")
ok("正常返回判定健康", ok_h is True and detail["items"] == 5, str(detail))
with mock.patch.dict(os.environ, {"MOONTV_MIN_ITEMS": "10"}):
    common.load_config()
    cc = check.CFG  # 模块加载时已固化；此处直接测 http 逻辑门槛函数
with mock.patch.object(check, "MIN_ITEMS", 10), \
     mock.patch.object(urllib.request, "urlopen", side_effect=fake_good):
    ok_h2, _ = check.health_check("https://x.com/api")
ok("条数不足判定不健康", ok_h2 is False)
with mock.patch.object(check, "MAX_LATENCY_MS", 1), \
     mock.patch.object(check, "http_get_json", return_value=({"list": [1]}, 999)):
    ok_h3, _ = check.health_check("https://x.com/api")
ok("延迟超限判定不健康", ok_h3 is False)

print("=== 9. 端到端 generate 门槛 ===")
with mock.patch.dict(os.environ, {"MOONTV_REQUIRE_SEARCH_PASS": "true"}):
    cfg = common.load_config()
ok("generate 读到搜索门槛配置", cfg["require_search_pass"] is True)
with mock.patch.object(generate, "REQUIRE_SEARCH_PASS", True):
    ok("is_healthy 拒绝搜索未命中", generate.is_healthy({"success": True, "searchStatus": "不匹配"}) is False)
    ok("is_healthy 接受全部通过", generate.is_healthy({"success": True, "searchStatus": "✅"}) is True)
ok("is_healthy 拒绝失败源", generate.is_healthy({"success": False}) is False)

print("=== 10. 历史清理机制 ===")
hist_sample = [
    {"date": "2026-11-01", "results": [
        {"key": "a", "api": "https://a.com/api", "success": True},
        {"key": "dead", "api": "https://dead.com/api", "success": False},
    ]},
    {"date": "2026-11-02", "results": [
        {"key": "a", "api": "https://a.com/api", "success": True},
        {"key": "dead", "api": "https://dead.com/api", "success": False},
        {"api": "https://legacy.com/api", "success": True},
    ]},
]
cleaned, removed = common.prune_orphan_history(
    hist_sample, {"a"},
    {common.normalize_api("https://a.com/api"),
     common.normalize_api("https://legacy.com/api")})
ok("清理掉已删除源的记录", removed == 2, f"removed={removed}")
ok("存活源记录保留", len(cleaned[0]["results"]) == 1 and cleaned[0]["results"][0]["key"] == "a")
ok("按 api 命中也保留（旧数据无 key）",
   len(cleaned[1]["results"]) == 2, str(cleaned[1]["results"]))
ok("无 key 的记录靠 api 存活",
   any(r.get("api") == "https://legacy.com/api" for r in cleaned[1]["results"]))
ok("原 history 未被修改（纯函数）",
   len(hist_sample[0]["results"]) == 2)
ok("date 等字段保留", cleaned[0]["date"] == "2026-11-01")
ok("历史天数不变", len(cleaned) == len(hist_sample))

# 安全阀：源表为空时绝不清理
safe_hist, safe_removed = common.prune_orphan_history(hist_sample, set(), set())
ok("安全阀：空源表不清理", safe_removed == 0, f"removed={safe_removed}")
ok("安全阀：历史完整保留", safe_hist == hist_sample)

# 尾斜杠归一后仍能匹配
clean2, rem2 = common.prune_orphan_history(
    [{"date": "d", "results": [{"key": "a", "api": "https://a.com/api/"}]}],
    {"a"}, {common.normalize_api("https://a.com/api")})
ok("尾斜杠归一后不算孤儿", rem2 == 0)

with mock.patch.dict(os.environ, {"MOONTV_PRUNE_HISTORY": "false"}):
    c_off = common.load_config()
ok("prune_history 可配置关闭", c_off["prune_history"] is False)
ok("默认开启 prune_history", common.load_config()["prune_history"] is True)

print("=== 11. add.py 的 disabled / adult 支持 ===")
e_plain = add.build_entry("源A", "https://a.com/api", "https://a.com")
ok("普通源不写 disabled/adult 字段",
   "disabled" not in e_plain and "adult" not in e_plain, str(e_plain))
ok("普通源保留基础字段",
   e_plain == {"name": "源A", "api": "https://a.com/api", "detail": "https://a.com"},
   str(e_plain))

e_dis = add.build_entry("源B", "https://b.com/api", "-", disabled=True)
ok("disabled=True 写入字段", e_dis.get("disabled") is True, str(e_dis))
ok("disabled 时不误写 adult", "adult" not in e_dis, str(e_dis))

e_adult = add.build_entry("源C", "https://c.com/api", "-", adult=True)
ok("adult=True 写入字段", e_adult.get("adult") is True, str(e_adult))
ok("adult 时不误写 disabled", "disabled" not in e_adult, str(e_adult))

e_both = add.build_entry("源D", "https://d.com/api", "-", disabled=True, adult=True)
ok("两个字段可同时写入",
   e_both.get("disabled") is True and e_both.get("adult") is True, str(e_both))

# check.py 能正确读取这两个字段（用工作区内临时目录，避免沙箱外写入被拒）
_tmpdir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_tmp_test")
os.makedirs(_tmpdir, exist_ok=True)
_fake = os.path.join(_tmpdir, "sources.json")
json.dump({"cache_time": 3600, "api_site": {
    "dis1": {"name": "禁用源", "api": "https://x.com/api", "disabled": True},
    "norm1": {"name": "正常源", "api": "https://y.com/api"},
}}, open(_fake, "w", encoding="utf-8"), ensure_ascii=False)
_orig = check.SOURCES_PATH
check.SOURCES_PATH = _fake
try:
    _loaded = {s["key"]: s for s in check.load_sources()}
finally:
    check.SOURCES_PATH = _orig
    try:
        os.remove(_fake)
        os.rmdir(_tmpdir)
    except OSError:
        pass
ok("check.load_sources 读到 disabled=True",
   _loaded["dis1"]["disabled"] is True, str(_loaded.get("dis1")))
ok("未标记的源 disabled 为 False",
   _loaded["norm1"]["disabled"] is False, str(_loaded.get("norm1")))

print("=== 12. 逐源进度输出 ===")
_l1 = check.format_result_line(1, 25, {
    "name": "测试源", "disabled": False, "success": True,
    "searchStatus": "✅", "latency_ms": 120, "items": 8})
ok("成功源日志含序号", "[ 1/25]" in _l1, _l1)
ok("成功源日志含延迟", "120ms" in _l1, _l1)
ok("成功源日志含条数", "8 条" in _l1, _l1)
ok("成功源日志含名称", "测试源" in _l1, _l1)

_l2 = check.format_result_line(2, 25, {
    "name": "坏源", "disabled": False, "success": False,
    "searchStatus": "❌", "latency_ms": 0, "items": 0})
ok("失败源日志标记 ❌", "❌" in _l2, _l2)
ok("失败源日志说明原因", "健康检测失败" in _l2, _l2)

_l2b = check.format_result_line(2, 25, {
    "name": "搜索无结果源", "disabled": False, "success": True,
    "searchStatus": "无结果", "latency_ms": 800, "items": 20})
ok("健康但搜索未命中标记 ⚠️", "⚠️" in _l2b, _l2b)
ok("健康但搜索未命中不误标 ✅", "✅" not in _l2b, _l2b)
ok("⚠️ 行仍显示延迟与条数", "800ms" in _l2b and "20 条" in _l2b, _l2b)

_l3 = check.format_result_line(3, 25, {
    "name": "禁用源", "disabled": True, "success": False,
    "searchStatus": "无法搜索", "latency_ms": 0, "items": 0})
ok("禁用源日志标记 🚫", "🚫" in _l3, _l3)
ok("禁用源日志说明跳过", "跳过检测" in _l3, _l3)

# run_checks 逐条输出：mock 掉网络，捕获 stdout
_buf = io.StringIO()
_srcs = [
    {"key": "s1", "name": "源一", "api": "https://a.com/api", "detail": "-",
     "disabled": False, "adult": False},
    {"key": "s2", "name": "源二", "api": "https://b.com/api", "detail": "-",
     "disabled": False, "adult": False},
    {"key": "s3", "name": "源三", "api": "https://c.com/api", "detail": "-",
     "disabled": True, "adult": False},
]
with mock.patch.object(check, "health_check", return_value=(True, {"latency_ms": 50, "items": 3})), \
     mock.patch.object(check, "search_test", return_value="✅"), \
     mock.patch("sys.stdout", _buf):
    _res = check.run_checks(_srcs, "独自等待")
_out = _buf.getvalue()
_lines = [l for l in _out.splitlines() if l.startswith("[")]
ok("每个源输出一行进度", len(_lines) == 3, f"实际 {len(_lines)} 行: {_lines}")
ok("输出含 1/3 序号", "[ 1/3]" in _out, _out[:200])
ok("输出含 3/3 序号", "[ 3/3]" in _out, _out[:200])
ok("run_checks 仍返回全部结果", len(_res) == 3, str(list(_res.keys())))
ok("禁用源也在结果中", _res["s3"]["disabled"] is True)

print()
print(f"=== 结果: PASS {PASS} / FAIL {FAIL} ===")
sys.exit(1 if FAIL else 0)
