"""Wild hybrid orchestration bridge: AutoStoneAdvisor + HsdataCatalog + CostGuard + WildLLMClient."""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Iterable


REPO_ROOT = Path(__file__).resolve().parents[1]
EXP_DIR = REPO_ROOT / "exp"
CLIENT_DIR = REPO_ROOT / "client"
for _path in (REPO_ROOT, EXP_DIR):
    _path_str = str(_path)
    if _path_str not in sys.path:
        sys.path.insert(0, _path_str)

from wild.cost_guard import CostGuard  # noqa: E402
from wild.hsdata_catalog import DEFAULT_CACHE_PATH, HsdataCatalog, clean_card_text  # noqa: E402
from wild.llm_client import (  # noqa: E402
    CostGuardTrippedError,
    LLMCancelledError,
    LLMClientError,
    WildLLMClient,
    estimate_chat_tokens,
    load_dotenv,
    redact_secrets,
    resolve_live_llm_model,
    sanitize_player_names,
)


DEFAULT_OVERLAY_PATH = REPO_ROOT / "data/wild_cache/wild-metadata-overlay.json"
DEFAULT_DECKS_PATH = EXP_DIR / "standard-decks-v3722.json"
DEFAULT_CARD_NAMES_PATH = CLIENT_DIR / "card_names_zh.json"

_STDOUT_LOCK = threading.Lock()


def write_stdout_json(payload: dict[str, Any]) -> None:
    """Serialize one JSON object line to stdout under a process-wide lock."""
    line = json.dumps(payload, ensure_ascii=False)
    with _STDOUT_LOCK:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()


class ValidationFallbackError(ValueError):
    """Raised when cloud LLM output fails strict legal/bounded validation."""


class _JsonIndexCatalog:
    """Read-only fallback catalog loaded directly from hsdata_index.json when CardDefs.xml is absent."""

    def __init__(self, index_path: Path) -> None:
        raw = json.loads(index_path.read_text(encoding="utf-8"))
        self.cards: dict[str, dict[str, Any]] = raw.get("cards") or {}

    def get(self, card_id: str) -> dict[str, Any] | None:
        return self.cards.get(card_id)

    def format_cards_for_prompt(
        self,
        card_ids: Iterable[str],
        *,
        locale: str = "zhCN",
        max_cards: int = 40,
        max_chars: int = 3500,
    ) -> str:
        fake = HsdataCatalog.__new__(HsdataCatalog)
        fake.cards = self.cards
        return fake.format_cards_for_prompt(
            card_ids, locale=locale, max_cards=max_cards, max_chars=max_chars
        )


def _load_catalog(hsdata_dir: str | Path | None) -> Any | None:
    try:
        return HsdataCatalog(hsdata_dir=hsdata_dir)
    except FileNotFoundError:
        if DEFAULT_CACHE_PATH.is_file():
            try:
                return _JsonIndexCatalog(DEFAULT_CACHE_PATH)
            except (OSError, ValueError):
                return None
        return None


