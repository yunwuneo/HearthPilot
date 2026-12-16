# HearthPilot 狂野模式深度融合架构设计（ARCHITECTURE.md）

本文档定义 HearthPilot 从 **37.2.2 标准模式离线模拟与神经搜索系统** 演进为 **标准 + 狂野双模式、本地神经模型与云端 LLM 深度融合决策系统** 的核心架构、模块边界、数据契约、训练闭环与分阶段落地计划。

---

## 1. 设计目标与硬约束

1. **深度融合而非另起炉灶**：狂野模式**绝不脱离本地 `AutoStoneNet` 权重**，而是通过语义扩表、核心狂野卡池补齐、自博弈 ExIt + Delta-V + Clock 重训与高保真蒸馏，持续增强本地模型；云端 OpenAI 兼容 LLM 负责「离线知识/代码编译」与「实时长程战略仲裁 + 长尾未实现卡语义补位」。
2. **标准模式零退化**：完整保留 37.2.2 标准模式 Profile（`AutoStoneAdvisor` + `violet-hold-2026-09.json` + `EngineProof` 基线），狂野能力以显式 Opt-in 方式挂载。
3. **本地 `hsdata` 单一事实源**：直接关联本地 `hsdata` 仓库（通过环境变量/配置文件指定路径，不提交上游原始 XML），统一供给 `AutoStoneNet` 语义扩表、`FasterStone` 狂野元数据叠加层与 LLM 实时卡文注入。
4. **实战时延与稳定性**：支持实战只读浮窗建议，采用**两阶段推送 + 请求抢占取消**——`150–300ms` 秒出本地搜索结果，回合初/争议局面在 `2–4.5s` 内完成云端 LLM 融合更新，同回合后续步骤毫秒级复用，超 `4.5s` 自动回退本地路线。
5. **合规与安全红线**：
   - 仅限离线模拟、本地训练及基于官方 `Power.log` 的只读建议浮窗，**严禁自动点击、键鼠输入执行、游戏内存读写或任何反作弊绕过**；
   - 严禁硬编码 API Key、私有服务 URL 或个人本地路径（含 `hsdata` 路径）；发往云端 LLM 的 Prompt 必须脱敏玩家 BattleTag/昵称（统一替换为 `You` / `Opponent`）。

---

## 2. 总体架构总览（四层深度融合）

```mermaid
flowchart TD
    HSD["本地 hsdata 仓库 (只读外部源)"] --> CAT["Layer 1: hsdata 统一元数据与缓存索引"]
    CAT --> EMB["全量狂野卡 256维语义向量<br/>wild_card_text_emb_256.json"]
    CAT --> META["受控狂野元数据叠加层<br/>wild-metadata-overlay.json"]
    CAT --> COMP["Layer 2: 离线 hsdata + LLM 双产物编译"]

    COMP --> CS["产物A: SabberStoneWild 核心单卡 C#<br/>四道门禁: 原语人工/元数据核对/CloneExact/Fuzz"]
    COMP --> PLAN["产物B: 统一 WildDeckPlan v2<br/>指纹匹配 + Mulligan/Discover/协同规则"]

    EMB --> TRAIN["Layer 3: AutoStoneNet 狂野增量重训闭环<br/>Stage0 扩表 -> Stage1 自博弈ExIt/Delta/Clock -> Stage2 高保真蒸馏"]
    CS --> SIM["FasterStone 离线引擎 + Wild 扩展"]
    PLAN --> SIM
    SIM --> TRAIN
    TRAIN --> CKPT["狂野融合检查点<br/>AutoStoneNet v3 + Delta + Clock"]

    LOG["Power.log 实时解析<br/>状态快照 + 权威 legalActions + 狂野标签"] --> BRIDGE["Layer 4: wild_hybrid_bridge 实时融合编排"]
    CKPT --> ADV["本地 AutoStoneAdvisor<br/>Gumbel + EV Rerank + Clock + Per-Line Fidelity"]
    META --> ADV
    SIM --> ADV
    PLAN --> ADV
    ADV -->|"Phase 1: ~200ms Top-K 路线 + 保真度报告"| BRIDGE
    CAT -->|"本局涉及卡精准文本"| BRIDGE
    BRIDGE <-->|"Phase 2: 2-4.5s 自适应门控 Tier1/2"| LLM["云端 OpenAI 兼容 LLM"]
    BRIDGE -->|"两阶段推送 + 请求可取消"| UI["client/overlay.py 只读浮窗"]
    BRIDGE -.->|"仅高保真局面脱敏回流"| TRAIN
```

