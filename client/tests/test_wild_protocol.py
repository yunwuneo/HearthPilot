import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from client import overlay
from client.decision_client import DecisionClient
from client.overlay import AdvisorOverlayApp
from client.power_log_parser import PowerLogTracker
from client.profiles import list_profiles, resolve_profile_config
from wild.cost_guard import CostGuard


def make_wild_tracker(**kwargs):
    tracker = PowerLogTracker(**kwargs)
    lines = [
        "CREATE_GAME",
        "GameEntity EntityID=1",
        "tag=STEP value=MAIN_ACTION",
        "tag=TURN value=6",
        "Player EntityID=2 PlayerID=1 GameAccountId=[hi=0 lo=0]",
        "tag=HERO_ENTITY value=20",
        "tag=CURRENT_PLAYER value=1",
        "tag=RESOURCES value=6",
        "Player EntityID=3 PlayerID=2 GameAccountId=[hi=0 lo=0]",
        "tag=HERO_ENTITY value=21",
        "FULL_ENTITY - Creating ID=20 CardID=HERO_01",
        "tag=CONTROLLER value=1",
        "tag=ZONE value=PLAY",
        "tag=CARDTYPE value=HERO",
        "FULL_ENTITY - Creating ID=21 CardID=HERO_08",
        "tag=CONTROLLER value=2",
        "tag=ZONE value=PLAY",
        "tag=CARDTYPE value=HERO",
        "FULL_ENTITY - Creating ID=22 CardID=HERO_01bp",
        "tag=CONTROLLER value=1",
        "tag=ZONE value=PLAY",
        "tag=CARDTYPE value=HERO_POWER",
        "tag=COST value=2",
    ]
    for body in lines:
        tracker.feed_line(f"GameState.DebugPrintPower() - {body}")
    return tracker


