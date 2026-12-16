[简体中文](README.md) | **English**

# HearthPilot (Standard 37.2.2 + Wild Dual-Layer Fusion Fork)

> [!IMPORTANT]
> **Upstream Fork Attribution**: This repository is forked from **[AmazingAmbudance/HearthPilot](https://github.com/AmazingAmbudance/HearthPilot)**.
>
> **Development Status**: This project is **still under active development and rapid iteration**. Wild-mode card scripts, hybrid decision policies, and model checkpoints are continuously evolving.
>
> The upstream author reached Legend rank using the `v6` model and open-sourced the FasterStone offline simulator, neural search, ExIt training/evaluation stack, and read-only log overlay ([Bilibili Demo Video BV1DnCiz2EYU](https://www.bilibili.com/video/BV1DnCiz2EYU/)). While **preserving 100% zero-regression compatibility with upstream Standard 37.2.2**, this fork adds a **Wild-mode extension** featuring a local `HearthSim/hsdata` full-card catalog, cross-space aligned vocabulary expansion, high-priority Wild card scripts, metadata-only fallback, and a three-tier local-neural + cloud-LLM hybrid advisor.

> [!WARNING]
> **Compliance Notice**: This repository is strictly for offline simulation, reproducible decision research, and a **read-only recommendation overlay** driven by official Hearthstone logs (`Power.log`). **This project does not include any input-execution, auto-clicking, game-memory read/write, or anti-cheat bypass layer.**

<div align="center">

**Offline High-Speed Simulation, Neural Search, and Dual-Layer Hybrid Decision Research for Hearthstone Standard 37.2.2 & Wild**

`.NET 10 FasterStone` · `PyTorch AutoStoneNet` · `HearthSim/hsdata` · `OpenAI-Compatible LLM` · `Read-Only Overlay`

[![.NET 10](https://img.shields.io/badge/.NET-10.0-512BD4?style=flat-square&logo=dotnet&logoColor=white)](./fasterstone/global.json)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB?style=flat-square&logo=python&logoColor=white)](./requirements.txt)
[![Mode](https://img.shields.io/badge/Mode-Standard%2037.2.2%20%2B%20Wild-0EA5E9?style=flat-square)](#capability-and-compatibility-matrix)
[![License](https://img.shields.io/badge/License-AGPL--3.0-10B981?style=flat-square)](./LICENSE)

[Highlights](#highlights) · [Overlay Showcase](#overlay-showcase) · [Architecture](#architecture) · [Quick Start](#quick-start) · [Evaluation Results](#evaluation-results) · [Capability Matrix](#capability-and-compatibility-matrix) · [Development & Training](#development-and-training)

</div>

---

## Highlights

<table>
  <tr>
    <td width="50%" valign="top">
      <strong>⚡ FasterStone Lossless High-Speed Simulator</strong><br/>
      Inherits 10 waves of copy-on-write cloning, lazy state borrowing, and search-branch caching from upstream <code>AmazingAmbudance/HearthPilot</code>, achieving ~6.65× Beam EV and ~6.8× Gumbel speedups with zero parity diffs.
    </td>
    <td width="50%" valign="top">
      <strong>🧠 Local Retrained Neural Net + SimLabel Fine-Tuning</strong><br/>
      Preserves all 11,084 Standard weights from <code>r12a</code> bit-exact (0.0 diff), expands to 14,982 Wild cards via 1,000-anchor Ridge alignment, and sharpens route ranking with 2-ply ExIt + 36,896 fair-world rollouts.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>📚 Full hsdata Catalog + Safe Metadata Fallback</strong><br/>
      Builds a 6,358-card Wild metadata overlay from <code>HearthSim/hsdata</code>; implements 18 high-impact Wild cards (100% 30/30 simulation for Pirate Warrior, Discard Warlock, and Corpse DK) while safely degrading unscripted cards instead of poisoning mana.
    </td>
    <td width="50%" valign="top">
      <strong>🔀 Two-Phase Streaming Fusion + CostGuard Breaker</strong><br/>
      Streams local neural recommendations in 30–300ms and invokes cloud LLM arbitration in 2–3s only on close splits (Tier 1) or missing-card states (Tier 2); skips lethals and decided states (Tier 0) with automatic budget/ROI circuit-breaking.
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>🪟 Cross-Platform Read-Only Live Overlay</strong><br/>
      Reads official <code>Power.log</code> in real time for Windows (Tkinter) and macOS (native PyObjC), allowing one-click switching between Standard 37.2.2 profiles and Wild hybrid fusion profiles.
    </td>
    <td width="50%" valign="top">
      <strong>🔍 Missing-Card Heatmap & Reproducible Benchmarks</strong><br/>
      Includes <code>wild/gap_heatmap.py</code> to scan local Wild logs read-only (filtering out 580 SabberStoneCore <code>TODO</code> stub cards and redacting paths) to prioritize future Wild card scripting.
    </td>
  </tr>
</table>

---

## Overlay Showcase

<table>
  <tr>
    <td width="50%" valign="top" align="center">
      <img src="./docs/screenshots/overlay-wild-fusion.png" alt="Wild Hybrid Fusion Overlay Example" /><br/>
      <strong>Wild Mode · Two-Phase Hybrid Fusion</strong><br/>
      <sub>Shows the Pirate Warrior Wild Fusion profile: local fast search + Chinese LLM rationale + Top-3 candidates + CostGuard spend summary (sanitized demo data)</sub>
    </td>
    <td width="50%" valign="top" align="center">
      <img src="./docs/screenshots/overlay-standard.png" alt="Standard 37.2.2 Overlay Example" /><br/>
      <strong>Standard 37.2.2 · Upstream Local Fast Mode</strong><br/>
      <sub>Preserves all 3 upstream Standard profiles (C'Thun Druid, Egg Warrior, Control Warrior) with pure-local millisecond advice and zero regression (demo data)</sub>
    </td>
  </tr>
</table>

---

## Architecture

```mermaid
flowchart LR
    LOG["Official Power.log<br/>Read-Only Parser"] --> UI["Read-Only Overlay<br/>Tkinter / PyObjC"]
    UI <-->|"Streaming JSONL<br/>Phase 1 Local / Phase 2 Fused"| BR["Wild Hybrid Bridge<br/>3-Tier Adaptive Gate + CostGuard"]
    BR <-->|"Offline JSON Decision"| W[".NET 10 FasterStone Engine<br/>Standard 37.2.2 + 18 Wild Scripts + Metadata Fallback"]
    W <-->|"Binary TCP"| G["PyTorch Inference Server<br/>AutoStoneNet BF16 + CUDA Graph"]
    HS["HearthSim/hsdata<br/>Full Card Text & Metadata"] --> EMB["Cross-Space Aligned Embeddings<br/>11,084 -> 14,982 Vocab"]
    EMB --> CKPT["Stage 2B-sharp Checkpoint"]
    CKPT --> G
    HS --> BR
    BR -.->|"Tier 1/2 Only<br/>2–3s Async Fusion"| LLM["OpenAI-Compatible Cloud LLM<br/>Fast Live / Slow Offline Compiler"]
```

See [ARCHITECTURE.md](./ARCHITECTURE.md) for detailed protocol schemas, cross-process boundaries, and compliance constraints.

---

## Quick Start

### 1. Prerequisites & Build

Install **.NET 10 SDK (≥ 10.0.402)**, **Python 3.10+**, and **Node.js** (for protocol smoke tests), then run from the repository root:

```sh
python -m pip install -r requirements.txt
dotnet build exp/Experiment.csproj -c Release
```

### 2. Download Upstream Base Checkpoints

Download the base checkpoints and `SHA256SUMS.txt` from [AmazingAmbudance/HearthPilot Releases](https://github.com/AmazingAmbudance/HearthPilot/releases), verify SHA-256 digests, and place them under `checkpoints/`:

| Asset | Destination | Purpose |
| --- | --- | --- |
| `hearthpilot-r12a-eotv3-mild-18k.pt` | `checkpoints/` | Upstream Standard 37.2.2 primary checkpoint (and base for Wild vocab expansion) |
| `hearthpilot-r12-eotv3-18k.pt` | `checkpoints/` | Upstream mask-v3 reference checkpoint |
| `hearthpilot-v6-3722-baseline.pt` | `checkpoints/` | Frozen 37.2.2 evaluation baseline |
| `card_text_emb_256.json` | `exp/runs/v82-assets/` | Optional Standard text vectors (for BC & Wild cross-space anchor alignment) |

### 3. Launch the Read-Only Overlay

```sh
python client/overlay.py
```

> [!NOTE]
> - The overlay loads [client/config.example.json](./client/config.example.json) by default. Copy it to `client/config.json` (gitignored) to customize settings. See [client/README.en.md](./client/README.en.md) for log setup, hotkeys, and protocol details.
> - **Before selecting the Wild Hybrid profile**, copy [`.env.example`](./.env.example) to `.env` with your OpenAI-compatible credentials (fast live model, slow offline compiler, and embedding API) and build the local `data/wild_cache/wild-metadata-overlay.json` + Wild checkpoint using the workflow in the collapsible Development & Training section below. Without cloud credentials, the bridge degrades gracefully to pure local neural search.

---

## Evaluation Results

### Upstream Standard 37.2.2 Baselines (from `AmazingAmbudance/HearthPilot`)

| Matchup | Evaluation Scope | Win Rate |
| --- | --- | --- |
| **v5 vs original GoldenPilot** (SoloStone heuristic, no NN) | Patch 37.0.2, 1,000 paired games (5 primary Standard decks vs 51-deck pool) | **57.39%** vs **51.06%** (**+6.33 pp** net gain) |
| **v6 vs v5** (`v6` neural search vs `v5 medium`) | 2,040 paired games across all 51 Standard decks (40 seat-swapped games/deck) | **61.67%** (`1,258/2,040`), S1 **67.75%** / S2 **55.59%**; Egg Warrior **81.25%** (`325/400`) |
| **r12a vs frozen v6-3722** | Patch 37.2.2, C'Thun Druid vs 51-deck Standard pool (400 games, `λ=0.002`) | **60.25%** (`241/400`), S1 **64.50%** / S2 **56.00%**; `r12` reference **58.00%** |

### This Fork's Wild Retraining & Anti-Forgetting Blind Benchmarks (Unseen Seeds `>= 7,900,000`)

All Wild checkpoints start from `hearthpilot-r12a-eotv3-mild-18k.pt` with lossless vocabulary expansion (`Stage 0-v2` Ridge alignment lifts validation cosine similarity from `-0.0224` to **`0.8816`** with `0.0` diff on all 11,084 Standard cards):

| Benchmark | Arms (Seed Window / Games) | Result & Significance | Notes |
| --- | --- | --- | --- |
| **Wild Pirate Warrior Mirror (Intermediate)** | `Stage 2A` vs `Stage 0-v2` (`7900000..7900199`, 400g) | **53.75%** (`215/400`, paired `37:141:22`) | Joint ExIt + 2-ply `neural_reply` warms up Wild cards & 6 synthetic enchantments |
| **Wild Pirate Warrior Mirror (Promoted)** | **`Stage 2B-sharp`** vs `Stage 0-v2` (`7900000..7900199`, 400g) | **55.25%** (`221/400`, paired `40:141:19`, exact two-sided $p=0.0086$) | `--freeze-trunk` `delta-ft` (`tau=0.05`) on 36,896 fair-world rollouts; S1 **60.5%** / S2 **50.0%**, avg `245ms/decision` |
| **Wild Cross-Deck Pool (incl. Discard Lock & Corpse DK)** | `Stage 2B-sharp` vs `Stage 0-v2` (`7920000..7920099`, 200g) | **77.50%** (`155/200`, matching `Stage 0-v2` pool baseline `77.50%`) | Faster avg latency (`251ms` vs `269ms`), 0 errors, zero cross-matchup regression |
| **True Unseen Standard Anti-Forgetting** | `Stage 2B-sharp` vs original `r12a` (`7950000..7950099`, 200g C'Thun Druid mirror) | **50.50%** (`101W-1D-98L`, paired `12:77:11`) | Strictly unseen seeds `>= 7,000,000`: **zero Standard forgetting** |
| **Live `Power.log` Wild Hybrid Replay** | `Stage 2B-sharp` + `gpt-4.1-mini` (local RTX 2070 + cloud API) | Phase 1 local **`28–284ms`** · Phase 2 fused **`1.66–3.24s`** | **`~$0.00022/call`** with automatic `CostGuard` budget/ROI fallback to local |

---

## Capability and Compatibility Matrix

| Module / Capability | Status | Notes & Known Limitations |
| --- | --- | --- |
| **Standard 37.2.2 Simulation, Search & ExIt** | Fully supported (zero regression) | All 52 Standard decks, Old Gods/C'Thun rules, Beam EV / Gumbel / EV Rerank preserved verbatim |
| **Fully Scripted Wild Decks** | 3 full 30/30 decks (18 Wild cards) | Pirate Warrior, Discard Warlock, and Corpse DK (+ 3 reprint IDs `CORE_CS3_008` / `CORE_REV_332` / `RLK_744`) with 0 `MetadataOnly` cards |
| **Full Wild Catalog (6,358 Cards)** | Metadata fallback + Tier 2 LLM | Uses `HearthSim/hsdata` for stats, cost, tribes, keywords; unscripted battlecries/deathrattles flag `MetadataOnly` and escalate to Tier 2 LLM constrained to legal actions |
| **Offline Deck Strategy Plans (`TwoLayer`)** | Cloud prompt context only (`two_layer=0` in C#) | C# `AutoStoneTwoLayer` hardcodes Standard synergy IDs and slightly lowers Wild local EV when enabled; kept at `two_layer=0` locally while feeding Chinese strategy notes to the LLM |
| **Read-Only Live Overlay** | Windows (Tkinter) / macOS (PyObjC) | Reads `Power.log` passively; contains zero clicking or input-execution layer |
| **Special Wild Mechanics** | Partial coverage | Supports 40-card Renathal, ETC Band Manager, Forge, Titans, and cosmetic basic vs upgraded Hero Power filtering (rejecting 18 Baku/Justicar upgraded skins); complex multi-step Wild chains remain work-in-progress |

---

## Development and Training

<details>
<summary><strong>1. Build & Full Regression Verification</strong></summary>

Run the full verification baseline from the repository root:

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

`EngineProof --b13-tag-isolation-only` runs without external fixtures. `exp/` defaults to the bundled `fasterstone/` tree and supports `-p:FasterStone=/path/to/fasterstone`.

</details>

<details>
<summary><strong>2. Wild Catalog, Vocabulary Expansion & Retraining Pipeline</strong></summary>

1. Shallow-clone `HearthSim/hsdata` and export the Wild metadata overlay:

```sh
git clone --depth 1 https://github.com/HearthSim/hsdata.git data/hsdata
python -m wild.hsdata_catalog build-index --hsdata data/hsdata --out data/wild_cache/hsdata_index.json
python -m wild.hsdata_catalog export-overlay --index data/wild_cache/hsdata_index.json --out data/wild_cache/wild-metadata-overlay.json
```

2. Compute cross-space aligned embeddings and expand the Standard checkpoint vocabulary (requires Embedding API in `.env`):

```sh
python -m wild.wild_embeddings embed-missing --index data/wild_cache/hsdata_index.json --base-emb exp/runs/v82-assets/card_text_emb_256.json --out data/wild_cache/wild_text_emb_256.json
python -m wild.wild_embeddings expand-ckpt --init checkpoints/hearthpilot-r12a-eotv3-mild-18k.pt --wild-emb data/wild_cache/wild_text_emb_256.json --out checkpoints/hearthpilot-wild-stage0-v2.pt
```

3. Compile offline deck notes (1 LLM call per deck) and scan local Wild logs for missing-card priorities:

```sh
python -m wild.deck_plan_compiler --deck-name "不是海盗战" --deck-code "AAEBAYwWBvsPkbwCwLkD69YHstgHq+AHDOmwA6S2A6+gBL7iBLqlBvyoBq3FBqbgB6fgB6jgB6ngB/vgBwAA"
python -m wild.gap_heatmap --logs-dir /path/to/Hearthstone/Logs --wild-only --top 30
```

4. Run Wild self-play (with `sibling_log=first sibling_teacher=neural_reply`), joint ExIt + Delta-V training, and SimLabel fair-rollout `delta-ft`:

```sh
# Start inference server
python exp/autostone_gpu_server.py --port 8765 --device cuda --bf16 --ckpt0 checkpoints/hearthpilot-wild-stage0-v2.pt --ckpt1 checkpoints/hearthpilot-wild-stage0-v2.pt

# Collect Wild rollout shards (example)
dotnet exp/bin/Release/net10.0/Experiment.dll autostone-rollout format=wild wild_overlay=data/wild_cache/wild-metadata-overlay.json decks=exp/wild-decks-close.json primary_deck=不是海盗战 first=7200000 seeds=40 group_k=1 workers=8 model=gpu:127.0.0.1:8765/0 opp_model=self search_mode=gumbel eot_eval=delta q_norm=minmax rollout_k=16 gumbel_m=8 sibling_log=first sibling_teacher=neural_reply out=data/wild_rollouts/sample.jsonl

# Stage 2A ExIt + Delta-V, followed optionally by autostone-srb-sample / rollout / to-delta + train_autostone.py delta-ft --freeze-trunk --delta-teacher v5_rollout --delta-teacher-tau 0.05
python exp/train_autostone.py exit --init checkpoints/hearthpilot-wild-stage0-v2.pt --anchor checkpoints/hearthpilot-wild-stage0-v2.pt --offline-dirs data/wild_rollouts --out data/wild_train/stage2a --eot-eval delta --q-norm minmax --mask-eot-dead-features --eot-mask-version 3 --delta-w-adv 1.5 --delta-teacher blend_q_neural_reply --lr 3e-5 --update-epochs 3 --bf16 --device cuda
```

</details>

<details>
<summary><strong>3. Standard Self-Play & Paired Evaluation (Upstream Compatible)</strong></summary>

```sh
# Terminal 1: Start inference server (omit --bf16 and --fast-sampling on CPU or Apple Silicon MPS)
python exp/autostone_gpu_server.py --port 8765 --device cuda --bf16 --fast-sampling --ckpt0 checkpoints/hearthpilot-r12a-eotv3-mild-18k.pt --ckpt1 checkpoints/hearthpilot-v6-3722-baseline.pt

# Terminal 2: Paired-seed self-play and one ExIt iteration
dotnet exp/bin/Release/net10.0/Experiment.dll autostone-rollout model=gpu:127.0.0.1:8765/0 opp_model=self decks=exp/standard-decks-v3722.json first=6900000 seeds=8 workers=2 group_k=4 rollout_k=16 search_mode=gumbel out=data/rollouts/selfplay.jsonl
python exp/train_autostone.py exit --init checkpoints/hearthpilot-r12a-eotv3-mild-18k.pt --offline-dirs data/rollouts --out data/exit-v3 --device cuda --bf16 --iterations 1 --mask-eot-dead-features --eot-mask-version 3

# Paired evaluation (200 seeds = 400 seat-swapped games)
dotnet exp/bin/Release/net10.0/Experiment.dll autostone-duel model=gpu:127.0.0.1:8765/0 opp_model=gpu:127.0.0.1:8765/1 decks=exp/standard-decks-v3722.json first=6800000 seeds=200 workers=4 search_mode=beam_ev lethal_ms=0 out=data/paired.jsonl
python exp/eval_autostone.py --analyze-only data/paired.jsonl
```

</details>

---

## Repository Layout

| Path | Contents |
| --- | --- |
| `fasterstone/` | Offline high-speed simulator, search dependencies, card facts, and engine proofs |
| `exp/` | .NET 10 search & offline JSON decision worker, `WildCardScripts.cs` / `WildMetadataRegistry.cs`, PyTorch inference/training scripts, Standard & Wild deck catalogs |
| `wild/` | Wild hybrid decision stack: `hsdata` catalog, cross-space embeddings, 3-tier streaming bridge, offline plan compiler, `CostGuard`, gap heatmap, and unit tests |
| `client/` | Official `Power.log` read-only parser, cross-platform live recommendation overlay, and unit tests |
| `docs/` | Architecture notes, research logs, benchmark reports, and overlay screenshots |
| `tests/r11-speed-client/` | Binary inference client wire fixture |

---

## Disclaimer, Upstream Attribution & License

Use HearthPilot for local simulation, reproducible research, and analysis of authorized data. The upstream author reached Legend with `v6`. The offline simulator, neural search, training and evaluation stack, and read-only overlay for official Hearthstone logs are open source; **this project does not include the final input-execution or clicking layer**. Respect game rules and platform terms. Hearthstone and Blizzard are trademarks of their respective owners. This independent project is unaffiliated with Blizzard Entertainment.

- **Upstream Fork Source**: [AmazingAmbudance/HearthPilot](https://github.com/AmazingAmbudance/HearthPilot) (Standard 37.2.2 FasterStone optimizations, AutoStoneNet neural search, ExIt pipeline, and read-only overlay)
- **Engine & Card Data Credits**: [KeyStarr/SoloStone](https://github.com/KeyStarr/SoloStone), [HearthSim/SabberStone](https://github.com/HearthSim/SabberStone) (AGPL-3.0), [HearthSim/HearthDb](https://github.com/HearthSim/HearthDb), and [HearthSim/hsdata](https://github.com/HearthSim/hsdata)
- Attribution and license terms are in [NOTICE](./NOTICE) and [LICENSE](./LICENSE).

## Community Links

- [LINUX DO](https://linux.do/) — An open, friendly, and technical developer community.
