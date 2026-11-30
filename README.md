# MoonTV API

视频源（macOS `provide/vod` 接口）可用性检测仓库。定时检测每个源是否正常、搜索是否命中，并自动生成一份只含健康源的订阅配置。

仓库地址：<https://github.com/dxs1256/MoonTV-api>

## 特点

- **单主数据源**：所有源只维护在 `sources.json`，它本身就是完整配置，可直接作为订阅使用
- **健康版订阅**：自动剔除检测失败的源，坏源消失、恢复后自动回来，不用手动维护
- **准确检测**：健康检测校验返回 JSON 的 `list` 字段（而非只看 HTTP 200），带浏览器 UA、超时、重试、并发控制、全局超时保护
- **质量门槛**：记录响应延迟与返回条数，可配置条数下限/延迟上限过滤低质量源
- **健壮解析**：历史数据用专用标记包裹，报告正文出现 ```json 也不影响解析；兼容旧格式
- **配置灵活**：超时/并发/重试/关键词/门槛全部可通过 `config.json` 或环境变量调整，无需改源码
- **状态细化**：健康通过但搜索异常标记 ⚠️，连续失败 3 天标记 🚨
- **自动运行**：GitHub Actions 每天定时检测并更新报告与健康版订阅

## 目录结构

```
├── sources.json              # 唯一主数据源，也是完整订阅配置
├── common.py                 # 公共工具：URL 拼接/配置/历史解析/api 规范化
├── config.json               # 可选配置（不填则用内置默认值）
├── add.py                    # 交互式添加新源，自动校验并生成 key
├── check.py                  # 健康+搜索检测，生成 report.md
├── generate.py               # 从检测结果生成健康版订阅
├── dedupe.py                 # 检测并清理重复 api
├── test_fixes.py             # 离线 mock 测试（不访问网络）
├── report.md                 # 检测报告（含30天历史）
├── web/
│   └── index.html            # 网页版源管理器
├── dist/
│   ├── healthy.json          # 健康版（只含检测通过的源）
│   └── healthy.txt           # healthy.json 的 Base58 订阅编码
└── .github/workflows/
    ├── check.yml             # 定时检测工作流
    └── pages.yml             # 部署网页版管理器
```

## 添加新源

### 网页版（最省事）

打开 <https://dxs1256.github.io/MoonTV-api/>：

1. 填 Owner / 仓库 / 分支（默认已填好本仓库），点「加载 sources.json」
2. 在「添加新源」填名称、API 地址、站点主页，点「添加到列表」
3. 需要直接提交时，在「GitHub Token」填入有 repo 权限的 Token，点「保存到 GitHub」

页面会校验 URL、拦截重复 API、自动生成 key；已有重复项会标红，点「检测并去重」可一键清理（每组保留第一个）。不需要提交可点「下载 sources.json」手动上传。Token 只存在本机浏览器 localStorage，不写入仓库。

### 命令行

推荐用 `add.py`，不用手写 JSON，自动校验格式、生成唯一 key、拦截重复：

```bash
# 交互模式，按提示填写
python add.py

# 命令行模式
python add.py --name "源名称" --api "https://example.com/api.php/provide/vod" --detail "https://example.com"

# api 已存在时强制添加
python add.py --name "源名称" --api "..." --force

# 添加为禁用状态（跳过检测）
python add.py --name "源名称" --api "..." --disabled

# 标记为成人内容源
python add.py --name "源名称" --api "..." --adult
```

脚本会校验 `name` 和 `api`（必须是合法 http/https 地址）、按站点域名生成唯一 key、api 重复时默认拒绝。添加后提交，GitHub Actions 会在下次定时运行时检测并更新健康版；也可先本地运行 `python check.py && python generate.py` 立即验证。

### 手动编辑格式

如果仍想手动编辑 `sources.json`，在 `api_site` 里加一项：

```json
"新源key": {
  "name": "源名称",
  "api": "https://example.com/api.php/provide/vod",
  "detail": "https://example.com"
}
```

| 字段 | 必填 | 说明 |
|------|------|------|
| `name` | 是 | 显示名称 |
| `api` | 是 | `provide/vod` 接口地址 |
| `detail` | 否 | 站点主页，用于报告中生成链接 |
| `disabled` | 否 | 设为 `true` 时跳过检测，报告中标记 🚫 |
| `adult` | 否 | 设为 `true` 时标记为成人内容源 |

命令行添加时可用 `--disabled` / `--adult` 直接写入这两个字段，无需手动编辑 JSON。

## 重复检测

源越加越多时容易出现同一个 `api` 重复登记。`dedupe.py` 用于检测和清理：

```bash
python dedupe.py           # 只检测，列出重复项
python dedupe.py --apply   # 去重并写回
```

重复判定规则：`api` 去掉首尾空白和末尾斜杠后完全相同即视为重复，每组只保留第一个出现的源。`check.py` 运行时也会提示是否存在重复，但不会自动修改。

## 历史清理

从 `sources.json` 删除源之后，`report.md` 的历史 JSON 里仍会残留该源的旧记录。`check.py` 每次运行会自动清理这些孤儿记录：

- 判定：历史记录中的 `key` 或 `api` 都不在当前 `sources.json` 中即为孤儿
- 兼容：旧数据若只有 `api` 没有 `key`，按 `api` 匹配（尾斜杠归一）仍可保留
- **安全阀**：当前存活源集合为空时（例如 `sources.json` 被误清空）直接跳过清理，绝不把历史删光
- 清理发生在统计之前，不影响成功率与趋势计算

关闭方式：`config.json` 设 `"prune_history": false`，或环境变量 `MOONTV_PRUNE_HISTORY=false`。

## 本地用法

```bash
# 检测（默认关键词）
python check.py