---

## 3. 四层架构详细设计

### 3.1 Layer 1：统一本地 `hsdata` 元数据底座与无毒化双身份编码

#### 3.1.1 本地 `hsdata` 索引层
- 新增 `wild/hsdata_catalog.py`，从配置或环境变量（如 `HEARTHPILOT_HSDATA_DIR`）读取本地 `hsdata` 仓库的 `CardDefs.xml` 与多语言文本（`zhCN` / `enUS`），生成本地可复用的结构化索引缓存（不入 git）：
  - 字段涵盖：`cardId`、`dbfId`、`name`、`text`（清洗后与原始文本）、`cardType`、`cost`、`attack`、`health`、`durability`、`armor`、`cardClass`、`cardSet`、`collectible`、`races`、`spellSchool`、`mechanics`、`referencedTags`、`playRequirements`、衍生/相关卡牌链。
- 由此单一事实源同时驱动三条下游产物：
  1. **`wild_card_text_emb_256.json`**：升级 [build_v82_embeddings.py](./exp/build_v82_embeddings.py)（同时清理其历史硬编码私有端点，改为纯环境变量/CLI 注入），为全量狂野可收藏卡、关键衍生物及新增全局虚拟 token 生成 256 维单位归一化语义向量；
  2. **`wild-metadata-overlay.json`**：受控外部元数据叠加层，提供 `violet-hold-2026-09.json` 之外的狂野卡牌基础属性与 `PlayRequirements`；
  3. **LLM 精准卡文按需查询**：运行时仅抽取当前手牌、场面、奥秘、坟场、任务/光环及候选动作中出现的卡牌文本，零冗余注入 Prompt。

