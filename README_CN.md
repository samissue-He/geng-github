<div align="center">

<img src="docs/assets/geng-banner.png" alt="geng-github v1.0" width="100%">

<p>
  <a href="README.md">English</a> · <strong>简体中文</strong> · <a href="#系统架构总览">系统架构</a> · <a href="#脱敏实测基准empirical-benchmark">实测基准</a> · <a href="#快速开始">快速开始</a>
</p>

<p>
  <img src="https://img.shields.io/badge/version-v1.0-555555" alt="version v1.0">
  <img src="https://img.shields.io/badge/python-3.10+-2563EB" alt="python 3.10+">
  <img src="https://img.shields.io/badge/license-MIT-16A34A" alt="license MIT">
  <img src="https://img.shields.io/badge/runtime%20deps-0%20(stdlib)-0F172A" alt="零运行时依赖">
  <img src="https://img.shields.io/badge/Agent%20Skill-SKILL.md-0D9488" alt="Agent Skill">
</p>

</div>

`geng-github` 面向 2026 年 7 月 GitHub 接口限制后的开源仓库活动审计与零执行 Skill/MCP 静态安全扫描。工具基于 Python `>=3.10` 标准库构建，无任何第三方运行时依赖。每次审计输出 `<= 4096` 字节的精简 JSON、内置 **`EN / 中文`** 切换的离线 HTML 报告，以及可选中/英文高 DPI PNG 长图。

---

## 系统架构总览

![](docs/assets/architecture.png)

---

## 核心机制

2026 年 7 月起，GitHub 对非管理员关闭了 `GET /repos/{o}/{r}/stargazers` 与 GraphQL `repository.stargazers`，依赖遍历全量 Star 名单的审计方式随之失效。`geng-github` 在公开多源通道上执行逆向信号分离：

- **反栽赃净有机星数（`S_organic`）**：以每日新增 Star 较低 60% 分位段计算抗污染基线并切分波次，仅对高置信度异常波次（`P_anom >= 0.75`）执行扣减，并将波次不确定量计入 90% Wilson 置信区间上界。
- **严格结论分离**：`activity_assessment`（流量真实性）与 `installation_risk`（静态安全风险）保持两套独立输出，绝不合并为单一标量分数。
- **零执行静态安全**：仅将 `SKILL.md`、`mcp.json`、项目清单与源码作为不可变文本或 Python AST 解析，全程不执行、不导入、不安装也不启动目标代码。
- **跨窗口等距与分层采样**：在默认 `<= 30` 次 API 预算内（`--owner-access` 时为 `100`），跨抓取页等距采样最多 15 个主窗口账号，并叠加最早 Fork（最多 10 个）与 Watcher（最多 10 个）历史分层，通过默认 2 次别名批处理 GraphQL 查询补全最多 30 个账号画像（`15s` 超时；遇 `502`/超时自动省略贡献日历并按需拆分为 5 人子批，4xx/限流即时熔断，始终受预算上限约束；未水合空桩不计作 0）。
- **低覆盖率默认弃权（`Unclassified`）**：缺失、返回 `403` 或 `404` 的通道保持 `null`。当总星数 `< 30`、公开模式下采样账号 `< 8`、活跃信号族 `< 2` 或通道覆盖率 `< 60%` 时，输出 `Unclassified`。

---

## 与现有方案的定位差异

