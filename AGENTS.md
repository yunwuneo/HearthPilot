# HearthPilot 项目协作与开发规范（AGENTS.md）

本文档定义了 HearthPilot 项目的 AI 协作分工、子代理调度规则、标准开发工作流、技术栈基线以及 `README.md` 撰写规范。规则基于项目采用的开发规范并结合 HearthPilot 实际技术栈整理。

---

## 1. 角色分工与模型路由表

| 角色 | 适用任务范围 | 指定 Provider / Model / 参数 | 降级策略 |
|---|---|---|---|
| **指挥官（Coordinator）** | 需求对齐、任务拆解、进度统筹、汇总验收、最终决策 | 主会话模型 | — |
| **代码审查 / 架构评审子代理** | 架构方案评审、关键技术选型把关（含模拟器/神经搜索/LLM 混合决策边界、跨进程 JSON 协议设计）、阶段代码 Review、安全性与合规边界检查 | **Google Antigravity** / `gemini-4-neon` (`thought_level: "extra"`) | 当 Gemini 4 Neon 不可用时，降级至 **Google Antigravity** / `gemini-4-hydrogen` (`thought_level: "high"`) |
| **UI/UX 设计子代理** | 全部 UI/UX 视觉设计、浮窗布局规范、交互动效、组件设计与界面走查（`client/` Tkinter / macOS 原生浮窗或后续界面） | **Google Antigravity** / `claude-opus-5-5` (`thought_level: "high"`) | 当 Claude Opus 5.5 不可用时，降级至 **Google Antigravity** / `gemini-4-neon` (`thought_level: "xhigh"`) |
| **测试与排错子代理** | 单元/集成测试编写与执行（`pytest`、`unittest`、`.NET` 引擎与冒烟验证、`node` 协议测试）、构建排错、运行时 Bug 定位与修复验证 | **Google Antigravity** / `gemini-4-hydrogen` (`thought_level: "high"`) | 若目标环境无 `gemini-4-hydrogen`，须先向用户确认替代模型后再派发，不得静默切换 |
| **简单检索与总结子代理** | 文档/依赖/API 资料检索、目录巡检、日志与卡牌数据梳理、信息整理与摘要 | **Google Antigravity** / `gemini-4-hydrogen` (`thought_level: "high"`) | — |
| **实现子代理（Implementation）** | 脚手架搭建、Python 模块（客户端 `Power.log` 解析、建议浮窗、LLM 编排/知识接入、PyTorch 推理与训练脚本）及 .NET 10 / C# 模块（`exp/` 搜索与决策服务、`fasterstone/` 模拟器扩展）编码 | **Google Antigravity** / `gemini-4-hydrogen` (`thought_level: "high"`) | — |

### 1.1 运行时参数映射与能力探测

指挥官在**每个新会话首次派发子代理前**，必须先调用 `orchestrator_capabilities` 核实当前可用 Provider 实例与参数枚举：

- **Google Antigravity**（`driverKind: "antigravity"`，通常 `providerInstanceId: "antigravity"`）：
  - `gemini-4-neon`：`thought_level` 实际支持枚举为 `low | medium | high | xhigh`；规则表中的 `thought_level: "extra"` 映射到最高档 **`thought_level: "xhigh"`**。
  - `claude-opus-5-5`：`thought_level: "high"`。
  - `gemini-4-hydrogen`：`thought_level: "high"`。

### 1.2 降级与模型不可用处理原则

1. 仅在明确定义降级策略的角色上，允许按表执行对应降级，并在向用户汇报进度时注明已触发降级及原因。
2. **严禁静默切换**：
   - **测试与排错子代理**在目标环境缺少 `gemini-4-hydrogen` 时，必须暂停派发并向用户确认替代模型。
   - 其余未配置降级策略的角色（**简单检索与总结**、**实现子代理**）若指定 Provider/模型不可用，同样不得擅自替换，须立即向用户说明并等待确认。

---

## 2. 指挥官（Coordinator）职责与调度规则

1. **只做统筹与把关，不越俎代庖**：
   - 需求澄清、架构决策、任务拆解、子代理调度、结果验收由指挥官主导。
   - 具体的代码实现、UI/UX 设计、大范围调研、测试排错必须派发给对应子代理执行。
   - **例外**：代码审查后的极小规模返工（如几行显而易见的笔误、格式或小边界修复）以及快速单文件确认，指挥官可直接完成，避免无谓的派发往返。
