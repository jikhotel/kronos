<div align="center">

  <h2><b>Kronos-WebUI 本地增强版</b></h2>

  <img src="https://img.shields.io/badge/version-1.17.1-blue" alt="v1.17.1">
  <img src="https://img.shields.io/badge/platform-macOS%20CPU-lightgrey" alt="platform">
  <img src="https://img.shields.io/badge/stocks-A%E8%82%A1%20%2B%20%E6%B8%AF%E8%82%A1-red" alt="A+HK">

</div>

## 🚀 v1.17.1 版本说明（2026-12-30）

**胜率回放权重寻优 + 调参复盘页面、列表排序与日期选择补全**

1. 自动选股三档（竞价 / 早盘 / 尾盘）改为胜率回放权重寻优：每次收盘或次日开盘验证后自动按 Top10/Top20 回放胜率调整六因子权重，目标函数含正则与权重上下限，防止过拟合。
2. 新增 `/auto-pick-tuning` 调参复盘页面：三档概览卡、当前权重对比表、每日胜率走势图、每日胜率明细表、每日参数调整记录表，并提供手动寻优按钮（`/api/auto-pick/optimize`）。
3. 推荐列表统一按预计 / 预测涨幅由高到低排序（自动选股单日与区间汇总、早盘选股）；所有股票列表页表头加排序按钮（`_table_sort.html`）。
4. `/morning-pick` 与 `/daily-pick` 新增日期选择，历史明细行可点击切换日期。
5. 自动选股候选池为空时退避重试并标记 `retryable`，scheduler 失败不锁定当天，避免任务永久空列表。

---

## 🚀 v1.17.0 版本说明（2026-12-22）

**自动选股判断规则可视化与在线可调、按时间段查看股票列表**

1. `/auto-pick` 表格「成功 / 未达」标记可点击弹窗：展示该股实际涨幅、判定依据、判定时规则快照与版本，不再只给一个结论。
2. 判断阈值从硬编码改为持久化配置（存 `cache/auto_picks.json` 的 `rules`）：弹窗内直接修改盘中最高 / 收盘 / 次日开盘阈值并保存，历史成功标记与成功率秒级重算，保留变更历史。
3. 新增 `GET/POST /api/auto-pick/rules` 与 `POST /api/auto-pick/reverify`，CLI 支持 `rules`、`rules set k=v`、`reverify`。
4. 股票列表支持时间段选择：当日 / 近3日 / 近7日 / 近30日 / 全部 / 自定义起止日期；新增「区间汇总」视图，按股票聚合重复入选次数、平均预测、平均实际与成功率，可展开逐日明细。
5. 修复个股分析页选中后自动分析卡死（改为「开始分析」按钮）、估值与资金流空值（腾讯字段口径校正 + 新浪历史兜底 + 磁盘缓存）。

---

## 🚀 v1.16.0 版本说明（2026-12-21）

**多时段自动选股 + 自进化、单股多维分析、9:26 早盘选股**

1. 新增 `/auto-pick`：竞价 9:27 / 早盘 10:00 / 尾盘 14:40 各选 30 支；收盘（盘中>5% 或 收盘>2%）与次日开盘（≥2%）验证，六因子权重按成功率自进化，三档独立。
2. 新增 `auto_pick.py` 与报告页：三档切换、成功率趋势、因子权重与进化历史，股票可点击弹行情；配套 `deploy/automations.json` 固化 5 个工作日定时任务。
3. 新增 `/stock-analysis` + `stock_analysis.py`：代码/名称/拼音模糊搜索，聚合基本面、实时盘口、短期资金面、板块资金及形态、研报摘要（带引用链接，不编造外资行研报）。
4. 新增 `/morning-pick` + `morning_pick.py`：9:26 预测收盘涨幅 Top10，硬性排除涨停/ST，轻量 K 线抓取 + 并发修复 scheduler 卡死。
5. 修复 `/daily-pick`：股票代码/名称可点击弹行情，推荐理由完整展示不再截断。
6. 全站端口统一 8091；代码内 scheduler + 页面「立即补做」双兜底保障定时任务。

---

## 🚀 v1.15.0 版本说明（2026-12-17）

**策略挖掘榜单 + 多分割点稳健性验证**