class WildParserProtocolTests(unittest.TestCase):
    def _power(self, tracker, *bodies):
        for body in bodies:
            tracker.feed_line(f"GameState.DebugPrintPower() - {body}")

    def _options(self, tracker, options_id, *lines):
        tracker.feed_line(f"GameState.DebugPrintOptions() - id={options_id}")
        for line in lines:
            tracker.feed_line(f"GameState.DebugPrintOptions() - {line}")

    def test_legal_actions_covers_all_action_types_and_targets(self):
        tracker = make_wild_tracker()
        self._power(
            tracker,
            # Deck card for Tradeable check
            "FULL_ENTITY - Creating ID=90 CardID=CAP_105",
            "tag=CONTROLLER value=1", "tag=ZONE value=DECK", "tag=CARDTYPE value=MINION",
            # Normal hand card (targetable)
            "FULL_ENTITY - Creating ID=31 CardID=CS2_024",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=SPELL",
            "tag=ZONE_POSITION value=1", "tag=COST value=2",
            # Forgeable card (cost 8 > mana 6 -> only FORGE_CARD legal)
            "FULL_ENTITY - Creating ID=32 CardID=DEEP_024",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=SPELL",
            "tag=ZONE_POSITION value=2", "tag=COST value=8", "tag=FORGE value=1", "tag=DECK_ACTION_COST value=2",
            # Tradeable card (cost 3 <= mana 6 -> both PLAY_CARD and TRADE_CARD legal)
            "FULL_ENTITY - Creating ID=33 CardID=SW_072",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=MINION",
            "tag=ZONE_POSITION value=3", "tag=COST value=3", "tag=TRADEABLE value=1", "tag=DECK_ACTION_COST value=1",
            # Prepare card (cost 7 > mana 6 -> only PREPARE_CARD legal)
            "FULL_ENTITY - Creating ID=34 CardID=JAIL_435",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=MINION",
            "tag=ZONE_POSITION value=4", "tag=COST value=7", "tag=PREPARE value=1", "tag=DECK_ACTION_COST value=1",
            # Choose One card
            "FULL_ENTITY - Creating ID=35 CardID=EX1_164",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=SPELL",
            "tag=ZONE_POSITION value=5", "tag=COST value=5", "tag=CHOOSE_ONE value=1",
            # Board minion (attack)
            "FULL_ENTITY - Creating ID=40 CardID=TOY_518",
            "tag=CONTROLLER value=1", "tag=ZONE value=PLAY", "tag=CARDTYPE value=MINION",
            "tag=ATK value=1", "tag=HEALTH value=2",
            # Board location
            "FULL_ENTITY - Creating ID=41 CardID=REV_990",
            "tag=CONTROLLER value=1", "tag=ZONE value=PLAY", "tag=CARDTYPE value=LOCATION",
            # Board Titan (1 ability used, 2 remaining)
            "FULL_ENTITY - Creating ID=42 CardID=TTN_903",
            "tag=CONTROLLER value=1", "tag=ZONE value=PLAY", "tag=CARDTYPE value=MINION",
            "tag=TITAN value=1", "tag=TITAN_ABILITY_USED_1 value=1",
            # Board Old God
            "FULL_ENTITY - Creating ID=43 CardID=BE_017",
            "tag=CONTROLLER value=1", "tag=ZONE value=PLAY", "tag=CARDTYPE value=MINION",
            "tag=OLD_GOD value=1",
            # Enemy minion target
            "FULL_ENTITY - Creating ID=50 CardID=CS2_182",
            "tag=CONTROLLER value=2", "tag=ZONE value=PLAY", "tag=CARDTYPE value=MINION",
            "tag=ATK value=4", "tag=HEALTH value=5",
        )
        self._options(
            tracker, 10,
            "option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
            "option 1 type=POWER mainEntity=[id=20] error=NONE errorParam=",
            "target 0 entity=[id=21] error=NONE errorParam=",
            "target 1 entity=[id=50] error=NONE errorParam=",
            "option 2 type=POWER mainEntity=[id=22] error=NONE errorParam=",
            "option 3 type=POWER mainEntity=[id=31] error=NONE errorParam=",
            "target 0 entity=[id=21] error=NONE errorParam=",
            "target 1 entity=[id=50] error=NONE errorParam=",
            "option 4 type=POWER mainEntity=[id=32] error=REQ_ENOUGH_MANA errorParam=",
            "option 5 type=POWER mainEntity=[id=32] error=NONE errorParam=",
            "option 6 type=POWER mainEntity=[id=33] error=NONE errorParam=",
            "option 7 type=POWER mainEntity=[id=33] error=NONE errorParam=",
            "option 8 type=POWER mainEntity=[id=34] error=REQ_ENOUGH_MANA errorParam=",
            "option 9 type=POWER mainEntity=[id=34] error=NONE errorParam=",
            "option 10 type=POWER mainEntity=[id=35] error=NONE errorParam=",
            "subOption 0 entity=[id=135 cardId=EX1_164a] error=NONE",
            "subOption 1 entity=[id=136 cardId=EX1_164b] error=NONE",
            "target 0 entity=[id=40] error=NONE errorParam=",
            "option 11 type=POWER mainEntity=[id=40] error=NONE errorParam=",
            "target 0 entity=[id=50] error=NONE errorParam=",
            "option 12 type=POWER mainEntity=[id=41] error=NONE errorParam=",
            "target 0 entity=[id=40] error=NONE errorParam=",
            "option 13 type=POWER mainEntity=[id=42] error=NONE errorParam=",
            "subOption 0 entity=[id=142 cardId=TTN_903t1] error=REQ_CANNOT_PLAY_THIS",
            "subOption 1 entity=[id=143 cardId=TTN_903t2] error=NONE",
            "target 0 entity=[id=50] error=NONE errorParam=",
            "subOption 2 entity=[id=144 cardId=TTN_903t3] error=NONE",
            "option 14 type=POWER mainEntity=[id=43] error=NONE errorParam=",
            "subOption 0 entity=[id=145 cardId=BE_017t5] error=NONE",
        )

        req = tracker.build_advise_request()
        actions = req["legalActions"]
        self.assertEqual([f"A{i}" for i in range(len(actions))], [a["actionId"] for a in actions])
        types = [a["type"] for a in actions]
        self.assertEqual([
            "END_TURN",
            "HERO_ATTACK",
            "HERO_POWER",
            "PLAY_CARD",
            "FORGE_CARD",
            "PLAY_CARD",
            "TRADE_CARD",
            "PREPARE_CARD",
            "CHOOSE_ONE",
            "CHOOSE_ONE",
            "MINION_ATTACK",
            "ACTIVATE_LOCATION",
            "ACTIVATE_TITAN",
            "ACTIVATE_TITAN",
            "ACTIVATE_OLD_GOD",
        ], types)

        hero_atk = next(a for a in actions if a["type"] == "HERO_ATTACK")
        self.assertEqual([
            {"entityId": 21, "cardId": "HERO_08", "side": "enemy", "zone": "HERO"},
            {"entityId": 50, "cardId": "CS2_182", "side": "enemy", "zone": "PLAY"},
        ], hero_atk["targets"])

        choose_ones = [a for a in actions if a["type"] == "CHOOSE_ONE"]
        self.assertEqual(0, choose_ones[0]["subOptionIndex"])
        self.assertEqual("EX1_164a", choose_ones[0]["subOptionCardId"])
        self.assertEqual(1, choose_ones[1]["subOptionIndex"])
        self.assertEqual("EX1_164b", choose_ones[1]["subOptionCardId"])
        self.assertEqual([{"entityId": 40, "cardId": "TOY_518", "side": "own", "zone": "PLAY"}], choose_ones[1]["targets"])

        titans = [a for a in actions if a["type"] == "ACTIVATE_TITAN"]
        self.assertEqual([1, 2], [t["subOptionIndex"] for t in titans])
        self.assertEqual(["TTN_903t2", "TTN_903t3"], [t["subOptionCardId"] for t in titans])
        self.assertEqual(50, titans[0]["targets"][0]["entityId"])
        self.assertEqual([], titans[1]["targets"])

        # Once Titan abilities are exhausted and subOptions disappear, it becomes MINION_ATTACK.
        self._options(
            tracker, 11,
            "option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
            "option 1 type=POWER mainEntity=[id=42] error=NONE errorParam=",
            "target 0 entity=[id=21] error=NONE errorParam=",
        )
        req2 = tracker.build_advise_request()
        self.assertEqual(["END_TURN", "MINION_ATTACK"], [a["type"] for a in req2["legalActions"]])

    def test_wild_tags_powered_up_titan_forge_questline_discard_and_spells(self):
        tracker = make_wild_tracker()
        self._power(
            tracker,
            # Generic poweredUp + forge + miniaturize + magnetic on hand cards
            "FULL_ENTITY - Creating ID=31 CardID=CAP_104",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=MINION",
            "tag=ZONE_POSITION value=1", "tag=POWERED_UP value=1", "tag=MINIATURIZE value=1", "tag=MODULAR value=1",
            "FULL_ENTITY - Creating ID=32 CardID=DEEP_024",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=SPELL",
            "tag=ZONE_POSITION value=2", "tag=FORGE value=1", "tag=FORGED value=1",
            # Own Titan on board with child ability + tag used
            "FULL_ENTITY - Creating ID=40 CardID=TTN_858",
            "tag=CONTROLLER value=1", "tag=ZONE value=PLAY", "tag=CARDTYPE value=MINION",
            "tag=TITAN value=1", "tag=TITAN_ABILITY_USED_2 value=1",
            "FULL_ENTITY - Creating ID=140 CardID=TTN_858t1",
            "tag=CONTROLLER value=1", "tag=CARDTYPE value=SPELL", "tag=PARENT_CARD value=40", "tag=LITERALLY_UNPLAYABLE value=1",
            "FULL_ENTITY - Creating ID=141 CardID=TTN_858t2",
            "tag=CONTROLLER value=1", "tag=CARDTYPE value=SPELL", "tag=PARENT_CARD value=40",
            # Own & Enemy Questline in SECRET zone
            "FULL_ENTITY - Creating ID=60 CardID=SW_028",
            "tag=CONTROLLER value=1", "tag=ZONE value=SECRET", "tag=CARDTYPE value=SPELL",
            "tag=QUESTLINE value=1", "tag=QUEST_PROGRESS value=2", "tag=QUEST_PROGRESS_TOTAL value=3",
            "FULL_ENTITY - Creating ID=61 CardID=SW_450",
            "tag=CONTROLLER value=2", "tag=ZONE value=SECRET", "tag=CARDTYPE value=SPELL",
            "tag=QUESTLINE value=1", "tag=QUEST_PROGRESS value=1", "tag=QUEST_PROGRESS_TOTAL value=3",
            # Discarded card from HAND -> GRAVEYARD
            "FULL_ENTITY - Creating ID=70 CardID=AT_022",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=MINION", "tag=ZONE_POSITION value=3",
            "TAG_CHANGE Entity=70 tag=ZONE value=GRAVEYARD",
            # Burned card from DECK -> GRAVEYARD must NOT count as discarded
            "FULL_ENTITY - Creating ID=71 CardID=CS2_029",
            "tag=CONTROLLER value=1", "tag=ZONE value=DECK", "tag=CARDTYPE value=SPELL",
            "TAG_CHANGE Entity=71 tag=ZONE value=GRAVEYARD",
            # Cast spell (PLAY + nested POWER must only record once)
            "FULL_ENTITY - Creating ID=72 CardID=BT_124",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=SPELL", "tag=ZONE_POSITION value=3",
            "BLOCK_START BlockType=PLAY Entity=[id=72 zone=HAND cardId=BT_124 player=1]",
            "TAG_CHANGE Entity=72 tag=ZONE value=PLAY",
            "TAG_CHANGE Entity=72 tag=JUST_PLAYED value=1",
            "BLOCK_START BlockType=POWER Entity=[id=72 zone=PLAY cardId=BT_124 player=1]",
            "BLOCK_END",
            "TAG_CHANGE Entity=72 tag=ZONE value=GRAVEYARD",
            "BLOCK_END",
        )

        req = tracker.build_advise_request()
        hand0, hand1 = req["ownHand"][0], req["ownHand"][1]
        self.assertTrue(hand0["poweredUp"])
        self.assertTrue(hand0["miniaturize"])
        self.assertTrue(hand0["magnetic"])
        self.assertFalse(hand0["forge"])
        self.assertTrue(hand1["forge"])
        self.assertTrue(hand1["forged"])

        titan = req["ownBoard"][0]
        self.assertTrue(titan["isTitan"])
        self.assertEqual(["TTN_858t1", "TTN_858t2"], titan["titanAbilitiesUsed"])

        self.assertTrue(req["ownSecrets"][0]["isQuestline"])
        self.assertTrue(req["enemyQuests"][0]["isQuestline"])
        self.assertEqual(["AT_022"], req["ownDiscardedCards"])
        self.assertEqual(["BT_124"], req["ownCastSpells"])

    def test_no_cs2_182_poisoning_and_battletag_sanitization(self):
        tracker = make_wild_tracker(own_deck_cards=["YOD_022", "TOY_518"])
        tracker.feed_line("GameState.DebugPrintGame() - PlayerID=1, PlayerName=SecretUser#12345")
        tracker.feed_line("GameState.DebugPrintGame() - PlayerID=2, PlayerName=EnemyTag#67890")
        self._power(
            tracker,
            "FULL_ENTITY - Creating ID=80 CardID=",
            "tag=CONTROLLER value=1", "tag=ZONE value=DECK",
            "FULL_ENTITY - Creating ID=81 CardID=",
            "tag=CONTROLLER value=1", "tag=ZONE value=DECK",
            "FULL_ENTITY - Creating ID=82 CardID=VAC_938",
            "tag=CONTROLLER value=1", "tag=ZONE value=DECK", "tag=CARDTYPE value=MINION", "tag=CREATOR value=20",
        )
        req = tracker.build_advise_request()
        self.assertEqual(3, req["ownDeckCount"])
        self.assertNotIn("CS2_182", req["ownDeckRemaining"])
        self.assertIn("VAC_938", req["ownDeckRemaining"])
        serialized = json.dumps(req, ensure_ascii=False)
        for sensitive in ("SecretUser", "EnemyTag", "#12345", "#67890"):
            self.assertNotIn(sensitive, serialized)

    def test_mulligan_request_includes_match_id_across_games(self):
        tracker = make_wild_tracker()
        gen1 = tracker.match_generation
        req1 = tracker.build_mulligan_request([{"entityId": 31, "cardId": "TOY_518", "cost": 1}], True)
        self.assertEqual(gen1, req1["matchId"])
        tracker.feed_line("GameState.DebugPrintPower() - CREATE_GAME")
        gen2 = tracker.match_generation
        self.assertGreater(gen2, gen1)
        req2 = tracker.build_mulligan_request([{"entityId": 32, "cardId": "YOD_022", "cost": 1}], False)
        self.assertEqual(gen2, req2["matchId"])

    def test_choose_one_with_forge_or_tradeable_at_low_mana_only_emits_special_action(self):
        # Mana=2, Card cost=5, Forge cost=2 -> only FORGE_CARD should be emitted (no PLAY_CARD / CHOOSE_ONE)
        tracker = make_wild_tracker()
        self._power(
            tracker,
            "TAG_CHANGE Entity=2 tag=RESOURCES value=2",
            "FULL_ENTITY - Creating ID=90 CardID=CAP_105",
            "tag=CONTROLLER value=1", "tag=ZONE value=DECK", "tag=CARDTYPE value=MINION",
            "FULL_ENTITY - Creating ID=36 CardID=TEST_CHOOSE_FORGE",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=SPELL",
            "tag=ZONE_POSITION value=1", "tag=COST value=5", "tag=CHOOSE_ONE value=1",
            "tag=FORGE value=1", "tag=DECK_ACTION_COST value=2",
            "FULL_ENTITY - Creating ID=37 CardID=TEST_CHOOSE_TRADE",
            "tag=CONTROLLER value=1", "tag=ZONE value=HAND", "tag=CARDTYPE value=SPELL",
            "tag=ZONE_POSITION value=2", "tag=COST value=5", "tag=CHOOSE_ONE value=1",
            "tag=TRADEABLE value=1", "tag=DECK_ACTION_COST value=1",
        )
        self._options(
            tracker, 20,
            "option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
            "option 1 type=POWER mainEntity=[id=36] error=REQ_ENOUGH_MANA errorParam=",
            "subOption 0 entity=[id=136 cardId=TEST_CF_A] error=REQ_ENOUGH_MANA",
            "subOption 1 entity=[id=137 cardId=TEST_CF_B] error=REQ_ENOUGH_MANA",
            "option 2 type=POWER mainEntity=[id=36] error=NONE errorParam=",
            "option 3 type=POWER mainEntity=[id=37] error=REQ_ENOUGH_MANA errorParam=",
            "subOption 0 entity=[id=138 cardId=TEST_CT_A] error=NONE",
            "option 4 type=POWER mainEntity=[id=37] error=NONE errorParam=",
        )
        actions = tracker.build_advise_request()["legalActions"]
        self.assertEqual(["END_TURN", "FORGE_CARD", "TRADE_CARD"], [a["type"] for a in actions])

        # With enough mana (6 >= 5), CHOOSE_ONE branches AND FORGE_CARD are emitted, still no spurious PLAY_CARD
        self._power(tracker, "TAG_CHANGE Entity=2 tag=RESOURCES value=6")
        self._options(
            tracker, 21,
            "option 0 type=END_TURN mainEntity= error=INVALID errorParam=",
            "option 1 type=POWER mainEntity=[id=36] error=NONE errorParam=",
            "subOption 0 entity=[id=136 cardId=TEST_CF_A] error=NONE",
            "subOption 1 entity=[id=137 cardId=TEST_CF_B] error=NONE",
            "option 2 type=POWER mainEntity=[id=36] error=NONE errorParam=",
        )
        actions_high = tracker.build_advise_request()["legalActions"]
        self.assertEqual(["END_TURN", "CHOOSE_ONE", "CHOOSE_ONE", "FORGE_CARD"], [a["type"] for a in actions_high])