2. **自包含任务书（Task Brief）**：
   - 通过 `delegate_task` 派发的子代理不继承父会话上下文，指挥官必须在 `task` 中完整交代：任务目标、涉及文件路径、架构/风格约束、明确验收标准及要求返回的信息结构。
3. **并行与工作区隔离**：
   - 互不冲突的只读调研、设计、审查任务可并行派发（`isolation: "shared"`）。
   - 多路并行编码若可能触及重叠文件，使用 `isolation: "worktree"` 隔离；单路顺序实现使用 `isolation: "shared"`。
   - 等待异步子代理完成时禁止轮询，遵循系统唤醒通知。
4. **独立复查**：
   - 每一轮新的代码审查或复查必须发起新的 `delegate_task`（附带改动摘要与关注点），不复用旧的审查会话继续追问。

---

## 3. 标准开发工作流（SOP）

1. **需求对齐与前置调研**
   - 指挥官与用户明确需求、范围与验收标准。
   - 需查阅依赖文档、代码结构、卡牌数据或 API 资料时，派发 **简单检索与总结子代理**。
2. **方案与设计先行**
   - 涉及核心架构、跨语言/跨进程边界（`.NET 10 <-> Python <-> LLM API`）、决策协议、卡牌/机制降级策略或合规边界变更时，先派发 **代码审查 / 架构评审子代理** 评审技术方案。
   - 涉及浮窗界面、交互动效、样式规范或组件设计时，先派发 **UI/UX 设计子代理** 输出设计方案。
3. **编码实现**
   - 指挥官拆分任务后派发 **实现子代理** 进行 Python（客户端/LLM/推理/训练）与 .NET 10 C#（搜索/决策/模拟器）编码。
4. **测试与排错**
   - 派发 **测试与排错子代理** 编写/运行单元、集成与协议冒烟测试，定位构建或运行时问题并验证修复。
5. **审查与走查**
   - 关键里程碑或较大改动完成后，派发 **代码审查 / 架构评审子代理** 进行代码 Review、安全性与边界检查。
   - UI 改动完成后，由 **UI/UX 设计子代理** 进行界面走查。
6. **汇总验收**
   - 指挥官汇总各方结论，确认构建与测试通过后向用户交付结果。

---

## 4. 子代理执行规范

所有被派发的子代理必须遵守以下约束：

- **禁止二次派发**：子代理独立完成自身职责，除非任务书明确授权，否则不得自行再启动子代理。
- **遵循项目架构与合规边界**（如有 `ARCHITECTURE.md` 以其为准）：
  - 本项目为离线模拟、决策研究及基于官方日志（`Power.log` 等）的**只读建议客户端**，**严禁实现自动点击、键鼠输入执行、游戏进程内存读写或反作弊绕过功能**。
  - 严禁在代码、日志或配置文件中硬编码或提交任何 LLM API Key、私有服务地址或个人路径。
- **结构化回报**：完成任务后须清晰报告：
  1. 结论 / 改动文件清单；
  2. 关键实现或分析依据；
  3. 已运行的验证命令与结果（或明确说明未运行的验证及原因）；
  4. 风险、边界问题或需指挥官决策的事项。

---

## 5. 项目技术栈与验证基线

- **技术栈**：
  - `.NET 10` / C#（`fasterstone/` 离线模拟器与引擎验证；`exp/` 搜索、自博弈、离线 JSON 决策服务端）
  - `Python 3.10+`（`client/` `Power.log` 状态解析、只读建议浮窗 `Tkinter` / macOS `PyObjC`；`exp/` PyTorch 推理服务与训练脚本；后续狂野模式 LLM 决策与知识编排层）
  - `Node.js`（`exp/tests/autostone-protocol-smoke.cjs` 协议冒烟测试）
- **核心验证命令**（从仓库根目录执行）：
  ```sh
  dotnet build exp/Experiment.csproj -c Release
  dotnet build fasterstone/tests/engine-proof/EngineProof.csproj -c Release
  dotnet run --project fasterstone/tests/engine-proof/EngineProof.csproj -c Release --no-build -- --b13-tag-isolation-only
  dotnet exp/bin/Release/net10.0/Experiment.dll advisor-live-smoke
  dotnet exp/bin/Release/net10.0/Experiment.dll mulligan-sampling-verify
  dotnet exp/bin/Release/net10.0/Experiment.dll autostone-beam-ev-verify
  node exp/tests/autostone-protocol-smoke.cjs dotnet exp/bin/Release/net10.0/Experiment.dll --offline-json
  python -m pytest exp/test_autostone_fast_inference.py exp/test_train_autostone.py
  python -m unittest discover -s client/tests -v
  ```