1. 新增 `/strategy-mine` 榜单页与 `/api/strategy-mine/data`：把策略挖掘成果按稳健等级 AAA（三分割点全过）/AA/A 分层排行，可筛选排序。
2. 新增 `quant/mine.py`：股票 × 策略类型 × 参数网格挖掘，样本内选参、样本外验证、稳健闸门；支持扩展网格与多种训练分割点。
3. 新增 `webui/strategy_mine_data.py`：只读聚合产物文件，不触发回测。
4. 四轮 campaign 累计 107 候选 / 72 唯一策略，最稳健为 002208 RSI(14,30,70)。
5. 云端部署端口保持 8091（覆盖后需重跑 `_swap.ps1`，见 CONTEXT §5.4）。

---

## 🚀 v1.14.0 版本说明（2026-12-04）

**手机验证码找回密码（白名单手机号 + WorkBuddy 云服务 OTP）**

1. 新增 `/forgot` 找回密码页及 `/api/forgot/send-code`、`/api/forgot/reset`：仅可重置内置 admin，手机号白名单校验，60 秒重发间隔、5 次校验上限、全程审计。
2. 新增 `webui/sms_otp.py`：复用 WorkBuddy 云服务 OTP（sendOtp/verifyOtp）下发验证码；未配置凭据时降级为服务端日志调试模式（禁止公网使用）。
3. 新增 `webui/templates/forgot.html`：复用全站主题，语义表单 + 无障碍状态区（modern-web-guidance，`legacy-scan` 0 问题）。
4. 新增 `tools/set_secret.py`：凭据加密写入（getpass 隐藏输入）；`tools/get_secret.py` 支持 `KRONOS_SECRETS_DIR`。
5. `auth.py` 公开路径放行 `/forgot`、`/api/forgot`（通用改动单独提交，PBKDF2 本机补丁不入库）。
6. 手机号与 OTP 凭据均由使用者自行写入加密库，代码只读取、不硬编码、不回显；明文不进 git。

---

## 🚀 v1.13.0 版本说明（2026-12-04）

**全站主题系统 + 通用导航条 SPA + ETF 资金动向 + 数学站点挂载**

1. 新增 `webui/templates/_theme.html`：深色/浅色/深夜蓝/护眼绿 4 套主题，localStorage 持久化，涨红跌绿始终固定。
2. 新增 `webui/templates/_navbar.html`：全站横向通用导航条 + SPA 无刷新切换，10 页统一，切页顶部固定不动。
3. 新增 ETF 资金动向页 `/etf-flow`（`get_etf_flow()` + `/api/etf/flow`）：65 只主流 ETF 净流向估算、分类资金分布、活跃度排行。
4. 只读挂载 `cn-math-taxonomy` 静态站点到 `/math/`（异常隔离，保留线上数据）。
5. 更新 `CONTEXT.md` 状态快照；本版本仅推送通用功能，本机专用补丁不入库。

---

## 🚀 v1.12.0 版本说明（2026-11-21）

**行情数据更新 + 项目导引体系 + 内核版本核验**

1. 全量刷新 154 只 A 股/港股日线 K 线至 11-20 收盘（东财限流期间用腾讯行情兜底重建选股快照与实时缓存，5423 只）。
2. 新增项目导引文件 `CONTEXT.md`（无上下文/换模型时的 single source of truth）与加密凭据库 `tools/get_secret.py`；明文密码/token 全部移出仓库。
3. `deploy_cloud.py` 支持从加密凭据库读取 WinRM 密码，云端部署进一步自动化。
4. 核验模型内核与上游 `shiyu-coder/Kronos` 最新稳定版（master `67b630e`）逐字节一致，无需更新。

---

## 🚀 v1.11.0 版本说明（2026-11-19）

**每日推荐：双时段策略 + 自动验证 + 滚动成功率**

1. `webui/daily_pick.py`（新增）：上午 10:00 依据开盘表现选 10 只（当日收盘价验证）、尾盘 14:35 选 10 只（次日开盘价验证），多因子打分，JSON 持久化，历史不丢。
2. 三级数据回退（东财实时 → 完整缓存 → 腾讯全市场批量报价），过滤开盘跳空异常；东财限流时推荐照常生成。
3. `webui/stock_data.py`：修复缓存污染 bug——仅当抓取 ≥2000 只才落缓存，避免限流时 600 只残缺结果覆盖完整快照。
4. `webui/app.py` + `home.html` + 新增 `daily_pick.html`：`/daily-pick` 页面与 4 个 API，首页加入口；后台线程定时生成/验证，页面加载自动补做。

