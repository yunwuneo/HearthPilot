"""Unit tests for read-only Power*.log missing-card heatmap tool (wild/gap_heatmap.py)."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from wild.gap_heatmap import (  # noqa: E402
    DEFAULT_CARDSETS_DIR,
    DEFAULT_FACTS_PATH,
    build_gap_heatmap,
    extract_scripted_card_ids,
    extract_unimplemented_stub_ids,
    format_gap_heatmap_zh,
    load_facts_known_ids,
    main as heatmap_main,
)
from wild.hsdata_catalog import HsdataCatalog  # noqa: E402


def _write_synthetic_hsdata(root: Path) -> Path:
    hsdir = root / "hsdata"
    hsdir.mkdir(parents=True, exist_ok=True)
    (hsdir / "RaceTagMap.xml").write_text('<RaceTagMap build="1"/>\n', encoding="utf-8")
    xml = """<?xml version="1.0" encoding="utf-8"?>
<CardDefs build="999999">
  <Entity CardID="FACT_BASE_1" ID="1001">
    <Tag enumID="185" type="LocString"><zhCN>事实库基础牌</zhCN><enUS>Fact Base</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="48" type="Int" value="2"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="FACT_OVERLAY_1" ID="1002">
    <Tag enumID="185" type="LocString"><zhCN>事实库叠加牌</zhCN><enUS>Fact Overlay</enUS></Tag>
    <Tag enumID="202" type="Int" value="5"/>
    <Tag enumID="199" type="Int" value="10"/>
    <Tag enumID="48" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="SCRIPTED_WILD_1" ID="1003">
    <Tag enumID="185" type="LocString"><zhCN>脚本化海盗</zhCN><enUS>Scripted Pirate</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="48" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="MISSING_TOP_1" ID="2001">
    <Tag enumID="185" type="LocString"><zhCN>雷纳索尔测试</zhCN><enUS>Renathal Test</enUS></Tag>
    <Tag enumID="184" type="LocString"><zhCN>你的对战开始时拥有40点生命值，OwnerTag#4321。</zhCN><enUS>40 HP.</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="48" type="Int" value="3"/>
    <Tag enumID="968" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="MISSING_SECOND_1" ID="2002">
    <Tag enumID="185" type="LocString"><zhCN>孤胆雷诺测试</zhCN><enUS>Reno Test</enUS></Tag>
    <Tag enumID="202" type="Int" value="3"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="48" type="Int" value="8"/>
    <Tag enumID="218" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="MISSING_TOKEN_1" ID="2003">
    <Tag enumID="185" type="LocString"><zhCN>非收集衍生物</zhCN><enUS>Token Minion</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="48" type="Int" value="1"/>
    <Tag enumID="321" type="Int" value="0"/>
  </Entity>
  <Entity CardID="PET_COSMETIC_1" ID="2004">
    <Tag enumID="185" type="LocString"><zhCN>装饰宠物</zhCN><enUS>Cosmetic Pet</enUS></Tag>
    <Tag enumID="202" type="Int" value="45"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="321" type="Int" value="0"/>
  </Entity>
  <Entity CardID="HERO_01_SKIN" ID="2005">
    <Tag enumID="185" type="LocString"><zhCN>战士皮肤</zhCN><enUS>Warrior Skin</enUS></Tag>
    <Tag enumID="202" type="Int" value="3"/>
    <Tag enumID="183" type="Int" value="17"/>
    <Tag enumID="199" type="Int" value="10"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
  <Entity CardID="MISSING_ENCH_1e" ID="2006">
    <Tag enumID="185" type="LocString"><zhCN>测试附魔</zhCN><enUS>Test Enchant</enUS></Tag>
    <Tag enumID="202" type="Int" value="6"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="321" type="Int" value="0"/>
  </Entity>
  <Entity CardID="ETC_COIN2" ID="2007">
    <Tag enumID="185" type="LocString"><zhCN>幸运币</zhCN><enUS>The Coin</enUS></Tag>
    <Tag enumID="202" type="Int" value="5"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="321" type="Int" value="0"/>
  </Entity>
  <Entity CardID="TEST_ONLY_CARD" ID="2008">
    <Tag enumID="185" type="LocString"><zhCN>仅测试引用卡</zhCN><enUS>Test Only Card</enUS></Tag>
    <Tag enumID="202" type="Int" value="4"/>
    <Tag enumID="199" type="Int" value="12"/>
    <Tag enumID="48" type="Int" value="2"/>
    <Tag enumID="321" type="Int" value="1"/>
  </Entity>