#### 3.1.2 解决核心硬伤：双身份分离 + 无副作用 `MetadataOnly` 实体
现有 [AdvisorEngine.cs:715-739](./exp/AdvisorEngine.cs#L715-L739) 将未实现卡替换为 `CS2_182`（雪人）或 `GAME_005`（幸运币），会造成两个致命问题：
- `AutoStoneWorker.cs` 按 `ent.Card` 编码神经网络输入，未实现卡全变成 `CS2_182`/`GAME_005`，导致 `AutoStoneNet` 语义扩表彻底失效；
- `GAME_005` 在模拟器中会**真实增加 1 点临时法力**，导致搜索树误以为未实现狂野法术可以虚空造费。

**架构级纠偏方案**：
1. **标准隔离与 Opt-in 注册**：
   - 标准 Profile 启动时不加载狂野扩展，`Cards.Data`、`violet-hold-2026-09.json` 与 37.2.2 行为 100% 字节级一致；
   - 狂野核心新卡实现优先放入独立扩展程序集（如 `SabberStoneWild.csproj`），通过显式 Opt-in 注册钩子在狂野进程启动期挂载（`format=wild` + `wild_overlay=...`）；对于极少数必须开放的引擎底层原语，以 37.2.2 `EngineProof` + 标准回归测试全绿为硬门禁。
2. **`MetadataOnly` 实体（执行与编码解耦）**：
   - 对已有元数据但尚未编写 C# 行为脚本的狂野卡，构造 `Card.IsMetadataOnly = true` 的真实卡牌对象，挂载**显式无副作用空操作（No-Op）`Power`**（随从按真实费用/身材/关键词入场，法术按真实费用进入坟场但不加费，武器按真实攻耐装备）；
   - **神经网络编码层**：`AutoToken.CardId`、`AutoAction.SourceCardId/TargetCardId`、`OwnDeck` 均保留**真实狂野 `CardId`**，直接命中扩表后的 `sem_emb[真实卡]`，填写真实身材/费用/种族/法术派系/关键词；
   - **牌库未知填充清理**：移除 [power_log_parser.py:1876-1880](./client/power_log_parser.py#L1876-L1880) 与 [AdvisorEngine.cs:530](./exp/AdvisorEngine.cs#L530) 的 `CS2_182` 假牌填充；未知剩余牌只计入 `DeckCount`，已知的 `MetadataOnly` 剩余牌保留真实 `CardId`。
3. **单路线保真度追踪（Per-Line Fidelity）**：
   - 搜索模拟每条候选路线时记录 `touchedMetadataOnly`（是否打出/攻击/激活了 `MetadataOnly` 实体，或场上存在未实现光环/触发器）以及 `unimplementedEntities` 清单。若未实现卡仅闲置在手牌未触及，该路线仍为高保真。
4. **狂野卡组解码放宽**：
   - 狂野模式下升级 [ImportedDeck.cs](./exp/ImportedDeck.cs) 与 [DeckbuildingRules.cs](./fasterstone/engine/SabberStoneCore/src/Actions/DeckbuildingRules.cs)：支持 40 张雷纳索尔王子（`REV_018`）、精英牛头人酋长 Sideboard（`ETC_080`）以及狂野实战中 `allowMetadataOnly: true`。

---

### 3.2 Layer 2：离线「hsdata + LLM 辅助编译」双产物流水线

#### 3.2.1 产物 A：狂野核心卡池 C# 效果扩充（四道质量门禁）
聚焦首批选定的 **6–10 套狂野核心卡组**（预计补齐 2020–2024 缺失高频卡约 150–250 张）：
- **门禁 1（引擎底层原语人工设计）**：跨状态机原语（雷纳索尔 40 卡/40 血、ETC 3 卡 Sideboard、任务线 3 阶段推进、泰坦 3 技能一次性标记、锻造 2 费升级、`MatchRandomPool.WildExtra` 纯已实现狂野随机池）由人工严格设计与审查。
- **门禁 2（`hsdata` 确定性元数据校验）**：LLM 生成单卡脚本（`CardSets/Wild/*.cs`）后，脚本自动校验 `cardId / dbfId / cost / atk / health / playRequirements` 与 `hsdata` 一致，禁止手抄偏差。
- **门禁 3（`CloneExact` 隔离 + 随机 Fuzz）**：每张新卡强制配对独立行为测试 + **`CloneExact` 分支拷贝隔离测试**（防止在 Trigger/Aura 中捕获可变引用污染搜索树）+ 100 局随机对局零异常 Fuzz。
- **门禁 4（标准零回归）**：每批合入后完整通过 `EngineProof --b13-tag-isolation-only`、`advisor-live-smoke`、`autostone-beam-ev-verify`、`autostone-protocol-smoke.cjs`。

#### 3.2.2 产物 B：统一 `WildDeckPlan` v2（合并现有两套规则体系）
- 将 [LlmPlan.cs](./exp/LlmPlan.cs)（`MulliganRules`、`DiscoverRules`、`HoldSynergyRules`）与 [AutoStoneTwoLayer.cs](./exp/AutoStoneTwoLayer.cs)（`TwoLayerPlanBook`）统一升级为 **Schema v2**：
  - **数据驱动**：消除 C# 中硬编码的标准单卡协同条件，改为声明式条件表达式/标签规则；
  - **指纹匹配**：按卡组核心卡加权 Jaccard 相似度 + 职业兜底匹配，彻底解除对静态 `deckName` 字符串的绑定；
  - **接通起手留牌钩子**：将 `MulliganRules` 正式接入 [AutoStoneGpuClient.cs:545](./exp/AutoStoneGpuClient.cs#L545) 预留的 `mullBonus` 参数（立解狂野“绝不留帕奇斯、必留任务线/关键组件”的冷启动痛点）。
- 同时维护一份**狂野主流对手卡组先验库**（`wild-meta-decks.json`），替换标准静态 `standard-decks-v3722.json`，用于狂野 `DeckInference.Posterior` 与 `FairWorld` 对手隐牌采样。

---

### 3.3 Layer 3：本地 `AutoStoneNet` 狂野增量重训与蒸馏闭环

#### 3.3.1 零 Wire 破坏的特征兼容扩展
- 严格保持 [AutoStoneGpuClient.cs:143-146](./exp/AutoStoneGpuClient.cs#L143-L146) 的固定 wire 维度（`Dense128 / TokAttr44 / MaxComp6`），保障标准检查点权重 100% 平滑迁移；
- 通过 [AutoStoneWorker.cs:693-840](./exp/AutoStoneWorker.cs#L693-L840) 的 `AddEffects` 通道注入狂野全局虚拟 token（如 `GLOBAL_QUESTLINE_STAGE`、`GLOBAL_DISCARD_COUNT`、`GLOBAL_SELF_DAMAGE`、`GLOBAL_GRAVEYARD_DEMONS`、`GLOBAL_GRAVEYARD_SPELLS`、`GLOBAL_TITAN_USED`），并在 `build_v82_embeddings.py` 的 `EXPLICIT_PROMPTS` 中赋予语义向量一并扩表；
- 利用 `AutoStoneNet` 现有 `F.one_hot(kind, 12)` 预留的动作槽位 `10`（`FORGE_CARD`）和 `11`（`ACTIVATE_TITAN`）。

#### 3.3.2 三阶段融合重训飞轮
1. **Stage 0 — 语义扩表热启动**：
   - 从现有标准最优检查点（如 `hearthpilot-r12a-eotv3-mild-18k.pt`）出发，执行 `train_autostone.py` 的 `--expand-vocab-embeddings` 接入 `wild_card_text_emb_256.json`；
   - 原标准词表前缀 `1..old_n-1` 与权重原样保留，新狂野卡以 `sem_norm(sem_proj(sem_emb))` 热启动、`card_delta` 零初始化。
2. **Stage 1 — 狂野核心自博弈 + `WildDeckPlan` 引导 ExIt 重训**：
   - 在补齐核心狂野卡池的 `FasterStone`（启用 `PoolFormat = GenerationFormat.Wild`）上跑配对种子、先后手互换自博弈（`autostone-rollout`），搜索端接入离线编译的 `WildDeckPlan` v2 引导避坑与保组件；
   - **两段式防遗忘/防过拟合微调**：
     - 先以较低学习率热身新卡 `card_delta` 与 `sem_proj`，按 20–30% 比例混入标准 `--bc-aux-dirs` 防止通用棋感遗忘，同时监控冻结 `dense_mean/dense_std` 在狂野 40 血/高费下的分布；
     - 再放开全网执行 `ExIt` + `--delta-w-adv`（兄弟候选排序）+ `train_clock_head.py`（重训狂野快节奏斩杀/生存时钟）。
3. **Stage 2 — 实战高保真数据回流蒸馏（严守数据卫生）**：
   - **严格分流**：
     - 仅当实战对局为**全实现高保真局面**时，才允许将经 LLM 仲裁修正的高价值决策对齐回 `AutoGame`（`SoftProbs` / `SiblingGroups`）回流重训 `AutoStoneNet`；
     - 低保真局面（存在 `MetadataOnly` 失真）的 LLM 修正日志**严禁**喂入 `SiblingGroups`（防止将错误的模拟器 `EotState` 蒸馏毒化本地模型），而是自动汇总为「**缺卡影响热力榜**」，指导下一批 C# 卡牌补齐。

---

### 3.4 Layer 4：实战实时融合决策引擎（2–5 秒回合初融合 + 毫秒级跟步）

#### 3.4.1 客户端 `Power.log` 增强与两阶段可取消协议
- **`power_log_parser.py` 扩展**：
  - 将已解析的 `DebugPrintOptions()` 序列化为带唯一 `actionId` 的权威 `legalActions` 字段随请求发往后端（仅强校验 Step-1，避免把多步路线里尚未生成的衍生物强绑到当前 `liveEntityId`）；
  - 放弃脆弱的 `len(entries) >= 2` 启发式，综合实体标签（`FORGE`、`TITAN`、`TRADEABLE`、`PREPARE`、`CHOOSE_ONE`）与 `sub_options` 精确区分动作类型；
  - 补齐通用 `poweredUp`（解除仅 `BE_EVENT_104` 硬编码）、任务线阶段、通用泰坦技能与使用次数、锻造、弃牌/坟场法术与种族摘要的透传。
- **两阶段增量推送 + 抢占取消**：
  - 标准 Profile 保持原有单行同步响应协议 100% 兼容；
  - 狂野 Profile 在 `DecisionClient` 与新增编排进程 `wild_hybrid_bridge.py` 之间采用带递增 `reqId` 的可取消两阶段协议：
    - 玩家快速连打触发新 `reqId` 时，客户端直接发送新请求/取消指令，不阻塞在旧 LLM HTTP 请求上；`wild_hybrid_bridge.py` 立即 `abort` 过期云端请求；
    - **Phase 1（`~150–300ms`）**：本地 `AutoStoneAdvisor`（统一采用 **`Gumbel + EV Rerank + Clock`**，扩展输出 Top-K 完整路线 + `winProb` / `deltaV` / `clock` + `fidelityReport`）先返回 `phase="local_fast"`，浮窗秒出可读建议；
    - **Phase 2（`2–4.5s`）**：若触发 LLM 门控，异步请求云端 OpenAI 兼容模型；未过期则回写 `phase="llm_fused"` 并缓存高阶 `WildTurnPlan` 供同回合跟步复用；超时（`4.5s`）或异常自动无缝保留 Phase 1 本地路线。
- **`LiveTurnPlan` 狂野精细化**：将 [AutoStoneAdvisor.cs:104,206](./exp/AutoStoneAdvisor.cs#L104-L106) 的 `warnings.Count == 0` 细化为 `!touchedMetadataOnlyInPlan && !hasUntrackedLiveAura`，恢复狂野同回合毫秒级跟步。

#### 3.4.2 三档自适应融合门控（防退化、防算术幻觉）

| 档位 | 触发条件 | 本地与 LLM 职责划分及数学约束 | 延迟目标 |
|---|---|---|---|
| **Tier 0：确定性快路径** | ① 同回合命中有效 `WildTurnPlan`；<br>② 无奥秘确定性斩杀（且未触及 `MetadataOnly`）；<br>③ 唯一合法动作；<br>④ 高保真且本地 Top-1 领先 Top-2 胜率差 $\ge 7\%$ 且无敌方奥秘/高危预警 | **跳过 LLM**，直接输出本地路线 | `10–250ms` |
| **Tier 1：高保真战略仲裁** | 路线高保真，但 Top-1 与 Top-2..K 胜率接近（$<7\%$），或涉及敌方奥秘、跨回合 Combo 保留、关键发现/留牌 | 输入带编号 `L1..LK` 的本地 Top-K 路线（含 `winProb / deltaV / clock`）+ `hsdata` 卡文 + `WildDeckPlan`。<br>**仅允许在近优候选集 $\{i: p_1 - p_i \le 8\%\}$ 内做有界战略重排**（等价 $\le 5\%$ 胜率差偏置）并输出一句话理由，杜绝 LLM 选出算术败着 | `1.5–3.5s`（先 200ms 推本地） |
| **Tier 2：低保真缺卡修正** | 候选动作触及 `MetadataOnly` 卡，或模拟器合法集与 `Power.log` `legalActions` 分叉 | 输入权威 Step-1 `legalActions` 白名单 `A0..Am` + 明确标注哪些卡 `MetadataOnly` 及其完整 `hsdata` 文本 + 本地全局 `winProb/clock`。<br>放开动作选择至 `A0..Am` 全集，但强制返回合法 `actionId` + 简短因果说明；校验失败或超 `4.5s` 立即回退经 `legalActions` 过滤的本地路线 | `2.0–4.5s`（先 200ms 推本地+降级提示） |

- **`mulligan` 与 `choose` 同步融合**：起手换牌（每局仅 1 次）由本地 Value Head + `WildDeckPlan` `mullBonus` 给出排序，再由 LLM 结合狂野对手职业主流形态做最终裁决与理由提示；发现（`choose`）遇到未实现狂野卡或近优选项时注入 `hsdata` 文本走 Tier 1/2 融合。
- **浮窗展示（`client/overlay.py`）**：保留简洁风格，新增模式/保真度状态徽章（`标准` / `狂野·本地` / `狂野·融合` / `缺卡修正`）、简短 `reason` 理由区及 `FORGE_CARD` / `ACTIVATE_TITAN` 动作格式化。

---

## 4. 分阶段落地路线图（MVP → V1 → V2）

### 阶段 1（MVP）：全量语义底座 + 无毒化编码 + 实时双层融合跑通
- **目标**：先跑通全链路闭环，聚焦 2–3 套代表狂野卡组实测，不破坏标准基线。
- **核心交付**：
  1. `wild/hsdata_catalog.py` 本地 `hsdata` 解析与缓存，产出 `wild_card_text_emb_256.json` 与 `wild-metadata-overlay.json`（同步清理 `build_v82_embeddings.py` 硬编码私有端点）；
  2. 完成 `--expand-vocab-embeddings` 生成 **Stage 0 狂野冷启动权重**；
  3. 落地 Opt-in 狂野 `MetadataOnly` 无副作用实体 + 双身份编码分离 + 狂野 `ImportedDeck`（40 卡 / ETC / `allowMetadataOnly`）+ 清理 `CS2_182` 牌库占位；
  4. `power_log_parser.py` 导出权威 `legalActions` 及缺失狂野标签；
  5. `AutoStoneAdvisor` 扩展输出 Top-K 路线 + `touchedMetadataOnly`；落地 `wild_hybrid_bridge.py` + 两阶段可取消协议 + 三档融合门控 + 狂野 Profile + `overlay.py` 扩展。
- **验收标准**：标准 37.2.2 全套验证命令 100% 绿灯；5–10 份真实狂野 `Power.log` 回放零崩溃、无 `CS2_182/GAME_005` 毒化、Phase 1 `<300ms`、Phase 2 `<4.5s`、快打可抢占取消、100% 通过 Step-1 `legalActions` 合法性校验。

### 阶段 2（V1）：首批 6–10 套狂野核心卡池实现 + `AutoStoneNet` 狂野增量重训
- **目标**：让狂野核心卡组在 `FasterStone` 里可高保真自博弈，并产出真正重训过的狂野本地权重。
- **核心交付**：
  1. 人工实现核心狂野底层原语（雷纳索尔、ETC、任务线、泰坦、锻造、`MatchRandomPool.WildExtra`）；
  2. 通过 `hsdata` + LLM 脚手架 + 四道质量门禁（含 `CloneExact` + Fuzz）补齐 6–10 套核心卡组缺失单卡（~150–250 张）及 `wild-meta-decks.json`；
  3. 合并 `LlmPlan.cs` 与 `AutoStoneTwoLayer.cs` 为数据驱动的 `WildDeckPlan` v2（含指纹匹配与 `mullBonus`）；
  4. 执行狂野核心配对自博弈（`autostone-rollout`）+ Stage 1 重训（两段式 `ExIt` + `--bc-aux-dirs` + `--delta-w-adv` + `train_clock_head.py`），接入实战 `Clock` 输出。
- **验收标准**：首批 6–10 套核心卡组引擎实现率 100%，1,000 局自博弈异常率 `<0.1%`；纯本地狂野重训权重在核心基准集上显著胜过 Stage 0 权重且标准基准无明显遗忘；实战核心卡组内战走 Tier 0/1 高保真路径占比 `>=85%`。

### 阶段 3（V2）：飞轮闭环（高保真蒸馏 + 缺卡热力驱动扩张）
- **目标**：打通「实战 → 蒸馏重训 → 缺卡扩张 → 本地模型更强」长期迭代飞轮。
- **核心交付**：
  1. 脱敏对局录制与分流管线：高保真 LLM 修正对齐回 `AutoGame` 参与 Stage 2 蒸馏，低保真缺卡自动统计热力榜驱动下一批 C# 卡牌补齐；
  2. 扩展狂野卡组池至主流 Top 20+ 并完成新一轮自博弈与 Clock 校准；
  3. `overlay.py` 完善理由折叠展示、保真度徽章与 UI 走查（由 UI/UX 设计子代理把关）。
- **验收标准**：Stage 2 蒸馏后本地模型在历史争议局面上与 LLM 决策一致率显著上升、Tier 1 触发率下降且纯本地胜率提升；全套回归、脱敏审计与长时压测通过。