---

## 🚀 v1.10.2 版本说明（2026-11-18）

**智能选股「更新实时数据」修复：提速、可见进度、失败不覆盖、部署不回退**

1. `webui/screener_gen.py`：双域名 push2 / push2his 兜底、短重试 + 递增退避、页间节流、整体 120s deadline；原先 56 页 × 6 次 × 35s 导致单次刷新 2~5 分钟，现在正常路径约 20~60 秒。
2. 数据不完整（<1000 只）或数据源不可用时 **2.5 秒快速失败并保留上一次成功的实时数据**，绝不写残缺快照；写文件改为 `OUT.tmp` + `os.replace` 原子替换。
3. `webui/app.py`：改用 `Popen` + stdout 泵线程，把 `progress: ...` 实时透传到 `/api/screener/status`；180s 超时主动终止；失败时把子进程错误原文回显给前端。
4. **运行时数据不再随发布包回退**：`webui/screener_data.json` 移出版本控制并加入 `.gitignore`，`deploy_cloud.ps1` 同步跳过该文件。
5. `screener.html`：刷新提示改「通常 1 分钟内」，状态轮询 4s → 2s。

---

## 🚀 v1.10.1 版本说明（2026-11-16）

**云端部署安全加固 + 全站页面版本标识对齐**

1. `deploy_cloud.ps1`：默认版本 `v1.10.1`；部署时跳过所有 `*.db` / WAL / SHM / `.bak` / `.secret_key` / `prediction_results` / `cache` / `*.log`，绝不覆盖线上账号库、密钥、量化策略库与预测历史；移除旧版强制覆盖 `quant.db` 的高危逻辑；代码更新后无论计划任务是否 Running 都真正重启进程。
2. 下载源改为 `codeload.github.com` 优先，每个候选写临时文件并校验 zip 中央目录，截断的归档不会被部署。
3. 已部署至 Windows 云端（`123.207.186.241`），本地与云端页面、分时/分钟 K 线 API 返回一致。

---

## 🚀 v1.10.0 版本说明（2026-11-16）

**全站股票可点击 → 当日走势弹窗（分时 + 分钟级 K 线 + 交易日切换）**

1. **覆盖范围**：`/predict`、`/quant`、`/screener`、`/dashboard`、`/lhb` 五个页面出现的**股票名称与代码**均可点击；共享组件 `_stock_modal.html` 自包含样式，同时兼容浅色预测页与深色看板页；纯代码文本的 `<td>` 由自动装饰兜底覆盖（带列上下文校验，不会误伤成交量/市值）
2. **弹窗能力**：
   - 实时行情（现价 / 涨跌幅 / 开高低 / 换手 / 量比 / 成交额 / 总市值）
   - 视图切换：**分时**（价格线 + 均价线 + 成交量柱 + 昨收基准）与 **1/5/15/30/60 分钟 K 线**（同花顺风格涨红跌绿实心蜡烛 + 成交量）
   - 底部**交易日按钮**：一次请求最近 5 个交易日分时，切换日期零延迟重绘
   - 「在 Kronos 预测」深链；预测页额外提供「✅ 选用该股」，点击后回填原搜索选择，不破坏既有流程
3. **数据层**（`webui/stock_data.py`，仍为零额外依赖）：
   - `get_intraday_days()`：腾讯 `day/query` 一次取 5 个交易日的分钟级分时，含累计量/额 → 准确均价线，按相邻交易日收盘回填每日昨收
   - `get_minute_kline()`：腾讯 `mkline` 真实 m1/m5/m15/m30/m60 K 线（自动切换可用 host）
   - mkline 覆盖不足的日期/周期自动回退为分时聚合，保证 5 天 × 6 视图全部有图；A 股 + 港股均支持
4. **新增 API**：`/api/intraday_days`（symbol, limit≤5）、`/api/minute_kline`（symbol, period, count）
5. **健壮性修正**：`_full_code()` 幂等并支持 5 位港股代码；弹窗引入渲染序号，避免快速切换日期/周期时旧请求覆盖新选择

## 🚀 v1.9.0 版本说明（2026-11-13）