def _load_fallback_names(path: Path = DEFAULT_CARD_NAMES_PATH) -> dict[str, str]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _load_overlay_card_ids(overlay_path: Path | None) -> set[str]:
    if overlay_path is None or not overlay_path.is_file():
        return set()
    try:
        data = json.loads(overlay_path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return set()
    cards = data.get("cards") or []
    return {str(c["id"]).strip() for c in cards if isinstance(c, dict) and c.get("id")}


def _resolve_input_path(raw_path: Path | str | None, extra_bases: Iterable[Path] = ()) -> Path | None:
    if raw_path is None:
        return None
    raw_str = str(raw_path).strip()
    if not raw_str:
        return None
    candidate = Path(raw_str)
    if candidate.is_file():
        return candidate.resolve()
    bases = [Path.cwd(), REPO_ROOT, EXP_DIR, CLIENT_DIR, *extra_bases]
    for base in bases:
        joined = (base / candidate).resolve()
        if joined.is_file():
            return joined
    if raw_str.startswith("../") or raw_str.startswith("..\\"):
        trimmed = Path(raw_str[3:])
        for base in (REPO_ROOT, EXP_DIR, CLIENT_DIR):
            joined = (base / trimmed).resolve()
            if joined.is_file():
                return joined
    return candidate.resolve()


def _card_display_name(
    card_id: str,
    catalog: Any | None,
    fallback_names: dict[str, str] | None = None,
) -> str:
    if not card_id:
        return ""
    if card_id == "__OWN_HERO__":
        return "我方英雄"
    if card_id == "__ENEMY_HERO__":
        return "敌方英雄"
    if catalog is not None:
        meta = catalog.get(card_id)
        if meta:
            name = meta.get("name_zh") or meta.get("name_en") or ""
            if name:
                return clean_card_text(str(name))
    if fallback_names and card_id in fallback_names:
        return str(fallback_names[card_id])
    return card_id


def _format_step_zh(
    step: dict[str, Any],
    catalog: Any | None = None,
    fallback_names: dict[str, str] | None = None,
) -> str:
    stype = str(step.get("type", ""))
    src = _card_display_name(str(step.get("source", "")), catalog, fallback_names)
    tgt = _card_display_name(str(step.get("target", "")), catalog, fallback_names)
    ability = _card_display_name(str(step.get("ability", "") or step.get("subOptionCardId", "")), catalog, fallback_names)
    if stype == "END_TURN":
        return "结束回合"
    if stype == "PLAY_CARD":
        return f"打出【{src}】" + (f" → {tgt}" if tgt else "")
    if stype == "CHOOSE_ONE":
        branch = f" ({ability})" if ability else ""
        return f"抉择【{src}】{branch}" + (f" → {tgt}" if tgt else "")
    if stype == "PREPARE_CARD":
        return f"预备【{src}】"
    if stype == "TRADE_CARD":
        return f"交易【{src}】"
    if stype == "FORGE_CARD":
        return f"锻造【{src}】"
    if stype == "MINION_ATTACK":
        return f"【{src}】攻击 → {tgt}"
    if stype == "HERO_ATTACK":
        return f"英雄攻击 → {tgt}"
    if stype == "HERO_POWER":
        return "英雄技能" + (f" → {tgt}" if tgt else "")
    if stype == "ACTIVATE_LOCATION":
        return f"激活地标【{src}】" + (f" → {tgt}" if tgt else "")
    if stype == "ACTIVATE_TITAN":
        ab_txt = f"·{ability}" if ability else ""
        return f"激活泰坦【{src}】{ab_txt}" + (f" → {tgt}" if tgt else "")
    if stype == "ACTIVATE_OLD_GOD":
        ab_txt = f"·{ability}" if ability else ""
        return f"激活古神【{src}】{ab_txt}" + (f" → {tgt}" if tgt else "")
    return f"{stype} {src}" + (f" → {tgt}" if tgt else "")


def _format_line_zh(
    line: list[dict[str, Any]],
    catalog: Any | None = None,
    fallback_names: dict[str, str] | None = None,
) -> str:
    if not line:
        return "(空路线)"
    return " -> ".join(_format_step_zh(step, catalog, fallback_names) for step in line)


def _extract_names_for_sanitization(req: dict[str, Any]) -> tuple[list[str], list[str]]:
    own_names: list[str] = []
    opp_names: list[str] = []
    for key in ("ownName", "playerName", "ownBattleTag"):
        val = req.get(key)
        if isinstance(val, str) and val.strip():
            own_names.append(val.strip())
    for key in ("oppName", "opponentName", "oppBattleTag", "enemyName"):
        val = req.get(key)
        if isinstance(val, str) and val.strip():
            opp_names.append(val.strip())
    return own_names, opp_names


def _target_matches(
    step: dict[str, Any],
    action_targets: list[dict[str, Any]],
) -> bool:
    tgt_eid = int(step.get("targetEntityId") or 0)
    tgt_cid = str(step.get("target") or "")
    if tgt_eid <= 0 and not tgt_cid:
        return len(action_targets) == 0
    if not action_targets:
        return False
    if tgt_eid > 0:
        if any(int(t.get("entityId") or 0) == tgt_eid for t in action_targets):
            return True
        # Simulated future step might carry a sim-only entityId; fall back to card/hero role if target label is set.
        if not tgt_cid:
            return False
    if tgt_cid == "__ENEMY_HERO__":
        return any(t.get("side") == "enemy" and t.get("zone") == "HERO" for t in action_targets)
    if tgt_cid == "__OWN_HERO__":
        return any(t.get("side") == "own" and t.get("zone") == "HERO" for t in action_targets)
    if tgt_cid:
        return any(str(t.get("cardId") or "") == tgt_cid for t in action_targets)
    return False


def match_step_to_legal_action(
    step: dict[str, Any] | None,
    legal_actions: list[dict[str, Any]],
    req: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Match an advisor step dict to an authoritative legalActions entry, or return None."""
    if not step or not legal_actions:
        return None
    stype = str(step.get("type") or "")
    src_eid = int(step.get("sourceEntityId") or 0)
    src_cid = str(step.get("source") or "")
    choose_one = int(step.get("chooseOne") or 0)
    ability = str(step.get("ability") or step.get("subOptionCardId") or "")
    sub_idx = step.get("subOptionIndex")
    own_hero_eid = int(((req or {}).get("ownHero") or {}).get("entityId") or 0)

    if stype == "END_TURN":
        for action in legal_actions:
            if action.get("type") == "END_TURN":
                return action
        return None

    for action in legal_actions:
        atype = str(action.get("type") or "")
        if stype == "PLAY_CARD" and choose_one >= 1:
            if atype == "CHOOSE_ONE":
                if action.get("subOptionIndex") is not None and int(action["subOptionIndex"]) != choose_one - 1:
                    continue
            elif atype != "PLAY_CARD":
                continue
        elif stype == "CHOOSE_ONE":
            if atype != "CHOOSE_ONE":
                continue
            if sub_idx is not None and action.get("subOptionIndex") is not None:
                if int(sub_idx) != int(action["subOptionIndex"]):
                    continue
        elif stype != atype:
            continue

        a_src_eid = int(action.get("sourceEntityId") or 0)
        a_src_cid = str(action.get("sourceCardId") or "")
        if src_eid > 0 and a_src_eid > 0:
            if src_eid != a_src_eid:
                continue
        elif src_cid:
            if src_cid == "__OWN_HERO__":
                if atype != "HERO_ATTACK" and (own_hero_eid <= 0 or a_src_eid != own_hero_eid):
                    continue
            elif a_src_cid and src_cid != a_src_cid:
                continue

        if atype in ("ACTIVATE_TITAN", "ACTIVATE_OLD_GOD"):
            a_sub_cid = str(action.get("subOptionCardId") or "")
            a_sub_idx = action.get("subOptionIndex")
            if sub_idx is not None and a_sub_idx is not None and int(sub_idx) != int(a_sub_idx):
                continue
            if ability and a_sub_cid and ability != a_sub_cid:
                continue

        if _target_matches(step, action.get("targets") or []):
            return action
    return None


def legal_action_to_step(
    action: dict[str, Any],
    target_entity_id: int | None = None,
    req: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert an authoritative legalActions entry (+ optional chosen target) to a standard step dict."""
    atype = str(action.get("type") or "")
    src_eid = int(action.get("sourceEntityId") or 0)
    src_cid = str(action.get("sourceCardId") or "")
    sub_idx = action.get("subOptionIndex")
    sub_cid = str(action.get("subOptionCardId") or "")
    targets = action.get("targets") or []

    chosen_target: dict[str, Any] | None = None
    if targets:
        if target_entity_id is not None and int(target_entity_id) > 0:
            for t in targets:
                if int(t.get("entityId") or 0) == int(target_entity_id):
                    chosen_target = t
                    break
        if chosen_target is None and len(targets) == 1:
            chosen_target = targets[0]

    target_label = ""
    target_eid = 0
    if chosen_target is not None:
        target_eid = int(chosen_target.get("entityId") or 0)
        if chosen_target.get("zone") == "HERO" and chosen_target.get("side") == "enemy":
            target_label = "__ENEMY_HERO__"
        elif chosen_target.get("zone") == "HERO" and chosen_target.get("side") == "own":
            target_label = "__OWN_HERO__"
        else:
            target_label = str(chosen_target.get("cardId") or "")

    if atype == "HERO_ATTACK":
        source_label = "__OWN_HERO__"
    else:
        source_label = src_cid

    step_type = atype
    choose_one = 0
    ability = sub_cid
    if atype == "CHOOSE_ONE":
        step_type = "PLAY_CARD"
        choose_one = (int(sub_idx) + 1) if sub_idx is not None else 1
        if sub_cid:
            source_label = sub_cid

    return {
        "type": step_type,
        "source": source_label,
        "ability": ability,
        "target": target_label,
        "sourceEntityId": src_eid,
        "targetEntityId": target_eid,
        "chooseOne": choose_one,
        "position": 0,
    }


def _bind_step_to_legal_action(
    step: dict[str, Any],
    action: dict[str, Any],
    req: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Bind a cached multi-step plan step's entity IDs to the live matched legalAction."""
    bound = dict(step)
    if action.get("sourceEntityId"):
        bound["sourceEntityId"] = int(action["sourceEntityId"])
    targets = action.get("targets") or []
    if targets:
        tgt_eid = int(bound.get("targetEntityId") or 0)
        tgt_cid = str(bound.get("target") or "")
        matched_t = None
        if tgt_eid > 0:
            matched_t = next((t for t in targets if int(t.get("entityId") or 0) == tgt_eid), None)
        if matched_t is None and tgt_cid == "__ENEMY_HERO__":
            matched_t = next((t for t in targets if t.get("side") == "enemy" and t.get("zone") == "HERO"), None)
        if matched_t is None and tgt_cid == "__OWN_HERO__":
            matched_t = next((t for t in targets if t.get("side") == "own" and t.get("zone") == "HERO"), None)
        if matched_t is None and tgt_cid:
            matched_t = next((t for t in targets if str(t.get("cardId") or "") == tgt_cid), None)
        if matched_t is None and len(targets) == 1:
            matched_t = targets[0]
        if matched_t is not None:
            bound["targetEntityId"] = int(matched_t.get("entityId") or 0)
    return bound


def _steps_equivalent(a: dict[str, Any] | None, b: dict[str, Any] | None) -> bool:
    if not a or not b:
        return False
    return (
        a.get("type") == b.get("type")
        and int(a.get("sourceEntityId") or 0) == int(b.get("sourceEntityId") or 0)
        and int(a.get("targetEntityId") or 0) == int(b.get("targetEntityId") or 0)
        and int(a.get("chooseOne") or 0) == int(b.get("chooseOne") or 0)
        and str(a.get("ability") or "") == str(b.get("ability") or "")
        and str(a.get("source") or "") == str(b.get("source") or "")
        and str(a.get("target") or "") == str(b.get("target") or "")
    )


def _fallback_legal_step(
    local_resp: dict[str, Any],
    legal_actions: list[dict[str, Any]],
    req: dict[str, Any],
) -> tuple[dict[str, Any] | None, bool]:
    """Pick the best legal Step-1 from topLines, candidates, or legalActions when local Step-1 is illegal."""
    if not legal_actions:
        line = local_resp.get("line") or []
        return (line[0] if line else None), False
    for tl in local_resp.get("topLines") or []:
        tline = tl.get("line") or []
        if tline and match_step_to_legal_action(tline[0], legal_actions, req) is not None:
            return tline[0], True
    for cand in local_resp.get("candidates") or []:
        step = cand.get("step")
        if step and match_step_to_legal_action(step, legal_actions, req) is not None:
            return step, True
    non_end = [a for a in legal_actions if a.get("type") != "END_TURN"]
    chosen = non_end[0] if non_end else legal_actions[0]
    return legal_action_to_step(chosen, None, req), True


def _collect_involved_card_ids(
    req: dict[str, Any],
    *,
    lines: Iterable[list[dict[str, Any]]] = (),
    extra_cards: Iterable[str] = (),
) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()

    def add(cid: Any) -> None:
        if not isinstance(cid, str):
            return
        clean = cid.strip()
        if not clean or clean in ("__OWN_HERO__", "__ENEMY_HERO__") or clean in seen:
            return
        seen.add(clean)
        ordered.append(clean)

    for cid in extra_cards:
        add(cid)

    for hero_key in ("ownHero", "enemyHero"):
        hero = req.get(hero_key) or {}
        add(hero.get("cardId"))
        add(hero.get("heroPowerId"))
        weapon = hero.get("weapon") or {}
        add(weapon.get("cardId"))
        add(weapon.get("storedSpellCardId"))

    for zone_key in ("ownHand", "ownBoard", "enemyBoard", "ownSecrets", "enemyQuests", "ownActiveEnchantments"):
        for item in req.get(zone_key) or []:
            if isinstance(item, dict):
                add(item.get("cardId"))
                add(item.get("darkGiftCardId"))
                add(item.get("storedSpellCardId"))
                for ab in item.get("oldGodAbilities") or []:
                    add(ab)
                for ench in item.get("enchantments") or []:
                    add(ench)

    for action in req.get("legalActions") or []:
        if isinstance(action, dict):
            add(action.get("sourceCardId"))
            add(action.get("subOptionCardId"))
            for tgt in action.get("targets") or []:
                if isinstance(tgt, dict):
                    add(tgt.get("cardId"))

    for opt in req.get("offered") or req.get("choiceOptions") or []:
        if isinstance(opt, dict):
            add(opt.get("cardId"))
            add(opt.get("darkGiftCardId"))

    add(req.get("choiceSource"))
    add(req.get("choiceEffect"))

    for line in lines:
        for step in line:
            if isinstance(step, dict):
                add(step.get("source"))
                add(step.get("target"))
                add(step.get("ability"))
                add(step.get("subOptionCardId"))

    for list_key in ("ownCastSpells", "ownDiscardedCards"):
        for cid in (req.get(list_key) or [])[-8:]:
            add(cid)
    for cid in (req.get("oppPlayed") or [])[-12:]:
        add(cid)

    return ordered


def _summarize_board_state(
    req: dict[str, Any],
    catalog: Any | None,
    fallback_names: dict[str, str] | None,
) -> str:
    own_h = req.get("ownHero") or {}
    opp_h = req.get("enemyHero") or {}
    own_mana = int(own_h.get("baseMana", 0)) + int(own_h.get("tempMana", 0)) - int(own_h.get("usedMana", 0))
    own_hp = int(own_h.get("baseHealth", 30)) - int(own_h.get("damage", 0))
    opp_hp = int(opp_h.get("baseHealth", 30)) - int(opp_h.get("damage", 0))

    def fmt_minion(m: dict[str, Any]) -> str:
        name = _card_display_name(str(m.get("cardId") or ""), catalog, fallback_names)
        hp = int(m.get("health", 0)) - int(m.get("damage", 0))
        tags = []
        for k, zh in (("taunt", "嘲讽"), ("divineShield", "圣盾"), ("lifesteal", "吸血"),
                      ("poisonous", "剧毒"), ("windfury", "风怒"), ("reborn", "复生"),
                      ("stealth", "潜行"), ("frozen", "冻结")):
            if m.get(k):
                tags.append(zh)
        tag_str = f"[{','.join(tags)}]" if tags else ""
        return f"{name}({m.get('attack', 0)}/{hp}{tag_str},eid={m.get('entityId', 0)})"

    own_hand = [
        f"{_card_display_name(str(c.get('cardId') or ''), catalog, fallback_names)}({c.get('cost', 0)}费)"
        for c in (req.get("ownHand") or [])
    ]
    own_board = [fmt_minion(m) for m in (req.get("ownBoard") or [])]
    opp_board = [fmt_minion(m) for m in (req.get("enemyBoard") or [])]
    lines = [
        f"卡组: {req.get('deckName', 'Unknown')} | 回合: T{req.get('turn', 1)} | 可用法力: {own_mana}/{own_h.get('baseMana', 0)}",
        f"You({own_h.get('class', '')}): 血量 {own_hp} + 护甲 {own_h.get('armor', 0)} | 手牌({len(own_hand)}): {', '.join(own_hand) or '空'}",
        f"Opponent({opp_h.get('class', '')}): 血量 {opp_hp} + 护甲 {opp_h.get('armor', 0)} | 手牌数 {req.get('enemyHandCount', 0)} | 奥秘数 {req.get('enemySecretCount', 0)}",
        f"我方场面: {', '.join(own_board) or '空'}",
        f"敌方场面: {', '.join(opp_board) or '空'}",
    ]
    if req.get("enemyQuests"):
        quests = [
            f"{_card_display_name(str(q.get('cardId') or ''), catalog, fallback_names)}"
            f"({q.get('questProgress', 0)}/{q.get('questTotal', 0)})"
            for q in req["enemyQuests"]
        ]
        lines.append(f"敌方任务: {', '.join(quests)}")
    return "\n".join(lines)


def _is_high_risk_warning(msg: str) -> bool:
    if not msg:
        return False
    if "使用 MetadataOnly 无副作用近似" in msg:
        return False
    return True


def _parse_explicit_prob(obj: Any) -> float | None:
    """Strictly parse a probability value in [0.0, 1.0]; reject None, bool, non-numeric, NaN/Inf."""
    if obj is None or isinstance(obj, bool):
        return None
    if not isinstance(obj, (int, float)):
        return None
    val = float(obj)
    if not math.isfinite(val) or val < 0.0 or val > 1.0:
        return None
    return val


def _prob_or_default(obj: Any, default: float) -> float:
    parsed = _parse_explicit_prob(obj)
    return parsed if parsed is not None else default


def _safe_float(obj: Any, default: float) -> float:
    if obj is None or isinstance(obj, bool) or not isinstance(obj, (int, float)):
        return default
    val = float(obj)
    return val if math.isfinite(val) else default


@dataclass
class WildTurnPlan:
    """Short-lived per-turn plan cache for millisecond Tier 0 step reuse."""

    match_id: Any
    turn: int
    remaining_steps: list[dict[str, Any]]
    expected_max_hand_count: int
    hand_entity_ids: set[int]
    enemy_secret_count: int
    source_state_fp: tuple[Any, ...]
    win_prob: float
    neural_win_prob: float
    neural_logit: float
    posterior: list[dict[str, Any]] = field(default_factory=list)
    fidelity: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    reason: str = ""
    score: float = 0.0
    expected_consumed_hand_eid: int = 0
    step0_may_enter_board: bool = False
    own_board_entity_ids: set[int] = field(default_factory=set)
    enemy_board_entity_ids: set[int] = field(default_factory=set)


class CSharpAdvisorClient:
    """Thread-safe JSON-line client for the C# Experiment.dll autostone-advisor-serve child process."""

    def __init__(self, command: list[str], cwd: Path) -> None:
        self.command = command
        self.cwd = cwd
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._stderr_thread: threading.Thread | None = None
        self.ready_info: dict[str, Any] = {}
        self._start()

    def _start(self) -> None:
        self._proc = subprocess.Popen(
            self.command,
            cwd=self.cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        try:
            assert self._proc.stdout is not None and self._proc.stderr is not None

            def _forward_stderr() -> None:
                try:
                    proc = self._proc
                    if proc is None or proc.stderr is None:
                        return
                    for err_line in proc.stderr:
                        sys.stderr.write(err_line)
                        sys.stderr.flush()
                except (OSError, ValueError):
                    pass

            self._stderr_thread = threading.Thread(target=_forward_stderr, daemon=True)
            self._stderr_thread.start()

            line = self._proc.stdout.readline()
            if not line:
                raise RuntimeError("AutoStoneAdvisor child exited before sending ready handshake")
            info = json.loads(line)
            if not isinstance(info, dict) or info.get("status") != "ready":
                raise RuntimeError(f"Unexpected AutoStoneAdvisor handshake: {info!r}")
            self.ready_info = info
        except BaseException:
            self.close()
            raise

    def request(self, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._proc is None or self._proc.poll() is not None:
                raise RuntimeError("AutoStoneAdvisor child process is not running")
            assert self._proc.stdin is not None and self._proc.stdout is not None
            self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self._proc.stdin.flush()
            resp_line = self._proc.stdout.readline()
            if not resp_line:
                raise RuntimeError("AutoStoneAdvisor child exited without a response")
            return json.loads(resp_line)

    def poll(self) -> int | None:
        return None if self._proc is None else self._proc.poll()

    def close(self) -> None:
        proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                if proc.stdin is not None:
                    try:
                        proc.stdin.close()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=1.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
            for pipe in (proc.stdin, proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
        finally:
            self._proc = None


class WildHybridOrchestrator:
    """Orchestrates two-phase streaming, preemption, WildTurnPlan reuse, and 3-tier fusion gating."""

    def __init__(
        self,
        *,
        local_advisor: Any,
        llm_client: WildLLMClient,
        cost_guard: CostGuard | None = None,
        hsdata_catalog: Any | None = None,
        wild_overlay_ids: set[str] | None = None,
        disable_llm: bool = False,
        label: str = "HearthPilot-Wild",
        emit_fn: Callable[[dict[str, Any]], None] = write_stdout_json,
        async_phase2: bool = True,
        fallback_names: dict[str, str] | None = None,
    ) -> None:
        self.local_advisor = local_advisor
        self.llm_client = llm_client
        self.cost_guard = cost_guard if cost_guard is not None else llm_client.cost_guard
        self.hsdata_catalog = hsdata_catalog
        self.wild_overlay_ids = set(wild_overlay_ids or ())
        self.disable_llm = bool(disable_llm)
        self.label = label
        self.emit_fn = emit_fn
        self.async_phase2 = async_phase2
        self.fallback_names = dict(fallback_names or {})

        self._state_lock = threading.Lock()
        self.latest_advise_req_id: int | str | None = None
        self.active_cancels: dict[int | str, threading.Event] = {}
        self._internal_seq = 0
        self._current_match_id: Any = None
        self.turn_plan: WildTurnPlan | None = None
        self._bg_threads: set[threading.Thread] = set()
        self._bg_cond = threading.Condition()

    def llm_enabled(self) -> bool:
        return (not self.disable_llm) and self.llm_client.is_configured()

    def ready_payload(self) -> dict[str, Any]:
        child_info = getattr(self.local_advisor, "ready_info", None) or {}
        return {
            "status": "ready",
            "backend": "wild_hybrid",
            "format": "wild",
            "model": self.label,
            "supportsWinrate": True,
            "supportsStreaming": True,
            "supportsCancel": True,
            "llmConfigured": self.llm_enabled(),
            "llmModel": self.llm_client.model,
            "wildOverlayCards": int(child_info.get("wildOverlayCards") or len(self.wild_overlay_ids)),
        }

    def _emit(self, payload: dict[str, Any], req_id: int | str | None = None) -> None:
        out = dict(payload)
        if req_id is not None:
            out["reqId"] = req_id
        self.emit_fn(out)

    def _emit_if_active(
        self,
        token: int | str,
        cancel_event: threading.Event,
        payload: dict[str, Any],
        req_id: int | str | None = None,
    ) -> bool:
        with self._state_lock:
            if cancel_event.is_set() or self.latest_advise_req_id != token:
                return False
            self._emit(payload, req_id=req_id)
            return True

    def _next_req_token(self, req_id: int | str | None) -> tuple[int | str, threading.Event]:
        with self._state_lock:
            if req_id is None:
                self._internal_seq += 1
                token: int | str = f"_internal_{self._internal_seq}"
            else:
                token = req_id
            for old_id, ev in list(self.active_cancels.items()):
                if old_id != token:
                    ev.set()
            cancel_event = threading.Event()
            self.active_cancels[token] = cancel_event
            self.latest_advise_req_id = token
            return token, cancel_event

    def _is_cancelled(self, token: int | str, cancel_event: threading.Event) -> bool:
        with self._state_lock:
            return cancel_event.is_set() or self.latest_advise_req_id != token

    def _finish_req_token(self, token: int | str, cancel_event: threading.Event) -> None:
        with self._state_lock:
            if self.active_cancels.get(token) is cancel_event:
                self.active_cancels.pop(token, None)

    def _handle_match_boundary(self, req: dict[str, Any]) -> None:
        if "matchId" not in req or req["matchId"] is None:
            return
        match_id = req["matchId"]
        reset_needed = False
        with self._state_lock:
            if self._current_match_id is not None and match_id != self._current_match_id:
                reset_needed = True
            self._current_match_id = match_id
            if reset_needed:
                self.turn_plan = None
        if reset_needed:
            self.cost_guard.reset_match()

    @staticmethod
    def _state_fingerprint(req: dict[str, Any]) -> tuple[Any, ...]:
        own_h = req.get("ownHero") or {}
        mana = int(own_h.get("baseMana", 0)) + int(own_h.get("tempMana", 0)) - int(own_h.get("usedMana", 0))
        hand = tuple((c.get("entityId", 0), c.get("cardId", ""), c.get("cost", 0)) for c in (req.get("ownHand") or []))
        own_b = tuple(
            (m.get("entityId", 0), m.get("cardId", ""), m.get("attacksThisTurn", 0), m.get("damage", 0), m.get("exhausted", False))
            for m in (req.get("ownBoard") or [])
        )
        opp_b = tuple(
            (m.get("entityId", 0), m.get("cardId", ""), m.get("damage", 0))
            for m in (req.get("enemyBoard") or [])
        )
        return (
            req.get("matchId"),
            req.get("turn"),
            mana,
            int(req.get("ownCardsPlayedThisTurn") or 0),
            int(own_h.get("attacksThisTurn") or 0),
            bool(own_h.get("heroPowerExhausted", False)),
            int(req.get("enemySecretCount") or 0),
            hand,
            own_b,
            opp_b,
        )

    def _try_reuse_turn_plan(self, req: dict[str, Any]) -> dict[str, Any] | None:
        with self._state_lock:
            plan = self.turn_plan
            if plan is None:
                return None
            if (
                req.get("matchId") != plan.match_id
                or req.get("turn") != plan.turn
                or req.get("pendingChoice")
                or req.get("isOwnTurn", True) is False
                or int(req.get("enemySecretCount") or 0) != plan.enemy_secret_count
                or not plan.remaining_steps
            ):
                self.turn_plan = None
                return None

            hand = req.get("ownHand") or []
            if len(hand) > plan.expected_max_hand_count:
                self.turn_plan = None
                return None

            hand_eids = {int(c["entityId"]) for c in hand if isinstance(c, dict) and c.get("entityId")}
            if plan.expected_consumed_hand_eid > 0 and plan.expected_consumed_hand_eid in hand_eids:
                self.turn_plan = None
                return None
            if not hand_eids.issubset(plan.hand_entity_ids):
                self.turn_plan = None
                return None

            own_board_eids = {
                int(m["entityId"]) for m in (req.get("ownBoard") or []) if isinstance(m, dict) and m.get("entityId")
            }
            opp_board_eids = {
                int(m["entityId"]) for m in (req.get("enemyBoard") or []) if isinstance(m, dict) and m.get("entityId")
            }
            allowed_own_board_eids = set(plan.own_board_entity_ids)
            if plan.expected_consumed_hand_eid > 0 and plan.step0_may_enter_board:
                allowed_own_board_eids.add(plan.expected_consumed_hand_eid)
            if not own_board_eids.issubset(allowed_own_board_eids) or not opp_board_eids.issubset(
                plan.enemy_board_entity_ids
            ):
                self.turn_plan = None
                return None

            fp = self._state_fingerprint(req)
            if fp == plan.source_state_fp:
                return None

            legal_actions = req.get("legalActions") or []
            if not legal_actions:
                self.turn_plan = None
                return None

            next_step = plan.remaining_steps[0]
            matched = match_step_to_legal_action(next_step, legal_actions, req)
            if matched is None:
                self.turn_plan = None
                return None
            next_step = _bind_step_to_legal_action(next_step, matched, req)

            reused_line = [next_step, *plan.remaining_steps[1:]]
            next_remaining = plan.remaining_steps[1:]
            if not next_remaining or next_step.get("type") == "END_TURN" or next_remaining[0].get("type") == "CHOOSE":
                self.turn_plan = None
            else:
                consumes_hand = next_step.get("type") in ("PLAY_CARD", "CHOOSE_ONE", "TRADE_CARD")
                next_src_eid = int(next_step.get("sourceEntityId") or 0)
                expected_consumed_eid = next_src_eid if (consumes_hand and next_src_eid in hand_eids) else 0
                may_enter_board = next_step.get("type") in ("PLAY_CARD", "CHOOSE_ONE")
                self.turn_plan = WildTurnPlan(
                    match_id=plan.match_id,
                    turn=plan.turn,
                    remaining_steps=next_remaining,
                    expected_max_hand_count=max(0, len(hand) - (1 if consumes_hand else 0)),
                    hand_entity_ids=hand_eids,
                    enemy_secret_count=plan.enemy_secret_count,
                    source_state_fp=fp,
                    win_prob=plan.win_prob,
                    neural_win_prob=plan.neural_win_prob,
                    neural_logit=plan.neural_logit,
                    posterior=plan.posterior,
                    fidelity=plan.fidelity,
                    warnings=plan.warnings,
                    reason=plan.reason,
                    score=plan.score,
                    expected_consumed_hand_eid=expected_consumed_eid,
                    step0_may_enter_board=may_enter_board,
                    own_board_entity_ids=own_board_eids,
                    enemy_board_entity_ids=opp_board_eids,
                )

            return {
                "ok": True,
                "type": "advise",
                "lethal": False,
                "rerankerChanged": False,
                "drawFirstReordered": False,
                "model": self.label,
                "elapsedMs": 1,
                "nodes": 0,
                "planReused": True,
                "phase": "local_fast",
                "final": True,
                "decisionSource": "狂野·回合计划跟步",
                "line": reused_line,
                "candidates": [
                    {
                        "step": next_step,
                        "score": round(plan.score, 4),
                        "delta": 0.0,
                        "winProb": round(plan.win_prob, 4),
                        "winrateDelta": 0.0,
                    }
                ],
                "topLines": [
                    {
                        "id": "L1",
                        "line": reused_line,
                        "score": round(plan.score, 4),
                        "delta": 0.0,
                        "winProb": round(plan.win_prob, 4),
                        "touchedMetadataOnly": False,
                    }
                ],
                "fidelity": plan.fidelity or {
                    "highFidelity": True,
                    "metadataOnlyCount": 0,
                    "metadataOnlyCards": [],
                    "touchedByTopLine": False,
                },
                "winProb": plan.win_prob,
                "neuralWinProb": plan.neural_win_prob,
                "neuralLogit": plan.neural_logit,
                "posterior": plan.posterior,
                "warnings": plan.warnings,
                "reason": plan.reason or "沿用本回合已融合策略计划",
                "costSummary": self.cost_guard.snapshot(),
            }

    def _save_turn_plan(
        self,
        req: dict[str, Any],
        local_resp: dict[str, Any],
        chosen_line_obj: dict[str, Any],
        reason: str,
        *,
        token: int | str | None = None,
        cancel_event: threading.Event | None = None,
    ) -> None:
        def _is_stale_locked() -> bool:
            if cancel_event is not None and cancel_event.is_set():
                return True
            if token is not None and self.latest_advise_req_id != token:
                return True
            return False

        line = chosen_line_obj.get("line") or []
        if len(line) < 2 or req.get("pendingChoice") or int(req.get("enemySecretCount") or 0) > 0:
            with self._state_lock:
                if not _is_stale_locked():
                    self.turn_plan = None
            return
        step0 = line[0]
        if step0.get("type") in ("END_TURN", "TRADE_CARD", "CHOOSE"):
            with self._state_lock:
                if not _is_stale_locked():
                    self.turn_plan = None
            return
        remaining = line[1:]
        if not remaining or remaining[0].get("type") == "CHOOSE":
            with self._state_lock:
                if not _is_stale_locked():
                    self.turn_plan = None
            return
        hand = req.get("ownHand") or []
        hand_eids = {int(c["entityId"]) for c in hand if isinstance(c, dict) and c.get("entityId")}
        own_board_eids = {
            int(m["entityId"]) for m in (req.get("ownBoard") or []) if isinstance(m, dict) and m.get("entityId")
        }
        opp_board_eids = {
            int(m["entityId"]) for m in (req.get("enemyBoard") or []) if isinstance(m, dict) and m.get("entityId")
        }
        consumes_hand = step0.get("type") in ("PLAY_CARD", "CHOOSE_ONE")
        step0_src_eid = int(step0.get("sourceEntityId") or 0)
        expected_consumed_eid = step0_src_eid if (consumes_hand and step0_src_eid in hand_eids) else 0
        default_wp = _prob_or_default(local_resp.get("winProb"), 0.5)
        plan = WildTurnPlan(
            match_id=req.get("matchId"),
            turn=int(req.get("turn") or 1),
            remaining_steps=[dict(s) for s in remaining],
            expected_max_hand_count=max(0, len(hand) - (1 if consumes_hand else 0)),
            hand_entity_ids=hand_eids,
            enemy_secret_count=int(req.get("enemySecretCount") or 0),
            source_state_fp=self._state_fingerprint(req),
            win_prob=_prob_or_default(chosen_line_obj.get("winProb"), default_wp),
            neural_win_prob=_prob_or_default(local_resp.get("neuralWinProb"), default_wp),
            neural_logit=_safe_float(local_resp.get("neuralLogit"), 0.0),
            posterior=list(local_resp.get("posterior") or []),
            fidelity=dict(local_resp.get("fidelity") or {
                "highFidelity": False,
                "metadataOnlyCount": 0,
                "metadataOnlyCards": [],
                "touchedByTopLine": False,
            }),
            warnings=list(local_resp.get("warnings") or []),
            reason=reason,
            score=_safe_float(chosen_line_obj.get("score"), 0.0),
            expected_consumed_hand_eid=expected_consumed_eid,
            step0_may_enter_board=consumes_hand,
            own_board_entity_ids=own_board_eids,
            enemy_board_entity_ids=opp_board_eids,
        )
        with self._state_lock:
            if not _is_stale_locked():
                self.turn_plan = plan

    def _spawn_phase2(self, fn: Callable[[], None]) -> None:
        if not self.async_phase2:
            fn()
            return

        def _runner() -> None:
            try:
                fn()
            finally:
                with self._bg_cond:
                    self._bg_threads.discard(threading.current_thread())
                    self._bg_cond.notify_all()

        t = threading.Thread(target=_runner, daemon=True)
        with self._bg_cond:
            self._bg_threads.add(t)
        t.start()

    def wait_idle(self, timeout: float | None = 5.0) -> bool:
        """Wait for all active Phase 2 background tasks to finish."""
        deadline = None if timeout is None else (time.monotonic() + timeout)
        with self._bg_cond:
            while self._bg_threads:
                remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
                if remaining is not None and remaining <= 0:
                    return False
                self._bg_cond.wait(timeout=remaining)
            return True

    def close(self) -> None:
        with self._state_lock:
            for ev in self.active_cancels.values():
                ev.set()
            self.active_cancels.clear()
        self.wait_idle(timeout=2.0)

    def _card_block(self, card_ids: Iterable[str], max_chars: int = 2400) -> str:
        if self.hsdata_catalog is not None:
            text = self.hsdata_catalog.format_cards_for_prompt(
                card_ids, locale="zhCN", max_cards=36, max_chars=max_chars
            )
            if text:
                return text
        lines = []
        seen: set[str] = set()
        for cid in card_ids:
            clean = str(cid or "").strip()
            if not clean or clean in seen:
                continue
            seen.add(clean)
            lines.append(f"[{clean}] {_card_display_name(clean, None, self.fallback_names)}")
        return "\n".join(lines[:30])

    def _build_tier1_messages(
        self,
        req: dict[str, Any],
        local_resp: dict[str, Any],
        near_lines: list[dict[str, Any]],
    ) -> list[dict[str, str]]:
        card_ids = _collect_involved_card_ids(
            req, lines=[l.get("line") or [] for l in near_lines]
        )
        cards_block = self._card_block(card_ids, max_chars=2400)
        board_summary = _summarize_board_state(req, self.hsdata_catalog, self.fallback_names)
        lines_block = "\n".join(
            f"- {l['id']}: 胜率 {_prob_or_default(l.get('winProb'), 0.0) * 100:.1f}% | "
            f"{_format_line_zh(l.get('line') or [], self.hsdata_catalog, self.fallback_names)}"
            for l in near_lines
        )
        allowed_ids = ", ".join(str(l["id"]) for l in near_lines)
        system = (
            "你是炉石传说狂野模式的战略仲裁助手。你必须严格在给定的近优候选路线中选择最合理的一条，"
            "绝不能编造列表之外的路线 ID。只输出合法 JSON：{\"chosenLineId\": \"L1\", \"reason\": \"一句话中文理由\"}。"
        )
        user = (
            f"【当前局面】\n{board_summary}\n\n"
            f"【涉及卡牌文本】\n{cards_block or '(无)'}\n\n"
            f"【本地搜索近优候选路线（允许选择范围: {allowed_ids}）】\n{lines_block}\n\n"
            "请结合奥秘防备、资源节奏与跨回合斩杀潜力，从上述候选路线中选择最优的一条，返回 JSON。"
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _build_tier2_messages(
        self,
        req: dict[str, Any],
        local_resp: dict[str, Any],
        legal_actions: list[dict[str, Any]],
        extra_meta_cards: Iterable[str] = (),
    ) -> list[dict[str, str]]:
        fidelity = local_resp.get("fidelity") or {}
        meta_cards = list(dict.fromkeys([*(fidelity.get("metadataOnlyCards") or []), *extra_meta_cards]))
        local_line = local_resp.get("line") or []
        card_ids = _collect_involved_card_ids(
            req, lines=[local_line], extra_cards=meta_cards
        )
        cards_block = self._card_block(card_ids, max_chars=2800)
        board_summary = _summarize_board_state(req, self.hsdata_catalog, self.fallback_names)
        missing_block = self._card_block(meta_cards, max_chars=1400) if meta_cards else "(无)"

        actions_lines: list[str] = []
        for act in legal_actions:
            aid = act.get("actionId", "")
            atype = act.get("type", "")
            src_cid = str(act.get("sourceCardId") or "")
            src_name = _card_display_name(src_cid, self.hsdata_catalog, self.fallback_names)
            sub_cid = str(act.get("subOptionCardId") or "")
            sub_str = f" · 分支:{_card_display_name(sub_cid, self.hsdata_catalog, self.fallback_names)}" if sub_cid else ""
            targets = act.get("targets") or []
            if targets:
                tgt_parts = [
                    f"{t.get('entityId')}:{_card_display_name('__ENEMY_HERO__' if t.get('zone')=='HERO' and t.get('side')=='enemy' else '__OWN_HERO__' if t.get('zone')=='HERO' and t.get('side')=='own' else str(t.get('cardId') or ''), self.hsdata_catalog, self.fallback_names)}"
                    for t in targets
                ]
                tgt_str = f" -> 可选目标[{', '.join(tgt_parts)}]"
            else:
                tgt_str = ""
            actions_lines.append(f"- {aid}: {atype} {src_name}({src_cid}){sub_str}{tgt_str}")

        system = (
            "你是炉石传说狂野模式的缺卡语义修正专家。当前局面包含本地模拟器未实现效果的 MetadataOnly 卡牌"
            "（模拟器仅作无副作用白板近似）。你必须严格从权威 legalActions 白名单中选择最合理的 Step-1 动作，"
            "若该动作存在多个可选目标，必须同时给出合法的 targetEntityId。"
            "只输出合法 JSON：{\"actionId\": \"A0\", \"targetEntityId\": 0, \"reason\": \"一句话中文因果说明\"}。"
        )
        user = (
            f"【当前局面】\n{board_summary}\n\n"
            f"【MetadataOnly 未实现卡完整文本】\n{missing_block}\n\n"
            f"【本局涉及卡牌文本】\n{cards_block or '(无)'}\n\n"
            f"【本地参考信息】全局胜率={_prob_or_default(local_resp.get('winProb'), 0.5) * 100:.1f}% | "
            f"本地参考路线={_format_line_zh(local_line, self.hsdata_catalog, self.fallback_names)}\n\n"
            f"【权威 Step-1 legalActions 白名单】\n" + "\n".join(actions_lines)
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _build_mulligan_messages(
        self,
        req: dict[str, Any],
        local_resp: dict[str, Any],
    ) -> list[dict[str, str]]:
        offered = req.get("offered") or []
        card_ids = [str(c.get("cardId") or "") for c in offered if c.get("cardId")]
        cards_block = self._card_block(card_ids, max_chars=2000)
        offered_lines = [
            f"- entityId={c['entityId']} | [{c.get('cardId', '')}] {_card_display_name(str(c.get('cardId', '')), self.hsdata_catalog, self.fallback_names)} ({c.get('cost', 0)}费)"
            for c in offered
        ]
        local_keep_ids = [c.get("EntityId", c.get("entityId")) for c in (local_resp.get("keep") or [])]
        order = "后手(有硬币)" if req.get("hasCoin") else "先手"
        system = (
            "你是炉石传说狂野模式的起手留牌顾问。请结合我方卡组形态、对手职业与卡牌文本，"
            "复核本地模型的留牌建议。keepEntityIds 中的每个整数必须来自 offered 列表。"
            "只输出合法 JSON：{\"keepEntityIds\": [10], \"reason\": \"一句话中文留牌理由\"}。"
        )
        user = (
            f"卡组: {req.get('deckName', '')} | 对手职业: {req.get('opponentClass', '')} | 顺序: {order}\n"
            f"【起手候选牌】\n" + "\n".join(offered_lines) + "\n\n"
            f"【卡牌文本】\n{cards_block or '(无)'}\n\n"
            f"【本地模型初步建议保留 entityId】{local_keep_ids}"
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    def _build_choose_messages(
        self,
        req: dict[str, Any],
        local_resp: dict[str, Any],
        options: list[dict[str, Any]],
        has_metadata_only: bool,
    ) -> list[dict[str, str]]:
        card_ids = _collect_involved_card_ids(req)
        cards_block = self._card_block(card_ids, max_chars=2400)
        board_summary = _summarize_board_state(req, self.hsdata_catalog, self.fallback_names)
        opt_lines = [
            f"- index={idx} | entityId={opt.get('entityId')} | [{opt.get('cardId', '')}] "
            f"{_card_display_name(str(opt.get('cardId', '')), self.hsdata_catalog, self.fallback_names)} "
            f"({opt.get('cost', 0)}费, 本地胜率={_prob_or_default(opt.get('winProb'), 0.5) * 100:.1f}%)"
            for idx, opt in enumerate(options)
        ]
        system = (
            "你是炉石传说狂野模式的发现/抉择仲裁助手。请根据当前局面与卡牌文本从给定选项中选出最优 index（0 到 N-1）。"
            "只输出合法 JSON：{\"chosenIndex\": 0, \"reason\": \"一句话中文选择理由\"}。"
        )
        user = (
            f"【当前局面】\n{board_summary}\n\n"
            f"选项来源: {req.get('choiceSource', '')} | 类型: {req.get('choiceType', '')} | 含未实现卡: {has_metadata_only}\n"
            f"【候选项】\n" + "\n".join(opt_lines) + "\n\n"
            f"【涉及卡牌文本】\n{cards_block or '(无)'}"
        )
        return [{"role": "system", "content": system}, {"role": "user", "content": user}]

    @staticmethod
    def _parse_optional_int(raw: Any, field_name: str) -> int | None:
        if raw is None or raw == "":
            return None
        if isinstance(raw, bool):
            raise ValidationFallbackError(f"非法 {field_name}: {raw!r}")
        if isinstance(raw, int):
            return raw
        if isinstance(raw, str) and raw.strip().lstrip("-").isdigit():
            return int(raw.strip())
        raise ValidationFallbackError(f"非法 {field_name}: {raw!r}")

    def _emit_advise_fallback(
        self,
        *,
        req: dict[str, Any],
        local_resp: dict[str, Any],
        token: int | str,
        cancel_event: threading.Event,
        reason: str,
    ) -> None:
        legal_actions = req.get("legalActions") or []
        line = list(local_resp.get("line") or [])
        warnings = list(local_resp.get("warnings") or [])
        step1_legal = (not legal_actions) or (
            bool(line) and match_step_to_legal_action(line[0], legal_actions, req) is not None
        )
        if legal_actions and not step1_legal:
            fb_step, changed = _fallback_legal_step(local_resp, legal_actions, req)
            if fb_step is not None:
                line = [fb_step]
                if changed:
                    warnings.append("本地推荐动作与权威合法动作不一致，已回退到合法动作")
        self._emit_if_active(
            token,
            cancel_event,
            {
                **local_resp,
                "phase": "local_fallback",
                "final": True,
                "decisionSource": "本地回退（云端异常/超时）",
                "line": line,
                "warnings": warnings,
                "reason": reason,
                "costSummary": self.cost_guard.snapshot(),
            },
            req_id=req.get("reqId"),
        )

    def _handle_advise(self, req: dict[str, Any]) -> None:
        self._handle_match_boundary(req)
        req_id = req.get("reqId")
        token, cancel_event = self._next_req_token(req_id)
        spawned_phase2 = False

        try:
            reused = self._try_reuse_turn_plan(req)
            if reused is not None:
                self._emit_if_active(token, cancel_event, reused, req_id=req_id)
                return

            if self._is_cancelled(token, cancel_event):
                return

            local_resp = self.local_advisor.request(req)
            if self._is_cancelled(token, cancel_event):
                return

            if not local_resp.get("ok"):
                self._emit_if_active(token, cancel_event, {**local_resp, "final": True}, req_id=req_id)
                return

            line = list(local_resp.get("line") or [])
            raw_fidelity = local_resp.get("fidelity")
            fidelity = raw_fidelity if isinstance(raw_fidelity, dict) else {}
            touched = bool(fidelity.get("touchedByTopLine", False))
            top_lines = list(local_resp.get("topLines") or [])
            if not top_lines and line:
                top_lines = [
                    {
                        "id": "L1",
                        "line": line,
                        "score": _prob_or_default(local_resp.get("winProb"), 0.5),
                        "delta": 0.0,
                        "winProb": _parse_explicit_prob(local_resp.get("winProb")),
                        "touchedMetadataOnly": touched,
                    }
                ]
            legal_actions = req.get("legalActions") or []
            step1_legal = (not legal_actions) or (
                bool(line) and match_step_to_legal_action(line[0], legal_actions, req) is not None
            )
            enemy_secrets = int(req.get("enemySecretCount") or 0)
            lethal = bool(local_resp.get("lethal", False))
            warnings = list(local_resp.get("warnings") or [])

            meta_only_cards = {
                str(c).strip()
                for c in (fidelity.get("metadataOnlyCards") or [])
                if str(c).strip()
            }
            has_authoritative_meta_list = isinstance(local_resp.get("fidelity"), dict) and (
                "metadataOnlyCards" in local_resp["fidelity"]
            )
            effective_meta_cards = (
                meta_only_cards if has_authoritative_meta_list else (meta_only_cards | self.wild_overlay_ids)
            )
            playable_meta_cards = [
                str(a.get("sourceCardId") or "").strip()
                for a in legal_actions
                if str(a.get("sourceCardId") or "").strip() in effective_meta_cards
            ]
            has_playable_meta = bool(playable_meta_cards)

            def _aligned_local_payload() -> dict[str, Any]:
                out_line = line
                out_warnings = list(warnings)
                if legal_actions and not step1_legal:
                    fb_step, changed = _fallback_legal_step(local_resp, legal_actions, req)
                    if fb_step is not None:
                        out_line = [fb_step]
                        if changed:
                            out_warnings.append("本地推荐动作与权威合法动作不一致，已对齐合法动作")
                return {**local_resp, "line": out_line, "warnings": out_warnings}

            # 1. LLM disabled / unconfigured -> Tier 0 local mode
            if not self.llm_enabled():
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **_aligned_local_payload(),
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "狂野·本地模式（未配置云端Key）",
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            # 2. CostGuard already tripped -> circuit_open Tier 0
            if self.cost_guard.tripped:
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **_aligned_local_payload(),
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "已熔断回退本地",
                        "fusionTier": "circuit_open",
                        "reason": self.cost_guard.trip_reason,
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            # 3. Single legal action -> Tier 0 deterministic fast path
            if len(legal_actions) == 1:
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **_aligned_local_payload(),
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "狂野·本地快路径",
                        "fusionTier": "tier0",
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            # 4. Tier 2 gate: touchedMetadataOnly OR playable MetadataOnly card in legalActions OR Step-1 illegal
            if touched or has_playable_meta or (legal_actions and not step1_legal):
                if not legal_actions:
                    # Without legalActions whitelist, safely emit local fallback
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **_aligned_local_payload(),
                            "phase": "local_fast",
                            "final": True,
                            "decisionSource": "狂野·本地快路径",
                            "fusionTier": "tier0",
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                    return

                messages = self._build_tier2_messages(
                    req, local_resp, legal_actions, extra_meta_cards=playable_meta_cards
                )
                est_in, est_out = estimate_chat_tokens(messages, 256)
                allowed, trip_reason = self.cost_guard.can_call(est_in, est_out)
                if not allowed:
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **_aligned_local_payload(),
                            "phase": "local_fast",
                            "final": True,
                            "decisionSource": "已熔断回退本地",
                            "fusionTier": "circuit_open",
                            "reason": trip_reason,
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                    return

                if not self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **_aligned_local_payload(),
                        "phase": "local_fast",
                        "final": False,
                        "decisionSource": "本地快推（含未实现卡）· 等待LLM修正...",
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                ):
                    return

                own_names, opp_names = _extract_names_for_sanitization(req)
                legal_by_id = {str(a.get("actionId")): a for a in legal_actions}

                def _run_tier2() -> None:
                    llm_resp = None
                    try:
                        if self._is_cancelled(token, cancel_event):
                            return
                        llm_resp = self.llm_client.chat(
                            messages,
                            expect_json=True,
                            max_tokens=256,
                            cancel_event=cancel_event,
                            own_names=own_names,
                            opp_names=opp_names,
                            record_usage=False,
                        )
                        parsed = llm_resp.parsed or {}
                        action_id = str(parsed.get("actionId", "")).strip()
                        action = legal_by_id.get(action_id)
                        if action is None:
                            raise ValidationFallbackError(f"非法 actionId: {action_id!r}")

                        targets = action.get("targets") or []
                        raw_target = parsed.get("targetEntityId")
                        parsed_tid = self._parse_optional_int(raw_target, "targetEntityId")
                        target_eid: int | None = None
                        if targets:
                            valid_eids = {int(t.get("entityId") or 0) for t in targets}
                            if parsed_tid is not None and parsed_tid != 0:
                                if parsed_tid not in valid_eids:
                                    raise ValidationFallbackError(f"非法 targetEntityId: {parsed_tid}")
                                target_eid = parsed_tid
                            elif len(targets) == 1:
                                target_eid = int(targets[0].get("entityId") or 0)
                            else:
                                raise ValidationFallbackError("多目标动作缺少合法 targetEntityId")
                        elif parsed_tid is not None and parsed_tid != 0:
                            raise ValidationFallbackError(f"无目标动作给出了非法 targetEntityId: {raw_target}")

                        chosen_step = legal_action_to_step(action, target_eid, req)
                        changed = (not line) or (not _steps_equivalent(chosen_step, line[0]))
                        self.cost_guard.record_success(
                            llm_resp.input_tokens,
                            llm_resp.output_tokens,
                            changed_decision=changed,
                            fixed_low_fidelity=True,
                            track_roi=True,
                        )

                        reason = sanitize_player_names(
                            redact_secrets(str(parsed.get("reason") or "结合缺失卡完整文本修正本地路线"), [self.llm_client.api_key]),
                            own_names=own_names,
                            opp_names=opp_names,
                        )
                        wp = _prob_or_default(local_resp.get("winProb"), 0.5)
                        new_cands = [
                            {
                                "step": chosen_step,
                                "score": round(wp, 4),
                                "delta": 0.0,
                                "winProb": round(wp, 4),
                                "winrateDelta": 0.0,
                            },
                            *(local_resp.get("candidates") or [])[:2],
                        ]
                        self._emit_if_active(
                            token,
                            cancel_event,
                            {
                                **local_resp,
                                "phase": "llm_fused",
                                "final": True,
                                "decisionSource": "狂野·缺卡修正",
                                "fusionTier": "tier2",
                                "chosenActionId": action_id,
                                "rerankerChanged": changed,
                                "line": [chosen_step],
                                "candidates": new_cands,
                                "reason": reason,
                                "costSummary": self.cost_guard.snapshot(),
                            },
                            req_id=req_id,
                        )
                    except LLMCancelledError:
                        return
                    except ValidationFallbackError as exc:
                        if llm_resp is not None:
                            self.cost_guard.record_failure(
                                str(exc),
                                input_tokens=llm_resp.input_tokens,
                                output_tokens=llm_resp.output_tokens,
                            )
                        else:
                            self.cost_guard.record_failure(str(exc))
                        self._emit_advise_fallback(
                            req=req, local_resp=local_resp, token=token, cancel_event=cancel_event,
                            reason=f"云端动作校验失败，已回退本地路线（{exc}）",
                        )
                    except (CostGuardTrippedError, LLMClientError) as exc:
                        self._emit_advise_fallback(
                            req=req, local_resp=local_resp, token=token, cancel_event=cancel_event,
                            reason=redact_secrets(str(exc), [self.llm_client.api_key]),
                        )
                    except Exception as exc:
                        if llm_resp is not None:
                            self.cost_guard.record_failure(
                                type(exc).__name__,
                                input_tokens=llm_resp.input_tokens,
                                output_tokens=llm_resp.output_tokens,
                            )
                        else:
                            self.cost_guard.record_failure(type(exc).__name__)
                        self._emit_advise_fallback(
                            req=req, local_resp=local_resp, token=token, cancel_event=cancel_event,
                            reason=f"云端异常，已回退本地（{type(exc).__name__}）",
                        )
                    finally:
                        self._finish_req_token(token, cancel_event)

                spawned_phase2 = True
                self._spawn_phase2(_run_tier2)
                return

            # 5. High-fidelity Tier 0 deterministic fast paths
            high_risk = (
                enemy_secrets > 0
                or bool(req.get("enemyQuests"))
                or any(_is_high_risk_warning(w) for w in warnings)
            )
            if lethal and enemy_secrets == 0 and not high_risk:
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "狂野·本地快路径",
                        "fusionTier": "tier0",
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            is_own_turn = True if req.get("isOwnTurn") is None else bool(req.get("isOwnTurn"))
            top_prob = _parse_explicit_prob(top_lines[0].get("winProb")) if top_lines else None
            line_probs = [_parse_explicit_prob(l.get("winProb")) for l in top_lines]
            all_lines_have_valid_prob = bool(top_lines) and all(p is not None for p in line_probs)

            def _is_near_line(cand: dict[str, Any]) -> bool:
                if legal_actions and not (
                    cand.get("line") and match_step_to_legal_action(cand["line"][0], legal_actions, req) is not None
                ):
                    return False
                if top_prob is None:
                    return True
                cand_prob = _parse_explicit_prob(cand.get("winProb"))
                if cand_prob is None:
                    return True
                return (top_prob - cand_prob) <= 0.08

            near_lines = [l for l in top_lines if _is_near_line(l)]
            if top_lines and (not near_lines or near_lines[0].get("id") != top_lines[0].get("id")):
                near_lines = [top_lines[0], *[l for l in near_lines if l.get("id") != top_lines[0].get("id")]]

            top2_prob = _parse_explicit_prob(top_lines[1].get("winProb")) if len(top_lines) >= 2 else None
            clear_gap = (
                len(top_lines) >= 2
                and top_prob is not None
                and top2_prob is not None
                and (top_prob - top2_prob) >= 0.07
            )
            raw_meta_count = fidelity.get("metadataOnlyCount", 0)
            if isinstance(raw_meta_count, bool):
                metadata_only_count = 1
            else:
                try:
                    metadata_only_count = int(raw_meta_count or 0)
                except (TypeError, ValueError):
                    metadata_only_count = 1
            high_fidelity = (
                bool(fidelity.get("highFidelity", False))
                and metadata_only_count == 0
                and not touched
                and not has_playable_meta
                and step1_legal
                and not any(bool(l.get("touchedMetadataOnly")) for l in near_lines)
            )
            near_probs = [
                p for p in (_parse_explicit_prob(l.get("winProb")) for l in near_lines) if p is not None
            ]
            neural_prob = _parse_explicit_prob(local_resp.get("neuralWinProb"))
            one_sided_win = (
                all_lines_have_valid_prob
                and top_prob is not None
                and top_prob >= 0.95
                and all(p >= 0.92 for p in near_probs)
                and (neural_prob is None or neural_prob >= 0.95)
            )
            one_sided_loss = (
                all_lines_have_valid_prob
                and top_prob is not None
                and top_prob <= 0.05
                and all(p <= 0.08 for p in near_probs)
                and (neural_prob is None or neural_prob <= 0.05)
            )
            decided_game = (
                is_own_turn
                and high_fidelity
                and not high_risk
                and enemy_secrets == 0
                and (one_sided_win or one_sided_loss)
            )

            if decided_game:
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "狂野·本地快路径",
                        "fusionTier": "tier0",
                        "reason": "局势已定（高保真），本地秒出省去云端调用",
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            if not high_risk and (
                clear_gap or (len(near_lines) <= 1 and (not top_lines or all_lines_have_valid_prob))
            ):
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "狂野·本地快路径",
                        "fusionTier": "tier0",
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            # 6. Tier 1: High-fidelity bounded strategic arbitration
            messages = self._build_tier1_messages(req, local_resp, near_lines)
            est_in, est_out = estimate_chat_tokens(messages, 200)
            allowed, trip_reason = self.cost_guard.can_call(est_in, est_out)
            if not allowed:
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "已熔断回退本地",
                        "fusionTier": "circuit_open",
                        "reason": trip_reason,
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            if not self._emit_if_active(
                token,
                cancel_event,
                {
                    **local_resp,
                    "phase": "local_fast",
                    "final": False,
                    "decisionSource": "本地快推 · 等待融合...",
                    "costSummary": self.cost_guard.snapshot(),
                },
                req_id=req_id,
            ):
                return

            near_by_id = {str(l["id"]): l for l in near_lines}
            own_names, opp_names = _extract_names_for_sanitization(req)

            def _run_tier1() -> None:
                llm_resp = None
                try:
                    if self._is_cancelled(token, cancel_event):
                        return
                    llm_resp = self.llm_client.chat(
                        messages,
                        expect_json=True,
                        max_tokens=200,
                        cancel_event=cancel_event,
                        own_names=own_names,
                        opp_names=opp_names,
                        record_usage=False,
                    )
                    parsed = llm_resp.parsed or {}
                    chosen_id = str(parsed.get("chosenLineId", "")).strip()
                    chosen_line_obj = near_by_id.get(chosen_id)
                    if chosen_line_obj is None:
                        raise ValidationFallbackError(f"chosenLineId 超出近优集: {chosen_id!r}")
                    chosen_steps = list(chosen_line_obj.get("line") or [])
                    if legal_actions and (
                        not chosen_steps
                        or match_step_to_legal_action(chosen_steps[0], legal_actions, req) is None
                    ):
                        raise ValidationFallbackError(f"候选路线 {chosen_id} Step-1 不在 legalActions 内")

                    changed = chosen_id != "L1"
                    self.cost_guard.record_success(
                        llm_resp.input_tokens,
                        llm_resp.output_tokens,
                        changed_decision=changed,
                        fixed_low_fidelity=False,
                        track_roi=True,
                    )

                    reason = sanitize_player_names(
                        redact_secrets(str(parsed.get("reason") or "高保真近优路线战略仲裁"), [self.llm_client.api_key]),
                        own_names=own_names,
                        opp_names=opp_names,
                    )
                    self._save_turn_plan(
                        req,
                        local_resp,
                        chosen_line_obj,
                        reason,
                        token=token,
                        cancel_event=cancel_event,
                    )

                    chosen_wp = _prob_or_default(
                        chosen_line_obj.get("winProb"),
                        top_prob if top_prob is not None else 0.5,
                    )
                    cands = list(local_resp.get("candidates") or [])
                    if changed and chosen_steps:
                        cands = [
                            {
                                "step": chosen_steps[0],
                                "score": round(_safe_float(chosen_line_obj.get("score"), 0.0), 4),
                                "delta": 0.0,
                                "winProb": round(chosen_wp, 4),
                                "winrateDelta": 0.0,
                            },
                            *[c for c in cands if not _steps_equivalent(c.get("step"), chosen_steps[0])][:2],
                        ]

                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **local_resp,
                            "phase": "llm_fused",
                            "final": True,
                            "decisionSource": "狂野·策略融合",
                            "fusionTier": "tier1",
                            "chosenLineId": chosen_id,
                            "rerankerChanged": changed,
                            "line": chosen_steps,
                            "winProb": chosen_wp,
                            "candidates": cands,
                            "reason": reason,
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                except LLMCancelledError:
                    return
                except ValidationFallbackError as exc:
                    if llm_resp is not None:
                        self.cost_guard.record_failure(
                            str(exc),
                            input_tokens=llm_resp.input_tokens,
                            output_tokens=llm_resp.output_tokens,
                        )
                    else:
                        self.cost_guard.record_failure(str(exc))
                    self._emit_advise_fallback(
                        req=req, local_resp=local_resp, token=token, cancel_event=cancel_event,
                        reason=f"云端候选校验失败，已回退本地路线（{exc}）",
                    )
                except (CostGuardTrippedError, LLMClientError) as exc:
                    self._emit_advise_fallback(
                        req=req, local_resp=local_resp, token=token, cancel_event=cancel_event,
                        reason=redact_secrets(str(exc), [self.llm_client.api_key]),
                    )
                except Exception as exc:
                    if llm_resp is not None:
                        self.cost_guard.record_failure(
                            type(exc).__name__,
                            input_tokens=llm_resp.input_tokens,
                            output_tokens=llm_resp.output_tokens,
                        )
                    else:
                        self.cost_guard.record_failure(type(exc).__name__)
                    self._emit_advise_fallback(
                        req=req, local_resp=local_resp, token=token, cancel_event=cancel_event,
                        reason=f"云端异常，已回退本地（{type(exc).__name__}）",
                    )
                finally:
                    self._finish_req_token(token, cancel_event)

            spawned_phase2 = True
            self._spawn_phase2(_run_tier1)
        finally:
            if not spawned_phase2:
                self._finish_req_token(token, cancel_event)

    def _handle_mulligan(self, req: dict[str, Any]) -> None:
        self._handle_match_boundary(req)
        with self._state_lock:
            self.turn_plan = None
        req_id = req.get("reqId")
        token, cancel_event = self._next_req_token(req_id)
        spawned_phase2 = False

        try:
            local_resp = self.local_advisor.request(req)
            if self._is_cancelled(token, cancel_event):
                return
            if not local_resp.get("ok"):
                self._emit_if_active(token, cancel_event, {**local_resp, "final": True}, req_id=req_id)
                return

            if not self.llm_enabled():
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "狂野·本地模式（未配置云端Key）",
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            if self.cost_guard.tripped:
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "已熔断回退本地",
                        "fusionTier": "circuit_open",
                        "reason": self.cost_guard.trip_reason,
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            messages = self._build_mulligan_messages(req, local_resp)
            est_in, est_out = estimate_chat_tokens(messages, 200)
            allowed, trip_reason = self.cost_guard.can_call(est_in, est_out)
            if not allowed:
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "已熔断回退本地",
                        "fusionTier": "circuit_open",
                        "reason": trip_reason,
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            if not self._emit_if_active(
                token,
                cancel_event,
                {
                    **local_resp,
                    "phase": "local_fast",
                    "final": False,
                    "decisionSource": "本地快推 · 等待融合...",
                    "costSummary": self.cost_guard.snapshot(),
                },
                req_id=req_id,
            ):
                return

            offered = list(req.get("offered") or [])
            offered_ids = {int(c["entityId"]) for c in offered if "entityId" in c}
            local_keep_ids = {
                int(c.get("EntityId", c.get("entityId")))
                for c in (local_resp.get("keep") or [])
                if c.get("EntityId", c.get("entityId")) is not None
            }
            own_names, opp_names = _extract_names_for_sanitization(req)

            def _run_mulligan() -> None:
                llm_resp = None
                try:
                    if self._is_cancelled(token, cancel_event):
                        return
                    llm_resp = self.llm_client.chat(
                        messages,
                        expect_json=True,
                        max_tokens=200,
                        cancel_event=cancel_event,
                        own_names=own_names,
                        opp_names=opp_names,
                        record_usage=False,
                    )
                    parsed = llm_resp.parsed or {}
                    raw_keep = parsed.get("keepEntityIds")
                    if not isinstance(raw_keep, list) or any(isinstance(x, bool) or not isinstance(x, int) for x in raw_keep):
                        raise ValidationFallbackError("keepEntityIds 必须为 entityId 整数列表")
                    keep_set = set(raw_keep)
                    if not keep_set.issubset(offered_ids):
                        raise ValidationFallbackError("keepEntityIds 包含不在 offered 中的 entityId")

                    self.cost_guard.record_success(
                        llm_resp.input_tokens,
                        llm_resp.output_tokens,
                        changed_decision=(keep_set != local_keep_ids),
                        fixed_low_fidelity=False,
                        track_roi=True,
                    )

                    keep = [
                        {"entityId": c["entityId"], "cardId": c["cardId"], "cost": c.get("cost", 0)}
                        for c in offered if int(c["entityId"]) in keep_set
                    ]
                    replace = [
                        {"entityId": c["entityId"], "cardId": c["cardId"], "cost": c.get("cost", 0)}
                        for c in offered if int(c["entityId"]) not in keep_set
                    ]
                    reason = sanitize_player_names(
                        redact_secrets(str(parsed.get("reason") or "结合狂野对局节奏复核起手留牌"), [self.llm_client.api_key]),
                        own_names=own_names,
                        opp_names=opp_names,
                    )
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **local_resp,
                            "phase": "llm_fused",
                            "final": True,
                            "decisionSource": "狂野·策略融合",
                            "fusionTier": "tier1",
                            "keep": keep,
                            "replace": replace,
                            "reason": reason,
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                except LLMCancelledError:
                    return
                except ValidationFallbackError as exc:
                    if llm_resp is not None:
                        self.cost_guard.record_failure(
                            str(exc),
                            input_tokens=llm_resp.input_tokens,
                            output_tokens=llm_resp.output_tokens,
                        )
                    else:
                        self.cost_guard.record_failure(str(exc))
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **local_resp,
                            "phase": "local_fallback",
                            "final": True,
                            "decisionSource": "本地回退（云端异常/超时）",
                            "reason": f"云端留牌校验失败，已回退本地（{exc}）",
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                except (CostGuardTrippedError, LLMClientError) as exc:
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **local_resp,
                            "phase": "local_fallback",
                            "final": True,
                            "decisionSource": "本地回退（云端异常/超时）",
                            "reason": redact_secrets(str(exc), [self.llm_client.api_key]),
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                except Exception as exc:
                    if llm_resp is not None:
                        self.cost_guard.record_failure(
                            type(exc).__name__,
                            input_tokens=llm_resp.input_tokens,
                            output_tokens=llm_resp.output_tokens,
                        )
                    else:
                        self.cost_guard.record_failure(type(exc).__name__)
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **local_resp,
                            "phase": "local_fallback",
                            "final": True,
                            "decisionSource": "本地回退（云端异常/超时）",
                            "reason": f"云端异常，已回退本地（{type(exc).__name__}）",
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                finally:
                    self._finish_req_token(token, cancel_event)

            spawned_phase2 = True
            self._spawn_phase2(_run_mulligan)
        finally:
            if not spawned_phase2:
                self._finish_req_token(token, cancel_event)

    def _handle_choose(self, req: dict[str, Any]) -> None:
        self._handle_match_boundary(req)
        with self._state_lock:
            self.turn_plan = None
        req_id = req.get("reqId")
        token, cancel_event = self._next_req_token(req_id)
        spawned_phase2 = False

        try:
            local_resp = self.local_advisor.request(req)
            if self._is_cancelled(token, cancel_event):
                return
            if not local_resp.get("ok"):
                self._emit_if_active(token, cancel_event, {**local_resp, "final": True}, req_id=req_id)
                return

            options = list(local_resp.get("options") or [])
            has_metadata_only = any(
                str(opt.get("cardId") or "") in self.wild_overlay_ids for opt in options
            ) or (str(req.get("choiceSource") or "") in self.wild_overlay_ids)
            opt0_prob = _parse_explicit_prob(options[0].get("winProb")) if len(options) >= 2 else None
            opt1_prob = _parse_explicit_prob(options[1].get("winProb")) if len(options) >= 2 else None
            close_gap = len(options) >= 2 and (
                opt0_prob is None or opt1_prob is None or abs(opt0_prob - opt1_prob) < 0.05
            )

            if len(options) < 2 or not (has_metadata_only or close_gap):
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "狂野·本地快路径",
                        "fusionTier": "tier0",
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            if not self.llm_enabled():
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "狂野·本地模式（未配置云端Key）",
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            if self.cost_guard.tripped:
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "已熔断回退本地",
                        "fusionTier": "circuit_open",
                        "reason": self.cost_guard.trip_reason,
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            messages = self._build_choose_messages(req, local_resp, options, has_metadata_only)
            est_in, est_out = estimate_chat_tokens(messages, 200)
            allowed, trip_reason = self.cost_guard.can_call(est_in, est_out)
            if not allowed:
                self._emit_if_active(
                    token,
                    cancel_event,
                    {
                        **local_resp,
                        "phase": "local_fast",
                        "final": True,
                        "decisionSource": "已熔断回退本地",
                        "fusionTier": "circuit_open",
                        "reason": trip_reason,
                        "costSummary": self.cost_guard.snapshot(),
                    },
                    req_id=req_id,
                )
                return

            if not self._emit_if_active(
                token,
                cancel_event,
                {
                    **local_resp,
                    "phase": "local_fast",
                    "final": False,
                    "decisionSource": "本地快推（含未实现卡）· 等待LLM修正..." if has_metadata_only else "本地快推 · 等待融合...",
                    "costSummary": self.cost_guard.snapshot(),
                },
                req_id=req_id,
            ):
                return

            own_names, opp_names = _extract_names_for_sanitization(req)

            def _run_choose() -> None:
                llm_resp = None
                try:
                    if self._is_cancelled(token, cancel_event):
                        return
                    llm_resp = self.llm_client.chat(
                        messages,
                        expect_json=True,
                        max_tokens=200,
                        cancel_event=cancel_event,
                        own_names=own_names,
                        opp_names=opp_names,
                        record_usage=False,
                    )
                    parsed = llm_resp.parsed or {}
                    idx = parsed.get("chosenIndex")
                    if isinstance(idx, bool) or not isinstance(idx, int) or not (0 <= idx < len(options)):
                        raise ValidationFallbackError(f"非法选项索引 chosenIndex={idx!r}")

                    changed = idx != 0
                    self.cost_guard.record_success(
                        llm_resp.input_tokens,
                        llm_resp.output_tokens,
                        changed_decision=changed,
                        fixed_low_fidelity=has_metadata_only,
                        track_roi=True,
                    )

                    reordered = [options[idx], *[opt for i, opt in enumerate(options) if i != idx]]
                    updated_opts = [{**opt, "recommended": (rank == 0)} for rank, opt in enumerate(reordered)]
                    reason = sanitize_player_names(
                        redact_secrets(str(parsed.get("reason") or "结合卡牌语义与局面收益选出最优发现"), [self.llm_client.api_key]),
                        own_names=own_names,
                        opp_names=opp_names,
                    )
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **local_resp,
                            "phase": "llm_fused",
                            "final": True,
                            "decisionSource": "狂野·缺卡修正" if has_metadata_only else "狂野·策略融合",
                            "fusionTier": "tier2" if has_metadata_only else "tier1",
                            "chosenIndex": idx,
                            "winProb": updated_opts[0].get("winProb", local_resp.get("winProb", 0.5)),
                            "options": updated_opts,
                            "reason": reason,
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                except LLMCancelledError:
                    return
                except ValidationFallbackError as exc:
                    if llm_resp is not None:
                        self.cost_guard.record_failure(
                            str(exc),
                            input_tokens=llm_resp.input_tokens,
                            output_tokens=llm_resp.output_tokens,
                        )
                    else:
                        self.cost_guard.record_failure(str(exc))
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **local_resp,
                            "phase": "local_fallback",
                            "final": True,
                            "decisionSource": "本地回退（云端异常/超时）",
                            "reason": f"云端选项索引校验失败，已回退本地（{exc}）",
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                except (CostGuardTrippedError, LLMClientError) as exc:
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **local_resp,
                            "phase": "local_fallback",
                            "final": True,
                            "decisionSource": "本地回退（云端异常/超时）",
                            "reason": redact_secrets(str(exc), [self.llm_client.api_key]),
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                except Exception as exc:
                    if llm_resp is not None:
                        self.cost_guard.record_failure(
                            type(exc).__name__,
                            input_tokens=llm_resp.input_tokens,
                            output_tokens=llm_resp.output_tokens,
                        )
                    else:
                        self.cost_guard.record_failure(type(exc).__name__)
                    self._emit_if_active(
                        token,
                        cancel_event,
                        {
                            **local_resp,
                            "phase": "local_fallback",
                            "final": True,
                            "decisionSource": "本地回退（云端异常/超时）",
                            "reason": f"云端异常，已回退本地（{type(exc).__name__}）",
                            "costSummary": self.cost_guard.snapshot(),
                        },
                        req_id=req_id,
                    )
                finally:
                    self._finish_req_token(token, cancel_event)

            spawned_phase2 = True
            self._spawn_phase2(_run_choose)
        finally:
            if not spawned_phase2:
                self._finish_req_token(token, cancel_event)

    def handle_message(self, req: dict[str, Any]) -> None:
        if not isinstance(req, dict):
            self._emit({"ok": False, "error": "Request must be a JSON object", "final": True})
            return
        rtype = str(req.get("type") or "").strip().lower()
        req_id = req.get("reqId")

        if rtype == "cancel":
            if req_id is not None:
                with self._state_lock:
                    ev = self.active_cancels.get(req_id)
                    if ev is not None:
                        ev.set()
            return

        if rtype in ("ping", "winrate", "evaluate"):
            resp = self.local_advisor.request(req)
            self._emit({**resp, "final": True}, req_id=req_id)
            return

        if rtype == "mulligan":
            self._handle_mulligan(req)
            return

        if rtype == "choose":
            self._handle_choose(req)
            return

        if rtype == "advise":
            self._handle_advise(req)
            return

        resp = self.local_advisor.request(req)
        self._emit({**resp, "final": True}, req_id=req_id)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ckpt", type=Path, required=True)
    parser.add_argument("--worker", type=Path, required=True)
    parser.add_argument("--decks", type=Path, default=DEFAULT_DECKS_PATH)
    parser.add_argument("--wild-overlay", type=Path, default=DEFAULT_OVERLAY_PATH)
    parser.add_argument("--hsdata-dir", type=str, default=None)
    parser.add_argument("--llm-model", type=str, default=None)
    parser.add_argument("--label", default="HearthPilot-Wild")
    parser.add_argument("--device", choices=("auto", "cuda", "mps", "cpu"), default="auto")
    parser.add_argument("--bf16", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--disable-llm", action="store_true", default=False)
    parser.add_argument("--rollout-k", type=int, default=16)
    parser.add_argument("--gumbel-m", type=int, default=8)
    parser.add_argument("--lethal-k", type=int, default=64)
    parser.add_argument("--q-agg", default="world2max")
    parser.add_argument("--eot-eval", default="delta")
    parser.add_argument("--q-norm", default="minmax")
    parser.add_argument("--delta-v-beta", type=float, default=0.0)
    parser.add_argument("--lethal-ms", type=int, default=15)
    parser.add_argument("--mull-draws", type=int, default=16)
    parser.add_argument("--two-layer", type=int, default=None)
    parser.add_argument("--root-dedupe-pos", type=int, default=None)
    parser.add_argument("--anti-optimism", type=int, default=None)
    parser.add_argument("--exact-lethal", type=int, default=None)
    parser.add_argument("--ev-prior-lambda", type=float, default=None)
    parser.add_argument("--ev-rerank-top", type=int, default=None)
    parser.add_argument("--ev-worlds", type=int, default=None)
    parser.add_argument("--ev-rerank-rollout", type=int, choices=(0, 1), default=None)
    parser.add_argument("--end-turn-completion", type=int, choices=(0, 1), default=None)
    parser.add_argument("--deck-plans", type=str, default="")
    return parser


def main(argv: list[str] | None = None) -> int:
    load_dotenv()
    parser = _build_parser()
    args = parser.parse_args(argv)

    ckpt = _resolve_input_path(args.ckpt)
    dll = _resolve_input_path(args.worker)
    decks = _resolve_input_path(args.decks)
    overlay = _resolve_input_path(args.wild_overlay)
    deck_plans = _resolve_input_path(args.deck_plans) if args.deck_plans else None

    for path in (ckpt, dll, decks, overlay, deck_plans):
        if path is not None and not path.is_file():
            parser.error(f"file not found: {path}")

    assert ckpt is not None and dll is not None and decks is not None and overlay is not None

    from autostone_advisor_bridge import choose_device, enable_windows_child_cleanup, resolve_dotnet
    from autostone_gpu_server import AutoServer, InferenceWorker, torch

    dotnet = resolve_dotnet()
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: stop.set())
        except ValueError:
            pass
    if sys.platform == "win32":
        enable_windows_child_cleanup()

    device = choose_device(args.device, torch)
    if device == "cpu":
        torch.set_num_threads(1)
    bf16 = device == "cuda" if args.bf16 is None else args.bf16

    worker = InferenceWorker(device, bf16, compile_model=False)
    advisor_client: CSharpAdvisorClient | None = None
    orchestrator: WildHybridOrchestrator | None = None
    try:
        worker.reload(0, ckpt)
        if stop.is_set():
            return 0

        effective_model = resolve_live_llm_model(args.llm_model)
        cost_guard = CostGuard.from_env(model=effective_model)
        llm_client = WildLLMClient(model=effective_model, cost_guard=cost_guard)
        catalog = _load_catalog(args.hsdata_dir)
        overlay_ids = _load_overlay_card_ids(overlay)
        fallback_names = _load_fallback_names()

        with AutoServer(("127.0.0.1", 0), worker) as server:
            port = server.server_address[1]
            listener = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            listener.start()
            try:
                settings = (
                    "label", "rollout_k", "gumbel_m", "lethal_k", "q_agg", "eot_eval",
                    "q_norm", "delta_v_beta", "lethal_ms", "mull_draws",
                )
                command = [
                    dotnet,
                    str(dll),
                    "autostone-advisor-serve",
                    f"model=gpu:127.0.0.1:{port}/0",
                    f"decks={decks}",
                    "format=wild",
                    f"wild_overlay={overlay}",
                    *(f"{key}={getattr(args, key)}" for key in settings),
                ]
                optional_settings = (
                    "two_layer", "root_dedupe_pos", "anti_optimism", "exact_lethal",
                    "ev_prior_lambda", "ev_rerank_top", "ev_worlds",
                    "ev_rerank_rollout", "end_turn_completion",
                )
                for key in optional_settings:
                    value = getattr(args, key)
                    if value is not None:
                        command.append(f"{key}={value}")
                if deck_plans is not None:
                    command.append(f"deck_plans={deck_plans}")

                advisor_client = CSharpAdvisorClient(command, EXP_DIR)
                orchestrator = WildHybridOrchestrator(
                    local_advisor=advisor_client,
                    llm_client=llm_client,
                    cost_guard=cost_guard,
                    hsdata_catalog=catalog,
                    wild_overlay_ids=overlay_ids,
                    disable_llm=args.disable_llm,
                    label=args.label,
                    fallback_names=fallback_names,
                )
                print(
                    f"Wild hybrid bridge port={port} overlay_cards={orchestrator.ready_payload()['wildOverlayCards']} "
                    f"llm_configured={orchestrator.llm_enabled()}",
                    file=sys.stderr,
                    flush=True,
                )
                write_stdout_json(orchestrator.ready_payload())

                while not stop.is_set():
                    raw_line = sys.stdin.readline()
                    if not raw_line:
                        break
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        req = json.loads(line)
                    except ValueError as exc:
                        write_stdout_json({"ok": False, "error": f"Invalid JSON request: {exc}", "final": True})
                        continue
                    try:
                        orchestrator.handle_message(req)
                    except Exception as exc:
                        req_id = req.get("reqId") if isinstance(req, dict) else None
                        err_resp: dict[str, Any] = {
                            "ok": False,
                            "error": redact_secrets(str(exc), [llm_client.api_key]),
                            "final": True,
                        }
                        if req_id is not None:
                            err_resp["reqId"] = req_id
                        write_stdout_json(err_resp)
                return 0
            finally:
                if orchestrator is not None:
                    orchestrator.close()
                if advisor_client is not None:
                    advisor_client.close()
                server.shutdown()
                listener.join(timeout=2.0)
    finally:
        worker.close()


if __name__ == "__main__":
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")
    raise SystemExit(main())