# 检测（指定关键词）
python check.py "独自等待"

# 根据检测结果生成健康版订阅
python generate.py

# 检测重复 api（只报告，不修改）
python dedupe.py

# 去重并写回 sources.json（每组保留第一个）
python dedupe.py --apply
```

执行顺序：先 `check.py` 生成报告，再 `generate.py` 生成健康版。

### 检测日志

`check.py` 会逐条实时打印每个源的检测结果（CI 日志中同样可见，无需等全部结束）：

```
⏳ 正在检测 25 个源（关键词: 独自等待，并发 10，超时 10000ms，重试 3 次）...

[ 1/25] ✅ 猫眼资源  延迟 1797ms · 返回 30 条 · 搜索 ✅
[ 2/25] ⚠️ 最大资源  延迟 1671ms · 返回 20 条 · 搜索 不匹配
[ 8/25] ⚠️ 茅台资源  延迟 3890ms · 返回 20 条 · 搜索 ❌
[22/25] ❌ 艾旦影视  健康检测失败（❌）
[ 3/25] 🚫 某禁用源  已禁用，跳过检测

────────────────────────────────────────────────────────────
📄 报告已生成: .../report.md
📊 统计: ✅ 17 | ⚠️ 7 | ❌/🚨 1
⏱️ 总耗时: 16.7s（并发 10）
```

行首图标含义：`✅` 健康且搜索命中 · `⚠️` 健康通过但搜索未命中/异常 · `❌` 健康检测失败 · `🚫` 已禁用。

序号按**完成顺序**递增，不是 `sources.json` 中的定义顺序（并发执行，先完成先打印）。

## 配置（可选）

检测参数无需改源码：可在仓库根目录建 `config.json`，或用同名环境变量 `MOONTV_*` 覆盖（环境变量优先级更高）。

```json
{
  "search_keyword": "独自等待",
  "timeout_ms": 10000,
  "concurrent_limit": 10,
  "max_retry": 3,
  "retry_delay_ms": 500,
  "max_days": 30,
  "warn_streak": 3,
  "global_timeout_s": 300,
  "min_items": 0,
  "max_latency_ms": 0,
  "require_search_pass": false,
  "prune_history": true
}
```

| 配置项 | 说明 |
|------|------|
| `search_keyword` | 搜索检测关键词（命令行参数优先级最高） |
| `timeout_ms` / `concurrent_limit` / `max_retry` / `retry_delay_ms` | 单请求超时、并发数、最大重试、重试间隔 |
| `max_days` / `warn_streak` | 历史保留天数、连续失败几天标 🚨 |
| `global_timeout_s` | 整轮检测全局超时，超时未完成的源记为失败，防止 Actions 卡死 |
| `min_items` | 返回条数下限（0=不启用），返回过少的源判为不健康 |
| `max_latency_ms` | 响应延迟上限（0=不启用），过慢的源判为不健康 |
| `require_search_pass` | 健康订阅是否要求搜索也命中 |
| `prune_history` | 是否自动清理历史中已删除源的孤儿记录（默认 `true`） |

环境变量示例：`MOONTV_TIMEOUT_MS=5000 MOONTV_REQUIRE_SEARCH_PASS=true python check.py`。

## 订阅使用

- 完整订阅（全部源）：直接使用 `sources.json`
- 健康订阅（只含检测通过的源）：使用 `dist/healthy.txt`（Base58）或 `dist/healthy.json`

```
https://raw.githubusercontent.com/dxs1256/MoonTV-api/main/sources.json
https://raw.githubusercontent.com/dxs1256/MoonTV-api/main/dist/healthy.txt
```

Base58 编码与 `bs58` 完全一致。

## 健康版说明

`healthy` 版本读取 `report.md` 中最近一次检测结果，只保留健康检测通过的源：

- 坏源自动从 `healthy.txt` 消失，恢复后下次检测通过会自动回来
- `sources.json` 始终保留全部源，不因检测失败被删除
- `report.md` 不存在时跳过健康版生成
- 新加入、尚未检测过的源不会进入健康版，直到下一次检测
- 默认只要健康检测通过即算通过；如需搜索也命中，在 `config.json` 设 `require_search_pass: true`（或用环境变量 `MOONTV_REQUIRE_SEARCH_PASS=true`），无需改源码
- 还可叠加质量门槛：`min_items`（返回条数下限）、`max_latency_ms`（响应延迟上限），未达标同样不进健康版
- `disabled: true` 的源不参与检测，也不会进入健康版

## 状态说明

| 状态 | 含义 |
|------|------|
| ✅ | 健康检测通过，搜索命中 |
| ⚠️ | 健康检测通过，但搜索无结果 / 不匹配 / 搜索接口异常 |
| ❌ | 健康检测失败 |
| 🚨 | 连续失败达到 `warn_streak` 天数（默认 3，可配置） |
| 🚫 | 已禁用（`disabled: true`），跳过检测 |