**当日看板 + 龙虎榜子系统并入 Kronos（原 stock-platform 功能整体迁移，单一股票仓库）**

1. **当日看板（`/dashboard`）**：基金经理 + 操盘手视角的盘中全景
   - 大盘指数（腾讯财经，7 大指数实时涨跌幅）
   - 盘面宽度（上涨/下跌/平盘家数 + 涨跌幅分布直方图）
   - 行业板块排名（东财，涨跌/领涨股/换手率，可排序）
   - 资金动向（板块主力净流入榜 + 个股主力净流入 Top50）
   - 个股榜单 Top10（涨幅 / 跌幅 / 换手率 / 总市值）
2. **当日龙虎榜（`/lhb`）**：东财龙虎榜明细，含上榜原因与后 1/2/5/10 日表现；东财不可用时降级为「实时异动榜」
3. **个股弹窗（共享组件）**：任意代码可点击 → 腾讯实时行情 + 当日分时 SVG 迷你图；一键「在 Kronos 预测」深链至 `/predict`
4. **零额外依赖**：看板/龙虎榜数据层（`webui/stock_data.py`）仅用标准库直连腾讯 + 东财，无需 akshare；运行时行情缓存落 `webui/cache/`（已加入 .gitignore）
5. **新增 API**：`/api/indices` `/api/spot` `/api/fund_flow` `/api/sector_rank` `/api/sector_capital` `/api/dragon_tiger` `/api/quote` `/api/kline` `/api/intraday`
6. **健壮性**：东财接口偶发限流时设置分级重试与整体超时（全 A 快照 55s 上限 + 空页早停），避免看板挂起

> 说明：本版本起，所有股票相关功能统一收敛到 Kronos 仓库，原独立 stock-platform 不再维护。

## 🚀 v1.1 版本说明（2026-11-05）

1. **平台首页**（`/`）：K 线预测与量化交易双卡片入口，底部实时状态概览（模型加载 / 数据文件 / 策略数 / 实盘引擎）；原预测页移至 `/predict`，三页面导航闭环
2. **策略描述 / 交易逻辑**：策略管理支持为每个策略记录交易逻辑说明；5 类内置策略均附带完整逻辑介绍（信号规则、适用行情、参数含义），新建策略时自动填充、可编辑，策略列表新增「交易逻辑」列；旧库自动迁移并回填
3. **kronos半年策略示例**：基于 Kronos 半年展望（horizon=120、±5% 阈值）的策略与 10 只随机股票批量回测结果入库（策略库 #3 / 回测记录 #2–#11），4 笔触发交易全部盈利
4. **数据扩充**：新增 002669 / 300456 / 300607 / 600487 日线前复权数据，日线标的达 10 只

<details><summary><b>📦 v1.0 版本说明</b></summary>

## 📦 本地增强版 v1.0

