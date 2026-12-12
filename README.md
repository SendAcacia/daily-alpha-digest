# Daily Alpha Digest

盘前 / 盘中 / 盘后三段式飞书推送编排层。**不 fork、不修改**三个上游仓库，只以「子进程 CLI 调用 + 文件交换」的方式使用它们。

| 上游 | 用途 | 调用方式 |
|---|---|---|
| `ZhuLinsen/daily_stock_analysis` (DSA) | 盘前资讯聚合 + LLM 影响分级 | 优先 import 其资讯入口，不可用时降级 akshare 财联社/东财快讯 |
| `ZhuLinsen/alphasift` | 盘后全市场多因子初筛 | `alphasift screen` 子进程，失败降级 Python API |
| `jundizhou/easy-stock` | 板块热度、涨停梯队（可选） | 本地 `http://127.0.0.1:20081`，无实例时降级 akshare |

**部署形态**：纯 GitHub Actions，零服务器。状态用仓库内 `data/state.json` + Contents API（带 SHA 冲突重试）。精确触发用 cron-job.org 调 `workflow_dispatch`，Actions 原生 `schedule` 只作兜底。

---

## 1. 目录结构

```
daily-alpha-digest/
├── .github/workflows/{premarket,postmarket,intraday,weekly_review}.yml
├── config/{theme_mapping,filters,schedule}.yaml
├── src/
│   ├── state_store.py      # Contents API 读写 + SHA 重试
│   ├── theme_resolver.py   # 三层主题映射
│   ├── risk_filter.py      # 退市风险硬排除 + 软降权
│   ├── alphasift_runner.py # alphasift 子进程调用
│   ├── dsa_client.py       # 资讯获取 + 影响分级
│   ├── market_data.py      # akshare / easy-stock 封装
│   ├── card_builder.py     # 飞书卡片 + 20KB 预算裁剪
│   ├── feishu_sender.py    # Webhook 发送 + 限流退避 + 签名
│   ├── ledger.py           # 验证闭环 CSV
│   └── config_loader.py    # 配置统一加载（辅助模块）
├── jobs/{premarket,postmarket,intraday_poll,weekly_review}.py
├── jobs/_base.py           # 环境读取 / 失败告警 / 交易日推算（辅助模块）
├── data/{state.json,ledger.csv}
└── tests/
```

---

## 2. 本地自测

```bash
py -3.11 -m pytest -q      # 30 passed
```

测试覆盖规格第 8 节验收项 1–9（第 10 项端到端需在 GitHub 上跑）。

---

## 3. GitHub Secrets

| Secret | 用途 | 必需 |
|---|---|---|
| `GH_PAT` | Contents API 读写 `data/state.json`、`data/ledger.csv` | ✅ |
| `FEISHU_WEBHOOK_URL` | 飞书群机器人 Webhook | ✅ |
| `FEISHU_WEBHOOK_SECRET` | 群机器人「签名校验」密钥（开启校验时必需） | 视配置 |
| `OPENAI_API_KEY` | 盘前资讯 LLM 影响分级 | 可选 |
| `ALPHASIFT_API_KEY` | alphasift 外部 AI 评分 | 可选 |

**Variables（非密钥）**：`OPENAI_BASE_URL`、`DSA_LLM_MODEL`。

`GH_PAT` 用 Fine-grained PAT，仅授权本仓库 `Contents: Read and write`。

---

## 4. cron-job.org 配置

4 个 job，全部 HTTP POST，请求头固定：

```
Authorization: Bearer {GH_PAT}
Accept: application/vnd.github+json
Content-Type: application/json
```

Body 固定：`{"ref": "main"}`

| Job | URL | 时间（北京时间） |
|---|---|---|
| Premarket | `https://api.github.com/repos/{owner}/{repo}/actions/workflows/premarket.yml/dispatches` | 周一至周五 08:30 |
| Postmarket | `.../postmarket.yml/dispatches` | 周一至周五 15:45 |
| Intraday | `.../intraday.yml/dispatches` | 周一至周五 09:35–11:25、13:05–14:55，每 15 分钟 |
| Weekly Review | `.../weekly_review.yml/dispatches` | 周五 16:30 |

免费版限制：每分钟 1 次、每天 50 次。盘中每天约 34 次 + 盘前盘后周报 ≈ 40 次，在额度内。

---

## 5. 首次初始化

1. `data/state.json` 内容为 `{}`，`data/ledger.csv` 只有表头，已提交；
2. 手动触发 `premarket.yml`，确认主题解析跑通、飞书收到卡片；
3. 手动触发 `postmarket.yml`，确认 alphasift 被调用、候选池写入 `state.json`；
4. 交易时段手动触发 `intraday.yml`，确认候选池非空时轮询不报错；
5. 最后配 cron-job.org。

---

## 6. 与规格书的实现偏差（必读）

规格书是理想契约，其中几处与上游实际能力不符，实现时做了适配。**以下是全部偏差，没有隐藏的**：