</CardDefs>
"""
    (hsdir / "CardDefs.xml").write_text(xml, encoding="utf-8")
    return hsdir


def _write_synthetic_facts(root: Path) -> Path:
    facts_path = root / "facts.json"
    facts_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "meta": "test-facts",
                "cards": [{"id": "FACT_BASE_1", "dbf": 1001}],
                "overlay": {"schemaVersion": 1, "cards": [{"id": "FACT_OVERLAY_1", "dbf": 1002}]},
            }
        ),
        encoding="utf-8",
    )
    return facts_path


def _write_synthetic_scripts(root: Path) -> Path:
    scripts_path = root / "WildCardScripts.cs"
    scripts_path.write_text(
        """
internal static class WildCardScripts
{
    public static void Apply(ConcurrentDictionary<string, Card> byCardId, ConcurrentDictionary<int, Card> byDbfId)
    {
        RegisterEnchantment(byCardId, "SCRIPTED_WILD_1e", "Buff", new Power());
        var c = EnsureCard(byCardId, byDbfId, "SCRIPTED_WILD_1", 1003, "Scripted Pirate", CardType.MINION, 1, 1, 2, CardClass.NEUTRAL, Race.PIRATE);
    }
}
internal static partial class TurnValueExperiment
{
    public static int WildCardsVerify(string[] args)
    {
        AddHand(p1, "TEST_ONLY_CARD");
        return 0;
    }
}
""",
        encoding="utf-8",
    )
    return scripts_path


def test_gap_heatmap_parses_logs_ranks_and_redacts_pii_and_paths(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    catalog = HsdataCatalog(hsdata_dir=hsdir, cache_path=tmp_path / "hs_idx.json")
    facts_path = _write_synthetic_facts(tmp_path)
    scripts_path = _write_synthetic_scripts(tmp_path)

    scripted_ids = extract_scripted_card_ids(scripts_path)
    assert scripted_ids == {"SCRIPTED_WILD_1", "SCRIPTED_WILD_1e"}
    assert "TEST_ONLY_CARD" not in scripted_ids

    # Put logs under a directory containing a personal username and BattleTag to ensure zero leakage.
    logs_root = tmp_path / "PrivateOwner#1111" / "Logs"
    run_dir_1 = logs_root / "Hearthstone_2026_12_15_01_00_00"
    run_dir_2 = logs_root / "Hearthstone_2026_12_15_02_00_00"
    run_dir_1.mkdir(parents=True, exist_ok=True)
    run_dir_2.mkdir(parents=True, exist_ok=True)

    # Log 1: 2 matches (Power.log); includes PowerTaskList duplicate lines, BattleTags, Coin, Pet, Skin, Enchantment.
    (run_dir_1 / "Power.log").write_text(
        "\n".join(
            [
                "D 20:51:10.100 GameState.DebugPrintPower() - CREATE_GAME",
                "D 20:51:10.101 GameState.DebugPrintGame() - GameType=GT_RANKED",
                "D 20:51:10.101 GameState.DebugPrintGame() - FormatType=FT_WILD",
                "D 20:51:10.102 GameState.DebugPrintGame() - PlayerID=1, PlayerName=SecretUser#12345",
                "D 20:51:10.103 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=64 CardID=PET_COSMETIC_1",
                "D 20:51:10.104 GameState.DebugPrintPower() - FULL_ENTITY - Creating ID=65 CardID=HERO_01_SKIN",
                "D 20:51:10.105 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=10 CardID=FACT_BASE_1",
                "D 20:51:10.106 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=11 CardID=FACT_OVERLAY_1",
                "D 20:51:10.107 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=12 CardID=SCRIPTED_WILD_1",
                "D 20:51:10.108 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=13 CardID=ETC_COIN2",
                "D 20:51:10.109 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=14 CardID=MISSING_ENCH_1e",
                "D 20:51:10.110 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=15 CardID=MISSING_TOP_1",
                "D 20:51:10.111 GameState.DebugPrintPower() - TAG_CHANGE Entity=[entityName=雷纳索尔测试 id=15 cardId=MISSING_TOP_1] tag=ZONE value=PLAY",
                "D 20:51:10.112 PowerTaskList.DebugPrintPower() - TAG_CHANGE Entity=[entityName=雷纳索尔测试 id=15 cardId=MISSING_TOP_1] tag=ZONE value=PLAY",
                "D 20:51:10.113 GameState.DebugPrintPower() - BLOCK_START BlockType=TRIGGER Entity=EnemyPlayer#98765 EffectCardId=System.Collections.Generic.List",
                "D 20:51:10.114 GameState.DebugPrintEntityChoices() - Entities[0]=[entityName=孤胆雷诺测试 id=16 cardId=MISSING_SECOND_1]",
                "D 20:51:10.115 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=17 CardID=MISSING_TOKEN_1",
                "D 20:55:00.100 GameState.DebugPrintPower() - CREATE_GAME",
                "D 20:55:00.101 GameState.DebugPrintGame() - GameType=GT_RANKED",
                "D 20:55:00.101 GameState.DebugPrintGame() - FormatType=FT_WILD",
                "D 20:55:00.102 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=21 CardID=MISSING_TOP_1",
                "D 20:55:00.103 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=22 CardID=TEST_ONLY_CARD",
            ]
        ),
        encoding="utf-8",
    )

    # Log 2: Power_old.log (Standard match with MISSING_TOP_1 + MISSING_SECOND_1)
    (run_dir_2 / "Power_old.log").write_text(
        "\n".join(
            [
                "D 19:10:00.100 GameState.DebugPrintPower() - CREATE_GAME",
                "D 19:10:00.101 GameState.DebugPrintGame() - FormatType=FT_STANDARD",
                "D 19:10:00.102 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=31 CardID=MISSING_TOP_1",
                "D 19:10:00.103 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=32 CardID=MISSING_SECOND_1",
                "D 19:10:00.104 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=33 CardID=MISSING_SECOND_1",
            ]
        ),
        encoding="utf-8",
    )

    report = build_gap_heatmap(
        logs_root,
        catalog=catalog,
        facts_path=facts_path,
        scripts_path=scripts_path,
        cardsets_dir=None,
        top_n=10,
    )
    assert report["files_scanned"] == 2
    assert report["matches_scanned"] == 3
    assert report["format_counts"] == {"FT_STANDARD": 1, "FT_WILD": 2}
    assert report["facts_known_count"] == 2
    assert report["scripted_known_count"] == 2

    missing_ids = [c["cardId"] for c in report["missing_cards"]]
    # MISSING_TOP_1 appeared in 3 matches (4 times: PowerTaskList duplicate ignored!)
    # MISSING_SECOND_1 appeared in 2 matches (3 times)
    # TEST_ONLY_CARD appeared in 1 match (1 time; not considered scripted!)
    assert missing_ids == ["MISSING_TOP_1", "MISSING_SECOND_1", "TEST_ONLY_CARD"]
    assert report["missing_cards"][0]["matches"] == 3
    assert report["missing_cards"][0]["occurrences"] == 4
    assert report["missing_cards"][1]["matches"] == 2
    assert report["missing_cards"][1]["occurrences"] == 3

    # Non-collectible token is excluded by default, included when collectible_only=False
    report_with_tokens = build_gap_heatmap(
        logs_root,
        catalog=catalog,
        facts_path=facts_path,
        scripts_path=scripts_path,
        top_n=10,
        collectible_only=False,
    )
    assert "MISSING_TOKEN_1" in [c["cardId"] for c in report_with_tokens["missing_cards"]]

    # --wild-only excludes FT_STANDARD match in Power_old.log
    report_wild_only = build_gap_heatmap(
        logs_root,
        catalog=catalog,
        facts_path=facts_path,
        scripts_path=scripts_path,
        wild_only=True,
    )
    assert report_wild_only["matches_scanned"] == 2
    assert report_wild_only["missing_cards"][0]["matches"] == 2

    # Single-file input works as well
    single_report = build_gap_heatmap(
        run_dir_2 / "Power_old.log",
        catalog=catalog,
        facts_path=facts_path,
        scripts_path=scripts_path,
    )
    assert single_report["files_scanned"] == 1
    assert single_report["matches_scanned"] == 1

    # Strict PII & personal path redaction across both JSON and Chinese summary table
    summary_zh = format_gap_heatmap_zh(report)
    serialized = json.dumps(report, ensure_ascii=False)
    for blob in (serialized, summary_zh):
        assert not re.search(r"#\d{4,8}", blob), f"BattleTag leaked in output: {blob}"
        for forbidden in ("SecretUser", "EnemyPlayer", "PrivateOwner", "OwnerTag", str(tmp_path), "Hearthstone_2026"):
            assert forbidden not in blob, f"Sensitive text {forbidden!r} leaked in output"
    assert "雷纳索尔测试" in summary_zh
    assert "狂野缺卡热力榜" in summary_zh

    # CLI smoke with --out and --json
    out_json = tmp_path / "heatmap.json"
    rc = heatmap_main(
        [
            str(logs_root),
            "--hsdata-dir", str(hsdir),
            "--hsdata-cache", str(tmp_path / "cli_hs_idx.json"),
            "--facts", str(facts_path),
            "--scripts", str(scripts_path),
            "--top", "2",
            "--out", str(out_json),
            "--json",
        ]
    )
    assert rc == 0
    written = json.loads(out_json.read_text(encoding="utf-8"))
    assert len(written["missing_cards"]) == 2
    assert written["missing_cards"][0]["cardId"] == "MISSING_TOP_1"


def test_gap_heatmap_excludes_sabberstone_stubs_and_includes_wild_scripts(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    catalog = HsdataCatalog(hsdata_dir=hsdir, cache_path=tmp_path / "hs_idx.json")
    facts_path = tmp_path / "facts.json"
    facts_path.write_text(
        json.dumps(
            {
                "schemaVersion": 1,
                "cards": [
                    {"id": "FACT_BASE_1", "dbf": 1001},
                    {"id": "STUB_TODO_1", "dbf": 3001},
                    {"id": "STUB_IMPL_FALSE_1", "dbf": 3002},
                    {"id": "IMPL_WITH_TODO_COMMENT", "dbf": 3003},
                ],
            }
        ),
        encoding="utf-8",
    )
    cardsets_dir = tmp_path / "CardSets"
    (cardsets_dir / "Standard").mkdir(parents=True, exist_ok=True)
    (cardsets_dir / "Standard" / "TestCardsGen.cs").write_text(
        """