Changes（基于清华开源 [shiyu-coder/Kronos](https://github.com/shiyu-coder/Kronos) MIT 协议）：

1. 调整k线图展示，支持缩放，区间选择，增加成交量
2. 调整历史数据，预测数据选择，支持预测功能
3. 增加选股器，连接腾讯获取实时数据
4. 增加分钟k线预测
5. 修复页面显示bug，选股下拉问题，数据修改

</details>

### 快速启动

```bash
bash start_webui.sh
# 浏览器访问 http://localhost:7070
```

功能特性：
- 同花顺风格 K 线（涨红跌绿、实心阴阳线、坐标轴右置），连续交易日无断档
- 滚轮平滑缩放 / 拖动平移 / 双击重置
- 下方参考指标切换：成交量 / 成交额 / 换手率（免重算重绘）
- 未来走势预测（forecast）与历史回测（backtest）双模式
- A股 + 港股模糊搜索（代码 / 拼音首字母）实时拉取数据并导入
- 默认模型 kronos-base，CPU 推理，全程本地运行

### 🤖 量化交易系统（`/quant`）

内置完整量化闭环：**策略管理 → 回测 → 实盘交易**，数据与策略全程本地存储（SQLite）。

**策略管理**
- 内置 5 类策略：双均线交叉 / MACD 金叉死叉 / RSI 超买超卖 / 布林带突破 / Kronos 预测驱动
- Kronos 预测策略直接调用本站已加载的 K 线基础模型产生交易信号
- 策略参数（JSON）、标的、初始资金、佣金、滑点、仓位比例均可配置，随时启停

**策略回测**
- 信号 T 收盘产生、T+1 开盘成交，严格无未来函数（已通过截断一致性检验）
- A 股规则：整百股、佣金双边最低 5 元、涨跌停
- 绩效指标：总/年化收益、最大回撤、夏普、胜率、盈亏比 vs 买入持有基准
- 回测图表：K 线 + 买卖点标记 + 净值曲线（数值索引轴，缩放顺滑），历史记录可回看

**实盘交易（模拟盘）**
- 后台引擎每 60 秒轮询 active 策略：拉取最新日 K 计算信号 → 实时行情价模拟成交
- A 股约束完整落地：T+1、整手、涨跌停拒单（创业板/科创板 ±20%）
- 账户 / 持仓 / 订单流水实时可视
- 预留 `BrokerBase` 实盘网关接口：实现券商通道（QMT/PTrade 等）即可切换真实交易，策略与信号层复用

```bash
bash start_webui.sh
# K线预测: http://localhost:7070
# 量化交易: http://localhost:7070/quant
```

---

<div align="center">
  <h2><b>Kronos: A Foundation Model for the Language of Financial Markets </b></h2>
</div>


<div align="center">

</a> 
<a href="https://huggingface.co/NeoQuasar"> 
<img src="https://img.shields.io/badge/🤗-Hugging_Face-yellow" alt="Hugging Face"> 
</a> 
<a href="https://shiyu-coder.github.io/Kronos-demo/"> <img src="https://img.shields.io/badge/🚀-Live_Demo-brightgreen" alt="Live Demo"> </a>
<a href="https://github.com/shiyu-coder/Kronos/graphs/commit-activity"> 
<img src="https://img.shields.io/github/last-commit/shiyu-coder/Kronos?color=blue" alt="Last Commit"> 
</a> 
<a href="https://github.com/shiyu-coder/Kronos/stargazers"> 
<img src="https://img.shields.io/github/stars/shiyu-coder/Kronos?color=lightblue" alt="GitHub Stars"> 
</a> 
<a href="https://github.com/shiyu-coder/Kronos/network/members"> 
<img src="https://img.shields.io/github/forks/shiyu-coder/Kronos?color=yellow" alt="GitHub Forks"> 
</a> 
<a href="./LICENSE"> 
<img src="https://img.shields.io/github/license/shiyu-coder/Kronos?color=green" alt="License"> 
</a>

</div>

<div align="center">
  <!-- Keep these links. Translations will automatically update with the README. -->
  <a href="https://zdoc.app/de/shiyu-coder/Kronos">Deutsch</a> | 
  <a href="https://zdoc.app/es/shiyu-coder/Kronos">Español</a> | 
  <a href="https://zdoc.app/fr/shiyu-coder/Kronos">Français</a> | 
  <a href="https://zdoc.app/ja/shiyu-coder/Kronos">日本語</a> | 
  <a href="https://zdoc.app/ko/shiyu-coder/Kronos">한국어</a> | 
  <a href="https://zdoc.app/pt/shiyu-coder/Kronos">Português</a> | 
  <a href="https://zdoc.app/ru/shiyu-coder/Kronos">Русский</a> | 
  <a href="https://zdoc.app/zh/shiyu-coder/Kronos">中文</a>
</div>

<p align="center">

<img src="./figures/logo.png" width="100">

</p>

> Kronos is the **first open-source foundation model** for financial candlesticks (K-lines), 
> trained on data from over **45 global exchanges**.


</div>

## 📰 News
*   🚩 **[2025.11.10]** Kronos has been accpeted by AAAI 2026.
*   🚩 **[2025.08.17]** We have released the scripts for fine-tuning! Check them out to adapt Kronos to your own tasks.
*   🚩 **[2025.08.02]** Our paper is now available on [arXiv](https://arxiv.org/abs/2508.02739)!

<p align="center">

## 📜 Introduction

**Kronos** is a family of decoder-only foundation models, pre-trained specifically for the "language" of financial markets—K-line sequences. Unlike general-purpose TSFMs, Kronos is designed to handle the unique, high-noise characteristics of financial data. It leverages a novel two-stage framework: 
1. A specialized tokenizer first quantizes continuous, multi-dimensional K-line data (OHLCV) into **hierarchical discrete tokens**. 
2. A large, autoregressive Transformer is then pre-trained on these tokens, enabling it to serve as a unified model for diverse quantitative tasks.

<p align="center">
    <img src="figures/overview.png" alt="" align="center" width="700px" />
</p>

## ✨ Live Demo 
We have set up a live demo to visualize Kronos's forecasting results. The webpage showcases a forecast for the **BTC/USDT** trading pair over the next 24 hours. 

**👉 [Access the Live Demo Here](https://shiyu-coder.github.io/Kronos-demo/)** 

## 📦 Model Zoo 
We release a family of pre-trained models with varying capacities to suit different computational and application needs. All models are readily accessible from the Hugging Face Hub.

| Model        | Tokenizer                                                                       | Context length | Params  | Open-source                                                               |
|--------------|---------------------------------------------------------------------------------| -------------- | ------ |---------------------------------------------------------------------------|
| Kronos-mini  | [Kronos-Tokenizer-2k](https://huggingface.co/NeoQuasar/Kronos-Tokenizer-2k)     | 2048           | 4.1M   | ✅ [NeoQuasar/Kronos-mini](https://huggingface.co/NeoQuasar/Kronos-mini)  |
| Kronos-small | [Kronos-Tokenizer-base](https://huggingface.co/NeoQuasar/Kronos-Tokenizer-base) | 512            | 24.7M  | ✅ [NeoQuasar/Kronos-small](https://huggingface.co/NeoQuasar/Kronos-small) |
| Kronos-base  | [Kronos-Tokenizer-base](https://huggingface.co/NeoQuasar/Kronos-Tokenizer-base) | 512            | 102.3M | ✅ [NeoQuasar/Kronos-base](https://huggingface.co/NeoQuasar/Kronos-base)   |
| Kronos-large | [Kronos-Tokenizer-base](https://huggingface.co/NeoQuasar/Kronos-Tokenizer-base) | 512            | 499.2M | ❌                                                                         |


## 🚀 Getting Started

### Installation

1. Install Python 3.10+, and then install the dependencies:

```shell
pip install -r requirements.txt
```

### 📈 Making Forecasts

Forecasting with Kronos is straightforward using the `KronosPredictor` class. It handles data preprocessing, normalization, prediction, and inverse normalization, allowing you to get from raw data to forecasts in just a few lines of code.

**Important Note**: The `max_context` for `Kronos-small` and `Kronos-base` is **512**. This is the maximum sequence length the model can process. For optimal performance, it is recommended that your input data length (i.e., `lookback`) does not exceed this limit. The `KronosPredictor` will automatically handle truncation for longer contexts.

Here is a step-by-step guide to making your first forecast.

#### 1. Load the Tokenizer and Model

First, load a pre-trained Kronos model and its corresponding tokenizer from the Hugging Face Hub.

```python
from model import Kronos, KronosTokenizer, KronosPredictor

# Load from Hugging Face Hub
tokenizer = KronosTokenizer.from_pretrained("NeoQuasar/Kronos-Tokenizer-base")
model = Kronos.from_pretrained("NeoQuasar/Kronos-small")
```

#### 2. Instantiate the Predictor

Create an instance of `KronosPredictor`, passing the model, tokenizer, and desired device.

```python
# Initialize the predictor
predictor = KronosPredictor(model, tokenizer, max_context=512)
```

#### 3. Prepare Input Data

The `predict` method requires three main inputs:
-   `df`: A pandas DataFrame containing the historical K-line data. It must include columns `['open', 'high', 'low', 'close']`. `volume` and `amount` are optional.
-   `x_timestamp`: A pandas Series of timestamps corresponding to the historical data in `df`.
-   `y_timestamp`: A pandas Series of timestamps for the future periods you want to predict.

```python
import pandas as pd

# Load your data
df = pd.read_csv("./data/XSHG_5min_600977.csv")
df['timestamps'] = pd.to_datetime(df['timestamps'])

# Define context window and prediction length
lookback = 400
pred_len = 120

# Prepare inputs for the predictor
x_df = df.loc[:lookback-1, ['open', 'high', 'low', 'close', 'volume', 'amount']]
x_timestamp = df.loc[:lookback-1, 'timestamps']
y_timestamp = df.loc[lookback:lookback+pred_len-1, 'timestamps']
```

#### 4. Generate Forecasts 

Call the `predict` method to generate forecasts. You can control the sampling process with parameters like `T`, `top_p`, and `sample_count` for probabilistic forecasting.

```python
# Generate predictions
pred_df = predictor.predict(
    df=x_df,
    x_timestamp=x_timestamp,
    y_timestamp=y_timestamp,
    pred_len=pred_len,
    T=1.0,          # Temperature for sampling
    top_p=0.9,      # Nucleus sampling probability
    sample_count=1  # Number of forecast paths to generate and average
)

print("Forecasted Data Head:")
print(pred_df.head())
```

The `predict` method returns a pandas DataFrame containing the forecasted values for `open`, `high`, `low`, `close`, `volume`, and `amount`, indexed by the `y_timestamp` you provided.

For efficient processing of multiple time series, Kronos provides a `predict_batch` method that enables parallel prediction on multiple datasets simultaneously. This is particularly useful when you need to forecast multiple assets or time periods at once.

```python
# Prepare multiple datasets for batch prediction
df_list = [df1, df2, df3]  # List of DataFrames
x_timestamp_list = [x_ts1, x_ts2, x_ts3]  # List of historical timestamps
y_timestamp_list = [y_ts1, y_ts2, y_ts3]  # List of future timestamps

# Generate batch predictions
pred_df_list = predictor.predict_batch(
    df_list=df_list,
    x_timestamp_list=x_timestamp_list,
    y_timestamp_list=y_timestamp_list,
    pred_len=pred_len,
    T=1.0,
    top_p=0.9,
    sample_count=1,
    verbose=True
)

# pred_df_list contains prediction results in the same order as input
for i, pred_df in enumerate(pred_df_list):
    print(f"Predictions for series {i}:")
    print(pred_df.head())
```

**Important Requirements for Batch Prediction:**
- All series must have the same historical length (lookback window)
- All series must have the same prediction length (`pred_len`)
- Each DataFrame must contain the required columns: `['open', 'high', 'low', 'close']`
- `volume` and `amount` columns are optional and will be filled with zeros if missing

The `predict_batch` method leverages GPU parallelism for efficient processing and automatically handles normalization and denormalization for each series independently.

#### 5. Example and Visualization

For a complete, runnable script that includes data loading, prediction, and plotting, please see [`examples/prediction_example.py`](examples/prediction_example.py).

Running this script will generate a plot comparing the ground truth data against the model's forecast, similar to the one shown below:

<p align="center">
    <img src="figures/prediction_example.png" alt="Forecast Example" align="center" width="600px" />
</p>

Additionally, we provide a script that makes predictions without Volume and Amount data, which can be found in [`examples/prediction_wo_vol_example.py`](examples/prediction_wo_vol_example.py).


## 🔧 Finetuning on Your Own Data (A-Share Market Example)

We provide a complete pipeline for finetuning Kronos on your own datasets. As an example, we demonstrate how to use [Qlib](https://github.com/microsoft/qlib) to prepare data from the Chinese A-share market and conduct a simple backtest.

> **Disclaimer:** This pipeline is intended as a demonstration to illustrate the finetuning process. It is a simplified example and not a production-ready quantitative trading system. A robust quantitative strategy requires more sophisticated techniques, such as portfolio optimization and risk factor neutralization, to achieve stable alpha.

The finetuning process is divided into four main steps:

1.  **Configuration**: Set up paths and hyperparameters.
2.  **Data Preparation**: Process and split your data using Qlib.
3.  **Model Finetuning**: Finetune the Tokenizer and the Predictor models.
4.  **Backtesting**: Evaluate the finetuned model's performance.

### Prerequisites

1.  First, ensure you have all dependencies from `requirements.txt` installed.
2.  This pipeline relies on `qlib`. Please install it:
    ```shell
      pip install pyqlib
    ```
3.  You will need to prepare your Qlib data. Follow the [official Qlib guide](https://github.com/microsoft/qlib) to download and set up your data locally. The example scripts assume you are using daily frequency data.

### Step 1: Configure Your Experiment

All settings for data, training, and model paths are centralized in `finetune/config.py`. Before running any scripts, please **modify the following paths** according to your environment:

*   `qlib_data_path`: Path to your local Qlib data directory.
*   `dataset_path`: Directory where the processed train/validation/test pickle files will be saved.
*   `save_path`: Base directory for saving model checkpoints.
*   `backtest_result_path`: Directory for saving backtesting results.
*   `pretrained_tokenizer_path` and `pretrained_predictor_path`: Paths to the pre-trained models you want to start from (can be local paths or Hugging Face model names).

You can also adjust other parameters like `instrument`, `train_time_range`, `epochs`, and `batch_size` to fit your specific task. If you don't use [Comet.ml](https://www.comet.com/), set `use_comet = False`.

### Step 2: Prepare the Dataset

Run the data preprocessing script. This script will load raw market data from your Qlib directory, process it, split it into training, validation, and test sets, and save them as pickle files.

```shell
python finetune/qlib_data_preprocess.py
```

After running, you will find `train_data.pkl`, `val_data.pkl`, and `test_data.pkl` in the directory specified by `dataset_path` in your config.

### Step 3: Run the Finetuning

The finetuning process consists of two stages: finetuning the tokenizer and then the predictor. Both training scripts are designed for multi-GPU training using `torchrun`.

#### 3.1 Finetune the Tokenizer

This step adjusts the tokenizer to the data distribution of your specific domain.

```shell
# Replace NUM_GPUS with the number of GPUs you want to use (e.g., 2)
torchrun --standalone --nproc_per_node=NUM_GPUS finetune/train_tokenizer.py
```

The best tokenizer checkpoint will be saved to the path configured in `config.py` (derived from `save_path` and `tokenizer_save_folder_name`).

#### 3.2 Finetune the Predictor

This step finetunes the main Kronos model for the forecasting task.

```shell
# Replace NUM_GPUS with the number of GPUs you want to use (e.g., 2)
torchrun --standalone --nproc_per_node=NUM_GPUS finetune/train_predictor.py
```

The best predictor checkpoint will be saved to the path configured in `config.py`.

### Step 4: Evaluate with Backtesting

Finally, run the backtesting script to evaluate your finetuned model. This script loads the models, performs inference on the test set, generates prediction signals (e.g., forecasted price change), and runs a simple top-K strategy backtest.

```shell
# Specify the GPU for inference
python finetune/qlib_test.py --device cuda:0
```

The script will output a detailed performance analysis in your console and generate a plot showing the cumulative return curves of your strategy against the benchmark, similar to the one below:

<p align="center">
    <img src="figures/backtest_result_example.png" alt="Backtest Example" align="center" width="700px" />
</p>

### 💡 From Demo to Production: Important Considerations

*   **Raw Signals vs. Pure Alpha**: The signals generated by the model in this demo are raw predictions. In a real-world quantitative workflow, these signals would typically be fed into a portfolio optimization model. This model would apply constraints to neutralize exposure to common risk factors (e.g., market beta, style factors like size and value), thereby isolating the **"pure alpha"** and improving the strategy's robustness.
*   **Data Handling**: The provided `QlibDataset` is an example. For different data sources or formats, you will need to adapt the data loading and preprocessing logic.
*   **Strategy and Backtesting Complexity**: The simple top-K strategy used here is a basic starting point. Production-level strategies often incorporate more complex logic for portfolio construction, dynamic position sizing, and risk management (e.g., stop-loss/take-profit rules). Furthermore, a high-fidelity backtest should meticulously model transaction costs, slippage, and market impact to provide a more accurate estimate of real-world performance.

> **📝 AI-Generated Comments**: Please note that many of the code comments within the `finetune/` directory were generated by an AI assistant (Gemini 2.5 Pro) for explanatory purposes. While they aim to be helpful, they may contain inaccuracies. We recommend treating the code itself as the definitive source of logic.

## 📖 Citation

If you use Kronos in your research, we would appreciate a citation to our [paper](https://arxiv.org/abs/2508.02739):

```
@misc{shi2025kronos,
      title={Kronos: A Foundation Model for the Language of Financial Markets}, 
      author={Yu Shi and Zongliang Fu and Shuo Chen and Bohan Zhao and Wei Xu and Changshui Zhang and Jian Li},
      year={2025},
      eprint={2508.02739},
      archivePrefix={arXiv},
      primaryClass={q-fin.ST},
      url={https://arxiv.org/abs/2508.02739}, 
}
```

## 📜 License 
This project is licensed under the [MIT License](./LICENSE).