class WildDecisionClientTests(unittest.TestCase):
    def test_placeholder_interpolation_for_wild_keys(self):
        config = {
            "decks": "exp/standard-decks-v3722.json",
            "model": "ckpts/wild.pt",
            "blend": 0.5,
            "floor": 0.15,
            "wild_overlay": "data/wild_cache/overlay.json",
            "hsdata_dir": "data/hsdata",
            "llm_model": "gpt-4o-mini",
            "backend_cwd": ".",
            "backend_command": [
                sys.executable, "-c", "pass",
                "{decks}", "{model}", "{blend}", "{floor}",
                "{wild_overlay}", "{hsdata_dir}", "{llm_model}",
            ],
        }
        client = DecisionClient(config, Path("."))
        self.assertIn("data/wild_cache/overlay.json", client.command)
        self.assertIn("data/hsdata", client.command)
        self.assertIn("gpt-4o-mini", client.command)

    def test_streaming_two_phase_and_preemptive_cancel(self):
        script = """
import json, sys, threading, time
print(json.dumps({"status": "ready", "supportsStreaming": True, "supportsCancel": True}), flush=True)
cancelled = set()
lock = threading.Lock()

def handle(req):
    rid = req["reqId"]
    with lock:
        print(json.dumps({
            "ok": True, "type": "advise", "reqId": rid, "phase": "local_fast", "final": False,
            "line": [{"type": "PLAY_CARD", "source": "TOY_518"}], "decisionSource": "tier0_fast",
        }), flush=True)
    time.sleep(0.15)
    with lock:
        if rid in cancelled:
            return
        print(json.dumps({
            "ok": True, "type": "advise", "reqId": rid, "phase": "llm_fused", "final": True,
            "line": [{"type": "END_TURN"}], "decisionSource": "tier1_fused", "reason": "Keep tempo",
        }), flush=True)

while True:
    raw = sys.stdin.readline()
    if not raw:
        break
    req = json.loads(raw)
    if req.get("type") == "cancel":
        with lock:
            cancelled.add(req.get("reqId"))
        continue
    if req.get("type") == "winrate":
        with lock:
            print(json.dumps({"ok": True, "type": "winrate", "reqId": req["reqId"], "winProb": 0.62, "final": True}), flush=True)
        continue
    threading.Thread(target=handle, args=(req,), daemon=True).start()
"""
        with tempfile.TemporaryDirectory() as base:
            client = DecisionClient(
                {"model": "", "backend_cwd": ".", "backend_command": [sys.executable, "-c", script]},
                Path(base),
            )
            try:
                client.start()
                self.assertTrue(client.supports_streaming)
                self.assertTrue(client.supports_cancel)

                updates_1 = []
                updates_2 = []
                ev1 = client.request_staged({"type": "advise", "turn": 1}, "r1", updates_1.append)
                time.sleep(0.05)
                ev2 = client.request_staged({"type": "advise", "turn": 2}, "r2", updates_2.append)
                wr = client.predict_winrate({"type": "advise", "turn": 2})

                self.assertTrue(ev1.wait(2))
                self.assertTrue(ev2.wait(3))
                self.assertEqual(0.62, wr["winProb"])
                # r1 should never have received Phase 2 after being preempted by r2
                self.assertFalse(any(u.get("phase") == "llm_fused" for u in updates_1))
                self.assertEqual(["local_fast", "llm_fused"], [u["phase"] for u in updates_2])
            finally:
                client.stop()

    def test_request_staged_falls_back_to_sync_when_not_streaming(self):
        client = DecisionClient({"model": "", "backend_cwd": ".", "backend_command": []}, Path("."))
        client.ready_info = {"status": "ready", "supportsStreaming": False}
        client.proc = Mock()
        client.proc.poll.return_value = None
        client.request = Mock(return_value={"ok": True, "type": "advise", "line": [{"type": "END_TURN"}]})
        received = []
        done = client.request_staged({"type": "advise"}, "r1", received.append)
        self.assertTrue(done.is_set())
        self.assertEqual(1, len(received))
        client.request.assert_called_once_with({"type": "advise"})

    def test_send_staged_and_cancel_preserve_pipe_order_and_reader_checks_proc(self):
        script = """
import json, sys, threading, time
print(json.dumps({"status": "ready", "supportsStreaming": True, "supportsCancel": True}), flush=True)
events = []
lock = threading.Lock()
cancelled = set()

def handle(req):
    rid = req["reqId"]
    time.sleep(0.08)
    with lock:
        if rid in cancelled:
            return
        print(json.dumps({
            "ok": True, "type": "advise", "reqId": rid, "phase": "llm_fused", "final": True,
            "events": list(events), "line": [{"type": "END_TURN"}],
        }), flush=True)

while True:
    raw = sys.stdin.readline()
    if not raw:
        break
    req = json.loads(raw)
    with lock:
        events.append((req.get("type"), req.get("reqId")))
        if req.get("type") == "cancel":
            cancelled.add(req.get("reqId"))
            continue
    threading.Thread(target=handle, args=(req,), daemon=True).start()
"""
        with tempfile.TemporaryDirectory() as base:
            client = DecisionClient(
                {"model": "", "backend_cwd": ".", "backend_command": [sys.executable, "-c", script]},
                Path(base),
            )
            try:
                client.start()
                out_1, out_2 = [], []
                ev1 = client.request_staged({"type": "advise"}, "r1", out_1.append)
                # Concurrently cancel r1 while preempting with r2: cancel(r1) must never cancel r2
                t_cancel = threading.Thread(target=client.cancel, args=("r1",), daemon=True)
                t_send2 = threading.Thread(
                    target=lambda: client.request_staged({"type": "advise"}, "r2", out_2.append).wait(2),
                    daemon=True,
                )
                t_cancel.start()
                t_send2.start()
                t_cancel.join(timeout=2)
                t_send2.join(timeout=2)
                self.assertTrue(ev1.wait(2))
                self.assertEqual([], out_1)
                self.assertEqual(1, len(out_2))
                pipe_events = [tuple(x) for x in out_2[0]["events"]]
                self.assertIn(("advise", "r2"), pipe_events)
                self.assertNotIn(("cancel", "r2"), pipe_events)

                # Old reader loop exiting after proc replacement must not clear new proc's pending requests
                stale_proc = Mock()
                stale_proc.stdout.readline.return_value = ""
                sentinel_done = threading.Event()
                with client._stream_lock:
                    client._pending_requests["keep-new"] = {
                        "on_update": None, "done": sentinel_done, "result": None, "error": None,
                    }
                    client._active_req_id = "keep-new"
                client._reader_loop(stale_proc)
                self.assertFalse(sentinel_done.is_set())
                self.assertIn("keep-new", client._pending_requests)
                with client._stream_lock:
                    client._pending_requests.pop("keep-new", None)
                    client._active_req_id = None
            finally:
                client.stop()


