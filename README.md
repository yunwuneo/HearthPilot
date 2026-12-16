**简体中文** | [English](README.en.md)

# HearthPilot（标准 37.2.2 + 狂野双层融合扩展）

> [!IMPORTANT]
> **上游 Fork 来源声明**：本仓库 Fork 自 **[AmazingAmbudance/HearthPilot](https://github.com/AmazingAmbudance/HearthPilot)**。
>
> **开发状态说明**：本项目目前**仍在持续开发与快速迭代中**，狂野模式卡牌脚本、混合决策策略与模型权重会随着测试反馈不断更新完善。
>
> 上游原版作者已使用 `v6` 模型在《炉石传说》标准模式打上传说，开源了 FasterStone 离线高速模拟器、神经搜索、ExIt 训练评测栈及只读日志浮窗（[Bilibili 实战演示 BV1DnCiz2EYU](https://www.bilibili.com/video/BV1DnCiz2EYU/)）。本 Fork 在**完整保留原版 37.2.2 标准模式零回归**的前提下，新增了面向**狂野模式**的全量卡牌词典、跨空间向量对齐扩词表、高优先级狂野卡牌脚本、元数据降级层及「本地重训神经网络 + 云端大模型」三层融合决策架构。

> [!WARNING]
> **合规边界声明**：本仓库仅用于离线模拟、可复现决策研究以及通过《炉石传说》官方日志（`Power.log`）提供实时建议的**只读浮窗客户端**。**项目中不包含任何自动点击、键鼠输入执行、游戏进程内存读写或反作弊绕过层**。

<div align="center">

**面向《炉石传说》标准 37.2.2 与狂野模式的离线高速模拟、神经网络搜索与双层混合决策研究框架**

`.NET 10 FasterStone` · `PyTorch AutoStoneNet` · `HearthSim/hsdata` · `OpenAI-Compatible LLM` · `Read-Only Overlay`

[![.NET 10](https://img.shields.io/badge/.NET-10.0-512BD4?style=flat-square&logo=dotnet&logoColor=white)](./fasterstone/global.json)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](./requirements.txt)
[![Mode](https://img.shields.io/badge/Mode-Standard%2037.2.2%20%2B%20Wild-0EA5E9?style=flat-square)](#能力与兼容矩阵)
[![License](https://img.shields.io/badge/License-AGPL--3.0-10B981?style=flat-square)](./LICENSE)

[核心亮点](#核心亮点) · [浮窗展示](#浮窗展示) · [系统架构](#系统架构) · [快速开始](#快速开始) · [评测进展](#评测进展) · [能力与兼容矩阵](#能力与兼容矩阵) · [开发与训练](#开发与训练)

</div>

---

## 核心亮点

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>⚡ FasterStone 无损高速离线模拟器</strong><br/>
      继承自上游 <code>AmazingAmbudance/HearthPilot</code> 的 10 轮写时复制、惰性借用与分支缓存优化，Beam EV 与 Gumbel 搜索提速 6.65×–6.8×，并保持与原引擎零差异。
    </td>
    <td width="50%" valign="top">
      <strong>🧠 本地重训神经网络 + SimLabel 实战精调</strong><br/>
      保留上游 <code>r12a</code> 全部 11,084 张标准卡权重（零误差兼容），通过千卡锚点岭回归对齐扩展 14,982 狂野词表，并结合 2-ply ExIt 与 36,896 局公平推演精调路线裁判。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>📚 hsdata 全量卡牌库 + 元数据安全降级</strong><br/>
      直连开源 <code>HearthSim/hsdata</code> 构建 6,358 张狂野卡离线元数据覆盖层；已脚本化 18 张高热狂野卡（海盗战 / 弃牌术 / 残骸 DK 全 30/30 精确模拟），未脚本化卡牌安全退化而非错算为幽灵费。
    </td>
    <td width="50%" valign="top">
      <strong>🔀 两阶段流式三层融合 + 自动成本熔断</strong><br/>
      本地快推 30–300ms 抢先出招，仅在接近分歧（Tier 1）或触发缺失卡（Tier 2）时在 2–3 秒内异步融合云端大模型；斩杀、单线与极高/极低胜率局（Tier 0）自动跳过，内置 <code>CostGuard</code> 预算与收益熔断。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>🪟 跨平台只读实时建议浮窗</strong><br/>
      通过官方 <code>Power.log</code> 实时跟踪手牌、场面、奥秘、锻造与泰坦状态，支持 Windows（Tkinter）与 macOS（原生 PyObjC），同界面一键切换标准 37.2.2 与狂野融合配置。
    </td>
    <td width="50%" valign="top">
      <strong>🔍 缺卡热力图与可复现评测基线</strong><br/>
      内置 <code>wild/gap_heatmap.py</code> 只读扫描本地狂野日志（自动剔除模拟器 580 张 TODO 空壳桩卡并脱敏），用数据驱动下一批狂野卡牌脚本补齐优先级。
    </td>
  </tr>
</table>

---

## 浮窗展示

<table>
  <tr>
    <td width="50%" valign="top" align="center">
      <img src="./docs/screenshots/overlay-wild-fusion.png" alt="狂野混合融合浮窗示例" /><br/>
      <strong>狂野模式·两阶段策略融合</strong><br/>
      <sub>展示「不是海盗战-狂野融合」配置：本地快推 + 云端中文理由 + Top-3 候选 + CostGuard 费用统计（脱敏示例数据）</sub>
    </td>
    <td width="50%" valign="top" align="center">
      <img src="./docs/screenshots/overlay-standard.png" alt="标准 37.2.2 浮窗示例" /><br/>
      <strong>标准 37.2.2·原版高速本地模式</strong><br/>
      <sub>完整保留上游「克苏恩德-HearthPilot」等 3 套标准配置，纯本地毫秒级推荐与零退化胜率表现（示例数据）</sub>
    </td>
  </tr>
</table>

---

## 系统架构

```mermaid
flowchart LR
    LOG["官方 Power.log<br/>只读解析器"] --> UI["只读建议浮窗<br/>Tkinter / PyObjC"]
    UI <-->|"JSONL 流式协议<br/>Phase 1 快推 / Phase 2 融合"| BR["Wild Hybrid Bridge<br/>三层自适应门控 + CostGuard"]
    BR <-->|"离线 JSON 决策"| W[".NET 10 FasterStone 引擎<br/>标准 37.2.2 + 18 张狂野脚本 + 元数据降级"]
    W <-->|"二进制 TCP"| G["PyTorch 推理服务<br/>AutoStoneNet BF16 + CUDA Graph"]
    HS["HearthSim/hsdata<br/>全量卡牌文本与元数据"] --> EMB["跨空间对齐向量 + 扩词表<br/>11,084 -> 14,982"]
    EMB --> CKPT["Stage 2B-sharp 检查点"]
    CKPT --> G
    HS --> BR
    BR -.->|"仅 Tier 1/2 触发<br/>2–3s 异步融合"| LLM["OpenAI-Compatible 云端 LLM<br/>fast 实时 / slow 离线编译"]
```

完整架构设计、协议字段与合规边界说明见 [ARCHITECTURE.md](./ARCHITECTURE.md)。

---

## 快速开始

### 1. 环境准备

安装 **.NET 10 SDK（≥ 10.0.402）**、**Python 3.10+** 与 **Node.js**（协议冒烟测试），从仓库根目录执行：

```sh
python -m pip install -r requirements.txt
dotnet build exp/Experiment.csproj -c Release
```

### 2. 下载上游基础模型检查点

从上游仓库 [AmazingAmbudance/HearthPilot Releases](https://github.com/AmazingAmbudance/HearthPilot/releases) 下载基础检查点及 `SHA256SUMS.txt`，校验 SHA-256 后放入 `checkpoints/`：

| 资源 | 放置路径 | 用途 |
| --- | --- | --- |
| `hearthpilot-r12a-eotv3-mild-18k.pt` | `checkpoints/` | 上游标准 37.2.2 主推荐检查点（同时是狂野扩词表的基底） |
| `hearthpilot-r12-eotv3-18k.pt` | `checkpoints/` | 上游 mask v3 参考检查点 |
| `hearthpilot-v6-3722-baseline.pt` | `checkpoints/` | 冻结的 37.2.2 评测基线 |
| `card_text_emb_256.json` | `exp/runs/v82-assets/` | 可选标准卡牌文本向量（供行为克隆与狂野跨空间锚点对齐） |

### 3. 启动只读建议浮窗

```sh
python client/overlay.py
```

> [!NOTE]
> - 浮窗默认读取 [client/config.example.json](./client/config.example.json)，如需自定义可复制为 `client/config.json`（已 gitignore）。日志配置、快捷键与客户端协议详见 [client/README.md](./client/README.md)。
> - **使用狂野融合配置（`不是海盗战-狂野融合`）前**，请先按 [`.env.example`](./.env.example) 在仓库根目录创建 `.env` 填入兼容 OpenAI 的模型配置（实时推荐快模型 + 离线编译模型 + 向量模型），并按下方折叠的「开发与训练」区块中的狂野管线步骤生成本地 `data/wild_cache/wild-metadata-overlay.json` 与狂野检查点。不配置云端 Key 时，桥接器也会自动降级为纯本地模拟搜索。

---

## 评测进展

### 上游标准 37.2.2 基线评测（来自 `AmazingAmbudance/HearthPilot`）

| 对比 | 评测范围 | 胜率 |
| --- | --- | --- |
| **v5 vs 原始 GoldenPilot**（SoloStone 启发式，无神经网络） | 37.0.2 补丁，1,000 局配对对局（5 套标准主测牌组对 51 套牌组池） | **57.39%** vs **51.06%**（净提升 **+6.33 pp**） |
| **v6 vs v5**（`v6` 神经搜索对 `v5 medium`） | 全部 51 套标准牌组，2,040 局配对对局（每套 40 局交换先后手） | **61.67%**（`1,258/2,040`），先手 **67.75%** / 后手 **55.59%**；蛋战专项 **81.25%**（`325/400`） |
| **r12a vs 冻结 v6-3722** | 37.2.2 补丁，克苏恩德对 51 套标准牌组池（400 局，`λ=0.002`） | **60.25%**（`241/400`），先手 **64.50%** / 后手 **56.00%**；`r12` 参考检查点 **58.00%** |

### 本 Fork 狂野重训与防遗忘盲测（全未见种子 `>= 7,900,000`）

所有狂野权重均基于 `hearthpilot-r12a-eotv3-mild-18k.pt` 无损扩词表得到（`Stage 0-v2` 跨空间对齐验证余弦相似度由 `-0.0224` 提升至 **`0.8816`**，标准 11,084 张卡权重差严格为 `0.0`）：

| 评测维度 | 对比组（种子区间 / 局数） | 结果与统计检验 | 说明 |
| --- | --- | --- | --- |
| **狂野海盗战内战（主指标）** | `Stage 2A` vs `Stage 0-v2`（`7900000..7900199`，400 局） | **53.75%**（`215/400`，配对 `37:141:22`） | ExIt + 2-ply `neural_reply` 联合微调，预热全部狂野卡与 6 个合成附魔 |
| **狂野海盗战内战（最终版）** | **`Stage 2B-sharp`** vs `Stage 0-v2`（`7900000..7900199`，400 局） | **55.25%**（`221/400`，配对 `40:141:19`，双侧精确 $p=0.0086$） | 冻结主干仅用 36,896 局公平推演（`tau=0.05`）精调路线裁判；先手 **60.5%** / 后手 **50.0%**，单步均值 `245ms` |
| **狂野跨卡组对决（含弃牌术/残骸DK）** | `Stage 2B-sharp` vs `Stage 0-v2`（`7920000..7920099`，200 局） | **77.50%**（`155/200`，与 `Stage 0-v2` 同池基准 `77.50%` 持平） | 单步决策更快（`251ms` vs `269ms`），零报错，跨对局无退化 |
| **标准模式老本行防遗忘** | `Stage 2B-sharp` vs 原版 `r12a`（`7950000..7950099`，200 局克苏恩德对称内战） | **50.50%**（`101 胜 1 平 98 负`，配对 `12:77:11`） | 严格未见种子上与原版标准冠军完全持平，**标准模式零遗忘** |
| **真实 `Power.log` 实盘流式融合** | `Stage 2B-sharp` + `gpt-4.1-mini`（本地 RTX 2070 + 云端 API） | 本地快推 **`28–284ms`** · 融合完成 **`1.66–3.24s`** | 单次云端调用约 **`$0.00022`**，触发 `CostGuard` 预算或收益熔断时自动无缝回退本地 |

---

## 能力与兼容矩阵

| 模块 / 能力 | 支持状态 | 说明与已知限制 |
| --- | --- | --- |
| **标准 37.2.2 离线模拟、搜索与训练** | 完整支持（零回归） | 52 套标准牌组、古神/克苏恩机制、Beam EV / Gumbel / EV Rerank 均保持与上游一致 |
| **狂野精确脚本化牌组** | 已完成 3 套 30/30（18 张狂野核心卡） | 完整覆盖「不是海盗战」「狂野弃牌术」「残骸 DK」及 3 张核心重印 ID（`CORE_CS3_008` / `CORE_REV_332` / `RLK_744`） |
| **其余狂野全量卡牌（6,358 张）** | 元数据降级 + Tier 2 云端修正 | 依赖 `HearthSim/hsdata` 还原身材、费用、种族、关键字；未脚本化战吼/亡语由 `MetadataOnly` 标记触发云端 LLM 基于官方合法动作集裁决 |
| **狂野离线战略计划（`TwoLayer`）** | 仅作云端 Prompt 辅助（C# 默认关闭） | 实测 `two_layer=1` 因 C# 规则硬编码标准卡 ID 会略微拉低本地胜率，当前默认 `two_layer=0`，仅向云端融合层提供中文战略摘要 |
| **实时建议浮窗** | Windows（Tkinter） / macOS（PyObjC） | 只读解析 `Power.log`；严格不含点击或输入执行层 |
| **实盘未知卡与特殊机制** | 部分覆盖 | 支持 40 张雷纳索尔、ETC 乐队、锻造、泰坦与基本皮肤技能区分（已拦截 18 张巴库/图哈特升级皮肤技能防误降级）；复杂多步随机衍生仍在迭代补齐 |

---

## 开发与训练

<details>
<summary><strong>1. 构建与全套回归验证命令</strong></summary>

从仓库根目录运行以下全部验证基线：

```sh
dotnet build exp/Experiment.csproj -c Release
dotnet build fasterstone/tests/engine-proof/EngineProof.csproj -c Release
dotnet run --project fasterstone/tests/engine-proof/EngineProof.csproj -c Release --no-build -- --b13-tag-isolation-only
dotnet exp/bin/Release/net10.0/Experiment.dll advisor-live-smoke
dotnet exp/bin/Release/net10.0/Experiment.dll wild-cards-verify
dotnet exp/bin/Release/net10.0/Experiment.dll wild-advisor-smoke
dotnet exp/bin/Release/net10.0/Experiment.dll mulligan-sampling-verify
dotnet exp/bin/Release/net10.0/Experiment.dll autostone-beam-ev-verify
node exp/tests/autostone-protocol-smoke.cjs dotnet exp/bin/Release/net10.0/Experiment.dll --offline-json
python -m pytest wild/tests/ exp/test_train_autostone.py
python -m unittest discover -s client/tests -v
```

`EngineProof` 仅需仓库自带文件即可验证内部标签隔离；`exp/` 默认引用随仓库提供的 `fasterstone/`，亦可通过 `-p:FasterStone=/path/to/fasterstone` 覆盖。

</details>

<details>
<summary><strong>2. 狂野数据准备、扩词表与本地重训管线</strong></summary>

1. 克隆开源卡牌数据库 `HearthSim/hsdata` 并构建本地元数据覆盖层：

```sh
git clone --depth 1 https://github.com/HearthSim/hsdata.git data/hsdata
python -m wild.hsdata_catalog build-index --hsdata data/hsdata --out data/wild_cache/hsdata_index.json
python -m wild.hsdata_catalog export-overlay --index data/wild_cache/hsdata_index.json --out data/wild_cache/wild-metadata-overlay.json
```

2. 跨空间对齐卡牌向量并无损扩展标准检查点词表（需在 `.env` 配置 Embedding API）：

```sh
python -m wild.wild_embeddings embed-missing --index data/wild_cache/hsdata_index.json --base-emb exp/runs/v82-assets/card_text_emb_256.json --out data/wild_cache/wild_text_emb_256.json
python -m wild.wild_embeddings expand-ckpt --init checkpoints/hearthpilot-r12a-eotv3-mild-18k.pt --wild-emb data/wild_cache/wild_text_emb_256.json --out checkpoints/hearthpilot-wild-stage0-v2.pt
```

3. 离线编译卡组战略笔记（可选，单套牌仅调用 1 次离线大模型）与扫描本地狂野日志缺卡热力图：

```sh
python -m wild.deck_plan_compiler --deck-name "不是海盗战" --deck-code "AAEBAYwWBvsPkbwCwLkD69YHstgHq+AHDOmwA6S2A6+gBL7iBLqlBvyoBq3FBqbgB6fgB6jgB6ngB/vgBwAA"
python -m wild.gap_heatmap --logs-dir /path/to/Hearthstone/Logs --wild-only --top 30
```

4. 狂野自博弈（带 `sibling_log=first sibling_teacher=neural_reply`）、ExIt 联合训练与 SimLabel 公平推演 `delta-ft` 精调：

```sh
# 启动推理服务
python exp/autostone_gpu_server.py --port 8765 --device cuda --bf16 --ckpt0 checkpoints/hearthpilot-wild-stage0-v2.pt --ckpt1 checkpoints/hearthpilot-wild-stage0-v2.pt

# 采集狂野自博弈分片（示例）
dotnet exp/bin/Release/net10.0/Experiment.dll autostone-rollout format=wild wild_overlay=data/wild_cache/wild-metadata-overlay.json decks=exp/wild-decks-close.json primary_deck=不是海盗战 first=7200000 seeds=40 group_k=1 workers=8 model=gpu:127.0.0.1:8765/0 opp_model=self search_mode=gumbel eot_eval=delta q_norm=minmax rollout_k=16 gumbel_m=8 sibling_log=first sibling_teacher=neural_reply out=data/wild_rollouts/sample.jsonl

# Stage 2A ExIt + Delta-V 联合微调，随后可用 autostone-srb-sample / rollout / to-delta + train_autostone.py delta-ft --freeze-trunk --delta-teacher v5_rollout --delta-teacher-tau 0.05 精调路线裁判
python exp/train_autostone.py exit --init checkpoints/hearthpilot-wild-stage0-v2.pt --anchor checkpoints/hearthpilot-wild-stage0-v2.pt --offline-dirs data/wild_rollouts --out data/wild_train/stage2a --eot-eval delta --q-norm minmax --mask-eot-dead-features --eot-mask-version 3 --delta-w-adv 1.5 --delta-teacher blend_q_neural_reply --lr 3e-5 --update-epochs 3 --bf16 --device cuda
```

</details>

<details>
<summary><strong>3. 标准模式自博弈与配对评测（上游兼容）</strong></summary>

```sh
# 终端 1：启动推理服务（CPU 或 Apple Silicon MPS 省略 --bf16 与 --fast-sampling）
python exp/autostone_gpu_server.py --port 8765 --device cuda --bf16 --fast-sampling --ckpt0 checkpoints/hearthpilot-r12a-eotv3-mild-18k.pt --ckpt1 checkpoints/hearthpilot-v6-3722-baseline.pt

# 终端 2：配对种子自博弈与一轮 ExIt
dotnet exp/bin/Release/net10.0/Experiment.dll autostone-rollout model=gpu:127.0.0.1:8765/0 opp_model=self decks=exp/standard-decks-v3722.json first=6900000 seeds=8 workers=2 group_k=4 rollout_k=16 search_mode=gumbel out=data/rollouts/selfplay.jsonl
python exp/train_autostone.py exit --init checkpoints/hearthpilot-r12a-eotv3-mild-18k.pt --offline-dirs data/rollouts --out data/exit-v3 --device cuda --bf16 --iterations 1 --mask-eot-dead-features --eot-mask-version 3

# 配对评测（200 种子 = 400 局交换先后手）
dotnet exp/bin/Release/net10.0/Experiment.dll autostone-duel model=gpu:127.0.0.1:8765/0 opp_model=gpu:127.0.0.1:8765/1 decks=exp/standard-decks-v3722.json first=6800000 seeds=200 workers=4 search_mode=beam_ev lethal_ms=0 out=data/paired.jsonl
python exp/eval_autostone.py --analyze-only data/paired.jsonl
```

</details>

---

## 目录结构

| 路径 | 内容 |
| --- | --- |
| `fasterstone/` | 离线高速模拟器、搜索依赖、卡牌事实与引擎隔离验证 |
| `exp/` | .NET 10 搜索与离线 JSON 决策服务端、`WildCardScripts.cs` / `WildMetadataRegistry.cs`、PyTorch 推理与训练脚本、标准与狂野牌组库 |
| `wild/` | 狂野混合决策层：`hsdata` 索引器、跨空间向量对齐、三层流式桥接、离线战略编译器、成本熔断器、缺卡热力图与单测 |
| `client/` | 官方 `Power.log` 只读解析器、跨平台实时建议浮窗与客户端单测 |
| `docs/` | 架构文档、研究记录、评测报告与浮窗截图 |
| `tests/r11-speed-client/` | 二进制推理客户端协议夹具 |

---

## 免责声明、上游致谢与许可证

本项目用于本地模拟、可复现研究和获授权数据的分析。上游原版作者已用 `v6` 打上传说。离线模拟器、神经搜索、训练与评测框架，以及使用官方日志的只读建议浮窗均已开源，**项目中不包含最终输入执行与点击操作层**。请遵守游戏规则和平台条款。Hearthstone 与 Blizzard 商标归各自权利人所有。本项目独立于 Blizzard Entertainment。

- **上游 Fork 来源**：[AmazingAmbudance/HearthPilot](https://github.com/AmazingAmbudance/HearthPilot)（标准 37.2.2 FasterStone 优化、AutoStoneNet 神经搜索、ExIt 框架与只读浮窗原版项目）
- **引擎与卡牌数据致谢**：[KeyStarr/SoloStone](https://github.com/KeyStarr/SoloStone)、[HearthSim/SabberStone](https://github.com/HearthSim/SabberStone)（AGPL-3.0）、[HearthSim/HearthDb](https://github.com/HearthSim/HearthDb) 与 [HearthSim/hsdata](https://github.com/HearthSim/hsdata)
- 详细版权与许可证条款参见 [NOTICE](./NOTICE) 和 [LICENSE](./LICENSE)。

## 友情链接

- [LINUX DO](https://linux.do/) — 新的理想型社区，真诚、友善、团结、专业的技术交流社区。