| 维度 | [StarScout](https://github.com/hehao98/StarScout)（离线研究） | 全量 Stargazer 爬虫 | `geng-github` |
|---|---|---|---|
| 数据源与基础设施 | 基于 BigQuery 扫描多 TB 级 GH Archive | 逐页拉取 `/stargazers` REST 或 GraphQL 列表 | 公开在线 API（单仓 `<= 30` 次调用，零第三方依赖） |
| 2026 年 7 月后非管理员可用性 | 依赖历史归档快照 | 非维护者接口受限或返回空集 | 基于公开日序列、事件、包注册表与 GraphQL 抽样运行 |
| 输出与反归因设计 | 疑似虚假星标标记与占比 | 原始尖峰规则或单一合分 | 净有机星数 `S_organic`（90% CI）、`A`–`E`/`U` 分级与 `ExternalBurstPossible` |
| Skill 与 MCP 静态安全 | 不在范围内 | 不在范围内 | 零执行静态扫描（`Pass`–`Block`），与活动评级严格分离 |
| Agent 集成方式 | 离线数据分析流程 | 临时脚本或网页查询 | 单次 CLI 调用输出 `<= 4096` 字节 JSON 及离线 HTML/PNG |

如果需要基于 BigQuery 与 GH Archive 开展跨越多年、覆盖全网生态的回顾性研究，[StarScout](https://github.com/hehao98/StarScout) 更为适用。如果需要在 2026 年 7 月 API 限制下对指定仓库执行实时审计，并在单次 CLI 调用中同时获取独立静态安全结论与定长 Agent 摘要，则适用 `geng-github`。

---

## 适用人群与典型场景

| 适用人群 | 典型工作流 | 核心输出 |
|---|---|---|
| **HR、技术招聘与面试官** | 面试前在仓库维度批量初筛简历中附带的公开开源项目。 | 剥离集中突发波次后的净有机星数基线（`S_organic`）与 3–5 个锚定 Commit SHA 的技术讨论问题（仅用于仓库背景核验与面试准备，绝不对候选人排名、给开发者打分或输出录用结论）。 |
| **AI Agent 用户与安全评审人员** | 安装第三方 Agent Skill 或 MCP 服务前执行零执行静态安全扫描。 | 独立的 `installation_risk` 分级（`Pass`–`Block`）及脱敏命中证据，覆盖 `SKILL.md`、`mcp.json`、安装钩子、AST 混淆与敏感信息外泄模式。 |
| **开源项目维护者** | 使用 `--owner-access` 执行维护者自查，隔离不可归因的外部突发流量（`ExternalBurstPossible`）。 | 精确波次窗口、保留的 `S_organic` 与 90% Wilson 置信区间，以及可分享的双语离线 HTML 或 Retina PNG 报告。 |
| **研发负责人与依赖选型评估者** | 引入候选库或 CLI 工具前，结合包注册表遥测（`npm`、`PyPI`、GitHub Releases）与工程互动耦合批量核验。 | 活动真实性评级（`A`–`E` 或 `U`）、下载断崖检测结果以及外部 Issue/PR/Fork 互动耦合指标。 |
| **资助评审委员会、生态研究者与分析师** | 在严格 API 预算（单仓 `<= 30` 次调用）下对一批仓库执行可复现的队列审计。 | 固定结构精简 JSON 摘要（`<= 4096` 字节），附带明确的 `channels.degraded` 与 `Unclassified` 弃权记录。 |

---

## 脱敏实测基准（Empirical Benchmark）

![](docs/assets/benchmark.png)

以下数据均采集自单一环境下的冷缓存实测（每次运行独立清空 SQLite 缓存、使用相同模型，全程不披露任何仓库名、用户名或星数）。实际耗时与消耗会随目标仓库规模、缓存命中状态及网络环境变化。

### 1. 冷启动成对 A/B 对比（裸 Agent vs. `geng-github` Skill）

对同一公开仓库从零完成活动真实性与静态安全完整审计：

| 指标 | 裸 Agent（无 Skill/CLI） | `geng-github` Skill（冷缓存） | 实测变化 |
|---|---:|---:|---:|
| 端到端耗时 | `170.0s`（命令执行 `35.9s`） | `46.0s`（CLI 执行 `22.8s`） | `-72.9%`（快 `3.70x`） |
| 总 Token（新输入 + 缓存读 + 输出） | `484,018` | `135,716` | `-72.0%`（省 `3.57x`） |
| 未命中缓存 Token（新输入 + 输出） | `100,767`（`83,226` + `17,541`） | `42,490`（`39,761` + `2,729`） | `-57.8%` |
| 输出 Token | `17,541` | `2,729` | `-84.4%` |
| LLM 轮次 / GitHub API / 网页搜索 | `8` / `25` / `3` | `4` / `16` / `0` | 轮次 `-50%`，API `-36.0%` |

该成对测试中，CLI 输出 `3,903` 字节精简 JSON（约 `1.0k` tokens），将 Agent 上下文开销约束在固定上限内。无固定 CLI 与 Skill 的裸 Agent 跨越 `8` 轮对话与 `3` 次网页检索，临时编写针对单一仓库的查询脚本。在多仓库批量审计中，调用单一确定性 CLI 可固定输出结构、评分规则与 API 预算，无需为每个目标仓库重新生成临时脚本。

### 2. 十二类原型冷缓存盲测（CLI）

每例独立空 SQLite 缓存、`api_calls_max = 30`，`12/12` 退出码 `0`、零 `stderr`，全部 JSON 严格 `<= 4096` 字节：

| 编号 | 仓库原型 | 评级 | `C` | 佐证族（`k`） | 耗时 (s) | API 调用 | JSON 字节数 | 静态安全 |
|---|---|---|---:|---:|---:|---:|---:|---|
| Case 1 | 有机发布 | **A** | `0.232` | `1` | `28.7` | `17` | `3,827` | Pass |
| Case 2 | 多信号族异常 | **D** | `0.634` | `3` | `18.6` | `13` | `4,085` | Pass |
| Case 3 | 双信号族异常 | **C** | `0.451` | `2` | `25.2` | `13` | `3,979` | Pass |
| Case 4 | 高活跃工具 | **A** | `0.174` | `1` | `34.1` | `13` | `4,030` | Pass |
| Case 5 | 精选索引 | **A** | `0.011` | `0` | `28.0` | `11` | `3,462` | Pass |
| Case 6 | 低样本弃权 | **U** | `0.000` | `0` | `8.2` | `12` | `3,396` | Pass |
| Case 7 | 病毒式规范/协议仓 | **A** | `0.149` | `2` | `24.0` | `11` | `3,485` | Pass |
| Case 8 | 活跃开发工具 | **A** | `0.074` | `1` | `45.6` | `13` | `3,847` | Pass |
| Case 9 | 大型智能体运行时 | **A** | `0.134` | `0` | `39.5` | `14` | `4,034` | Pass |
| Case 10 | 耦合缺口异常波峰 | **D** | `0.574` | `2` | `13.1` | `11` | `3,962` | Pass |
| Case 11 | 锁步共星异常尖峰 | **D** | `0.579` | `2` | `18.5` | `11` | `3,553` | Pass |
| Case 12 | 历史混合异常 | **C** | `0.436` | `2` | `18.5` | `13` | `3,919` | Pass |

12 例冷缓存运行全部退出码 `0`、零 `stderr`、静态安全 `12/12 Pass`；耗时 `8.2–45.6s`（中位数 `24.6s`），API 调用 `11–17 / 30` 次（均值 `12.7`），输出 JSON 为 `3,396–4,085` 字节（约 `0.9–1.1k` tokens，全部 `<= 4096` 字节）。启用精简 GraphQL 降级的 Case 7–12 未出现 `reverse_starred` 通道错误；非致命通道受限均记录于 `channels.degraded` 中，全部正常退出（退出码 `0`）。

部分异常评测样本取自公开的 [StarScout](https://github.com/hehao98/StarScout) 疑似虚假星标数据集。在这些实测样本上，`geng-github` 仅通过单仓 `11–17` 次在线 API 调用（无需对 GH Archive 执行 BigQuery 全量扫描）即与 StarScout 的异常标注保持一致。

---

## 四组信号族、豁免闸门与平滑发布阻尼

| 信号族 | 权重 | 检测指标 |
|---|---:|---|
| `temporal` | `0.30` | 较低 60% 分位 Median-MAD 尖峰、低 Fano 滴灌平台（`10–150`/日）、时间间隔变异系数与对数分箱熵、以提交时间为锚点的夜间偏斜 |
| `actor` | `0.30` | 仅计入 `>= 8` 个已水合账号（排除空桩）；Fork 规避比（单独上限 `0.25`）、14 天批量注册集中度、全局流行度稀缺加权共星 2-core 图（`w(r)` 剔除 `>= 10k` 超大仓，缺失流行度保持中性 `1.0`，归一化加权 Jaccard `>= 0.20` 或共享 `>= 4` 且 `>= 0.10`，迭代 2-core 剥离与内部密度缩放，锁步权重 `w_costar` 仅在 `s_costar > 0.65` 且 `cluster_size > 6` 时由 `0.40` 平滑升至 `0.55`）、注销账号占比、历史 Fork/Watcher 分层校验 |
| `package` | `0.20` | npm 单日骤降 `>80%` 且反弹 `>3x` 的断崖黑洞、周末倒挂、同行比值、历史版本锁定；PyPI `without_mirrors` `[0, +2]` 发版屏蔽与 29 天滚动 P10 剥离；GitHub Releases 下载比 |
| `coupling` | `0.20` | 外部 Issue 作者数、外部 PR 作者数、分叉 Fork 数对数赤字，以及 Watcher/Star 比例异常 |

**合取门限**：输出 `ElevatedAnomaly` 或 `HighAnomaly` 需至少 2 个活跃信号族同时达到 `0.45`；否则综合得分钳制在 `<= 0.49`。

**误报豁免闸门与平滑发布阻尼**：
1. **原型豁免闸门**：`awesome`、教程与课程类仓库豁免 `coupling`；超大仓库（`>= 25,000` 星）将尖峰 MAD 倍数由 `3.5` 提至 `6.0`。含 `SKILL.md`、`mcp.json`、`package.json`、`pyproject.toml`、`setup.py`、`Makefile` 或安装脚本的仓库不享受 `>85%` Markdown 豁免。
2. **外部传播催化剂闸门（三态通道探测）**：与 GitHub Release 或已核实外部帖子重合（`[-1天, +4天]`）且具备真实互动耦合的非滴灌尖峰波次，获得 `0.80`–`0.90` 豁免系数（`0.25 <= actor < 0.50` 时线性衰减，`actor >= 0.50` 时强制拒绝）。仅当存在未豁免尖峰且 `actor < 0.50` 时，CLI 并发查询 HN（非引号 URL/文本检索）、Reddit 与 Bluesky 公开接口（`2.5s` 超时、0 GitHub API 消耗），以明确三态（`ok`、附带降级源说明的 `empty`、`error`）区分无命中与接口受限。外部检索属可选增强，并非评定 A 级的必要条件。
3. **CI 与镜像下载闸门**：需同时满足自动化特征（`daily_commits * max(1, workflow_matrix_jobs) * 3`、高 `Q0.10` 底噪或高自相关）与生态合理性（`dependents_count > 0` 或 `median_daily / max(1, S_ref) <= 20`）。
4. **微结构门控平滑发布阻尼（`ψ_launch`）**：仅在单一信号族超限（`k_high == 1` 且仅为 `temporal`）、`actor` 与 `coupling` 活跃且时序微结构（`s_drip`、`s_iat`、`star_dispersion`）完整可观测时启用。阻尼系数随 `actor`、`coupling` 与可选 `package` 得分单调递减，且严格仅作用于宏观时序超额项 `(T - T_micro)`；微结构缺失或出现多信号族佐证（`k_high >= 2`）时自动关闭。

---

## 零执行静态安全扫描（`installation_risk`）

| 规则 ID | 类别 | 分值 | 高危 |
|---|---|---:|:---:|
| `SAFE-UNI-001` | 隐藏 Unicode 标签、双向控制符或零宽字符 | 25 | 否 |
| `SAFE-INJ-002` | 提示词注入与凭证路径诱导（`~/.ssh`、`~/.aws`、`.env`） | 30 | 否 |
| `SAFE-HOOK-003` | 生命周期钩子执行（`postinstall` `curl\|sh`、`powershell -enc`） | 40 | 是 |
| `SAFE-AST-004` | Python AST 或 JavaScript 载荷混淆 | 35 | 否 |
| `SAFE-EXFIL-005` | 敏感信息向未声明外部宿主外泄 | 50 | 是 |
| `SAFE-MCP-006` | 未锁定或不安全的 MCP 配置（`npx -y`、`shell: true`、`sudo`） | 20 | 否 |

所有命中片段均转义控制字符、脱敏令牌字面量并截断至 `<= 100` 字符。

---

## 评级标尺

### 活动真实性分级（6 档）

| 等级 | 名称 | 判定条件 |
|---|---|---|
| **A** | Natural Organic（自然有机） | `C < 0.30` |
| **B** | External Burst Possible（可能为外部突发） | 活跃有机基线上出现短期集中突发 |
| **C** | Mixed Signals（混合信号） | `0.30–0.49` 或 `< 2` 个活跃信号族 `>= 0.45` |
| **D** | Elevated Anomaly（显著异常） | `0.50–0.74` 且 `>= 2` 个活跃信号族 `>= 0.45` |
| **E** | High Anomaly（高度异常） | `>= 0.75` 且 `>= 2` 个活跃信号族 `>= 0.45` |
| **U** | Unclassified（样本不足弃权） | 数据不足、总星 `< 30` 或覆盖率 `< 60%` |

### 独立静态安全分级（4 档）

| 等级 | 条件 | 含义 |
|---|---|---|
| **Pass（通过）** | `0–14` | 未检出静态安全风险 |
| **Caution（留意）** | `15–39` | 存在轻微提示项 |
| **Review（复核）** | `40–69` 或扫描截断 | 建议人工核查相关文件 |
| **Block（阻断）** | `>= 70` 或命中高危规则 | 检出高危静态模式 |

---

## 输出格式与退出码

- **精简 JSON（`--json`）**：严格控制在 `<= 4096` UTF-8 字节内，超限时按序裁剪波次、`hr_verification_questions`、`rationale`/`executive_summary`、通道备注与次要指标，始终保留前 5 条脱敏安全发现与伦理声明。
- **双语离线 HTML（`--html`，`--lang en|zh`）**：内联 CSS 与矢量 SVG 图表，支持悬停十字准星提示、波次/净有机基线切换、SVG 导出及顶部 **`EN / 中文`** 切换，不加载任何外部脚本或 CDN。
- **高 DPI PNG（`--png`，`--png-scale 1..3`，`--lang en|zh`）**：以静态排版模式导出英文或简体中文 Retina 长图（`2x` 宽度 `>= 2400px`），调用本地无头 Chrome/Chromium、Playwright CLI 或 macOS `qlmanage` + `sips`。
- **退出码**：`0` 正常完成，`2` 参数、夹具或 PNG 光栅化失败，`3` 仓库不可达或 HTTP `404`，`4` 指定 `--fail-on-block` 且静态安全为 `Block`。

以下审计报告示例由合成夹具 [`tests/fixtures/e2e_viral_launch.json`](tests/fixtures/e2e_viral_launch.json) 离线渲染生成：

![](docs/assets/sample-audit-zh.svg)

---

## 快速开始

运行环境要求 Python `>=3.10`，零第三方运行时依赖（`pytest>=7.0` 仅用于开发测试）。

```bash
git clone https://github.com/samissue-He/geng-github.git
cd geng-github
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
```

使用内置合成夹具运行一次完全离线审计（输出精简 JSON、双语交互 HTML 与 2x 中文高清 PNG）：

```bash
geng-github audit synth-org/sample-skill \
  --fixture tests/fixtures/e2e_viral_launch.json \
  --lang zh \
  --json - \
  --html report.html \
  --png report_zh.png \
  --png-scale 2
```

运行在线审计（令牌按 `--token`、`GITHUB_TOKEN`、`GH_TOKEN`、`gh auth token` 顺序读取）：

```bash
# 1. 统一完整审计（默认）：真实性 + 静态安全 + Commit 核验问题 + HTML/PNG
geng-github audit synth-org/sample-skill --html out.html --png out.png

# 2. 指定中文默认页面并导出中文版高 DPI PNG 长图
geng-github audit synth-org/sample-skill --lang zh --html out.html --png out_zh.png --png-scale 2

# 3. 本地目录零执行静态安全扫描
geng-github audit synth-org/sample-skill --local-dir ./my-skill --json -

# 4. 维护者自查（窗口化分页拉取 /stargazers）
geng-github audit example-dev/demo-tool --owner-access --max-api-calls 100 --html owner.html --png owner.png

# 5. 传入已核实的外部社区帖子日期复核（复用热缓存，0 额外 GitHub API 消耗）
geng-github audit synth-org/sample-skill --catalyst 2026-12-13 --json -
```

安装内置 Agent Skill（`SKILL.md < 100` 行，单次 CLI 调用闭环）：

```bash
geng-github install-skill --target ~/.agents/skills/geng-github
```

---

## 测试、文档与贡献

```bash
PYTHONPATH=src python3 -m pytest -q
wc -l .agents/skills/geng-github/SKILL.md
```

全部测试使用合成夹具离线运行。数学与架构规范见 [docs/DESIGN.md](docs/DESIGN.md)，提交 Issue 或 Pull Request 前请查阅 [CONTRIBUTING.md](CONTRIBUTING.md)。

---

## 许可证与边界

采用 [MIT 许可证](LICENSE) 发布。所有统计信号仅衡量公开通道可观测的仓库活动与静态文件模式，不归因维护者意图、流量来源或个人能力，亦无法识别未在公开遥测或已扫描静态文件中留下痕迹的协同行为。
