"""Unit and integration tests for wild.wild_hybrid_bridge."""

from __future__ import annotations

import io
import json
from pathlib import Path
import sys
import threading
import time
from unittest.mock import patch

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from wild.cost_guard import CostGuard  # noqa: E402
from wild.hsdata_catalog import HsdataCatalog  # noqa: E402
from wild.llm_client import WildLLMClient  # noqa: E402
import wild.wild_hybrid_bridge as bridge_mod  # noqa: E402
from wild.wild_hybrid_bridge import (  # noqa: E402
    CSharpAdvisorClient,
    WildHybridOrchestrator,
    _parse_explicit_prob,
    _resolve_input_path,
    legal_action_to_step,
    match_step_to_legal_action,
    write_stdout_json,
)


def _write_test_hsdata(root: Path) -> HsdataCatalog:
    hsdir = root / "hsdata"
    hsdir.mkdir(parents=True, exist_ok=True)
    (hsdir / "RaceTagMap.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?><RaceTagMap build="1"><Race race="PIRATE" tag="2522"/></RaceTagMap>\n',
        encoding="utf-8",
    )
    (hsdir / "CardDefs.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<CardDefs build="999999">
  <Entity CardID="TOY_518" ID="101">
    <Tag enumID="185" type="LocString"><zhCN>宝藏经销商</zhCN><enUS>Treasure Distributor</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>在你召唤一个海盗后，使其获得+1攻击力。</zhCN><enUS>After you summon a Pirate, give it +1 Attack.</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="48" type="Int" value="1"/>
    <Tag enumID="47" type="Int" value="1"/>
    <Tag enumID="45" type="Int" value="2"/>
  </Entity>
  <Entity CardID="CS3_008" ID="102">
    <Tag enumID="185" type="LocString"><zhCN>血帆桨手</zhCN><enUS>Bloodsail Deckhand</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>&lt;b&gt;战吼：&lt;/b&gt;你的下一张武器牌法力值消耗减少（1）点。</zhCN><enUS>Battlecry: Your next weapon costs (1) less.</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="48" type="Int" value="1"/>
    <Tag enumID="47" type="Int" value="2"/>
    <Tag enumID="45" type="Int" value="1"/>
  </Entity>
  <Entity CardID="WILD_META_SPELL" ID="201">
    <Tag enumID="185" type="LocString"><zhCN>狂野解场法术</zhCN><enUS>Wild Removal</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>对一个敌方随从造成5点伤害并抽一张牌。</zhCN><enUS>Deal 5 damage to an enemy minion and draw a card.</enUS></Tag>
    <Tag enumID="202" type="Int" value="5"/>
    <Tag enumID="48" type="Int" value="2"/>
  </Entity>
</CardDefs>
""",
        encoding="utf-8",
    )
    return HsdataCatalog(hsdata_dir=hsdir, cache_path=root / "hs_cache.json")


class _MockAdvisor:
    def __init__(self, handler=None) -> None:
        self.ready_info = {
            "status": "ready",
            "model": "Test-Wild",
            "backend": "autostone",
            "supportsWinrate": True,
            "format": "wild",
            "wildOverlayCards": 6123,
        }
        self.calls: list[dict] = []
        self._handler = handler

    def request(self, payload: dict) -> dict:
        self.calls.append(payload)
        if self._handler is not None:
            return self._handler(payload)
        rtype = payload.get("type")
        if rtype == "ping":
            return {"ok": True, "type": "pong"}
        if rtype == "winrate":
            return {"ok": True, "type": "winrate", "winProb": 0.61, "neuralWinProb": 0.59, "logit": 0.44}
        return {"ok": True, "type": rtype}


def _base_advise_req(*, req_id=1, match_id=1, turn=3, secrets=0) -> dict:
    return {
        "type": "advise",
        "reqId": req_id,
        "matchId": match_id,
        "turn": turn,
        "deckName": "不是海盗战",
        "ownName": "TestOwner#1234",
        "oppName": "EnemyTag#9999",
        "enemySecretCount": secrets,
        "enemyHandCount": 4,
        "ownHero": {
            "entityId": 20, "class": "WARRIOR", "cardId": "HERO_01",
            "baseHealth": 30, "damage": 0, "armor": 0, "baseMana": 3, "usedMana": 0, "tempMana": 0,
        },
        "enemyHero": {
            "entityId": 21, "class": "MAGE", "cardId": "HERO_08",
            "baseHealth": 30, "damage": 0, "armor": 0,
        },
        "ownHand": [
            {"entityId": 31, "cardId": "TOY_518", "cost": 1},
            {"entityId": 32, "cardId": "CS3_008", "cost": 1},
        ],
        "ownBoard": [
            {"entityId": 40, "cardId": "TOY_518", "attack": 2, "health": 2, "damage": 0},
        ],
        "enemyBoard": [
            {"entityId": 50, "cardId": "CS2_182", "attack": 4, "health": 5, "damage": 0},
        ],
        "legalActions": [
            {"actionId": "A0", "type": "END_TURN", "sourceEntityId": 0, "sourceCardId": "", "targets": []},
            {"actionId": "A1", "type": "PLAY_CARD", "sourceEntityId": 31, "sourceCardId": "TOY_518", "targets": []},
            {"actionId": "A2", "type": "PLAY_CARD", "sourceEntityId": 32, "sourceCardId": "CS3_008", "targets": []},
            {
                "actionId": "A3",
                "type": "MINION_ATTACK",
                "sourceEntityId": 40,
                "sourceCardId": "TOY_518",
                "targets": [
                    {"entityId": 21, "cardId": "HERO_08", "side": "enemy", "zone": "HERO"},
                    {"entityId": 50, "cardId": "CS2_182", "side": "enemy", "zone": "PLAY"},
                ],
            },
        ],
    }


def _make_llm(
    handler,
    *,
    cost_guard: CostGuard | None = None,
    api_key: str = "sk-test-valid-secret-key",
    timeout_sec: float = 2.0,
) -> WildLLMClient:
    guard = cost_guard or CostGuard(
        max_usd_per_match=1.0,
        max_usd_per_session=5.0,
        max_calls_per_match=20,
        max_noop_streak=6,
        max_error_streak=3,
    )
    return WildLLMClient(
        base_url="https://api.example.com/v1",
        api_key=api_key,
        model="gpt-6.2-sol",
        timeout_sec=timeout_sec,
        cost_guard=guard,
        transport=httpx.MockTransport(handler),
    )


def test_ready_ping_winrate_and_path_resolution(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)
    advisor = _MockAdvisor()
    llm = _make_llm(lambda req: httpx.Response(200, json={}))
    emitted: list[dict] = []
    orch = WildHybridOrchestrator(
        local_advisor=advisor,
        llm_client=llm,
        hsdata_catalog=catalog,
        wild_overlay_ids={"WILD_META_SPELL"},
        emit_fn=emitted.append,
        async_phase2=False,
    )
    ready = orch.ready_payload()
    assert ready["status"] == "ready"
    assert ready["backend"] == "wild_hybrid"
    assert ready["format"] == "wild"
    assert ready["supportsStreaming"] is True
    assert ready["supportsCancel"] is True
    assert ready["supportsWinrate"] is True
    assert ready["llmConfigured"] is True
    assert ready["llmModel"] == "gpt-6.2-sol"
    assert ready["wildOverlayCards"] == 6123

    orch.handle_message({"type": "ping", "reqId": 10})
    orch.handle_message({"type": "winrate", "reqId": 11})
    assert emitted[0]["type"] == "pong"
    assert emitted[0]["reqId"] == 10
    assert emitted[0]["final"] is True
    assert emitted[1]["type"] == "winrate"
    assert emitted[1]["reqId"] == 11
    assert emitted[1]["winProb"] == 0.61
    assert emitted[1]["final"] is True

    # Config example uses ../checkpoints/... relative to client/ even when cwd is repo root
    ckpt_path = _resolve_input_path(Path("../checkpoints/hearthpilot-wild-stage0.pt"))
    assert ckpt_path is not None
    assert ckpt_path.name == "hearthpilot-wild-stage0.pt"


def test_tier0_fast_paths_skip_llm(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)
    http_calls = 0

    def llm_handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(200, json={})

    def adv_handler(req: dict) -> dict:
        mode = req.get("_mode", "clear_gap")
        return {
            "ok": True,
            "type": "advise",
            "lethal": mode == "lethal",
            "winProb": 1.0 if mode == "lethal" else 0.72,
            "neuralWinProb": 0.68,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
            "topLines": [
                {
                    "id": "L1",
                    "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
                    "score": 0.9,
                    "delta": 0.0,
                    "winProb": 1.0 if mode == "lethal" else 0.72,
                    "touchedMetadataOnly": False,
                },
                {
                    "id": "L2",
                    "line": [{"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}],
                    "score": 0.2,
                    "delta": -0.7,
                    "winProb": 0.58,
                    "touchedMetadataOnly": False,
                },
            ],
            "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
            "warnings": ["手牌 WILD_META_SPELL 使用 MetadataOnly 无副作用近似"],
        }

    emitted: list[dict] = []
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=_make_llm(llm_handler),
        hsdata_catalog=catalog,
        emit_fn=emitted.append,
        async_phase2=False,
    )

    # 1. Clear margin (>= 0.07) even with idle hand MetadataOnly warning -> Tier 0
    orch.handle_message({**_base_advise_req(req_id="t0-gap"), "_mode": "clear_gap"})
    # 2. Deterministic lethal with no secrets -> Tier 0
    orch.handle_message({**_base_advise_req(req_id="t0-lethal"), "_mode": "lethal"})
    # 3. Single legal action -> Tier 0
    single_req = _base_advise_req(req_id="t0-single")
    single_req["legalActions"] = [single_req["legalActions"][0]]
    orch.handle_message(single_req)
    # 4. Disabled LLM -> Tier 0 local mode label
    orch_disabled = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=_make_llm(llm_handler),
        hsdata_catalog=catalog,
        disable_llm=True,
        emit_fn=emitted.append,
        async_phase2=False,
    )
    orch_disabled.handle_message(_base_advise_req(req_id="t0-disabled"))

    assert http_calls == 0
    assert emitted[0]["final"] is True and emitted[0]["decisionSource"] == "狂野·本地快路径"
    assert emitted[1]["final"] is True and emitted[1]["decisionSource"] == "狂野·本地快路径"
    assert emitted[2]["final"] is True and emitted[2]["decisionSource"] == "狂野·本地快路径"
    assert emitted[3]["final"] is True and emitted[3]["decisionSource"] == "狂野·本地模式（未配置云端Key）"


def test_tier1_bounded_arbitration_turn_plan_reuse_and_redaction(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)
    captured_prompts: list[str] = []

    def llm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_prompts.append(json.dumps(body["messages"], ensure_ascii=False))
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({
                    "chosenLineId": "L2",
                    "reason": "TestOwner#1234 先打血帆桨手减费后再攻击，EnemyTag#9999 血量压力更大",
                })}}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 25},
            },
        )

    def adv_handler(req: dict) -> dict:
        return {
            "ok": True,
            "type": "advise",
            "lethal": False,
            "winProb": 0.56,
            "neuralWinProb": 0.54,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
            "candidates": [
                {"step": {"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}, "score": 0.24, "delta": 0.0, "winProb": 0.56, "winrateDelta": 0.0},
                {"step": {"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}, "score": 0.20, "delta": -0.04, "winProb": 0.55, "winrateDelta": -0.01},
            ],
            "topLines": [
                {
                    "id": "L1",
                    "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
                    "score": 0.24,
                    "delta": 0.0,
                    "winProb": 0.56,
                    "touchedMetadataOnly": False,
                },
                {
                    "id": "L2",
                    "line": [
                        {"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0},
                        {"type": "MINION_ATTACK", "source": "TOY_518", "sourceEntityId": 40, "target": "__ENEMY_HERO__", "targetEntityId": 21},
                    ],
                    "score": 0.20,
                    "delta": -0.04,
                    "winProb": 0.55,
                    "touchedMetadataOnly": False,
                },
                {
                    "id": "L3",
                    "line": [{"type": "END_TURN", "source": "", "sourceEntityId": 0, "targetEntityId": 0}],
                    "score": -0.8,
                    "delta": -1.04,
                    "winProb": 0.30,
                    "touchedMetadataOnly": False,
                },
            ],
            "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
            "posterior": [{"deck": "海盗战", "prob": 0.8}],
            "warnings": [],
        }

    advisor = _MockAdvisor(adv_handler)
    emitted: list[dict] = []
    llm = _make_llm(llm_handler)
    orch = WildHybridOrchestrator(
        local_advisor=advisor,
        llm_client=llm,
        hsdata_catalog=catalog,
        emit_fn=emitted.append,
        async_phase2=False,
    )

    req1 = _base_advise_req(req_id="r1", match_id=1, turn=3)
    orch.handle_message(req1)

    assert len(emitted) == 2
    p1, p2 = emitted
    assert p1["phase"] == "local_fast" and p1["final"] is False
    assert p1["decisionSource"] == "本地快推 · 等待融合..."
    assert p2["phase"] == "llm_fused" and p2["final"] is True
    assert p2["decisionSource"] == "狂野·策略融合"
    assert p2["fusionTier"] == "tier1"
    assert p2["chosenLineId"] == "L2"
    assert p2["rerankerChanged"] is True
    assert p2["line"][0]["source"] == "CS3_008"
    # BattleTag sanitization in both outgoing prompt and returned reason
    assert "TestOwner#1234" not in captured_prompts[0]
    assert "EnemyTag#9999" not in captured_prompts[0]
    assert "sk-test-valid-secret-key" not in captured_prompts[0]
    assert "TestOwner#1234" not in p2["reason"]
    assert "EnemyTag#9999" not in p2["reason"]
    # L3 (winProb 0.30, diff > 0.08) must NOT be offered as an allowed candidate
    assert "L3" not in captured_prompts[0]
    assert "宝藏经销商" in captured_prompts[0] and "血帆桨手" in captured_prompts[0]

    # Follow-up step in the same match & turn hits WildTurnPlan without calling C# or LLM!
    req2 = _base_advise_req(req_id="r2", match_id=1, turn=3)
    req2["ownHero"]["usedMana"] = 1
    req2["ownCardsPlayedThisTurn"] = 1
    req2["ownHand"] = [{"entityId": 31, "cardId": "TOY_518", "cost": 1}]
    req2["legalActions"] = [
        req2["legalActions"][0],
        req2["legalActions"][1],
        req2["legalActions"][3],
    ]
    advisor_calls_before = len(advisor.calls)
    llm_calls_before = llm.cost_guard.session_calls
    orch.handle_message(req2)

    assert len(emitted) == 3
    p3 = emitted[2]
    assert p3["final"] is True
    assert p3["planReused"] is True
    assert p3["decisionSource"] == "狂野·回合计划跟步"
    assert p3["line"][0]["type"] == "MINION_ATTACK"
    assert p3["line"][0]["targetEntityId"] == 21
    assert len(advisor.calls) == advisor_calls_before
    assert llm.cost_guard.session_calls == llm_calls_before

    # Match boundary change resets CostGuard match counters and clears WildTurnPlan
    req_next_match = _base_advise_req(req_id="r3", match_id=2, turn=1)
    orch._save_turn_plan(req1, adv_handler(req1), adv_handler(req1)["topLines"][1], "keep")
    assert orch.turn_plan is not None
    orch._handle_match_boundary(req_next_match)
    assert orch.turn_plan is None
    assert llm.cost_guard.match_calls == 0


def test_tier1_rejects_out_of_bound_line_id_and_falls_back(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)

    def llm_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"chosenLineId": "L3", "reason": "bad"})}}]},
        )

    def adv_handler(_req: dict) -> dict:
        return {
            "ok": True,
            "type": "advise",
            "lethal": False,
            "winProb": 0.56,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
            "topLines": [
                {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 0.24, "delta": 0.0, "winProb": 0.56, "touchedMetadataOnly": False},
                {"id": "L2", "line": [{"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}], "score": 0.20, "delta": -0.04, "winProb": 0.55, "touchedMetadataOnly": False},
                {"id": "L3", "line": [{"type": "END_TURN", "source": "", "sourceEntityId": 0, "targetEntityId": 0}], "score": -0.9, "delta": -1.14, "winProb": 0.28, "touchedMetadataOnly": False},
            ],
            "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
            "warnings": [],
        }

    emitted: list[dict] = []
    llm = _make_llm(llm_handler)
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=llm,
        hsdata_catalog=catalog,
        emit_fn=emitted.append,
        async_phase2=False,
    )
    orch.handle_message(_base_advise_req(req_id="bad-l3"))

    assert [e["phase"] for e in emitted] == ["local_fast", "local_fallback"]
    assert emitted[1]["final"] is True
    assert emitted[1]["decisionSource"] == "本地回退（云端异常/超时）"
    assert emitted[1]["line"][0]["source"] == "TOY_518"
    assert llm.cost_guard.error_streak == 1


def test_tier2_missing_card_correction_and_illegal_action_rejection(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)
    captured: list[str] = []

    def adv_handler(_req: dict) -> dict:
        return {
            "ok": True,
            "type": "advise",
            "lethal": False,
            "winProb": 0.48,
            "line": [{"type": "END_TURN", "source": "", "sourceEntityId": 0, "targetEntityId": 0}],
            "topLines": [
                {"id": "L1", "line": [{"type": "END_TURN", "source": "", "sourceEntityId": 0, "targetEntityId": 0}], "score": -0.1, "delta": 0.0, "winProb": 0.48, "touchedMetadataOnly": True}
            ],
            "fidelity": {"highFidelity": False, "metadataOnlyCount": 1, "metadataOnlyCards": ["WILD_META_SPELL"], "touchedByTopLine": True},
            "warnings": ["手牌 WILD_META_SPELL 使用 MetadataOnly 无副作用近似"],
        }

    req = _base_advise_req(req_id="t2-ok")
    req["legalActions"].append({
        "actionId": "A4",
        "type": "PLAY_CARD",
        "sourceEntityId": 39,
        "sourceCardId": "WILD_META_SPELL",
        "targets": [{"entityId": 50, "cardId": "CS2_182", "side": "enemy", "zone": "PLAY"}],
    })

    def llm_valid(request: httpx.Request) -> httpx.Response:
        captured.append(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({
                "actionId": "A4",
                "targetEntityId": 50,
                "reason": "使用狂野解场法术解掉敌方4/5随从并过牌",
            })}}]},
        )

    emitted: list[dict] = []
    llm = _make_llm(llm_valid)
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=llm,
        hsdata_catalog=catalog,
        wild_overlay_ids={"WILD_META_SPELL"},
        emit_fn=emitted.append,
        async_phase2=False,
    )
    orch.handle_message(req)

    assert len(emitted) == 2
    assert emitted[0]["phase"] == "local_fast" and emitted[0]["final"] is False
    assert emitted[0]["decisionSource"] == "本地快推（含未实现卡）· 等待LLM修正..."
    assert emitted[1]["phase"] == "llm_fused" and emitted[1]["final"] is True
    assert emitted[1]["decisionSource"] == "狂野·缺卡修正"
    assert emitted[1]["fusionTier"] == "tier2"
    assert emitted[1]["line"][0]["source"] == "WILD_META_SPELL"
    assert emitted[1]["line"][0]["targetEntityId"] == 50
    assert "对一个敌方随从造成5点伤害并抽一张牌" in captured[0]
    assert llm.cost_guard.session_effective_calls == 1

    # Illegal actionId from LLM must be rejected and fall back cleanly
    def llm_illegal(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"actionId": "A999", "reason": "hallucinated"})}}]},
        )

    emitted_bad: list[dict] = []
    orch_bad = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=_make_llm(llm_illegal),
        hsdata_catalog=catalog,
        emit_fn=emitted_bad.append,
        async_phase2=False,
    )
    orch_bad.handle_message(req)
    assert emitted_bad[1]["phase"] == "local_fallback"
    assert emitted_bad[1]["final"] is True
    assert emitted_bad[1]["decisionSource"] == "本地回退（云端异常/超时）"


def test_preemptive_cancel_drops_stale_phase2_and_preserves_error_streak(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)
    r1_started = threading.Event()
    call_idx = 0

    def slow_llm_handler(request: httpx.Request) -> httpx.Response:
        nonlocal call_idx
        call_idx += 1
        body = json.loads(request.content.decode("utf-8"))
        content = json.dumps(body["messages"], ensure_ascii=False)
        if "回合: T3" in content:
            r1_started.set()
            time.sleep(0.35)
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps({"chosenLineId": "L2", "reason": "stale"})}}]},
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"chosenLineId": "L2", "reason": "fresh"})}}]},
        )

    def adv_handler(_req: dict) -> dict:
        return {
            "ok": True,
            "type": "advise",
            "lethal": False,
            "winProb": 0.56,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
            "topLines": [
                {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 0.24, "delta": 0.0, "winProb": 0.56, "touchedMetadataOnly": False},
                {"id": "L2", "line": [{"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}], "score": 0.20, "delta": -0.04, "winProb": 0.55, "touchedMetadataOnly": False},
            ],
            "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
            "warnings": [],
        }

    emitted: list[dict] = []
    emit_lock = threading.Lock()

    def collect(msg: dict) -> None:
        with emit_lock:
            emitted.append(msg)

    llm = _make_llm(slow_llm_handler, timeout_sec=3.0)
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=llm,
        hsdata_catalog=catalog,
        emit_fn=collect,
        async_phase2=True,
    )

    # 1. Explicit cancel of r1 during slow HTTP call
    orch.handle_message(_base_advise_req(req_id="r1", turn=3))
    assert r1_started.wait(1.0)
    orch.handle_message({"type": "cancel", "reqId": "r1"})
    assert orch.wait_idle(2.0)

    r1_msgs = [m for m in emitted if m.get("reqId") == "r1"]
    assert len(r1_msgs) == 1
    assert r1_msgs[0]["phase"] == "local_fast" and r1_msgs[0]["final"] is False
    assert llm.cost_guard.error_streak == 0

    # 2. Implicit preemption: r1_b (T3) is superseded by r2 (T4)
    r1_started.clear()
    orch.handle_message(_base_advise_req(req_id="r1b", turn=3))
    assert r1_started.wait(1.0)
    orch.handle_message(_base_advise_req(req_id="r2", turn=4))
    assert orch.wait_idle(2.0)

    r1b_msgs = [m for m in emitted if m.get("reqId") == "r1b"]
    r2_msgs = [m for m in emitted if m.get("reqId") == "r2"]
    assert len(r1b_msgs) == 1 and r1b_msgs[0]["final"] is False
    assert [m["phase"] for m in r2_msgs] == ["local_fast", "llm_fused"]
    assert r2_msgs[1]["reason"] == "fresh"
    assert llm.cost_guard.error_streak == 0


def test_cost_guard_roi_circuit_breaker_triggers_fallback(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)

    def llm_noop(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"chosenLineId": "L1", "reason": "同本地"})}}]},
        )

    def adv_handler(_req: dict) -> dict:
        return {
            "ok": True,
            "type": "advise",
            "lethal": False,
            "winProb": 0.56,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
            "topLines": [
                {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 0.24, "delta": 0.0, "winProb": 0.56, "touchedMetadataOnly": False},
                {"id": "L2", "line": [{"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}], "score": 0.20, "delta": -0.04, "winProb": 0.55, "touchedMetadataOnly": False},
            ],
            "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
            "warnings": [],
        }

    guard = CostGuard(max_noop_streak=2, max_usd_per_match=1.0, max_usd_per_session=5.0, max_calls_per_match=20)
    emitted: list[dict] = []
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=_make_llm(llm_noop, cost_guard=guard),
        cost_guard=guard,
        hsdata_catalog=catalog,
        emit_fn=emitted.append,
        async_phase2=False,
    )

    orch.handle_message(_base_advise_req(req_id="roi-1"))
    assert not guard.tripped
    orch.handle_message(_base_advise_req(req_id="roi-2"))
    assert guard.tripped

    emitted.clear()
    orch.handle_message(_base_advise_req(req_id="roi-3"))
    assert len(emitted) == 1
    assert emitted[0]["final"] is True
    assert emitted[0]["decisionSource"] == "已熔断回退本地"
    assert emitted[0]["fusionTier"] == "circuit_open"
    assert emitted[0]["costSummary"]["tripped"] is True


def test_mulligan_and_choose_fusion_with_validation(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)

    def adv_handler(req: dict) -> dict:
        if req["type"] == "mulligan":
            return {
                "ok": True,
                "type": "mulligan",
                "keep": [{"EntityId": 10, "CardId": "TOY_518", "Cost": 1}],
                "replace": [{"EntityId": 11, "CardId": "CS3_008", "Cost": 1}],
            }
        return {
            "ok": True,
            "type": "choose",
            "source": "TEST_DISCOVER",
            "winProb": 0.52,
            "options": [
                {"entityId": 81, "cardId": "TOY_518", "cost": 1, "winProb": 0.52, "recommended": True},
                {"entityId": 82, "cardId": "WILD_META_SPELL", "cost": 2, "winProb": 0.49, "recommended": False},
            ],
        }

    def llm_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        prompt = body["messages"][1]["content"]
        if "起手候选牌" in prompt:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps({"keepEntityIds": [10, 11], "reason": "双1费海盗抢先手节奏"})}}]},
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"chosenIndex": 1, "reason": "狂野解场法术可反制对手场面并过牌"})}}]},
        )

    emitted: list[dict] = []
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=_make_llm(llm_handler),
        hsdata_catalog=catalog,
        wild_overlay_ids={"WILD_META_SPELL"},
        emit_fn=emitted.append,
        async_phase2=False,
    )

    orch.handle_message({
        "type": "mulligan",
        "reqId": "m1",
        "deckName": "不是海盗战",
        "opponentClass": "PRIEST",
        "hasCoin": False,
        "offered": [
            {"entityId": 10, "cardId": "TOY_518", "cost": 1},
            {"entityId": 11, "cardId": "CS3_008", "cost": 1},
        ],
    })
    assert [m["phase"] for m in emitted] == ["local_fast", "llm_fused"]
    assert [c["entityId"] for c in emitted[1]["keep"]] == [10, 11]
    assert emitted[1]["replace"] == []

    emitted.clear()
    orch.handle_message({
        "type": "choose",
        "reqId": "c1",
        "choiceSource": "TEST_DISCOVER",
        "choiceType": "GENERAL",
        "choiceOptions": [
            {"entityId": 81, "cardId": "TOY_518", "cost": 1},
            {"entityId": 82, "cardId": "WILD_META_SPELL", "cost": 2},
        ],
    })
    assert [m["phase"] for m in emitted] == ["local_fast", "llm_fused"]
    assert emitted[1]["fusionTier"] == "tier2"
    assert emitted[1]["options"][0]["cardId"] == "WILD_META_SPELL"
    assert emitted[1]["options"][0]["recommended"] is True

    # Invalid mulligan entityId must fail validation and fall back
    def llm_bad_mull(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"keepEntityIds": [999], "reason": "bad"})}}]},
        )

    emitted_bad: list[dict] = []
    orch_bad = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=_make_llm(llm_bad_mull),
        hsdata_catalog=catalog,
        emit_fn=emitted_bad.append,
        async_phase2=False,
    )
    orch_bad.handle_message({
        "type": "mulligan",
        "reqId": "m-bad",
        "opponentClass": "PRIEST",
        "hasCoin": False,
        "offered": [
            {"entityId": 10, "cardId": "TOY_518", "cost": 1},
            {"entityId": 11, "cardId": "CS3_008", "cost": 1},
        ],
    })
    assert emitted_bad[1]["phase"] == "local_fallback"
    assert emitted_bad[1]["decisionSource"] == "本地回退（云端异常/超时）"


def test_step_matching_conversion_and_thread_safe_stdout():
    actions = [
        {"actionId": "A0", "type": "END_TURN", "sourceEntityId": 0, "sourceCardId": "", "targets": []},
        {
            "actionId": "A1",
            "type": "CHOOSE_ONE",
            "sourceEntityId": 35,
            "sourceCardId": "EX1_164",
            "subOptionIndex": 1,
            "subOptionCardId": "EX1_164b",
            "targets": [{"entityId": 40, "cardId": "TOY_518", "side": "own", "zone": "PLAY"}],
        },
        {
            "actionId": "A2",
            "type": "HERO_ATTACK",
            "sourceEntityId": 20,
            "sourceCardId": "HERO_01",
            "targets": [{"entityId": 21, "cardId": "HERO_08", "side": "enemy", "zone": "HERO"}],
        },
    ]
    assert match_step_to_legal_action(
        {"type": "PLAY_CARD", "source": "EX1_164", "sourceEntityId": 35, "chooseOne": 2, "targetEntityId": 40},
        actions,
    )["actionId"] == "A1"
    assert match_step_to_legal_action(
        {"type": "HERO_ATTACK", "source": "__OWN_HERO__", "target": "__ENEMY_HERO__", "sourceEntityId": 20, "targetEntityId": 21},
        actions,
    )["actionId"] == "A2"

    step = legal_action_to_step(actions[1], 40)
    assert step["type"] == "PLAY_CARD"
    assert step["chooseOne"] == 2
    assert step["source"] == "EX1_164b"
    assert step["targetEntityId"] == 40

    # Concurrent stdout writes must never interleave partial JSON lines
    buf = io.StringIO()
    with patch.object(sys, "stdout", buf):
        threads = [
            threading.Thread(target=lambda idx=i: [write_stdout_json({"idx": idx, "n": j}) for j in range(25)])
            for i in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
    lines = [line for line in buf.getvalue().splitlines() if line]
    assert len(lines) == 200
    for line in lines:
        parsed = json.loads(line)
        assert "idx" in parsed and "n" in parsed

    # chooseOne >= 3 matching (e.g., 4-option Choose One)
    actions_c4 = [
        {
            "actionId": "A3",
            "type": "CHOOSE_ONE",
            "sourceEntityId": 35,
            "sourceCardId": "EX1_164",
            "subOptionIndex": 2,
            "subOptionCardId": "EX1_164c",
            "targets": [],
        }
    ]
    assert match_step_to_legal_action(
        {"type": "PLAY_CARD", "source": "EX1_164", "sourceEntityId": 35, "chooseOne": 3, "targetEntityId": 0},
        actions_c4,
    )["actionId"] == "A3"


def test_main_loads_dotenv_before_cost_guard_from_env(tmp_path: Path):
    call_order: list[str] = []
    dummy_file = tmp_path / "dummy.bin"
    dummy_file.write_text("x", encoding="utf-8")

    def fake_load_dotenv(*_args, **_kwargs):
        call_order.append("load_dotenv")
        return {}

    def fake_from_env(*_args, **_kwargs):
        call_order.append("CostGuard.from_env")
        return CostGuard()

    class _DummyWorker:
        def __init__(self, *_a, **_kw):
            pass

        def reload(self, *_a, **_kw):
            pass

        def close(self):
            pass

    class _DummyServer:
        def __init__(self, *_a, **_kw):
            raise RuntimeError("stop after cost_guard init")

    fake_gpu_mod = type(sys)("autostone_gpu_server")
    fake_gpu_mod.AutoServer = _DummyServer
    fake_gpu_mod.InferenceWorker = _DummyWorker
    fake_gpu_mod.torch = type("T", (), {"set_num_threads": staticmethod(lambda _n: None)})()

    fake_bridge_mod = type(sys)("autostone_advisor_bridge")
    fake_bridge_mod.choose_device = staticmethod(lambda *_a: "cpu")
    fake_bridge_mod.enable_windows_child_cleanup = staticmethod(lambda: None)
    fake_bridge_mod.resolve_dotnet = staticmethod(lambda: "dotnet")

    with (
        patch.object(bridge_mod, "load_dotenv", side_effect=fake_load_dotenv),
        patch.object(bridge_mod.CostGuard, "from_env", side_effect=fake_from_env),
        patch.dict(
            sys.modules,
            {"autostone_gpu_server": fake_gpu_mod, "autostone_advisor_bridge": fake_bridge_mod},
        ),
    ):
        with pytest.raises(RuntimeError, match="stop after cost_guard init"):
            bridge_mod.main(
                [
                    "--ckpt", str(dummy_file),
                    "--worker", str(dummy_file),
                    "--decks", str(dummy_file),
                    "--wild-overlay", str(dummy_file),
                ]
            )
    assert call_order[:2] == ["load_dotenv", "CostGuard.from_env"]


def test_three_consecutive_hallucinations_trip_circuit_without_double_counting(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)
    http_calls = 0

    def llm_hallucinate(_request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({
                    "actionId": "A999",
                    "targetEntityId": "not-an-int",
                    "reason": "hallucinated",
                })}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20},
            },
        )

    def adv_handler(_req: dict) -> dict:
        return {
            "ok": True,
            "type": "advise",
            "lethal": False,
            "winProb": 0.48,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
            "topLines": [
                {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 0.1, "delta": 0.0, "winProb": 0.48, "touchedMetadataOnly": True}
            ],
            "fidelity": {"highFidelity": False, "metadataOnlyCount": 1, "metadataOnlyCards": ["WILD_META_SPELL"], "touchedByTopLine": True},
            "warnings": [],
        }

    guard = CostGuard(
        max_usd_per_match=5.0,
        max_usd_per_session=10.0,
        max_calls_per_match=20,
        max_error_streak=3,
    )
    emitted: list[dict] = []
    llm = _make_llm(llm_hallucinate, cost_guard=guard)
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=llm,
        cost_guard=guard,
        hsdata_catalog=catalog,
        emit_fn=emitted.append,
        async_phase2=False,
    )

    for i in range(1, 4):
        orch.handle_message(_base_advise_req(req_id=f"hal-{i}"))
        assert guard.match_calls == i
        assert guard.session_calls == i
        assert guard.session_success_calls == 0
        assert guard.error_streak == i
        assert guard.match_input_tokens == 100 * i
        assert guard.match_output_tokens == 20 * i
        if i < 3:
            assert not guard.tripped

    assert guard.tripped is True
    assert guard.trip_scope == "session"

    # 4th call must hit circuit_open without calling LLM HTTP
    emitted.clear()
    orch.handle_message(_base_advise_req(req_id="hal-4"))
    assert http_calls == 3
    assert len(emitted) == 1
    assert emitted[0]["fusionTier"] == "circuit_open"
    assert emitted[0]["final"] is True


def test_tier2_phase1_aligns_illegal_step1_and_playable_metadata_only_gating(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)
    llm_calls = 0

    def llm_valid(_request: httpx.Request) -> httpx.Response:
        nonlocal llm_calls
        llm_calls += 1
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": json.dumps({
                    "actionId": "A4",
                    "targetEntityId": 50,
                    "reason": "使用狂野解场法术",
                })}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 15},
            },
        )

    # Local advisor recommends an ILLEGAL step-1 (entityId=999 not in legalActions) and touchedByTopLine=True
    def adv_illegal(_req: dict) -> dict:
        return {
            "ok": True,
            "type": "advise",
            "lethal": False,
            "winProb": 0.45,
            "line": [{"type": "PLAY_CARD", "source": "FAKE_CARD", "sourceEntityId": 999, "targetEntityId": 0}],
            "topLines": [
                {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "FAKE_CARD", "sourceEntityId": 999, "targetEntityId": 0}], "score": 0.1, "delta": 0.0, "winProb": 0.45, "touchedMetadataOnly": True},
                {"id": "L2", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 0.05, "delta": -0.05, "winProb": 0.44, "touchedMetadataOnly": False},
            ],
            "fidelity": {"highFidelity": False, "metadataOnlyCount": 1, "metadataOnlyCards": ["WILD_META_SPELL"], "touchedByTopLine": True},
            "warnings": [],
        }

    req = _base_advise_req(req_id="align-t2")
    req["legalActions"].append({
        "actionId": "A4",
        "type": "PLAY_CARD",
        "sourceEntityId": 39,
        "sourceCardId": "WILD_META_SPELL",
        "targets": [{"entityId": 50, "cardId": "CS2_182", "side": "enemy", "zone": "PLAY"}],
    })

    emitted: list[dict] = []
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_illegal),
        llm_client=_make_llm(llm_valid),
        hsdata_catalog=catalog,
        wild_overlay_ids={"WILD_META_SPELL"},
        emit_fn=emitted.append,
        async_phase2=False,
    )
    orch.handle_message(req)
    assert emitted[0]["phase"] == "local_fast" and emitted[0]["final"] is False
    # Phase 1 MUST be aligned to a legal action (not FAKE_CARD)
    assert match_step_to_legal_action(emitted[0]["line"][0], req["legalActions"], req) is not None
    assert emitted[0]["line"][0]["source"] == "TOY_518"
    assert emitted[1]["phase"] == "llm_fused" and emitted[1]["fusionTier"] == "tier2"

    # P1 #3a: touchedByTopLine=False, clear winrate gap, BUT playable MetadataOnly card in legalActions -> Tier 2!
    def adv_untouched_playable(_req: dict) -> dict:
        return {
            "ok": True,
            "type": "advise",
            "lethal": False,
            "winProb": 0.72,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
            "topLines": [
                {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 0.9, "delta": 0.0, "winProb": 0.72, "touchedMetadataOnly": False},
                {"id": "L2", "line": [{"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}], "score": 0.1, "delta": -0.8, "winProb": 0.50, "touchedMetadataOnly": False},
            ],
            "fidelity": {"highFidelity": True, "metadataOnlyCount": 1, "metadataOnlyCards": ["WILD_META_SPELL"], "touchedByTopLine": False},
            "warnings": ["己方手牌 WILD_META_SPELL 使用 MetadataOnly 无副作用近似"],
        }

    emitted.clear()
    llm_calls = 0
    orch2 = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_untouched_playable),
        llm_client=_make_llm(llm_valid),
        hsdata_catalog=catalog,
        wild_overlay_ids={"WILD_META_SPELL", "TOY_518"},
        emit_fn=emitted.append,
        async_phase2=False,
    )
    orch2.handle_message({**req, "reqId": "playable-meta"})
    assert llm_calls == 1
    assert [m["phase"] for m in emitted] == ["local_fast", "llm_fused"]
    assert emitted[1]["fusionTier"] == "tier2"

    # Unplayable MetadataOnly card (not in legalActions) + built-in implemented card in wild_overlay_ids -> stays Tier 0!
    emitted.clear()
    llm_calls = 0
    req_unplayable = _base_advise_req(req_id="unplayable-meta")
    req_unplayable["ownHand"].append({"entityId": 39, "cardId": "WILD_META_SPELL", "cost": 10})
    orch2.handle_message(req_unplayable)
    assert llm_calls == 0
    assert len(emitted) == 1
    assert emitted[0]["phase"] == "local_fast" and emitted[0]["final"] is True
    assert emitted[0]["fusionTier"] == "tier0"


def test_turn_plan_strict_invalidation_and_minion_play_reuse(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)

    def llm_l2(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"chosenLineId": "L2", "reason": "ok"})}}]},
        )

    def adv_handler(_req: dict) -> dict:
        return {
            "ok": True,
            "type": "advise",
            "lethal": False,
            "winProb": 0.56,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
            "topLines": [
                {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 0.24, "delta": 0.0, "winProb": 0.56, "touchedMetadataOnly": False},
                {
                    "id": "L2",
                    "line": [
                        {"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0},
                        {"type": "MINION_ATTACK", "source": "TOY_518", "sourceEntityId": 40, "target": "__ENEMY_HERO__", "targetEntityId": 21},
                    ],
                    "score": 0.20,
                    "delta": -0.04,
                    "winProb": 0.55,
                    "touchedMetadataOnly": False,
                },
            ],
            "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
            "warnings": [],
        }

    advisor = _MockAdvisor(adv_handler)
    emitted: list[dict] = []
    orch = WildHybridOrchestrator(
        local_advisor=advisor,
        llm_client=_make_llm(llm_l2),
        hsdata_catalog=catalog,
        emit_fn=emitted.append,
        async_phase2=False,
    )

    def _seed_plan():
        req1 = _base_advise_req(req_id="seed", match_id=1, turn=3)
        orch._save_turn_plan(req1, adv_handler(req1), adv_handler(req1)["topLines"][1], "keep")
        assert orch.turn_plan is not None
        return req1

    # 1. Expected played minion (eid 32) moves from hand to ownBoard -> valid reuse!
    _seed_plan()
    req_minion_moved = _base_advise_req(req_id="reuse-ok", match_id=1, turn=3)
    req_minion_moved["ownHero"]["usedMana"] = 1
    req_minion_moved["ownCardsPlayedThisTurn"] = 1
    req_minion_moved["ownHand"] = [{"entityId": 31, "cardId": "TOY_518", "cost": 1}]
    req_minion_moved["ownBoard"].append({"entityId": 32, "cardId": "CS3_008", "attack": 2, "health": 1, "damage": 0})
    req_minion_moved["legalActions"] = [req_minion_moved["legalActions"][0], req_minion_moved["legalActions"][3]]
    reused = orch._try_reuse_turn_plan(req_minion_moved)
    assert reused is not None and reused["planReused"] is True

    # 2. Empty legalActions -> invalidate!
    _seed_plan()
    req_no_legal = _base_advise_req(req_id="no-legal", match_id=1, turn=3)
    req_no_legal["ownHero"]["usedMana"] = 1
    req_no_legal["ownHand"] = [{"entityId": 31, "cardId": "TOY_518", "cost": 1}]
    req_no_legal["legalActions"] = []
    assert orch._try_reuse_turn_plan(req_no_legal) is None
    assert orch.turn_plan is None

    # 3. Expected consumed hand card (eid 32) still in hand -> invalidate!
    _seed_plan()
    req_still_in_hand = _base_advise_req(req_id="still-hand", match_id=1, turn=3)
    req_still_in_hand["ownHero"]["usedMana"] = 1
    req_still_in_hand["ownHand"] = [{"entityId": 32, "cardId": "CS3_008", "cost": 1}]  # Played 31 instead of 32!
    assert orch._try_reuse_turn_plan(req_still_in_hand) is None
    assert orch.turn_plan is None

    # 4. Unexpected new minion on enemyBoard (or ownBoard) -> invalidate!
    _seed_plan()
    req_opp_spawn = _base_advise_req(req_id="opp-spawn", match_id=1, turn=3)
    req_opp_spawn["ownHero"]["usedMana"] = 1
    req_opp_spawn["ownHand"] = [{"entityId": 31, "cardId": "TOY_518", "cost": 1}]
    req_opp_spawn["enemyBoard"].append({"entityId": 99, "cardId": "CS2_182", "attack": 1, "health": 1, "damage": 0})
    assert orch._try_reuse_turn_plan(req_opp_spawn) is None
    assert orch.turn_plan is None


def test_mulligan_choose_unexpected_exception_emits_final_fallback_and_stale_plan_ignored(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)

    def adv_handler(req: dict) -> dict:
        if req["type"] == "mulligan":
            return {
                "ok": True,
                "type": "mulligan",
                "keep": [{"EntityId": 10, "CardId": "TOY_518", "Cost": 1}],
                "replace": [{"EntityId": 11, "CardId": "CS3_008", "Cost": 1}],
            }
        return {
            "ok": True,
            "type": "choose",
            "source": "TEST_DISCOVER",
            "winProb": 0.52,
            "options": [
                {"entityId": 81, "cardId": "TOY_518", "cost": 1, "winProb": 0.52, "recommended": True},
                {"entityId": 82, "cardId": "WILD_META_SPELL", "cost": 2, "winProb": 0.50, "recommended": False},
            ],
        }

    def llm_ok(request: httpx.Request) -> httpx.Response:
        prompt = request.content.decode("utf-8")
        if "起手候选牌" in prompt:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": json.dumps({"keepEntityIds": [10], "reason": "ok"})}}]},
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"chosenIndex": 0, "reason": "ok"})}}]},
        )

    emitted: list[dict] = []
    guard = CostGuard(max_error_streak=5)
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=_make_llm(llm_ok, cost_guard=guard),
        cost_guard=guard,
        hsdata_catalog=catalog,
        emit_fn=emitted.append,
        async_phase2=False,
    )

    with patch.object(guard, "record_success", side_effect=RuntimeError("boom")):
        orch.handle_message({
            "type": "mulligan",
            "reqId": "m-crash",
            "opponentClass": "PRIEST",
            "hasCoin": False,
            "offered": [
                {"entityId": 10, "cardId": "TOY_518", "cost": 1},
                {"entityId": 11, "cardId": "CS3_008", "cost": 1},
            ],
        })
        assert emitted[-1]["phase"] == "local_fallback"
        assert emitted[-1]["final"] is True
        assert "RuntimeError" in emitted[-1]["reason"]

        emitted.clear()
        orch.handle_message({
            "type": "choose",
            "reqId": "c-crash",
            "choiceSource": "TEST_DISCOVER",
            "choiceType": "GENERAL",
            "choiceOptions": [
                {"entityId": 81, "cardId": "TOY_518", "cost": 1},
                {"entityId": 82, "cardId": "WILD_META_SPELL", "cost": 2},
            ],
        })
        assert emitted[-1]["phase"] == "local_fallback"
        assert emitted[-1]["final"] is True
        assert "RuntimeError" in emitted[-1]["reason"]

    # Stale token must NOT overwrite or clear a newer turn_plan in _save_turn_plan
    req1 = _base_advise_req(req_id="newer", match_id=1, turn=3)
    token_new, cancel_new = orch._next_req_token("newer")
    token_old = "stale"
    cancel_old = threading.Event()
    cancel_old.set()
    line_obj = {
        "id": "L2",
        "line": [
            {"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0},
            {"type": "END_TURN", "source": "", "sourceEntityId": 0, "targetEntityId": 0},
        ],
        "winProb": 0.55,
        "score": 0.2,
    }
    orch._save_turn_plan(req1, {"winProb": 0.55}, line_obj, "new", token=token_new, cancel_event=cancel_new)
    assert orch.turn_plan is not None
    # Attempting to clear with stale token must be ignored
    orch._save_turn_plan(req1, {"winProb": 0.55}, {"line": []}, "stale", token=token_old, cancel_event=cancel_old)
    assert orch.turn_plan is not None


def test_csharp_advisor_client_closes_subprocess_on_bad_handshake(tmp_path: Path):
    class _FakeProc:
        def __init__(self) -> None:
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("not-json-handshake\n")
            self.stderr = io.StringIO("")
            self.terminated = False
            self._alive = True

        def poll(self):
            return None if self._alive else 0

        def wait(self, timeout=None):
            self._alive = False
            return 0

        def terminate(self):
            self.terminated = True
            self._alive = False

        def kill(self):
            self._alive = False

    fake_proc = _FakeProc()
    with patch("wild.wild_hybrid_bridge.subprocess.Popen", return_value=fake_proc):
        with pytest.raises(ValueError):
            CSharpAdvisorClient(["dummy"], tmp_path)
    assert fake_proc.stdin.closed
    assert fake_proc.stdout.closed
    assert fake_proc.stderr.closed
    assert fake_proc.poll() == 0


def test_tier0_decided_game_skips_llm_but_protects_secrets_and_missing_cards(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)
    http_calls = 0

    def llm_handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        body = json.loads(request.content.decode("utf-8"))
        prompt_text = json.dumps(body["messages"], ensure_ascii=False)
        if "legalActions" in prompt_text or "MetadataOnly" in prompt_text:
            content = json.dumps({"actionId": "A4", "targetEntityId": 50, "reason": "补全缺失卡"})
        else:
            content = json.dumps({"chosenLineId": "L1", "reason": "高优防奥秘"})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 90, "completion_tokens": 20},
            },
        )

    def adv_handler(req: dict) -> dict:
        mode = req["_mode"]
        if mode == "win_96":
            return {
                "ok": True, "type": "advise", "lethal": False, "winProb": 0.96,
                "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
                "topLines": [
                    {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 3.0, "delta": 0.0, "winProb": 0.96, "touchedMetadataOnly": False},
                    {"id": "L2", "line": [{"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}], "score": 2.6, "delta": -0.4, "winProb": 0.93, "touchedMetadataOnly": False},
                    {"id": "L3", "line": [{"type": "END_TURN", "source": "", "sourceEntityId": 0, "targetEntityId": 0}], "score": 1.0, "delta": -2.0, "winProb": 0.70, "touchedMetadataOnly": False},
                ],
                "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
                "warnings": [],
            }
        if mode == "loss_04":
            return {
                "ok": True, "type": "advise", "lethal": False, "winProb": 0.04,
                "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
                "topLines": [
                    {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": -3.0, "delta": 0.0, "winProb": 0.04, "touchedMetadataOnly": False},
                    {"id": "L2", "line": [{"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}], "score": -3.2, "delta": -0.2, "winProb": 0.07, "touchedMetadataOnly": False},
                ],
                "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
                "warnings": [],
            }
        if mode == "win_96_gap90":
            return {
                "ok": True, "type": "advise", "lethal": False, "winProb": 0.96,
                "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
                "topLines": [
                    {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 3.0, "delta": 0.0, "winProb": 0.96, "touchedMetadataOnly": False},
                    {"id": "L2", "line": [{"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}], "score": 2.2, "delta": -0.8, "winProb": 0.90, "touchedMetadataOnly": False},
                ],
                "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
                "warnings": [],
            }
        # mode == "win_96_meta": playable/touched MetadataOnly even at 96% -> must still run Tier 2!
        return {
            "ok": True, "type": "advise", "lethal": False, "winProb": 0.96,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}],
            "topLines": [
                {"id": "L1", "line": [{"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}], "score": 3.0, "delta": 0.0, "winProb": 0.96, "touchedMetadataOnly": True},
                {"id": "L2", "line": [{"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}], "score": 2.6, "delta": -0.4, "winProb": 0.94, "touchedMetadataOnly": True},
            ],
            "fidelity": {"highFidelity": False, "metadataOnlyCount": 1, "metadataOnlyCards": ["WILD_META_SPELL"], "touchedByTopLine": True},
            "warnings": [],
        }

    emitted: list[dict] = []
    guard = CostGuard(max_usd_per_match=5.0, max_usd_per_session=10.0, max_calls_per_match=20, max_noop_streak=6)
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=_make_llm(llm_handler, cost_guard=guard),
        cost_guard=guard,
        hsdata_catalog=catalog,
        wild_overlay_ids={"WILD_META_SPELL"},
        emit_fn=emitted.append,
        async_phase2=False,
    )

    # 1. 96% decided win, high-fidelity, no secrets -> Tier 0 skip LLM and preserve ROI noop_streak
    orch.handle_message({**_base_advise_req(req_id="decided-96", secrets=0), "_mode": "win_96"})
    assert http_calls == 0
    assert guard.noop_streak == 0
    assert emitted[-1]["final"] is True
    assert emitted[-1]["fusionTier"] == "tier0"
    assert emitted[-1]["decisionSource"] == "狂野·本地快路径"
    assert "局势已定" in emitted[-1]["reason"]

    # 2. 4% decided loss, high-fidelity, no secrets -> Tier 0 skip LLM
    emitted.clear()
    orch.handle_message({**_base_advise_req(req_id="decided-04", secrets=0), "_mode": "loss_04"})
    assert http_calls == 0
    assert guard.noop_streak == 0
    assert emitted[-1]["final"] is True
    assert emitted[-1]["fusionTier"] == "tier0"
    assert "局势已定" in emitted[-1]["reason"]

    # 3. 96% win BUT enemy has a secret -> MUST still trigger Tier 1 LLM!
    emitted.clear()
    orch.handle_message({**_base_advise_req(req_id="secret-96", secrets=1), "_mode": "win_96"})
    assert http_calls == 1
    assert [m["phase"] for m in emitted] == ["local_fast", "llm_fused"]
    assert emitted[-1]["fusionTier"] == "tier1"

    # 4. 96% win BUT MetadataOnly card touched -> MUST still trigger Tier 2 LLM!
    emitted.clear()
    req_meta = {**_base_advise_req(req_id="meta-96", secrets=0), "_mode": "win_96_meta"}
    req_meta["legalActions"].append({
        "actionId": "A4",
        "type": "PLAY_CARD",
        "sourceEntityId": 39,
        "sourceCardId": "WILD_META_SPELL",
        "targets": [{"entityId": 50, "cardId": "CS2_182", "side": "enemy", "zone": "PLAY"}],
    })
    orch.handle_message(req_meta)
    assert http_calls == 2
    assert [m["phase"] for m in emitted] == ["local_fast", "llm_fused"]
    assert emitted[-1]["fusionTier"] == "tier2"

    # 5. 96% win with L2=0.90 (< 0.92, diff=0.06 < 0.07) -> not decided, triggers Tier 1
    emitted.clear()
    orch.handle_message({**_base_advise_req(req_id="gap90-96", secrets=0), "_mode": "win_96_gap90"})
    assert http_calls == 3
    assert emitted[-1]["fusionTier"] == "tier1"


def test_parse_explicit_prob_rejects_invalid_values():
    assert _parse_explicit_prob(None) is None
    assert _parse_explicit_prob(True) is None
    assert _parse_explicit_prob(False) is None
    assert _parse_explicit_prob("0.5") is None
    assert _parse_explicit_prob(float("nan")) is None
    assert _parse_explicit_prob(float("inf")) is None
    assert _parse_explicit_prob(float("-inf")) is None
    assert _parse_explicit_prob(-0.01) is None
    assert _parse_explicit_prob(1.01) is None
    assert _parse_explicit_prob(0) == 0.0
    assert _parse_explicit_prob(1) == 1.0
    assert _parse_explicit_prob(0.95) == 0.95


def test_tier0_decided_game_and_lethal_boundary_hardening(tmp_path: Path):
    catalog = _write_test_hsdata(tmp_path)
    http_calls = 0

    def llm_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        content = json.dumps({"chosenLineId": "L1", "reason": "边界回退仲裁"})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": content}}],
                "usage": {"prompt_tokens": 80, "completion_tokens": 15},
            },
        )

    def adv_handler(req: dict) -> dict:
        mode = req["_mode"]
        l1 = {"type": "PLAY_CARD", "source": "TOY_518", "sourceEntityId": 31, "targetEntityId": 0}
        l2 = {"type": "PLAY_CARD", "source": "CS3_008", "sourceEntityId": 32, "targetEntityId": 0}
        if mode == "winprob_none":
            return {
                "ok": True, "type": "advise", "lethal": False, "winProb": None, "neuralWinProb": None,
                "line": [l1],
                "topLines": [
                    {"id": "L1", "line": [l1], "score": None, "delta": 0.0, "winProb": None, "touchedMetadataOnly": False},
                    {"id": "L2", "line": [l2], "score": None, "delta": 0.0, "winProb": None, "touchedMetadataOnly": False},
                ],
                "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
                "warnings": [],
            }
        if mode == "missing_l2_winprob":
            return {
                "ok": True, "type": "advise", "lethal": False, "winProb": 0.96,
                "line": [l1],
                "topLines": [
                    {"id": "L1", "line": [l1], "score": 3.0, "delta": 0.0, "winProb": 0.96, "touchedMetadataOnly": False},
                    {"id": "L2", "line": [l2], "score": 2.5, "delta": -0.5, "touchedMetadataOnly": False},
                ],
                "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
                "warnings": [],
            }
        if mode == "missing_fidelity":
            return {
                "ok": True, "type": "advise", "lethal": False, "winProb": 0.96,
                "line": [l1],
                "topLines": [
                    {"id": "L1", "line": [l1], "score": 3.0, "delta": 0.0, "winProb": 0.96, "touchedMetadataOnly": False},
                    {"id": "L2", "line": [l2], "score": 2.6, "delta": -0.4, "winProb": 0.93, "touchedMetadataOnly": False},
                ],
                "warnings": [],
            }
        if mode == "meta_count_nonzero":
            return {
                "ok": True, "type": "advise", "lethal": False, "winProb": 0.96,
                "line": [l1],
                "topLines": [
                    {"id": "L1", "line": [l1], "score": 3.0, "delta": 0.0, "winProb": 0.96, "touchedMetadataOnly": False},
                    {"id": "L2", "line": [l2], "score": 2.6, "delta": -0.4, "winProb": 0.93, "touchedMetadataOnly": False},
                ],
                "fidelity": {"highFidelity": True, "metadataOnlyCount": 1, "metadataOnlyCards": [], "touchedByTopLine": False},
                "warnings": [],
            }
        if mode == "neural_disagrees":
            return {
                "ok": True, "type": "advise", "lethal": False, "winProb": 0.96, "neuralWinProb": 0.52,
                "line": [l1],
                "topLines": [
                    {"id": "L1", "line": [l1], "score": 3.0, "delta": 0.0, "winProb": 0.96, "touchedMetadataOnly": False},
                    {"id": "L2", "line": [l2], "score": 2.6, "delta": -0.4, "winProb": 0.93, "touchedMetadataOnly": False},
                ],
                "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
                "warnings": [],
            }
        if mode == "neural_agrees":
            return {
                "ok": True, "type": "advise", "lethal": False, "winProb": 0.96, "neuralWinProb": 0.97,
                "line": [l1],
                "topLines": [
                    {"id": "L1", "line": [l1], "score": 3.0, "delta": 0.0, "winProb": 0.96, "touchedMetadataOnly": False},
                    {"id": "L2", "line": [l2], "score": 2.6, "delta": -0.4, "winProb": 0.93, "touchedMetadataOnly": False},
                ],
                "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
                "warnings": [],
            }
        # mode == "lethal_high_risk"
        return {
            "ok": True, "type": "advise", "lethal": True, "winProb": 0.99,
            "line": [l1],
            "topLines": [
                {"id": "L1", "line": [l1], "score": 4.0, "delta": 0.0, "winProb": 0.99, "touchedMetadataOnly": False},
                {"id": "L2", "line": [l2], "score": 3.8, "delta": -0.2, "winProb": 0.97, "touchedMetadataOnly": False},
            ],
            "fidelity": {"highFidelity": True, "metadataOnlyCount": 0, "metadataOnlyCards": [], "touchedByTopLine": False},
            "warnings": [],
        }

    emitted: list[dict] = []
    guard = CostGuard(max_usd_per_match=5.0, max_usd_per_session=10.0, max_calls_per_match=20, max_noop_streak=10)
    orch = WildHybridOrchestrator(
        local_advisor=_MockAdvisor(adv_handler),
        llm_client=_make_llm(llm_handler, cost_guard=guard),
        cost_guard=guard,
        hsdata_catalog=catalog,
        emit_fn=emitted.append,
        async_phase2=False,
    )

    # 1. winProb: None must not crash
    orch.handle_message({**_base_advise_req(req_id="wp-none"), "_mode": "winprob_none"})
    assert http_calls == 1
    assert emitted[-1]["final"] is True
    assert emitted[-1]["fusionTier"] == "tier1"

    # 2. Missing L2.winProb must NOT trigger decided_game (goes to Tier 1)
    emitted.clear()
    orch.handle_message({**_base_advise_req(req_id="no-l2-wp"), "_mode": "missing_l2_winprob"})
    assert http_calls == 2
    assert emitted[-1]["fusionTier"] == "tier1"

    # 3. Missing fidelity must fail-closed (does NOT trigger decided_game)
    emitted.clear()
    orch.handle_message({**_base_advise_req(req_id="no-fidelity"), "_mode": "missing_fidelity"})
    assert http_calls == 3
    assert emitted[-1]["fusionTier"] == "tier1"

    # 4. metadataOnlyCount > 0 must NOT trigger decided_game
    emitted.clear()
    orch.handle_message({**_base_advise_req(req_id="meta-cnt"), "_mode": "meta_count_nonzero"})
    assert http_calls == 4
    assert emitted[-1]["fusionTier"] == "tier1"

    # 5. neuralWinProb disagrees (0.52 vs 0.96) -> must NOT trigger decided_game
    emitted.clear()
    orch.handle_message({**_base_advise_req(req_id="neural-diff"), "_mode": "neural_disagrees"})
    assert http_calls == 5
    assert emitted[-1]["fusionTier"] == "tier1"

    # 6. isOwnTurn=False -> must NOT trigger decided_game
    emitted.clear()
    orch.handle_message({**_base_advise_req(req_id="not-own-turn"), "isOwnTurn": False, "_mode": "neural_agrees"})
    assert http_calls == 6
    assert emitted[-1]["fusionTier"] == "tier1"

    # 7. neuralWinProb agrees (0.97 >= 0.95) & isOwnTurn=True -> triggers decided_game Tier 0
    emitted.clear()
    orch.handle_message({**_base_advise_req(req_id="neural-ok"), "isOwnTurn": True, "_mode": "neural_agrees"})
    assert http_calls == 6
    assert emitted[-1]["fusionTier"] == "tier0"
    assert "局势已定" in emitted[-1]["reason"]

    # 8. lethal with high_risk (enemyQuests non-empty) must NOT skip via lethal Tier 0 fast path
    emitted.clear()
    orch.handle_message({
        **_base_advise_req(req_id="lethal-quest"),
        "enemyQuests": [{"cardId": "ULD_131", "progress": 3, "total": 4}],
        "_mode": "lethal_high_risk",
    })
    assert http_calls == 7
    assert emitted[-1]["fusionTier"] == "tier1"
