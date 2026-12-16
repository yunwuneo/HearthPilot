"""Unit and integration tests for HearthPilot Wild Layer 1, CostGuard, and LLMClient."""

from __future__ import annotations

import base64
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from unittest.mock import patch

import httpx
import numpy as np
import pytest
import torch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
EXP_DIR = REPO_ROOT / "exp"
if str(EXP_DIR) not in sys.path:
    sys.path.insert(0, str(EXP_DIR))

import train_autostone as trainer  # noqa: E402
from wild.cost_guard import CostGuard  # noqa: E402
from wild.hsdata_catalog import HsdataCatalog, clean_card_text, decode_deckstring, resolve_hsdata_dir  # noqa: E402
from wild.llm_client import (  # noqa: E402
    CostGuardTrippedError,
    LLMCancelledError,
    LLMClientError,
    WildLLMClient,
    extract_json_object,
    load_dotenv,
    redact_secrets,
    sanitize_player_names,
)
from wild.wild_embeddings import (  # noqa: E402
    EmbeddingBudgetError,
    WILD_GLOBAL_PROMPTS,
    WILD_SYNTHETIC_ENCHANT_PROMPTS,
    align_embeddings_to_base_space,
    collect_target_prompts,
    expand_checkpoint_stage0,
    generate_wild_embeddings,
    main as wild_embeddings_main,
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


def _build_deckstring(
    fmt: int,
    hero_dbf: int,
    cards: list[tuple[int, int]],
    sideboards: list[tuple[int, int, int]] | None = None,
) -> str:
    buf = bytearray([0])
    buf.extend(_encode_varint(1))  # version 1
    buf.extend(_encode_varint(fmt))
    buf.extend(_encode_varint(1))  # 1 hero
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
    if sideboards:
        buf.append(1)
        sb1 = [(d, o) for d, q, o in sideboards if q == 1]
        sb2 = [(d, o) for d, q, o in sideboards if q == 2]
        sbm = [(d, q, o) for d, q, o in sideboards if q > 2]
        for group in (sb1, sb2):
            buf.extend(_encode_varint(len(group)))
            for d, o in group:
                buf.extend(_encode_varint(d))
                buf.extend(_encode_varint(o))
        buf.extend(_encode_varint(len(sbm)))
        for d, q, o in sbm:
            buf.extend(_encode_varint(q))
            buf.extend(_encode_varint(d))
            buf.extend(_encode_varint(o))
    else:
        buf.append(0)
    return base64.b64encode(bytes(buf)).decode("ascii")


def _write_synthetic_hsdata(root: Path) -> Path:
    hsdir = root / "hsdata"
    hsdir.mkdir(parents=True, exist_ok=True)
    (hsdir / "RaceTagMap.xml").write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<RaceTagMap build="1"><Race race="PIRATE" tag="2522"/><Race race="DRAGON" tag="2523"/></RaceTagMap>\n',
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
  <Entity CardID="BASE_CARD_1" ID="1001">
    <Tag enumID="185" type="LocString"><zhCN>基础海盗</zhCN><enUS>Base Pirate</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>&lt;b&gt;冲锋&lt;/b&gt;。</zhCN><enUS>&lt;b&gt;Charge&lt;/b&gt;.</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="183" type="Int" value="25"/>
    <Tag enumID="199" type="Int" value="10"/>
    <Tag enumID="200" type="Int" value="23"/>
    <Tag enumID="48" type="Int" value="1"/>
    <Tag enumID="47" type="Int" value="1"/>
    <Tag enumID="45" type="Int" value="1"/>
    <Tag enumID="197" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="WILD_NEW_TITAN" ID="2001">
    <Tag enumID="185" type="LocString"><zhCN>狂野泰坦</zhCN><enUS>Wild Titan</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>[x]&lt;b&gt;泰坦&lt;/b&gt;，&lt;b&gt;嘲讽&lt;/b&gt;，&lt;b&gt;圣盾&lt;/b&gt;，&lt;b&gt;吸血&lt;/b&gt;。</zhCN><enUS>&lt;b&gt;Titan&lt;/b&gt;. &lt;b&gt;Taunt&lt;/b&gt;, &lt;b&gt;Divine Shield&lt;/b&gt;, &lt;b&gt;Lifesteal&lt;/b&gt;.</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="183" type="Int" value="1858"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="200" type="Int" value="24"/>
    <Tag enumID="2522" type="Int" value="1"/>
    <Tag enumID="48" type="Int" value="6"/>
    <Tag enumID="47" type="Int" value="5"/>
    <Tag enumID="45" type="Int" value="7"/>
    <Tag enumID="190" type="Int" value="1"/>
    <Tag enumID="194" type="Int" value="1"/>
    <Tag enumID="685" type="Int" value="1"/>
    <Tag enumID="2772" type="Int" value="1"/>
    <Tag enumID="1452" type="Int" value="2002"/>
    <Tag enumID="321" type="Int" value="1"/>
    <PlayRequirement reqID="1" param="0"/>
  </Entity>
  <Entity CardID="WILD_NEW_TITANt" ID="2002">
    <Tag enumID="185" type="LocString"><zhCN>泰坦衍生物</zhCN><enUS>Titan Spark</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>&lt;b&gt;突袭&lt;/b&gt;，&lt;b&gt;复生&lt;/b&gt;。</zhCN><enUS>&lt;b&gt;Rush&lt;/b&gt;, &lt;b&gt;Reborn&lt;/b&gt;.</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="183" type="Int" value="1858"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="48" type="Int" value="1"/>
    <Tag enumID="47" type="Int" value="2"/>
    <Tag enumID="45" type="Int" value="1"/>
    <Tag enumID="791" type="Int" value="1"/>
    <Tag enumID="1085" type="Int" value="1"/>
  </Entity>
  <Entity CardID="WILD_LOC_CARD" ID="2003">
    <Tag enumID="185" type="LocString"><zhCN>狂野地标</zhCN><enUS>Wild Location</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>抽一张牌。</zhCN><enUS>Draw a card.</enUS></Tag>
    <Tag enumID="202" type="Int" value="39"/>
    <Tag enumID="183" type="Int" value="1809"/>
    <Tag enumID="199" type="Int" value="10"/>
    <Tag enumID="48" type="Int" value="2"/>
    <Tag enumID="187" type="Int" value="3"/>
    <Tag enumID="2785" type="Int" value="1"/>
    <Tag enumID="3318" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="WILD_HERO_CARD" ID="2004">
    <Tag enumID="185" type="LocString"><zhCN>狂野英雄牌</zhCN><enUS>Wild Hero</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>&lt;b&gt;战吼：&lt;/b&gt;获得5点护甲值。</zhCN><enUS>&lt;b&gt;Battlecry:&lt;/b&gt; Gain 5 Armor.</enUS></Tag>
    <Tag enumID="202" type="Int" value="3"/>
    <Tag enumID="183" type="Int" value="1626"/>
    <Tag enumID="199" type="Int" value="10"/>
    <Tag enumID="48" type="Int" value="7"/>
    <Tag enumID="292" type="Int" value="5"/>
    <Tag enumID="218" type="Int" value="1"/>
    <Tag enumID="968" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="WILD_SPELL_FIRE" ID="2005">
    <Tag enumID="185" type="LocString"><zhCN>火焰狂野法术</zhCN><enUS>Wild Fire Spell</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>造成$3点伤害。</zhCN><enUS>Deal $3 damage.</enUS></Tag>
    <Tag enumID="202" type="Int" value="5"/>
    <Tag enumID="183" type="Int" value="1578"/>
    <Tag enumID="199" type="Int" value="4"/>
    <Tag enumID="48" type="Int" value="2"/>
    <Tag enumID="1635" type="Int" value="2"/>
    <Tag enumID="1725" type="Int" value="1"/>
    <Tag enumID="1720" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="1"/>
    <PlayRequirement reqID="11" param="0"/>
  </Entity>
</CardDefs>
"""
    (hsdir / "CardDefs.xml").write_text(xml, encoding="utf-8")
    return hsdir


def test_hsdata_resolve_priority_and_cache(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    cache_path = tmp_path / "cache/hsdata_index.json"

    # Explicit arg takes priority over env var
    with patch.dict(os.environ, {"HEARTHPILOT_HSDATA_DIR": str(tmp_path / "nonexistent")}):
        assert resolve_hsdata_dir(hsdir) == hsdir

    with patch.dict(os.environ, {"HEARTHPILOT_HSDATA_DIR": str(hsdir)}):
        assert resolve_hsdata_dir() == hsdir

    cat1 = HsdataCatalog(hsdata_dir=hsdir, cache_path=cache_path)
    assert not cat1.cache_hit
    assert cat1.build == "999999"
    titan = cat1.get("WILD_NEW_TITAN")
    assert titan is not None
    assert titan["dbfId"] == 2001
    assert titan["name_zh"] == "狂野泰坦"
    assert titan["races"] == ["DRAGON", "PIRATE"]
    assert {"TITAN", "TAUNT", "DIVINE_SHIELD", "LIFESTEAL"} <= set(titan["mechanics"])
    assert titan["playRequirements"] == [{"reqID": 1, "param": 0}]

    loc = cat1.get("WILD_LOC_CARD")
    assert loc is not None
    assert loc["cardType"] == "LOCATION"
    assert loc["durability"] == 3
    assert {"LOCATION", "FORGE", "MINIATURIZE"} <= set(loc["mechanics"])

    hero = cat1.get("WILD_HERO_CARD")
    assert hero is not None
    assert hero["armor"] == 5
    assert {"HERO", "BATTLECRY", "START_OF_GAME"} <= set(hero["mechanics"])

    spell = cat1.get("WILD_SPELL_FIRE")
    assert spell is not None
    assert spell["spellSchool"] == "FIRE"
    assert {"QUESTLINE", "TRADEABLE"} <= set(spell["mechanics"])

    # Second load hits JSON cache
    cat2 = HsdataCatalog(hsdata_dir=hsdir, cache_path=cache_path)
    assert cat2.cache_hit
    assert cat2.get("WILD_NEW_TITAN")["dbfId"] == 2001


def test_overlay_gap_report_deckstring_and_prompt_format(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    cache_path = tmp_path / "hsdata_index.json"
    facts_path = tmp_path / "facts.json"
    facts_path.write_text(
        json.dumps({"schemaVersion": 1, "meta": "test-facts", "cards": [{"id": "BASE_CARD_1", "dbf": 1001}]}),
        encoding="utf-8",
    )
    cat = HsdataCatalog(hsdata_dir=hsdir, cache_path=cache_path)

    overlay_path = tmp_path / "wild-metadata-overlay.json"
    overlay = cat.export_overlay(overlay_path, facts_path=facts_path)
    overlay_ids = {c["id"] for c in overlay["cards"]}
    assert "BASE_CARD_1" not in overlay_ids
    assert {"WILD_NEW_TITAN", "WILD_NEW_TITANt", "WILD_LOC_CARD", "WILD_HERO_CARD", "WILD_SPELL_FIRE"} <= overlay_ids

    code = _build_deckstring(1, 7, [(1001, 2), (2001, 1), (2003, 2)], sideboards=[(2004, 1, 2001)])
    pasted = f"### 不是海盗战\n# 职业：战士\n{code}\n"
    decoded = decode_deckstring(pasted)
    assert decoded["name"] == "不是海盗战"
    assert decoded["format"] == 1
    assert (2001, 1) in decoded["cards"]
    assert (2004, 1, 2001) in decoded["sideboards"]

    report = cat.gap_report(deck_code=pasted, facts_path=facts_path)
    assert report["deck_name"] == "不是海盗战"
    assert report["present_count"] == 1
    assert report["missing_count"] == 3
    missing_ids = {m["cardId"] for m in report["missing"]}
    assert missing_ids == {"WILD_NEW_TITAN", "WILD_LOC_CARD", "WILD_HERO_CARD"}

    summary = cat.format_cards_for_prompt(["WILD_NEW_TITAN", "WILD_SPELL_FIRE"], locale="zhCN", max_chars=500)
    assert "<b>" not in summary
    assert "[x]" not in summary
    assert "狂野泰坦" in summary
    assert "造成3点伤害" in summary
    assert len(summary) <= 500


def test_embeddings_dry_run_cloud_budget_cache_and_offline_stage0(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    hs_cache = tmp_path / "hs_cache.json"
    base_emb_path = tmp_path / "base_emb.json"
    embed_cache = tmp_path / "embed_cache.json"
    out_emb = tmp_path / "wild_emb.json"

    rng = np.random.default_rng(7)
    base_vec = rng.standard_normal(16)
    base_vec = (base_vec / np.linalg.norm(base_vec)).tolist()
    base_emb_path.write_text(
        json.dumps({"model": "base-test", "dim": 16, "count": 1, "embeddings": {"BASE_CARD_1": [round(x, 6) for x in base_vec]}}),
        encoding="utf-8",
    )

    # 1. Dry run must make 0 HTTP calls
    dry_stats = generate_wild_embeddings(
        base_embeddings_path=base_emb_path,
        out_path=out_emb,
        cache_path=embed_cache,
        hsdata_dir=hsdir,
        hsdata_cache_path=hs_cache,
        scope="cards",
        cards=["BASE_CARD_1", "WILD_NEW_TITAN"],
        dimensions=16,
        dry_run=True,
    )
    assert dry_stats["dry_run"] is True
    expected_extra = len(WILD_GLOBAL_PROMPTS) + len(WILD_SYNTHETIC_ENCHANT_PROMPTS)
    assert dry_stats["pending_count"] == 1 + expected_extra  # WILD_NEW_TITAN + globals + synthetic enchants
    assert not out_emb.exists()

    # 2. Budget hard-stop before calling API
    with pytest.raises(EmbeddingBudgetError):
        generate_wild_embeddings(
            base_embeddings_path=base_emb_path,
            out_path=out_emb,
            cache_path=embed_cache,
            hsdata_dir=hsdir,
            hsdata_cache_path=hs_cache,
            scope="cards",
            cards=["WILD_NEW_TITAN"],
            dimensions=16,
            max_tokens=5,
            base_url="https://api.example.com/v1",
            api_key="sk-test-valid-1234",
        )

    # 3. Cloud mock transport + resume cache (second call makes 0 HTTP requests)
    http_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal http_calls
        http_calls += 1
        body = json.loads(request.content.decode("utf-8"))
        items = []
        for idx, _txt in enumerate(body["input"]):
            vec = rng.standard_normal(body["dimensions"])
            vec = (vec / np.linalg.norm(vec)).tolist()
            items.append({"index": idx, "embedding": vec})
        return httpx.Response(200, json={"data": items, "usage": {"prompt_tokens": 42}})

    transport = httpx.MockTransport(handler)
    cloud_stats = generate_wild_embeddings(
        base_embeddings_path=base_emb_path,
        out_path=out_emb,
        cache_path=embed_cache,
        hsdata_dir=hsdir,
        hsdata_cache_path=hs_cache,
        scope="cards",
        cards=["WILD_NEW_TITAN"],
        dimensions=16,
        base_url="https://api.example.com/v1",
        api_key="sk-test-valid-1234",
        transport=transport,
    )
    assert http_calls == 1
    assert cloud_stats["actual_tokens"] == 42

    # Second run hits embed_cache.json -> 0 HTTP requests
    cloud_stats_2 = generate_wild_embeddings(
        base_embeddings_path=base_emb_path,
        out_path=out_emb,
        cache_path=embed_cache,
        hsdata_dir=hsdir,
        hsdata_cache_path=hs_cache,
        scope="cards",
        cards=["WILD_NEW_TITAN"],
        dimensions=16,
        base_url="https://api.example.com/v1",
        api_key="sk-test-valid-1234",
        transport=transport,
    )
    assert http_calls == 1
    assert cloud_stats_2["cached_hits"] == 1 + len(WILD_GLOBAL_PROMPTS) + len(WILD_SYNTHETIC_ENCHANT_PROMPTS)

    # 4. Offline fallback + Stage 0 checkpoint expansion preserves old card forward pass
    offline_out = tmp_path / "wild_offline_16.json"
    offline_stats = generate_wild_embeddings(
        base_embeddings_path=base_emb_path,
        out_path=offline_out,
        hsdata_dir=hsdir,
        hsdata_cache_path=hs_cache,
        scope="all_wild",
        offline_fallback=True,
        dimensions=16,
    )
    assert offline_stats["estimated_usd"] == 0.0
    offline_data = json.loads(offline_out.read_text(encoding="utf-8"))
    for cid, vec in offline_data["embeddings"].items():
        assert len(vec) == 16
        assert 0.999 <= math.hypot(*vec) <= 1.001, cid

    cfg = trainer.AutoConfig(
        sem_dim=16, emb_dim=16, d_model=16, n_heads=2, ffn_dim=32,
        history_layers=1, state_layers=1, policy_hidden=16, value_hidden=16,
        dropout=0.0, value_dropout=0.0, history_mode="none",
    )
    torch.manual_seed(42)
    old_vocab = {"BASE_CARD_1": 1}
    sem_init = np.zeros((2, 16), dtype=np.float32)
    sem_init[1] = np.array(base_vec, dtype=np.float32)
    base_model = trainer.AutoStoneNet(2, cfg, sem_init).eval()
    init_ckpt = tmp_path / "init.pt"
    stage0_ckpt = tmp_path / "stage0.pt"
    trainer.save_checkpoint(init_ckpt, base_model, old_vocab)

    exp_info = expand_checkpoint_stage0(init_ckpt=init_ckpt, embeddings_path=offline_out, out_ckpt=stage0_ckpt)
    assert set(WILD_GLOBAL_PROMPTS) <= set(exp_info["wild_globals_present"])
    assert set(WILD_SYNTHETIC_ENCHANT_PROMPTS) <= set(exp_info["synthetic_enchants_present"])
    loaded_model, loaded_vocab = trainer.load_checkpoint(stage0_ckpt, torch.device("cpu"))
    loaded_model.eval()
    assert loaded_vocab["BASE_CARD_1"] == 1
    assert set(WILD_GLOBAL_PROMPTS) <= set(loaded_vocab)
    assert set(WILD_SYNTHETIC_ENCHANT_PROMPTS) <= set(loaded_vocab)
    with torch.inference_mode():
        old_out = base_model.embed_card(torch.tensor([[1]]))
        new_out = loaded_model.embed_card(torch.tensor([[1]]))
        torch.testing.assert_close(old_out, new_out, rtol=0.0, atol=0.0)


def test_cost_guard_budgets_roi_and_error_streaks():
    # 1. Per-match call limit & reset_match behavior
    cg = CostGuard(max_usd_per_match=0.05, max_usd_per_session=0.50, max_calls_per_match=2, max_noop_streak=6, max_error_streak=3)
    assert cg.can_call(100, 50)[0]
    cg.record_success(100, 50, changed_decision=True)
    assert not cg.tripped
    cg.record_success(100, 50, changed_decision=True)
    assert cg.tripped
    assert cg.trip_scope == "match"
    assert not cg.can_call(100, 50)[0]

    cg.reset_match()
    assert not cg.tripped
    assert cg.match_calls == 0
    assert cg.session_calls == 2

    # 2. ROI circuit breaker: 5 noops + 1 effective resets streak; 6 consecutive noops trips
    cg_roi = CostGuard(max_calls_per_match=100, max_usd_per_match=10.0, max_usd_per_session=10.0, max_noop_streak=6)
    for _ in range(5):
        cg_roi.record_success(100, 50, changed_decision=False, fixed_low_fidelity=False)
    assert not cg_roi.tripped
    cg_roi.record_success(100, 50, fixed_low_fidelity=True)
    assert cg_roi.noop_streak == 0
    for _ in range(6):
        cg_roi.record_success(100, 50, changed_decision=False, fixed_low_fidelity=False)
    assert cg_roi.tripped
    assert "ROI" in cg_roi.trip_reason

    # 3. Error streak circuit breaker
    cg_err = CostGuard(max_calls_per_match=100, max_error_streak=3)
    cg_err.record_failure("超时")
    cg_err.record_failure("超时")
    assert not cg_err.tripped
    cg_err.record_failure("JSON 解析失败")
    assert cg_err.tripped
    assert cg_err.trip_scope == "session"


def test_dotenv_redaction_json_and_llm_client_preemption(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        '# comment\nHEARTHPILOT_LLM_BASE_URL="https://api.example.com/v1"\nexport HEARTHPILOT_LLM_MODEL=gpt-6.2-sol # inline\n',
        encoding="utf-8",
    )
    with patch.dict(os.environ, {}, clear=False):
        os.environ.pop("HEARTHPILOT_LLM_BASE_URL", None)
        os.environ.pop("HEARTHPILOT_LLM_MODEL", None)
        loaded = load_dotenv(env_file)
        assert loaded["HEARTHPILOT_LLM_BASE_URL"] == "https://api.example.com/v1"
        assert os.environ["HEARTHPILOT_LLM_MODEL"] == "gpt-6.2-sol"

    sanitized = sanitize_player_names(
        "Alice#1234 对战 Bob#56789，治疗 #4 点生命值，Alice 打出牌",
        own_names=["Alice"],
        opp_names=["Bob"],
    )
    assert "Alice" not in sanitized
    assert "Bob" not in sanitized
    assert "#4" in sanitized  # Hearthstone card healing marker preserved
    assert "You" in sanitized and "Opponent" in sanitized

    secret_msg = redact_secrets("Authorization: Bearer sk-secret123456789 failed", ["sk-secret123456789"])
    assert "sk-secret123456789" not in secret_msg
    assert "[REDACTED]" in secret_msg

    parsed = extract_json_object('分析如下：\n```json\n{"lineIndex": 1, "reason": "保留斩杀"}\n```\n完成。')
    assert parsed == {"lineIndex": 1, "reason": "保留斩杀"}

    # Mock client: verifies sanitized payload, CostGuard tripping on bad JSON, and cancel_event preemption
    seen_bodies: list[dict] = []

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            json={
                "model": "gpt-6.2-sol",
                "choices": [{"message": {"content": '```json\n{"choice": 0, "reason": "抢血"}\n```'}}],
                "usage": {"prompt_tokens": 50, "completion_tokens": 20},
            },
        )

    cg = CostGuard(max_error_streak=2, max_calls_per_match=10)
    client = WildLLMClient(
        base_url="https://api.example.com/v1",
        api_key="sk-secret-key-9999",
        model="gpt-6.2-sol",
        cost_guard=cg,
        transport=httpx.MockTransport(ok_handler),
    )
    res = client.chat_json(
        [{"role": "user", "content": "PlayerOne#1234 vs EnemyTwo#9999"}],
        own_names=["PlayerOne"],
        opp_names=["EnemyTwo"],
    )
    assert res["choice"] == 0
    sent_text = seen_bodies[0]["messages"][0]["content"]
    assert "PlayerOne" not in sent_text and "EnemyTwo" not in sent_text
    assert "1234" not in sent_text and "9999" not in sent_text

    # Preemption via cancel_event must NOT increment error_streak
    def slow_handler(_request: httpx.Request) -> httpx.Response:
        time.sleep(0.3)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    slow_client = WildLLMClient(
        base_url="https://api.example.com/v1",
        api_key="sk-secret-key-9999",
        cost_guard=cg,
        transport=httpx.MockTransport(slow_handler),
    )
    cancel_ev = threading.Event()
    timer = threading.Timer(0.05, cancel_ev.set)
    timer.start()
    try:
        with pytest.raises(LLMCancelledError):
            slow_client.chat([{"role": "user", "content": "hi"}], cancel_event=cancel_ev)
    finally:
        timer.cancel()
    assert cg.error_streak == 0

    # 2 consecutive bad JSON responses trip CostGuard and block the 3rd request without hitting transport
    bad_calls = 0

    def bad_handler(_request: httpx.Request) -> httpx.Response:
        nonlocal bad_calls
        bad_calls += 1
        return httpx.Response(200, json={"choices": [{"message": {"content": "not json at all"}}]})

    bad_client = WildLLMClient(
        base_url="https://api.example.com/v1",
        api_key="sk-secret-key-9999",
        cost_guard=cg,
        transport=httpx.MockTransport(bad_handler),
    )
    for _ in range(2):
        with pytest.raises(LLMClientError):
            bad_client.chat_json([{"role": "user", "content": "hi"}])
    assert cg.tripped
    with pytest.raises(CostGuardTrippedError):
        bad_client.chat_json([{"role": "user", "content": "hi"}])
    assert bad_calls == 2


def test_build_v82_embeddings_has_no_hardcoded_private_url():
    script_text = (REPO_ROOT / "exp/build_v82_embeddings.py").read_text(encoding="utf-8")
    assert "aliyuncs.com" not in script_text
    assert "HEARTHPILOT_EMBED_BASE_URL" in script_text
    assert "OPENAI_BASE_URL" in script_text
    assert "HEARTHPILOT_EMBED_API_KEY" in script_text
    assert "HEARTHPILOT_LLM_API_KEY" in script_text
    assert clean_card_text("<b>Test</b>") == "Test"


def test_dotenv_unconditional_load_when_base_url_already_set(tmp_path: Path):
    env_file = tmp_path / ".env"
    env_file.write_text(
        'HEARTHPILOT_LLM_BASE_URL="https://from-dotenv.example.com/v1"\n'
        'HEARTHPILOT_LLM_API_KEY="sk-dotenv-loaded-1234"\n'
        "HEARTHPILOT_MAX_USD_PER_MATCH=0.25\n",
        encoding="utf-8",
    )
    with patch.dict(
        os.environ,
        {"HEARTHPILOT_LLM_BASE_URL": "https://shell-override.example.com/v1"},
        clear=False,
    ):
        os.environ.pop("HEARTHPILOT_LLM_API_KEY", None)
        os.environ.pop("HEARTHPILOT_MAX_USD_PER_MATCH", None)
        client = WildLLMClient(env_path=env_file)
        # Existing shell var is preserved (override=False), while missing keys from .env ARE loaded
        assert client.base_url == "https://shell-override.example.com/v1"
        assert client.api_key == "sk-dotenv-loaded-1234"
        assert client.cost_guard.max_usd_per_match == pytest.approx(0.25)


def test_battletag_redaction_quotes_parens_colons_cjk_and_healing_marker():
    samples = [
        '"Alice#1234" vs (Bob#123456)',
        "玩家:张三#12345的卡组",
        "ID#12345678",
    ]
    for sample in samples:
        sanitized = sanitize_player_names(sample)
        assert "#" not in sanitized, f"BattleTag leaked in {sanitized!r}"
    assert "的卡组" in sanitize_player_names("玩家:张三#12345的卡组")
    assert '"Player"' in sanitize_player_names('"Alice#1234"')
    assert "(Player)" in sanitize_player_names("(Bob#123456)")

    # Hearthstone healing/damage markers must NOT be redacted
    card_text = "恢复#4点生命值，治疗 #4 点生命值"
    assert sanitize_player_names(card_text) == card_text


def test_usage_null_and_invalid_values_do_not_raise():
    def null_usage_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": None, "completion_tokens": None},
            },
        )

    cg = CostGuard(max_calls_per_match=10)
    client = WildLLMClient(
        base_url="https://api.example.com/v1",
        api_key="sk-test-valid-1234",
        cost_guard=cg,
        transport=httpx.MockTransport(null_usage_handler),
    )
    resp = client.chat([{"role": "user", "content": "hello world"}], expect_json=True)
    assert resp.parsed == {"ok": True}
    assert resp.input_tokens >= 1
    assert resp.output_tokens >= 1


def test_embeddings_usage_null_does_not_raise(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    base_emb_path = tmp_path / "base_emb.json"
    base_emb_path.write_text(
        json.dumps({"model": "base-test", "dim": 8, "count": 1, "embeddings": {"BASE_CARD_1": [0.353553] * 8}}),
        encoding="utf-8",
    )

    def null_usage_embed(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        items = [{"index": i, "embedding": [0.353553] * body["dimensions"]} for i in range(len(body["input"]))]
        return httpx.Response(
            200,
            json={"data": items, "usage": {"prompt_tokens": None, "total_tokens": None}},
        )

    stats = generate_wild_embeddings(
        base_embeddings_path=base_emb_path,
        out_path=tmp_path / "out_emb.json",
        cache_path=tmp_path / "embed_cache.json",
        hsdata_dir=hsdir,
        hsdata_cache_path=tmp_path / "hs_cache.json",
        scope="cards",
        cards=["WILD_NEW_TITAN"],
        dimensions=8,
        base_url="https://api.example.com/v1",
        api_key="sk-test-valid-1234",
        transport=httpx.MockTransport(null_usage_embed),
    )
    assert stats["actual_tokens"] > 0


def test_cost_guard_failure_checks_match_usd_and_cancelled_spend():
    cg = CostGuard(
        max_usd_per_match=0.01,
        max_usd_per_session=1.0,
        max_calls_per_match=100,
        max_error_streak=10,
        input_usd_per_1m=1000.0,
        output_usd_per_1m=1000.0,
    )
    cg.record_failure("超时", input_tokens=20, output_tokens=0)  # $0.02 >= $0.01
    assert cg.tripped
    assert cg.trip_scope == "match"

    # Dispatched cancellation records estimated input tokens without incrementing error_streak
    cg_cancel = CostGuard(
        max_usd_per_match=1.0,
        max_usd_per_session=1.0,
        max_calls_per_match=10,
        max_error_streak=3,
        input_usd_per_1m=1.0,
    )
    started = threading.Event()

    def slow_handler(_request: httpx.Request) -> httpx.Response:
        started.set()
        time.sleep(0.25)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

    client = WildLLMClient(
        base_url="https://api.example.com/v1",
        api_key="sk-test-valid-1234",
        cost_guard=cg_cancel,
        transport=httpx.MockTransport(slow_handler),
    )
    cancel_ev = threading.Event()
    # Pre-dispatch cancel: 0 tokens charged
    cancel_ev.set()
    with pytest.raises(LLMCancelledError):
        client.chat([{"role": "user", "content": "pre-cancel"}], cancel_event=cancel_ev)
    assert cg_cancel.match_calls == 0
    assert cg_cancel.match_input_tokens == 0

    # Post-dispatch cancel: input tokens charged, error_streak stays 0
    cancel_ev.clear()
    timer = threading.Timer(0.05, cancel_ev.set)
    timer.start()
    try:
        with pytest.raises(LLMCancelledError):
            client.chat([{"role": "user", "content": "x" * 90}], cancel_event=cancel_ev)
    finally:
        timer.cancel()
    assert started.is_set()
    assert cg_cancel.error_streak == 0
    assert cg_cancel.match_calls == 1
    assert cg_cancel.match_input_tokens >= 30
    assert cg_cancel.match_usd > 0.0


def test_hsdata_export_overlay_includes_rarity_spellpower_classes_and_heropower(tmp_path: Path):
    hsdir = tmp_path / "hsdata"
    hsdir.mkdir(parents=True, exist_ok=True)
    (hsdir / "RaceTagMap.xml").write_text('<RaceTagMap build="1"/>', encoding="utf-8")
    # Tag 476: 296 = MAGE(4)->8 + PRIEST(6)->32 + WARLOCK(9)->256; primary class WARLOCK(9)
    # Tag 203: 5 = LEGENDARY; Tag 192: 2 = SPELLPOWER +2; Tag 380: 9001 = HERO_POWER dbf
    (hsdir / "CardDefs.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<CardDefs build="123456">
  <Entity CardID="MULTI_SP_MINION" ID="5001">
    <Tag enumID="185" type="LocString"><zhCN>暗金教法强</zhCN><enUS>Kabal Spellweaver</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="183" type="Int" value="25"/>
    <Tag enumID="199" type="Int" value="9"/>
    <Tag enumID="476" type="Int" value="296"/>
    <Tag enumID="203" type="Int" value="5"/>
    <Tag enumID="192" type="Int" value="2"/>
    <Tag enumID="48" type="Int" value="4"/>
    <Tag enumID="47" type="Int" value="3"/>
    <Tag enumID="45" type="Int" value="3"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="WILD_HERO_HP" ID="5002">
    <Tag enumID="185" type="LocString"><zhCN>狂野英雄</zhCN><enUS>Wild Hero HP</enUS></Tag>
    <Tag enumID="202" type="Int" value="3"/>
    <Tag enumID="183" type="Int" value="25"/>
    <Tag enumID="199" type="Int" value="4"/>
    <Tag enumID="203" type="Int" value="5"/>
    <Tag enumID="380" type="Int" value="9001"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
</CardDefs>
""",
        encoding="utf-8",
    )
    facts_path = tmp_path / "facts.json"
    facts_path.write_text('{"schemaVersion": 1, "meta": "test", "cards": []}', encoding="utf-8")
    cat = HsdataCatalog(hsdata_dir=hsdir, cache_path=tmp_path / "idx.json")
    overlay = cat.export_overlay(tmp_path / "overlay.json", facts_path=facts_path)
    by_id = {c["id"]: c for c in overlay["cards"]}
    m = by_id["MULTI_SP_MINION"]
    assert m["rarity"] == "LEGENDARY"
    assert m["spellPower"] == 2
    assert m["classes"] == ["WARLOCK", "MAGE", "PRIEST"]
    assert "heroPowerDbfId" not in m

    h = by_id["WILD_HERO_HP"]
    assert h["rarity"] == "LEGENDARY"
    assert h["spellPower"] == 0
    assert h["classes"] == ["MAGE"]
    assert h["heroPowerDbfId"] == 9001