class WildConfigAndOverlayTests(unittest.TestCase):
    def test_profiles_and_example_config_preserve_standard_and_add_wild_hybrid(self):
        cfg = json.loads(overlay.EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8"))
        names = list_profiles(cfg)
        self.assertEqual([
            "克苏恩德-HearthPilot",
            "蛋战-HearthPilot",
            "防战-HearthPilot",
            "不是海盗战-狂野融合",
        ], names)
        _, wild = resolve_profile_config(cfg, "不是海盗战-狂野融合")
        self.assertEqual("wild_hybrid", wild["mode"])
        self.assertEqual("不是海盗战", wild["deck_name"])
        self.assertEqual(30, len(wild["own_deck_cards"]))
        self.assertEqual(
            "AAEBAYwWBvsPkbwCwLkD69YHstgHq+AHDOmwA6S2A6+gBL7iBLqlBvyoBq3FBqbgB6fgB6jgB6ngB/vgBwAA",
            wild["deck_code"],
        )
        self.assertIn("wild.wild_hybrid_bridge", wild["backend_command"])
        self.assertEqual("data/wild_cache/wild-metadata-overlay.json", wild["wild_overlay"])
        self.assertIn("{wild_overlay}", wild["backend_command"])
        self.assertIn("--ev-rerank-top", wild["backend_command"])
        self.assertIn("4", wild["backend_command"])
        self.assertIn("--ev-prior-lambda", wild["backend_command"])
        self.assertIn("0.002", wild["backend_command"])
        client = DecisionClient(wild, Path("."))
        self.assertIn("data/wild_cache/wild-metadata-overlay.json", client.command)
        raw_text = overlay.EXAMPLE_CONFIG_PATH.read_text(encoding="utf-8")
        self.assertNotIn("sk-", raw_text)
        self.assertNotIn("Bearer ", raw_text)

    def _make_test_app(self):
        app = AdvisorOverlayApp.__new__(AdvisorOverlayApp)
        app.cfg = {"profiles": {
            "StdNoModel": {"deck_name": "Std", "model": ""},
            "WildHybrid": {"deck_name": "不是海盗战", "mode": "wild_hybrid", "model": "", "backend_command": ["python", "-m", "wild.wild_hybrid_bridge"]},
        }}
        app.active_profile = "WildHybrid"
        app.profile = resolve_profile_config(app.cfg, "WildHybrid")[1]
        app.names = {"DEEP_024": "岩石锻造", "TTN_903": "阿曼苏尔", "TTN_903t2": "塑造未来"}
        app.tracker = PowerLogTracker()
        app.menu_tracker = Mock()
        app.tracker_lock = threading.Lock()
        app.request_lock = threading.Lock()
        app._submit_lock = threading.Lock()
        app.ui_queue = overlay.queue.Queue()
        app.boot_gen = 1
        app.daemon = None
        app.model_ready = True
        app.boot_error = None
        app.running = True
        app.req_seq = 0
        app.active_req_id = None
        app.last_rendered_seq = None
        app.last_scheduled_sig = None
        app.turn_eval_count = 0
        app.last_eval_turn = -1
        app.dot = Mock()
        app.footer_var = Mock()
        app.post_var = Mock()
        app.winrate_var = Mock()
        app.winrate_lbl = Mock()
        app.banner_var = Mock()
        app.banner_lbl = Mock()
        app._apply_spans = Mock()
        app.root = Mock()
        return app

    def test_overlay_formatting_boot_relaxation_and_two_phase_render(self):
        app = self._make_test_app()

        self.assertEqual("锻造【岩石锻造】", app._fmt_step({"type": "FORGE_CARD", "source": "DEEP_024"}))
        self.assertEqual(
            "激活泰坦【阿曼苏尔】 · 塑造未来",
            app._fmt_step({"type": "ACTIVATE_TITAN", "source": "TTN_903", "ability": "TTN_903t2"}),
        )

        entries = dict(app._profile_menu_entries())
        self.assertIn("(待配置模型)", entries["StdNoModel"])
        self.assertNotIn("(待配置模型)", entries["WildHybrid"])

        # Phase 1 -> Phase 2 render check
        app._render_response({
            "ok": True, "type": "advise", "phase": "local_fast", "final": False,
            "_req_seq": 5, "_meta": {"turn": 3, "mana_avail": 3, "mana_total": 3, "hand_count": 4},
            "winProb": 0.54, "decisionSource": "tier0_fast",
            "line": [{"type": "FORGE_CARD", "source": "DEEP_024"}],
        })
        app.footer_var.set.assert_called_with("本地快推 · 等待融合...")
        text_p1 = "".join(v for _, v in app._apply_spans.call_args.args[0])
        self.assertIn("狂野·本地快路径", text_p1)
        self.assertEqual(1, app.turn_eval_count)

        app._render_response({
            "ok": True, "type": "advise", "phase": "llm_fused", "final": True,
            "_req_seq": 5, "_meta": {"turn": 3, "mana_avail": 3, "mana_total": 3, "hand_count": 4},
            "winProb": 0.58, "fusionTier": "tier1_fused",
            "reason": "保留剑刃乱舞配合下回合斩杀",
            "costSummary": {"sessionUsd": 0.0025, "calls": 2},
            "line": [{"type": "PLAY_CARD", "source": "TOY_518"}],
        })
        text_p2 = "".join(v for _, v in app._apply_spans.call_args.args[0])
        self.assertIn("狂野·策略融合", text_p2)
        self.assertIn("保留剑刃乱舞配合下回合斩杀", text_p2)
        self.assertIn("$0.0025", text_p2)
        self.assertEqual(1, app.turn_eval_count)

    def test_cost_summary_formats_real_cost_guard_snapshot_without_raw_keys(self):
        guard = CostGuard(max_calls_per_match=12, max_usd_per_match=0.05, max_usd_per_session=0.50)
        guard.record_success(800, 400, cost_usd=0.0042, changed_decision=True)
        guard.record_success(0, 0, cost_usd=0.0078, changed_decision=False)
        snap = guard.snapshot()
        self.assertEqual(21, len(snap))

        app = self._make_test_app()
        app._render_response({
            "ok": True, "type": "advise", "phase": "llm_fused", "final": True,
            "_req_seq": 1, "_meta": {"turn": 3, "mana_avail": 3, "mana_total": 3, "hand_count": 4},
            "winProb": 0.58, "fusionTier": "tier1_fused",
            "costSummary": snap,
            "line": [{"type": "END_TURN"}],
        })
        text = "".join(v for _, v in app._apply_spans.call_args.args[0])
        self.assertIn("本局 $0.0120 (2/12次)", text)
        self.assertIn("会话 $0.0120", text)
        self.assertIn("1.2k tok", text)
        for raw_key in ("max_noop_streak", "error_streak", "roi_rate", "session_effective_calls", "trip_scope"):
            self.assertNotIn(raw_key, text)

        # Tripped CostGuard snapshot includes circuit-breaker reason
        tripped_guard = CostGuard(max_calls_per_match=1)
        tripped_guard.record_success(100, 50, cost_usd=0.001, changed_decision=True)
        tripped_snap = tripped_guard.snapshot()
        self.assertTrue(tripped_snap["tripped"])
        summary = overlay._format_cost_summary({"costSummary": tripped_snap})
        self.assertIn("本局 $0.0010 (1/1次)", summary)
        self.assertIn("已熔断", summary)
        self.assertIn("单局云端调用次数已达上限", summary)
        self.assertNotIn("max_calls_per_match=", summary)

    def test_stale_run_request_does_not_preempt_newer_seq_and_cancel_outside_tracker_lock(self):
        app = self._make_test_app()
        lock_states = []
        called_req_ids = []
        req1_done = threading.Event()
        req1_started = threading.Event()

        class FakeDaemon:
            supports_streaming = True

            def cancel(self, req_id):
                lock_states.append(("cancel", app.tracker_lock.locked(), req_id))
                if req_id == "req-1":
                    req1_done.set()
                return True

            def request_staged(self, request, req_id, on_update):
                called_req_ids.append(req_id)
                if req_id == "req-1":
                    req1_started.set()
                    return req1_done
                done = threading.Event()
                done.set()
                return done

        app.daemon = FakeDaemon()
        # 1. Start seq=1 waiting in done.wait(): _submit_lock MUST NOT be held during done.wait(),
        #    so a subsequent _submit_advice(seq=2) must proceed immediately without blocking.
        app.req_seq = 1
        app.active_req_id = "req-1"
        t1 = threading.Thread(target=app._run_request, args=({"type": "advise"}, 1, app.daemon), daemon=True)
        t1.start()
        self.assertTrue(req1_started.wait(1.0))
        self.assertFalse(app._submit_lock.locked())

        # 2. Slow seq=1 wakes up AFTER seq=2 became active: must NOT call request_staged
        app.req_seq = 2
        app.active_req_id = "req-2"
        app._run_request({"type": "advise"}, 1, app.daemon)
        self.assertEqual(["req-1"], called_req_ids)
        req1_done.set()
        t1.join(timeout=1.0)

        # 3. _replay_file must invalidate and execute daemon.cancel outside tracker_lock
        app.last_scheduled_sig = ("advise", 1, ("sig",))
        with patch.object(overlay.filedialog, "askopenfilename", return_value="missing.log"), \
                patch.object(overlay.threading, "Thread") as thread_cls:
            app._replay_file()
            thread_cls.assert_called_once()
        self.assertEqual([("cancel", False, "req-2")], lock_states)
        self.assertIsNone(app.last_scheduled_sig)
        self.assertEqual(3, app.req_seq)

        # 4. game_over in _feed_live_line also cancels outside tracker_lock
        app._feed_live_line("GameState.DebugPrintPower() - CREATE_GAME")
        app.active_req_id = "req-3"
        app._feed_live_line("GameState.DebugPrintPower() - TAG_CHANGE Entity=1 tag=STATE value=COMPLETE")
        self.assertEqual(("cancel", False, "req-3"), lock_states[-1])

    def test_phase1_followed_by_backend_exit_clears_waiting_indicator(self):
        script = """
import json, sys
print(json.dumps({"status": "ready", "supportsStreaming": True, "supportsCancel": True}), flush=True)
sys.stdin.readline()
print(json.dumps({
    "ok": True, "type": "advise", "reqId": "req-1", "phase": "local_fast", "final": False,
    "winProb": 0.52, "decisionSource": "tier0_fast",
    "line": [{"type": "END_TURN"}],
}), flush=True)
sys.exit(1)
"""
        app = self._make_test_app()
        app.running = False
        app.req_seq = 1
        with tempfile.TemporaryDirectory() as base:
            daemon = DecisionClient(
                {"model": "", "backend_cwd": ".", "backend_command": [sys.executable, "-c", script]},
                Path(base),
            )
            try:
                daemon.start()
                app.daemon = daemon
                app.running = True
                req = {"type": "advise", "turn": 3, "ownHero": {"baseMana": 3, "tempMana": 0, "usedMana": 0}, "ownHand": []}
                app._run_request(req, 1, daemon)
                app.running = False
                app._poll_ui_queue()
                # Yellow dot & "本地快推 · 等待融合..." must not remain stuck after backend exits
                last_dot_fg = app.dot.configure.call_args.kwargs["fg"]
                last_footer = app.footer_var.set.call_args.args[0]
                self.assertNotEqual("#f5b041", last_dot_fg)
                self.assertEqual("#e74c3c", last_dot_fg)
                self.assertNotEqual("本地快推 · 等待融合...", last_footer)
                self.assertIn("融合阶段中断", last_footer)
            finally:
                daemon.stop()


if __name__ == "__main__":
    unittest.main()