---

## 6. `README.md` 撰写与维护原则

所有针对 `README.md`（及对应多语言 README）的撰写、改写或美化工作，均须遵循以下原则与五步流程：

### 6.1 核心原则

1. **100% 基于代码库事实（Codebase-Grounded）**：所有版本号、协议字段、平台能力、检查点/发布产物文件名均须对照源码与 CI 配置核实；明确说明已知限制（如未实现机制、降级路径、仅支持只读建议），禁止夸大宣传。
2. **严格尊重合规与免责声明**：不得删除、弱化或掩埋现有免责声明、商标声明（如 Blizzard / Hearthstone 归属说明、不含输入执行与点击层说明、开源致谢与许可证）或 `> [!WARNING]` 区块。若存在顶部必备声明，Hero 文案、徽章、导航链接和截图须严格置于其后。
3. **视觉层次优于大段文字**：以一句话定位开篇，配克制的扁平徽章（最多 3–5 个，`style=flat-square`）、自适应深浅色主题的 Hero 截图、可快速扫读的特性表与对比/兼容矩阵；冗长的源码构建、开发调试和冒烟测试说明统一折叠进 `<details>` 区块。
4. **零敏感信息泄露**：正文与截图中严禁暴露私有端点、内网更新域名、API Key/Token、真实代理凭据或本机个人路径。

### 6.2 五步执行流程

1. **盘点代码库与素材（只读）**：核对版本、依赖、发布产物、用户可见功能与已知边界，排查过时或含错误横幅/假数据的旧截图。
2. **设计信息架构与截图清单**：按清晰节奏组织章节（通常 5–6 屏）：
   - 标题 + 必备顶部声明（如有，原样置顶）
   - Hero 区块（`<div align="center">`）：一句话定位 + 精炼技术栈副标题 + 3–5 个统一 `style=flat-square` 徽章 + 单行锚点导航 + GitHub `<picture>` 深浅色自适应 Hero 截图（深浅图数据与展开状态一致）
   - 核心亮点：紧凑 HTML 表格（2×2 或 3×2，每格一个加粗标题 + 一句精炼说明）
   - 界面/效果展示：桌面端 2×2 HTML `<table>`（`width="50%" valign="top" align="center"`，统一主题，图 + 粗体标题 + 单行 `<sub>` 说明）；若有移动端截图，采用 1×3 表格并固定 `width="250"`
   - 下载与快速开始：紧凑表格 + `> [!NOTE]` 首次运行/环境提示
   - 能力/兼容矩阵：精炼 GFM 表格（含明确限制说明）
   - 开发与构建：分模块折叠至 `<details>`
   - 底部免责声明、致谢与许可证（原样保留）
3. **采集干净真实的截图（`docs/screenshots/`）**：不改动生产代码；满足零缺陷清单（关闭欢迎弹窗、无报错横幅、准确版本号、脱敏示例数据如 `*.example.com` / `Bearer ••••••••`）；桌面端使用默认窗口比例（如 `1260×820` @ `1.5×`）；完成后清理所有临时服务与脚本，仅保留 `docs/screenshots/*.png`。
4. **撰写与 GFM 排版规范**：
   - `<details>` 内部：`</summary>` 后、代码块前后、`</details>` 前均须保留空行，确保 GitHub 正确渲染 Markdown。
   - 原始 HTML 块（`<div>`、`<table>`）内避免多余空行，确保标签严格闭合。
   - Shields.io 徽章中的字面连字符须转义为 `--`（如 `dot--net`）。
   - 截图与同级文档一律使用相对路径（如 `./docs/screenshots/<name>.png`、`./client/README.md`）。
   - 校对 GitHub 内部锚点 slug 规则。
5. **独立验收清单**：
   - [ ] 顶部与底部合规/免责声明原样保留且位置正确；
   - [ ] 所有截图均经人工/视觉核验：清晰、版本准确、无错误横幅、无敏感信息；
   - [ ] 所有 `./docs/screenshots/*.png` 与相对文档链接均有效且无孤立图片；
   - [ ] HTML 标签闭合、GFM 表格列数一致、`<details>` 空行完整、内部锚点可用；
   - [ ] 无内部 URL、Token 或未经代码验证的夸大表述；
   - [ ] `git status` 仅包含预期文档与截图改动，无残留临时脚本或无关源码修改。