def test_synthetic_enchants_and_ridge_anchor_alignment(tmp_path: Path):
    required_enchants = {"CS3_008e", "TOY_518e", "REV_332e", "BT_124e", "VAC_938e", "DMF_119e"}
    assert required_enchants <= set(WILD_SYNTHETIC_ENCHANT_PROMPTS)

    hsdir = _write_synthetic_hsdata(tmp_path)
    cat = HsdataCatalog(hsdata_dir=hsdir, cache_path=tmp_path / "hs_idx.json")
    targets = collect_target_prompts(cat, {"BASE_CARD_1": [1.0] + [0.0] * 15}, scope="all_wild")
    assert required_enchants <= set(targets)
    assert set(WILD_GLOBAL_PROMPTS) <= set(targets)

    # Synthetic orthogonal rotation between base space and raw cloud space
    dim = 16
    rng = np.random.default_rng(123)
    q_mat, _ = np.linalg.qr(rng.standard_normal((dim, dim)))

    base_embs: dict[str, list[float]] = {}
    anchor_raw: dict[str, list[float]] = {}
    for i in range(40):
        vec = rng.standard_normal(dim)
        vec /= np.linalg.norm(vec)
        raw = vec @ q_mat + rng.normal(0.0, 0.02, size=dim)
        raw /= np.linalg.norm(raw)
        cid = f"ANCHOR_{i:02d}"
        base_embs[cid] = [round(float(x), 6) for x in vec]
        anchor_raw[cid] = [round(float(x), 6) for x in raw]

    # Raw vectors for two new tokens generated by the rotated model
    true_new = rng.standard_normal(dim)
    true_new /= np.linalg.norm(true_new)
    raw_new_vec = true_new @ q_mat
    raw_new_vec /= np.linalg.norm(raw_new_vec)

    aligned, align_stats = align_embeddings_to_base_space(
        base_embs,
        {"CS3_008e": [round(float(x), 6) for x in raw_new_vec]},
        anchor_raw,
    )
    assert align_stats["anchor_count"] == 40
    assert align_stats["val_cosine"] >= 0.95
    aligned_vec = np.asarray(aligned["CS3_008e"], dtype=np.float64)
    assert 0.999 <= np.linalg.norm(aligned_vec) <= 1.001
    assert float(np.dot(aligned_vec, true_new)) >= 0.95

    with pytest.raises(ValueError):
        align_embeddings_to_base_space(base_embs, {}, {"ONLY_ONE": anchor_raw["ANCHOR_00"]})
    with pytest.raises(ValueError):
        align_embeddings_to_base_space(base_embs, {}, anchor_raw, lam_grid=())

    # End-to-end CLI & generate_wild_embeddings with pre-populated flat anchor_embed_cache.json (0 anchor HTTP calls)
    base_path = tmp_path / "base.json"
    base_path.write_text(
        json.dumps({"model": "text-embedding-v4", "dim": dim, "count": len(base_embs), "embeddings": base_embs}),
        encoding="utf-8",
    )
    anchor_cache_path = tmp_path / "anchor_embed_cache.json"
    anchor_cache_path.write_text(json.dumps(anchor_raw), encoding="utf-8")
    embed_cache_path = tmp_path / "embed_cache.json"
    out_path = tmp_path / "wild_aligned.json"

    http_requests: list[list[str]] = []

    def rotated_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        http_requests.append(list(body["input"]))
        items = []
        for idx, _txt in enumerate(body["input"]):
            raw = true_new @ q_mat
            raw /= np.linalg.norm(raw)
            items.append({"index": idx, "embedding": raw.tolist()})
        return httpx.Response(200, json={"data": items, "usage": {"prompt_tokens": 100}})

    stats = generate_wild_embeddings(
        base_embeddings_path=base_path,
        out_path=out_path,
        cache_path=embed_cache_path,
        anchor_cache_path=anchor_cache_path,
        hsdata_dir=hsdir,
        hsdata_cache_path=tmp_path / "hs_idx.json",
        scope="cards",
        cards=["WILD_NEW_TITAN"],
        dimensions=dim,
        model="text-embedding-3-small",
        base_url="https://api.example.com/v1",
        api_key="sk-test-valid-1234",
        transport=httpx.MockTransport(rotated_handler),
    )
    # Only the 13 missing targets (1 card + 6 globals + 6 synthetic enchants) are requested; 0 anchor requests
    assert len(http_requests) == 1
    assert len(http_requests[0]) == 1 + len(WILD_GLOBAL_PROMPTS) + len(WILD_SYNTHETIC_ENCHANT_PROMPTS)
    assert stats["aligned_to_base_space"] is True
    assert stats["anchor_cached_hits"] == 40
    assert stats["alignment"]["val_cosine"] >= 0.95

    out_data = json.loads(out_path.read_text(encoding="utf-8"))
    assert out_data["aligned_to_base_space"] is True
    assert out_data["alignment_val_cosine"] >= 0.95
    assert required_enchants <= set(out_data["embeddings"])
    for k, v in base_embs.items():
        assert out_data["embeddings"][k] == v
    assert float(np.dot(np.asarray(out_data["embeddings"]["CS3_008e"]), true_new)) >= 0.95

    # CLI --no-align-anchors and --align-anchors flags work and hit cache (0 HTTP calls)
    out_no_align = tmp_path / "wild_no_align.json"
    rc = wild_embeddings_main(
        [
            "--base-embeddings",
            str(base_path),
            "--out",
            str(out_no_align),
            "--cache",
            str(embed_cache_path),
            "--anchor-cache",
            str(anchor_cache_path),
            "--hsdata-dir",
            str(hsdir),
            "--hsdata-cache",
            str(tmp_path / "hs_idx.json"),
            "--scope",
            "cards",
            "--cards",
            "WILD_NEW_TITAN",
            "--dimensions",
            str(dim),
            "--model",
            "text-embedding-3-small",
            "--no-align-anchors",
        ]
    )
    assert rc == 0
    no_align_data = json.loads(out_no_align.read_text(encoding="utf-8"))
    assert "aligned_to_base_space" not in no_align_data