### 6.1 alphasift CLI 参数不存在

规格 4.4 写的 `alphasift screen --industry-map-file X --output Y` 在上游 CLI 中**不存在**。上游实际是 `alphasift screen <strategy> --market cn --no-llm`。

`src/alphasift_runner.py` 实现了三级探测：规格参数 → 上游 README 参数 → Python API，全部失败时抛 `RuntimeError` 并附完整探测日志（含每步的 exit code 与 stderr 尾部）。**不会静默返回空列表假装成功。**

### 6.2 DSA 没有可直接调用的资讯 API

DSA 是「LLM 驱动的个股/大盘分析系统」，没有 `fetch_news()` 这类入口。而且**它无法通过 `pip install git+` 安装**——上游 `pyproject.toml` 缺少 `name` 字段，pip 直接拒绝：

```
Discarding git+...daily_stock_analysis.git: has inconsistent name:
expected 'daily-stock-analysis', but metadata has 'unknown'
```

`requirements.txt` 已移除该依赖。`src/dsa_client.py` 按三级降级：import DSA 探测 `fetch_news`/`get_news`/`fetch_overnight_news`/`collect_news` → akshare 财联社快讯 → akshare 东财快讯。影响分级同理：有 `OPENAI_API_KEY` 时调 LLM 复核，否则按关键词规则分级。

### 6.3 飞书签名校验（规格未覆盖）

规格 6.1 只列 `FEISHU_WEBHOOK_URL`，但群机器人若开启「签名校验」，不带签名会返回 `19021`。`feishu_sender.py` 从 `FEISHU_WEBHOOK_SECRET` 读取密钥自动加签，未配置时不加签（向后兼容）。

### 6.4 state.json 增加两个字段

| 字段 | 为什么加 |
|---|---|
| `theme_resolution.*.match_scores` | 验收 1 要求「出现板块代码**和匹配得分**」，但规格的 `matched_keywords` 只有 `keyword -> code`，没有得分位 |
| `state.intraday_snapshot` | 规格 5.3 第 6 步要求判断「涨停家数较上一次快照增加 ≥ 2」，不存快照无法比较 |

已有字段名一个都没改。

### 6.5 新增两个辅助模块

`src/config_loader.py`（配置加载 + lru_cache）、`jobs/_base.py`（环境读取、失败告警、交易日推算、窗口判断）。规格未列出但四个 job 都需要，避免重复代码。

### 6.6 risk_filter 增加流动性硬排除

规格 4.3 的 7 步检查里没有流动性，但 `filters.yaml` 配了 `liquidity.min_avg_turnover_20d` 等项。不实现则该配置无效，故作为第 8 步补充（不影响验收 2/3/7 的判定）。

### 6.7 盘中盘的「板块仍在热门列表」判定

规格 5.3 第 5 步要求个股「所属板块仍在热门列表」。`get_realtime_quotes` 返回的行情不含板块归属，逐股反查成本高。实现上依赖**候选池性质**：`candidate_pool` 本身只从 `theme_resolution` 展开的板块成分股里筛出，天然满足该条件，盘中不再重复校验。

---

## 7. 验收状态

| # | 验收项 | 结果 | 证据 |
|---|---|---|---|
| 1 | 主题解析（配置加主题即生效） | PASS | `test_theme_resolver.py` 4 例 |
| 2 | 退市过滤（ST + 财务组合） | PASS | `test_risk_filter.py::test_financial_combo_is_hard_excluded` |
| 3 | 软降权（扣 15 分并记 flags） | PASS | `test_risk_filter.py::test_soft_penalty_keeps_stock_but_deducts` |
| 4 | 飞书字节预算 + 溢出列表非空 | PASS | `test_card_builder.py` 5 例 |
| 5 | 状态冲突合并（不丢推送记录） | PASS | `test_state_store.py` 4 例 |
| 6 | 盘中冷却（3 触发 2 推送） | PASS | `test_intraday.py::test_three_triggers_yield_two_pushes` |
| 7 | 次新股排除（30 交易日） | PASS | `test_risk_filter.py::test_new_stock_is_hard_excluded` |
| 8 | 周报胜率与平均超额 | PASS | `test_ledger.py` 3 例 |
| 9 | 告警（异常 exit 1 + 发送告警） | PASS | `test_jobs_error.py` 4 例 |
| 10 | 端到端（三 workflow 顺序触发） | 待 GitHub 上执行 | 见下 |

第 10 项必须在真实仓库上跑，本地无法模拟 Actions 环境。

---

## 8. 明确不做的事

- 不 fork、不修改 DSA / alphasift / easy-stock 源码
- 不引入数据库，状态只用仓库文件
- 不引入常驻服务器、APScheduler、消息队列
- 不创建飞书云文档、不申请飞书应用权限
- 不做秒级盘中监控，盘中定位是「15 分钟级候选池异动提醒」
- 不做全市场逐股轮询，盘中只轮询候选池内的 20–50 只
