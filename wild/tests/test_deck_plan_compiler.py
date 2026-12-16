"""Unit tests for Layer 2 offline deck strategy plan compiler (wild/deck_plan_compiler.py)."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys
from unittest.mock import patch

import httpx
import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from wild.cost_guard import CostGuard  # noqa: E402
from wild.deck_plan_compiler import (  # noqa: E402
    ALLOWED_BLUNDER_CONDITIONS,
    ALLOWED_ROLES,
    BOARD_CONTROL_BIAS_RANGE,
    FACE_PUSH_BIAS_RANGE,
    HERO_POWER_FLOAT_PENALTY_RANGE,
    MAX_COMPILATION_TOKENS,
    MUST_KILL_BONUS_RANGE,
    SETUP_BONUS_RANGE,
    DeckSpec,
    compile_deck_plans,
    load_decks_from_json,
    main as compiler_main,
    sanitize_deck_plan,
)
from wild.hsdata_catalog import HsdataCatalog  # noqa: E402
from wild.llm_client import (  # noqa: E402
    DEFAULT_LLM_MODEL,
    DEFAULT_OFFLINE_LLM_MODEL,
    MODEL_PRICING_USD_PER_1M,
    WildLLMClient,
    resolve_live_llm_model,
    resolve_model_pricing,
    resolve_offline_llm_model,
)


def _encode_varint(value: int) -> bytes:
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            return bytes(out)


def _build_deckstring(fmt: int, hero_dbf: int, cards: list[tuple[int, int]]) -> str:
    buf = bytearray([0])
    buf.extend(_encode_varint(1))
    buf.extend(_encode_varint(fmt))
    buf.extend(_encode_varint(1))
    buf.extend(_encode_varint(hero_dbf))
    ones = [d for d, q in cards if q == 1]
    twos = [d for d, q in cards if q == 2]
    many = [(d, q) for d, q in cards if q > 2]
    for group in (ones, twos):
        buf.extend(_encode_varint(len(group)))
        for d in group:
            buf.extend(_encode_varint(d))
    buf.extend(_encode_varint(len(many)))
    for d, q in many:
        buf.extend(_encode_varint(d))
        buf.extend(_encode_varint(q))
    buf.append(0)
    return base64.b64encode(bytes(buf)).decode("ascii")


def _write_synthetic_hsdata(root: Path) -> Path:
    hsdir = root / "hsdata"
    hsdir.mkdir(parents=True, exist_ok=True)
    (hsdir / "RaceTagMap.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<RaceTagMap build="1"><Race race="PIRATE" tag="2522"/></RaceTagMap>\n',
        encoding="utf-8",
    )
    xml = """<?xml version="1.0" encoding="utf-8"?>
<CardDefs build="999999">
  <Entity CardID="HERO_01" ID="7">
    <Tag enumID="185" type="LocString"><zhCN>加尔鲁什</zhCN><enUS>Garrosh</enUS></Tag>
    <Tag enumID="202" type="Int" value="3"/>
    <Tag enumID="183" type="Int" value="17"/>
    <Tag enumID="199" type="Int" value="10"/>
    <Tag enumID="45" type="Int" value="30"/>
  </Entity>
  <Entity CardID="GVG_075" ID="2067">
    <Tag enumID="185" type="LocString"><zhCN>船载火炮</zhCN><enUS>Ship's Cannon</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>在你召唤一个海盗后，随机对一个敌人造成2点伤害。</zhCN><enUS>After you summon a Pirate, deal 2 damage to a random enemy.</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="48" type="Int" value="2"/>
    <Tag enumID="47" type="Int" value="2"/>
    <Tag enumID="45" type="Int" value="3"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="CFM_637" ID="40465">
    <Tag enumID="185" type="LocString"><zhCN>海盗帕奇斯</zhCN><enUS>Patches the Pirate</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>在你使用一张海盗牌后，从你的牌库中召唤本随从。</zhCN><enUS>After you play a Pirate, summon this minion from your deck.</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="200" type="Int" value="23"/>
    <Tag enumID="48" type="Int" value="1"/>
    <Tag enumID="47" type="Int" value="1"/>
    <Tag enumID="45" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="BT_124" ID="56455">
    <Tag enumID="185" type="LocString"><zhCN>海盗藏品</zhCN><enUS>Corsair Cache</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>抽一张武器牌。使其获得+1/+1。</zhCN><enUS>Draw a weapon. Give it +1/+1.</enUS></Tag>
    <Tag enumID="202" type="Int" value="5"/>
    <Tag enumID="199" type="Int" value="10"/>
    <Tag enumID="48" type="Int" value="2"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="OPP_THREAT_1" ID="90001">
    <Tag enumID="185" type="LocString"><zhCN>敌方核心威胁</zhCN><enUS>Enemy Threat</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>光环威胁随从。</zhCN><enUS>Aura threat.</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="199" type="Int" value="4"/>
    <Tag enumID="48" type="Int" value="3"/>
    <Tag enumID="47" type="Int" value="2"/>
    <Tag enumID="45" type="Int" value="4"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