namespace SabberStoneCore.CardSets.Standard
{
    public class TestCardsGen
    {
        public static void AddAll(IDictionary<string, CardDef> cards)
        {
            cards.Add("STUB_TODO_1", new CardDef(new Power
            {
                // TODO [STUB_TODO_1] Stub Card && Test: Stub_STUB_TODO_1
                //PowerTask = null,
            }));
            cards.Add("IMPL_WITH_TODO_COMMENT", new CardDef(new Power
            {
                // TODO [IMPL_WITH_TODO_COMMENT] Real Card && Test: Real_IMPL_WITH_TODO_COMMENT
                PowerTask = new DrawTask(1)
            }));
            cards.Add("STUB_IMPL_FALSE_1", new CardDef(new Power
            {
                PowerTask = new DrawTask(1),
            }) { Implemented = false });
        }
    }
}
""",
        encoding="utf-8",
    )
    scripts_path = tmp_path / "WildCardScripts.cs"
    scripts_path.write_text(
        """
internal static class WildCardScripts
{
    public static void Apply(ConcurrentDictionary<string, Card> byCardId, ConcurrentDictionary<int, Card> byDbfId)
    {
        var a = EnsureCard(byCardId, byDbfId, "CORE_CS3_008", 103098, "Bloodsail Deckhand", CardType.MINION, 1, 2, 1, CardClass.WARRIOR, Race.PIRATE);
        var aliases = new Dictionary<string, string>
        {
            { "CORE_REV_332", "REV_332" },
            { "RLK_744", "LEG_RLK_744" },
        };
    }
}
internal static partial class TurnValueExperiment
{
    public static int WildCardsVerify(string[] args)
    {
        AddHand(p1, "STUB_TODO_1");
        return 0;
    }
}
""",
        encoding="utf-8",
    )

    stubs = extract_unimplemented_stub_ids(cardsets_dir)
    assert stubs == {"STUB_TODO_1", "STUB_IMPL_FALSE_1"}
    known_facts = load_facts_known_ids(facts_path, cardsets_dir=cardsets_dir)
    assert known_facts == {"FACT_BASE_1", "IMPL_WITH_TODO_COMMENT"}

    scripted = extract_scripted_card_ids(scripts_path)
    assert {"CORE_CS3_008", "CORE_REV_332", "RLK_744"}.issubset(scripted)
    assert "STUB_TODO_1" not in scripted

    log_file = tmp_path / "Power.log"
    log_file.write_text(
        "\n".join(
            [
                "D 20:00:00.100 GameState.DebugPrintPower() - CREATE_GAME",
                "D 20:00:00.101 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=FORMAT_TYPE value=FT_WILD",
                "D 20:00:00.102 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=10 CardID=STUB_TODO_1",
                "D 20:00:00.103 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=11 CardID=STUB_IMPL_FALSE_1",
                "D 20:00:00.104 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=12 CardID=IMPL_WITH_TODO_COMMENT",
                "D 20:00:00.105 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=13 CardID=CORE_CS3_008",
                "D 20:00:00.106 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=14 CardID=CORE_REV_332",
                "D 20:00:00.107 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=15 CardID=RLK_744",
            ]
        ),
        encoding="utf-8",
    )
    report = build_gap_heatmap(
        log_file,
        catalog=catalog,
        facts_path=facts_path,
        scripts_path=scripts_path,
        cardsets_dir=cardsets_dir,
        wild_only=True,
    )
    assert report["matches_scanned"] == 1
    assert report["format_counts"] == {"FT_WILD": 1}
    missing_ids = [c["cardId"] for c in report["missing_cards"]]
    assert missing_ids == ["STUB_IMPL_FALSE_1", "STUB_TODO_1"]

    # Real repo CardSets + violet-hold facts sanity: ULD_003 / ULD_131 / DRG_209 must NOT be treated as implemented!
    real_stubs = extract_unimplemented_stub_ids(DEFAULT_CARDSETS_DIR)
    assert {"ULD_003", "ULD_131", "DRG_209"}.issubset(real_stubs)
    real_facts = load_facts_known_ids(DEFAULT_FACTS_PATH, cardsets_dir=DEFAULT_CARDSETS_DIR)
    for stub_id in ("ULD_003", "ULD_131", "DRG_209"):
        assert stub_id not in real_facts


def test_gap_heatmap_rejects_malformed_ids_handles_oserror_and_parses_power_format_type(tmp_path: Path):
    hsdir = _write_synthetic_hsdata(tmp_path)
    catalog = HsdataCatalog(hsdata_dir=hsdir, cache_path=tmp_path / "hs_idx.json")
    facts_path = _write_synthetic_facts(tmp_path)
    scripts_path = _write_synthetic_scripts(tmp_path)

    logs_root = tmp_path / "SecretOwnerHome" / "Logs"
    logs_root.mkdir(parents=True, exist_ok=True)
    locked_log = logs_root / "Power_locked.log"
    good_log = logs_root / "Power_good.log"

    locked_log.write_text(
        "D 20:00:00.100 GameState.DebugPrintPower() - CREATE_GAME\n",
        encoding="utf-8",
    )
    good_log.write_text(
        "\n".join(
            [
                "D 20:10:00.100 GameState.DebugPrintPower() - CREATE_GAME",
                "D 20:10:00.101 GameState.DebugPrintPower() -     tag=FORMAT_TYPE value=FT_WILD",
                "D 20:10:00.102 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=10 CardID=MISSING_TOP_1",
                "D 20:10:00.103 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=11 CardID=DirtyTag#9999",
                "D 20:10:00.104 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=12 CardID=C:\\SecretOwnerHome\\evil",
                "D 20:10:00.105 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=13 CardID=bad/slash-id",
                "D 20:10:00.106 GameState.DebugPrintPower() - CREATE_GAME",
                "D 20:10:00.107 GameState.DebugPrintPower() - TAG_CHANGE Entity=GameEntity tag=FORMAT_TYPE value=FT_STANDARD",
                "D 20:10:00.108 GameState.DebugPrintPower() - SHOW_ENTITY - Updating Entity=20 CardID=MISSING_SECOND_1",
            ]
        ),
        encoding="utf-8",
    )

    orig_open = Path.open

    def _guarded_open(self: Path, *args, **kwargs):
        if self.name == "Power_locked.log":
            raise PermissionError(f"Sharing violation on {self}")
        return orig_open(self, *args, **kwargs)

    with patch.object(Path, "open", _guarded_open):
        report = build_gap_heatmap(
            logs_root,
            catalog=catalog,
            facts_path=facts_path,
            scripts_path=scripts_path,
            cardsets_dir=None,
            wild_only=True,
        )

    assert report["files_scanned"] == 1
    assert report["unreadable_files_skipped"] == 1
    assert report["malformed_card_ids_skipped"] == 3
    assert report["matches_scanned"] == 1
    assert report["format_counts"] == {"FT_WILD": 1}
    assert [c["cardId"] for c in report["missing_cards"]] == ["MISSING_TOP_1"]

    summary_zh = format_gap_heatmap_zh(report)
    blob = json.dumps(report, ensure_ascii=False) + "\n" + summary_zh
    for forbidden in ("DirtyTag", "#9999", "SecretOwnerHome", "evil", "bad/slash-id", "Power_locked.log", str(tmp_path)):
        assert forbidden not in blob