</CardDefs>
"""
    (hsdir / "CardDefs.xml").write_text(xml, encoding="utf-8")
    return hsdir


def test_sanitize_deck_plan_schema_clamping_and_filtering(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    catalog = HsdataCatalog(hsdata_dir=hsdir, cache_path=tmp_path / "hs_idx.json")
    deck_card_ids = {"GVG_075", "CFM_637", "BT_124"}

    raw_payload = {
        "default_role": "INVALID_AGG",
        "role_switch": {
            "switch_to_control_if_opp_clock_le": 99,
            "switch_to_control_if_own_hp_le": -5,
            "switch_to_beatdown_if_opp_hp_le": "not_int",
            "switch_to_beatdown_if_my_clock_le": 0,
        },
        "setup_cards": [
            {
                "card_id": "GVG_075",
                "bonus": 5.0,
                "min_max_mana": 0,
                "max_max_mana": 15,
                "require_safe": "false",
                "protect_in_top_m": True,
            },
            # Duplicate setup card should be deduplicated
            {
                "card_id": "GVG_075",
                "bonus": 0.2,
                "min_max_mana": 2,
                "max_max_mana": 4,
            },
            # Valid in hsdata, but NOT in this deck -> must be filtered out
            {
                "card_id": "OPP_THREAT_1",
                "bonus": 0.4,
                "min_max_mana": 3,
                "max_max_mana": 6,
            },
            # Hallucinated card_id -> must be filtered out
            {
                "card_id": "HALLUCINATED_999",
                "bonus": 0.4,
                "min_max_mana": 1,
                "max_max_mana": 5,
            },
            # Inverted mana window -> max_max_mana adjusted to >= min_max_mana
            {
                "card_id": "BT_124",
                "bonus": -2.0,
                "min_max_mana": 5,
                "max_max_mana": 2,
                "require_safe": True,
                "protect_in_top_m": False,
            },
        ],
        "must_kill_threats": [
            {"card_id": "OPP_THREAT_1", "bonus": 9.9},
            {"card_id": "GVG_075", "bonus": -1.5},
            {"card_id": "GVG_075", "bonus": 0.3},  # duplicate
            {"card_id": "UNKNOWN_CARD_XYZ", "bonus": 0.3},  # absent from hsdata
        ],
        "avoid_blunder_cards": [
            {
                "card_id": "BT_124",
                "condition": "hold_until_synergy_active",
                "penalty": 3.5,
            },
            {
                "card_id": "GVG_075",
                "condition": "unknown_hallucinated_condition",
                "penalty": 0.5,
            },
            {
                "card_id": "OPP_THREAT_1",  # not in deck
                "condition": "never_heal_enemy_minion",
                "penalty": 0.5,
            },
        ],
        "board_control_bias": 50.0,
        "face_push_bias": -3.0,
        "hero_power_float_penalty": 2.5,
        "strategy_notes": "玩家Alice#1234起手留船载火炮，Authorization: Bearer sk-secretkey9999",
    }

    plan, notes = sanitize_deck_plan(raw_payload, deck_card_ids=deck_card_ids, catalog=catalog)

    assert plan["default_role"] in ALLOWED_ROLES
    assert plan["default_role"] == "tempo"
    assert plan["role_switch"] == {
        "switch_to_control_if_opp_clock_le": 6,
        "switch_to_control_if_own_hp_le": 5,
        "switch_to_beatdown_if_opp_hp_le": 12,
        "switch_to_beatdown_if_my_clock_le": 1,
    }

    assert [s["card_id"] for s in plan["setup_cards"]] == ["GVG_075", "BT_124"]
    assert plan["setup_cards"][0]["bonus"] == pytest.approx(SETUP_BONUS_RANGE[1])
    assert plan["setup_cards"][0]["min_max_mana"] == 1
    assert plan["setup_cards"][0]["max_max_mana"] == 10
    assert plan["setup_cards"][0]["require_safe"] is False
    assert plan["setup_cards"][1]["bonus"] == pytest.approx(SETUP_BONUS_RANGE[0])
    assert plan["setup_cards"][1]["min_max_mana"] == 5
    assert plan["setup_cards"][1]["max_max_mana"] == 5

    assert [t["card_id"] for t in plan["must_kill_threats"]] == ["OPP_THREAT_1", "GVG_075"]
    assert plan["must_kill_threats"][0]["bonus"] == pytest.approx(MUST_KILL_BONUS_RANGE[1])
    assert plan["must_kill_threats"][1]["bonus"] == pytest.approx(MUST_KILL_BONUS_RANGE[0])

    assert len(plan["avoid_blunder_cards"]) == 1
    assert plan["avoid_blunder_cards"][0] == {
        "card_id": "BT_124",
        "condition": "hold_until_synergy_active",
        "penalty": 1.0,
    }
    assert plan["avoid_blunder_cards"][0]["condition"] in ALLOWED_BLUNDER_CONDITIONS

    assert plan["board_control_bias"] == pytest.approx(BOARD_CONTROL_BIAS_RANGE[1])
    assert plan["face_push_bias"] == pytest.approx(FACE_PUSH_BIAS_RANGE[0])
    assert plan["hero_power_float_penalty"] == pytest.approx(HERO_POWER_FLOAT_PENALTY_RANGE[1])

    # strategy_notes is separated from TwoLayerDeckPlan and scrubbed
    assert "strategy_notes" not in plan
    assert "sk-secretkey9999" not in notes
    assert "Alice#1234" not in notes


def test_compile_cache_hit_skips_cloud_and_incremental_merge(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    catalog = HsdataCatalog(hsdata_dir=hsdir, cache_path=tmp_path / "hs_idx.json")
    code_a = _build_deckstring(1, 7, [(2067, 2), (40465, 1), (56455, 2)])
    code_b = _build_deckstring(1, 7, [(2067, 2), (56455, 2)])

    out_path = tmp_path / "wild-deck-plans.json"
    notes_path = tmp_path / "wild-deck-notes.json"

    requests_seen: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        requests_seen.append(body)
        resp_json = {
            "default_role": "beatdown",
            "role_switch": {
                "switch_to_control_if_opp_clock_le": 2,
                "switch_to_control_if_own_hp_le": 10,
                "switch_to_beatdown_if_opp_hp_le": 15,
                "switch_to_beatdown_if_my_clock_le": 3,
            },
            "setup_cards": [
                {
                    "card_id": "GVG_075",
                    "bonus": 0.45,
                    "min_max_mana": 2,
                    "max_max_mana": 6,
                    "require_safe": False,
                    "protect_in_top_m": True,
                }
            ],
            "must_kill_threats": [
                {"card_id": "OPP_THREAT_1", "bonus": 0.30},
                {"card_id": "NOT_IN_HSDATA", "bonus": 0.25},
            ],
            "avoid_blunder_cards": [
                {
                    "card_id": "BT_124",
                    "condition": "avoid_give_opp_resources_unless_ahead_aggro",
                    "penalty": 0.25,
                },
                {
                    "card_id": "BT_124",
                    "condition": "bad_enum",
                    "penalty": 0.50,
                },
            ],
            "board_control_bias": 0.45,
            "face_push_bias": 1.15,
            "hero_power_float_penalty": 0.12,
            "strategy_notes": "船载火炮为核心进攻引擎，优先抢血。",
        }
        return httpx.Response(
            200,
            json={
                "model": "gpt-6.2-sol",
                "choices": [{"message": {"content": json.dumps(resp_json, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 120},
            },
        )

    cg = CostGuard(max_calls_per_match=10, max_usd_per_match=1.0, max_usd_per_session=1.0)
    client = WildLLMClient(
        base_url="https://api.example.com/v1",
        api_key="sk-test-valid-1234",
        model="gpt-6.2-sol",
        cost_guard=cg,
        transport=httpx.MockTransport(handler),
    )

    # 1. First compile for Deck A (even requesting max_tokens=2000 gets capped to <=1000)
    res1 = compile_deck_plans(
        [DeckSpec(name="不是海盗战", deck_code=code_a)],
        out_path=out_path,
        notes_path=notes_path,
        catalog=catalog,
        llm_client=client,
        max_tokens=2000,
    )
    assert len(requests_seen) == 1
    assert requests_seen[0]["max_tokens"] <= MAX_COMPILATION_TOKENS
    assert res1["compiled"] == ["不是海盗战"]
    assert res1["cached"] == []
    assert res1["total_input_tokens"] == 300
    assert res1["total_output_tokens"] == 120
    assert out_path.is_file()
    assert notes_path.is_file()

    saved_book = json.loads(out_path.read_text(encoding="utf-8"))
    assert saved_book["schema_version"] == 1
    assert saved_book["global_must_kill_threats"] == []
    assert set(saved_book["decks"]) == {"不是海盗战"}
    expected_keys = {
        "default_role",
        "role_switch",
        "setup_cards",
        "must_kill_threats",
        "avoid_blunder_cards",
        "board_control_bias",
        "face_push_bias",
        "hero_power_float_penalty",
    }
    assert set(saved_book["decks"]["不是海盗战"]) == expected_keys

    # 2. Second compile WITHOUT --force: cache hit -> 0 HTTP requests, 0 tokens, 0 cost
    res2 = compile_deck_plans(
        [DeckSpec(name="不是海盗战", deck_code=code_a)],
        out_path=out_path,
        notes_path=notes_path,
        catalog=catalog,
        llm_client=client,
        force=False,
    )
    assert len(requests_seen) == 1
    assert res2["compiled"] == []
    assert res2["cached"] == ["不是海盗战"]
    assert res2["total_tokens"] == 0
    assert res2["total_estimated_usd"] == 0.0

    # 3. Incremental merge: compiling [Deck A, Deck B] skips Deck A and compiles only Deck B
    res3 = compile_deck_plans(
        [DeckSpec(name="不是海盗战", deck_code=code_a), DeckSpec(name="测试战士", deck_code=code_b)],
        out_path=out_path,
        notes_path=notes_path,
        catalog=catalog,
        llm_client=client,
        force=False,
    )
    assert len(requests_seen) == 2
    assert res3["cached"] == ["不是海盗战"]
    assert res3["compiled"] == ["测试战士"]
    merged_book = json.loads(out_path.read_text(encoding="utf-8"))
    assert set(merged_book["decks"]) == {"不是海盗战", "测试战士"}

    # 4. --force recompiles Deck A
    res4 = compile_deck_plans(
        [DeckSpec(name="不是海盗战", deck_code=code_a)],
        out_path=out_path,
        notes_path=notes_path,
        catalog=catalog,
        llm_client=client,
        force=True,
    )
    assert len(requests_seen) == 3
    assert res4["compiled"] == ["不是海盗战"]


def test_decks_json_loader_and_cli_smoke(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    code_a = _build_deckstring(1, 7, [(2067, 2), (40465, 1), (56455, 2)])

    decks_map_path = tmp_path / "decks_map.json"
    decks_map_path.write_text(json.dumps({"海盗战A": code_a}, ensure_ascii=False), encoding="utf-8")
    loaded_map = load_decks_from_json(decks_map_path)
    assert loaded_map == [DeckSpec(name="海盗战A", deck_code=code_a, cards=())]

    decks_list_path = tmp_path / "decks_list.json"
    decks_list_path.write_text(
        json.dumps([{"name": "海盗战B", "cards": ["GVG_075", "CFM_637"]}], ensure_ascii=False),
        encoding="utf-8",
    )
    loaded_list = load_decks_from_json(decks_list_path)
    assert loaded_list == [DeckSpec(name="海盗战B", deck_code=None, cards=("GVG_075", "CFM_637"))]

    out_path = tmp_path / "cli_out.json"
    cache_path = tmp_path / "cli_hs_idx.json"

    def cli_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "gpt-6.2-sol",
                "choices": [
                    {
                        "message": {
                            "content": json.dumps(
                                {
                                    "default_role": "combo",
                                    "setup_cards": [{"card_id": "GVG_075", "bonus": 0.4}],
                                    "must_kill_threats": [{"card_id": "OPP_THREAT_1", "bonus": 0.25}],
                                    "avoid_blunder_cards": [],
                                    "board_control_bias": 0.6,
                                    "face_push_bias": 0.9,
                                    "hero_power_float_penalty": 0.1,
                                    "strategy_notes": "测试策略摘要",
                                },
                                ensure_ascii=False,
                            )
                        }
                    }
                ],
                "usage": {"prompt_tokens": 200, "completion_tokens": 80},
            },
        )

    with patch(
        "wild.deck_plan_compiler.WildLLMClient",
        side_effect=lambda **kw: WildLLMClient(
            base_url="https://api.example.com/v1",
            api_key="sk-cli-test-1234",
            model="gpt-6.2-sol",
            cost_guard=kw.get("cost_guard") or CostGuard(),
            transport=httpx.MockTransport(cli_handler),
        ),
    ):
        rc = compiler_main(
            [
                "--decks-json",
                str(decks_map_path),
                "--hsdata-dir",
                str(hsdir),
                "--hsdata-cache",
                str(cache_path),
                "--out",
                str(out_path),
            ]
        )
    assert rc == 0
    out_doc = json.loads(out_path.read_text(encoding="utf-8"))
    assert out_doc["decks"]["海盗战A"]["default_role"] == "combo"


def test_dual_model_resolution_priority_and_pricing_overrides(tmp_path: Path):
    # 1. Default live vs offline models when neither env var is set
    with patch.dict(os.environ, {}, clear=True):
        assert resolve_live_llm_model() == DEFAULT_LLM_MODEL == "gpt-4.1-mini"
        assert resolve_offline_llm_model() == DEFAULT_OFFLINE_LLM_MODEL == "gpt-6.2-sol"

        live_client = WildLLMClient(env_path=tmp_path / "missing.env")
        offline_client = WildLLMClient(offline=True, env_path=tmp_path / "missing.env")
        assert live_client.model == "gpt-4.1-mini"
        assert offline_client.model == "gpt-6.2-sol"
        assert live_client.cost_guard.input_usd_per_1m == pytest.approx(MODEL_PRICING_USD_PER_1M["gpt-4.1-mini"][0])
        assert live_client.cost_guard.output_usd_per_1m == pytest.approx(MODEL_PRICING_USD_PER_1M["gpt-4.1-mini"][1])
        assert offline_client.cost_guard.input_usd_per_1m == pytest.approx(MODEL_PRICING_USD_PER_1M["gpt-6.2-sol"][0])
        assert offline_client.cost_guard.output_usd_per_1m == pytest.approx(MODEL_PRICING_USD_PER_1M["gpt-6.2-sol"][1])

    # 2. HEARTHPILOT_OFFLINE_LLM_MODEL unset -> offline tools fall back to HEARTHPILOT_LLM_MODEL
    with patch.dict(os.environ, {"HEARTHPILOT_LLM_MODEL": "gpt-4o-mini"}, clear=True):
        assert resolve_live_llm_model() == "gpt-4o-mini"
        assert resolve_offline_llm_model() == "gpt-4o-mini"

    # 3. HEARTHPILOT_OFFLINE_LLM_MODEL set -> prioritized for offline compiler while live stays fast
    with patch.dict(
        os.environ,
        {
            "HEARTHPILOT_LLM_MODEL": "gpt-4.1-mini",
            "HEARTHPILOT_OFFLINE_LLM_MODEL": "gpt-6.2-sol",
        },
        clear=True,
    ):
        assert resolve_live_llm_model() == "gpt-4.1-mini"
        assert resolve_offline_llm_model() == "gpt-6.2-sol"

    # 4. Pricing table lookup (including dated variants) and env var overrides
    for model_name in ("gpt-4.1-mini", "gpt-4o-mini", "gpt-4.1", "gpt-6.2-sol"):
        assert resolve_model_pricing(model_name) == MODEL_PRICING_USD_PER_1M[model_name]
    assert resolve_model_pricing("gpt-4.1-mini-2025-04-14") == MODEL_PRICING_USD_PER_1M["gpt-4.1-mini"]
    assert resolve_model_pricing("openai/gpt-4.1") == MODEL_PRICING_USD_PER_1M["gpt-4.1"]

    with patch.dict(
        os.environ,
        {
            "HEARTHPILOT_LLM_MODEL": "gpt-4.1-mini",
            "HEARTHPILOT_LLM_INPUT_USD_PER_1M": "1.23",
            "HEARTHPILOT_LLM_OUTPUT_USD_PER_1M": "4.56",
        },
        clear=True,
    ):
        cg = CostGuard.from_env(model="gpt-4.1-mini")
        assert cg.input_usd_per_1m == pytest.approx(1.23)
        assert cg.output_usd_per_1m == pytest.approx(4.56)

    # 5. compile_deck_plans automatically picks HEARTHPILOT_OFFLINE_LLM_MODEL over HEARTHPILOT_LLM_MODEL
    hsdir = _write_synthetic_hsdata(tmp_path)
    catalog = HsdataCatalog(hsdata_dir=hsdir, cache_path=tmp_path / "prio_idx.json")
    seen_models: list[str] = []

    class _FakeClient:
        def __init__(self, **kw) -> None:
            seen_models.append(kw["model"])
            self.cost_guard = CostGuard()

        def chat(self, *_args, **_kwargs):
            raise RuntimeError("stop after capturing model")

    with (
        patch.dict(
            os.environ,
            {
                "HEARTHPILOT_LLM_MODEL": "gpt-4.1-mini",
                "HEARTHPILOT_OFFLINE_LLM_MODEL": "gpt-6.2-sol",
            },
            clear=True,
        ),
        patch("wild.deck_plan_compiler.load_dotenv", return_value={}),
        patch("wild.deck_plan_compiler.WildLLMClient", side_effect=_FakeClient),
    ):
        with pytest.raises(RuntimeError, match="stop after capturing model"):
            compile_deck_plans(
                [DeckSpec(name="优先级测试", cards=("GVG_075", "CFM_637"))],
                out_path=tmp_path / "prio_out.json",
                catalog=catalog,
            )
    assert seen_models == ["gpt-6.2-sol"]
