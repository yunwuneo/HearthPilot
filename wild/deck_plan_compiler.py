"""Layer 2 offline hsdata + cloud LLM deck strategy plan compiler (TwoLayerPlanBook v1)."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import json
import math
from pathlib import Path
import sys
import tempfile
from typing import Any, Sequence

from .cost_guard import CostGuard
from .hsdata_catalog import HsdataCatalog, PLAYABLE_CARD_TYPES, clean_card_text
from .llm_client import (
    WildLLMClient,
    load_dotenv,
    redact_secrets,
    resolve_offline_llm_model,
    sanitize_player_names,
)


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUT_PATH = REPO_ROOT / "data/wild_cache/wild-deck-plans.json"

SCHEMA_VERSION = 1
MAX_COMPILATION_TOKENS = 1000
DEFAULT_MAX_TOKENS = 950
DEFAULT_TIMEOUT_SEC = 45.0

ALLOWED_ROLES = frozenset({"beatdown", "control", "tempo", "combo"})
ALLOWED_BLUNDER_CONDITIONS = frozenset(
    {
        "never_heal_enemy_minion",
        "avoid_give_opp_resources_unless_ahead_aggro",
        "avoid_burn_into_armor_when_threats_live",
        "hold_until_synergy_active",
    }
)

MUST_KILL_BONUS_RANGE = (0.0, 0.40)
SETUP_BONUS_RANGE = (0.0, 0.85)
BLUNDER_PENALTY_RANGE = (0.0, 1.0)
BOARD_CONTROL_BIAS_RANGE = (0.0, 1.5)
FACE_PUSH_BIAS_RANGE = (0.0, 1.5)
HERO_POWER_FLOAT_PENALTY_RANGE = (0.0, 0.50)

ROLE_SWITCH_BOUNDS: dict[str, tuple[int, int, int]] = {
    "switch_to_control_if_opp_clock_le": (1, 6, 3),
    "switch_to_control_if_own_hp_le": (5, 25, 14),
    "switch_to_beatdown_if_opp_hp_le": (5, 25, 12),
    "switch_to_beatdown_if_my_clock_le": (1, 5, 2),
}


@dataclass(frozen=True)
class DeckSpec:
    """Input specification for a single deck to compile."""

    name: str
    deck_code: str | None = None
    cards: tuple[str, ...] = ()


def _write_json_pretty_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
        ) as handle:
            tmp_path = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _clamp_float(value: Any, low: float, high: float, default: float) -> float:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    if not math.isfinite(num):
        return default
    return round(min(high, max(low, num)), 4)


def _clamp_int(value: Any, low: int, high: int, default: int) -> int:
    if value is None or isinstance(value, bool):
        return default
    try:
        num = float(value)
    except (ValueError, TypeError, OverflowError):
        return default
    if not math.isfinite(num):
        return default
    return min(high, max(low, int(round(num))))


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return bool(value)
    if isinstance(value, str):
        norm = value.strip().lower()
        if norm in ("true", "1", "yes"):
            return True
        if norm in ("false", "0", "no"):
            return False
    return default


def _sanitize_threat_list(
    raw_items: Any,
    *,
    catalog: Any,
) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        card_id = str(item.get("card_id", "")).strip()
        if not card_id or card_id in seen:
            continue
        if catalog.get(card_id) is None:
            continue
        seen.add(card_id)
        bonus = _clamp_float(
            item.get("bonus"),
            MUST_KILL_BONUS_RANGE[0],
            MUST_KILL_BONUS_RANGE[1],
            0.20,
        )
        out.append({"card_id": card_id, "bonus": bonus})
    return out


def _sanitize_setup_list(
    raw_items: Any,
    *,
    deck_card_ids: set[str] | None,
    catalog: Any,
) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        card_id = str(item.get("card_id", "")).strip()
        if not card_id or card_id in seen:
            continue
        if deck_card_ids is not None:
            if card_id not in deck_card_ids:
                continue
        elif catalog.get(card_id) is None:
            continue
        seen.add(card_id)
        min_mana = _clamp_int(item.get("min_max_mana"), 1, 10, 1)
        max_mana = _clamp_int(item.get("max_max_mana"), 1, 10, 10)
        if max_mana < min_mana:
            max_mana = min_mana
        bonus = _clamp_float(
            item.get("bonus"),
            SETUP_BONUS_RANGE[0],
            SETUP_BONUS_RANGE[1],
            0.35,
        )
        out.append(
            {
                "card_id": card_id,
                "bonus": bonus,
                "min_max_mana": min_mana,
                "max_max_mana": max_mana,
                "require_safe": _as_bool(item.get("require_safe"), False),
                "protect_in_top_m": _as_bool(item.get("protect_in_top_m"), True),
            }
        )
    return out


def _sanitize_blunder_list(
    raw_items: Any,
    *,
    deck_card_ids: set[str] | None,
    catalog: Any,
) -> list[dict[str, Any]]:
    if not isinstance(raw_items, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        card_id = str(item.get("card_id", "")).strip()
        condition = str(item.get("condition", "")).strip()
        if not card_id or condition not in ALLOWED_BLUNDER_CONDITIONS:
            continue
        if deck_card_ids is not None:
            if card_id not in deck_card_ids:
                continue
        elif catalog.get(card_id) is None:
            continue
        key = (card_id, condition)
        if key in seen:
            continue
        seen.add(key)
        penalty = _clamp_float(
            item.get("penalty"),
            BLUNDER_PENALTY_RANGE[0],
            BLUNDER_PENALTY_RANGE[1],
            0.35,
        )
        out.append({"card_id": card_id, "condition": condition, "penalty": penalty})
    return out


def _sanitize_role_switch(raw_switch: Any) -> dict[str, int]:
    src = raw_switch if isinstance(raw_switch, dict) else {}
    return {
        field: _clamp_int(src.get(field), low, high, default)
        for field, (low, high, default) in ROLE_SWITCH_BOUNDS.items()
    }


def sanitize_deck_plan(
    raw_plan: dict[str, Any],
    *,
    deck_card_ids: set[str] | None,
    catalog: Any,
) -> tuple[dict[str, Any], str]:
    """Validate, clean, and bound a single TwoLayerDeckPlan and extract strategy_notes."""
    if not isinstance(raw_plan, dict):
        raise ValueError("Deck plan payload must be a JSON object")

    raw_role = str(raw_plan.get("default_role", "")).strip().lower()
    default_role = raw_role if raw_role in ALLOWED_ROLES else "tempo"

    clean_plan: dict[str, Any] = {
        "default_role": default_role,
        "role_switch": _sanitize_role_switch(raw_plan.get("role_switch")),
        "setup_cards": _sanitize_setup_list(
            raw_plan.get("setup_cards"),
            deck_card_ids=deck_card_ids,
            catalog=catalog,
        ),
        "must_kill_threats": _sanitize_threat_list(
            raw_plan.get("must_kill_threats"),
            catalog=catalog,
        ),
        "avoid_blunder_cards": _sanitize_blunder_list(
            raw_plan.get("avoid_blunder_cards"),
            deck_card_ids=deck_card_ids,
            catalog=catalog,
        ),
        "board_control_bias": _clamp_float(
            raw_plan.get("board_control_bias"),
            BOARD_CONTROL_BIAS_RANGE[0],
            BOARD_CONTROL_BIAS_RANGE[1],
            0.5,
        ),
        "face_push_bias": _clamp_float(
            raw_plan.get("face_push_bias"),
            FACE_PUSH_BIAS_RANGE[0],
            FACE_PUSH_BIAS_RANGE[1],
            0.5,
        ),
        "hero_power_float_penalty": _clamp_float(
            raw_plan.get("hero_power_float_penalty"),
            HERO_POWER_FLOAT_PENALTY_RANGE[0],
            HERO_POWER_FLOAT_PENALTY_RANGE[1],
            0.15,
        ),
    }

    raw_notes = raw_plan.get("strategy_notes", "")
    notes = ""
    if isinstance(raw_notes, str):
        notes = redact_secrets(sanitize_player_names(raw_notes)).strip()
    elif isinstance(raw_notes, list):
        parts = [redact_secrets(sanitize_player_names(str(x))).strip() for x in raw_notes if str(x).strip()]
        notes = " ".join(parts)
    if len(notes) > 1000:
        notes = notes[:997].rstrip() + "..."

    return clean_plan, notes


def _load_existing_plan_book(path: Path, catalog: Any) -> dict[str, Any]:
    if not path.is_file():
        return {
            "schema_version": SCHEMA_VERSION,
            "global_must_kill_threats": [],
            "decks": {},
        }
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"Invalid TwoLayerPlanBook schema in {path.name}: expected schema_version={SCHEMA_VERSION}")
    raw_decks = data.get("decks")
    if not isinstance(raw_decks, dict):
        raise ValueError(f"Invalid TwoLayerPlanBook schema in {path.name}: 'decks' must be an object")

    global_threats = _sanitize_threat_list(data.get("global_must_kill_threats"), catalog=catalog)
    cleaned_decks: dict[str, dict[str, Any]] = {}
    for deck_name, deck_plan in raw_decks.items():
        if isinstance(deck_name, str) and deck_name.strip() and isinstance(deck_plan, dict):
            clean_plan, _ = sanitize_deck_plan(deck_plan, deck_card_ids=None, catalog=catalog)
            cleaned_decks[deck_name] = clean_plan
    return {
        "schema_version": SCHEMA_VERSION,
        "global_must_kill_threats": global_threats,
        "decks": cleaned_decks,
    }


def _load_existing_notes(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"schema_version": SCHEMA_VERSION, "decks": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(data, dict) and isinstance(data.get("decks"), dict):
            return {"schema_version": SCHEMA_VERSION, "decks": dict(data["decks"])}
    except (OSError, ValueError):
        pass
    return {"schema_version": SCHEMA_VERSION, "decks": {}}


def load_decks_from_json(path: str | Path) -> list[DeckSpec]:
    """Load deck specifications from JSON (dict of name->code, dict of name->obj, or list)."""
    file_path = Path(path)
    raw = json.loads(file_path.read_text(encoding="utf-8-sig"))
    if isinstance(raw, dict) and "decks" in raw and isinstance(raw["decks"], (dict, list)):
        raw = raw["decks"]

    specs: list[DeckSpec] = []
    if isinstance(raw, dict):
        for name, val in raw.items():
            deck_name = str(name).strip()
            if not deck_name:
                continue
            if isinstance(val, str):
                specs.append(DeckSpec(name=deck_name, deck_code=val.strip()))
            elif isinstance(val, dict):
                code = str(val.get("deck_code") or val.get("code") or "").strip() or None
                raw_cards = val.get("cards") or val.get("card_ids") or []
                cards = tuple(str(c).strip() for c in raw_cards if str(c).strip()) if isinstance(raw_cards, list) else ()
                specs.append(DeckSpec(name=deck_name, deck_code=code, cards=cards))
    elif isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            deck_name = str(item.get("name") or item.get("deck_name") or "").strip()
            if not deck_name:
                continue
            code = str(item.get("deck_code") or item.get("code") or "").strip() or None
            raw_cards = item.get("cards") or item.get("card_ids") or []
            cards = tuple(str(c).strip() for c in raw_cards if str(c).strip()) if isinstance(raw_cards, list) else ()
            specs.append(DeckSpec(name=deck_name, deck_code=code, cards=cards))
    else:
        raise ValueError(f"Unsupported decks JSON format in {file_path.name}")

    valid = [s for s in specs if s.deck_code or s.cards]
    if not valid:
        raise ValueError(f"No valid decks found in {file_path.name}")
    return valid


def _resolve_deck_context(
    spec: DeckSpec,
    catalog: HsdataCatalog,
) -> tuple[list[str], dict[str, int], str]:
    """Resolve valid card IDs, quantities, and hero class for a deck."""
    ordered_ids, decoded = catalog.resolve_deck_cards(
        cards=spec.cards or None,
        deck_code=spec.deck_code,
    )
    qty_by_id: Counter[str] = Counter()
    if decoded:
        for dbf_id, qty in decoded.get("cards", []):
            entry = catalog.get_by_dbf(dbf_id)
            if entry is not None:
                qty_by_id[entry["cardId"]] += int(qty)
        for dbf_id, qty, _owner in decoded.get("sideboards", []):
            entry = catalog.get_by_dbf(dbf_id)
            if entry is not None:
                qty_by_id[entry["cardId"]] += int(qty)

    valid_ids: list[str] = []
    class_counts: Counter[str] = Counter()
    for cid in ordered_ids:
        meta = catalog.get(cid)
        if meta is None:
            continue
        valid_ids.append(cid)
        if cid not in qty_by_id:
            qty_by_id[cid] = 1
        card_class = str(meta.get("cardClass", ""))
        if card_class and card_class not in ("INVALID", "NEUTRAL"):
            class_counts[card_class] += qty_by_id[cid]

    if not valid_ids:
        raise ValueError(f"Deck '{spec.name}' resolved zero known cards in HsdataCatalog")

    hero_class = ""
    if decoded and decoded.get("hero_dbf"):
        hero_meta = catalog.get_by_dbf(decoded["hero_dbf"])
        if hero_meta:
            hero_class = str(hero_meta.get("cardClass", ""))
    if not hero_class or hero_class in ("INVALID", "NEUTRAL"):
        hero_class = class_counts.most_common(1)[0][0] if class_counts else "NEUTRAL"

    return valid_ids, dict(qty_by_id), hero_class


def _format_deck_cards_prompt(
    card_ids: list[str],
    qty_by_id: dict[str, int],
    catalog: HsdataCatalog,
) -> str:
    """Format deck cards with hsdata stats/mechanics/text and copy counts."""
    base_block = catalog.format_cards_for_prompt(
        card_ids,
        locale="zhCN",
        max_cards=60,
        max_chars=5000,
    )
    enriched_lines: list[str] = []
    for line in base_block.splitlines():
        if line.startswith("[") and "]" in line:
            cid = line[1 : line.index("]")]
            qty = qty_by_id.get(cid, 1)
            meta = catalog.get(cid) or {}
            mechs = meta.get("mechanics") or []
            mech_tag = f" 机制:[{','.join(mechs)}]" if mechs else ""
            if ":" in line:
                head, desc = line.split(":", 1)
                enriched_lines.append(f"x{qty} {head}{mech_tag}:{desc}")
            else:
                enriched_lines.append(f"x{qty} {line}{mech_tag}")
        else:
            enriched_lines.append(line)
    return "\n".join(enriched_lines)


def build_compiler_messages(
    *,
    deck_name: str,
    hero_class: str,
    total_copies: int,
    card_block: str,
) -> list[dict[str, str]]:
    """Build compact prompt messages instructing cloud LLM to emit TwoLayerPlanBook v1 JSON."""
    safe_name = sanitize_player_names(deck_name)
    system_prompt = (
        "你是炉石传说狂野模式战略编译器。请根据完整卡表，为离线自博弈与实战搜索输出严格 JSON 战略配置。"
        "只输出单个合法 JSON 对象，不要输出任何额外说明或 Markdown 以外的文字。"
    )
    conditions_text = ", ".join(sorted(ALLOWED_BLUNDER_CONDITIONS))
    user_prompt = (
        f"套牌名称: {safe_name} | 职业: {hero_class} | 总张数: {total_copies}\n"
        f"完整卡表（来自本地 hsdata）：\n{card_block}\n\n"
        "请严格返回以下结构的 JSON（snake_case 字段名）：\n"
        "{\n"
        '  "default_role": "beatdown|control|tempo|combo",\n'
        '  "role_switch": {\n'
        '    "switch_to_control_if_opp_clock_le": 3,\n'
        '    "switch_to_control_if_own_hp_le": 14,\n'
        '    "switch_to_beatdown_if_opp_hp_le": 12,\n'
        '    "switch_to_beatdown_if_my_clock_le": 2\n'
        "  },\n"
        '  "setup_cards": [\n'
        '    {"card_id": "必须在卡表中的CardID", "bonus": 0.35, "min_max_mana": 1, "max_max_mana": 6, "require_safe": false, "protect_in_top_m": true}\n'
        "  ],\n"
        '  "must_kill_threats": [\n'
        '    {"card_id": "高威胁敌方随从真实CardID", "bonus": 0.25}\n'
        "  ],\n"
        '  "avoid_blunder_cards": [\n'
        '    {"card_id": "必须在卡表中的CardID", "condition": "合法条件枚举", "penalty": 0.35}\n'
        "  ],\n"
        '  "board_control_bias": 0.6,\n'
        '  "face_push_bias": 1.0,\n'
        '  "hero_power_float_penalty": 0.15,\n'
        '  "strategy_notes": "150字以内的中文策略要点（起手留牌、核心配合、制胜节奏）"\n'
        "}\n\n"
        "硬性约束：\n"
        "1. setup_cards(最多6张) 与 avoid_blunder_cards(最多4张) 的 card_id 必须严格来自上方卡表中的 [CardID]。\n"
        "2. avoid_blunder_cards[].condition 仅允许以下4种枚举之一，若卡组无对应单卡则填 []：\n"
        f"   [{conditions_text}]\n"
        "3. must_kill_threats(最多8张) 仅填写你确信的真实 CardID（如狂野高频光环/引擎核心随从），bonus 限制在 0.05..0.40。\n"
        "4. 数值边界：setup_cards.bonus in [0.05, 0.85]，board_control_bias/face_push_bias in [0.0, 1.5]，hero_power_float_penalty in [0.0, 0.50]。\n"
        "5. 只输出 JSON。"
    )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]


def compile_deck_plans(
    decks: Sequence[DeckSpec],
    *,
    out_path: str | Path = DEFAULT_OUT_PATH,
    notes_path: str | Path | None = None,
    catalog: HsdataCatalog | None = None,
    llm_client: WildLLMClient | None = None,
    model: str | None = None,
    cost_guard: CostGuard | None = None,
    force: bool = False,
    max_tokens: int = DEFAULT_MAX_TOKENS,
    timeout_sec: float = DEFAULT_TIMEOUT_SEC,
) -> dict[str, Any]:
    """Compile strategy plans for one or more decks into TwoLayerPlanBook JSON."""
    if not decks:
        raise ValueError("At least one deck must be provided")
    if int(max_tokens) <= 0:
        raise ValueError("max_tokens must be positive")
    effective_max_tokens = min(int(max_tokens), MAX_COMPILATION_TOKENS)

    resolved_out = Path(out_path)
    resolved_notes = Path(notes_path) if notes_path is not None else resolved_out.with_name("wild-deck-notes.json")

    cat = catalog if catalog is not None else HsdataCatalog()
    book = _load_existing_plan_book(resolved_out, cat)
    notes_doc = _load_existing_notes(resolved_notes)

    compiled_names: list[str] = []
    cached_names: list[str] = []
    per_deck: dict[str, Any] = {}
    total_input_tokens = 0
    total_output_tokens = 0
    total_usd = 0.0
    client = llm_client
    dirty = not resolved_out.is_file()

    for spec in decks:
        if not force and spec.name in book["decks"]:
            cached_names.append(spec.name)
            existing_note = ""
            note_entry = notes_doc["decks"].get(spec.name)
            if isinstance(note_entry, dict):
                existing_note = str(note_entry.get("strategy_notes", ""))
            per_deck[spec.name] = {
                "status": "cached",
                "input_tokens": 0,
                "output_tokens": 0,
                "estimated_usd": 0.0,
                "plan": book["decks"][spec.name],
                "strategy_notes": existing_note,
            }
            continue

        if client is None:
            load_dotenv()
            offline_model = resolve_offline_llm_model(model)
            client = WildLLMClient(
                model=offline_model,
                offline=True,
                cost_guard=cost_guard,
            )

        valid_ids, qty_by_id, hero_class = _resolve_deck_context(spec, cat)
        card_block = _format_deck_cards_prompt(valid_ids, qty_by_id, cat)
        total_copies = sum(qty_by_id.get(cid, 1) for cid in valid_ids)
        messages = build_compiler_messages(
            deck_name=spec.name,
            hero_class=hero_class,
            total_copies=total_copies,
            card_block=card_block,
        )

        # Single compilation call per deck with strict max_tokens <= 1000.
        resp = client.chat(
            messages,
            expect_json=True,
            temperature=0.1,
            max_tokens=effective_max_tokens,
            timeout_sec=timeout_sec,
            track_roi=False,
        )
        assert resp.parsed is not None

        clean_plan, strategy_notes = sanitize_deck_plan(
            resp.parsed,
            deck_card_ids=set(valid_ids),
            catalog=cat,
        )
        est_usd = client.cost_guard.estimate_cost(resp.input_tokens, resp.output_tokens)

        book["decks"][spec.name] = clean_plan
        notes_doc["decks"][spec.name] = {
            "default_role": clean_plan["default_role"],
            "hero_class": hero_class,
            "unique_cards": len(valid_ids),
            "total_cards": total_copies,
            "model": resp.model,
            "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens,
            "estimated_usd": round(est_usd, 6),
            "strategy_notes": strategy_notes,
        }
        dirty = True
        compiled_names.append(spec.name)
        total_input_tokens += resp.input_tokens
        total_output_tokens += resp.output_tokens
        total_usd += est_usd
        per_deck[spec.name] = {
            "status": "compiled",
            "model": resp.model,
            "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens,
            "estimated_usd": round(est_usd, 6),
            "elapsed_sec": round(resp.elapsed_sec, 3),
            "plan": clean_plan,
            "strategy_notes": strategy_notes,
        }

    if dirty:
        _write_json_pretty_atomic(resolved_out, book)
        if notes_doc["decks"]:
            _write_json_pretty_atomic(resolved_notes, notes_doc)

    return {
        "schema_version": SCHEMA_VERSION,
        "compiled": compiled_names,
        "cached": cached_names,
        "total_input_tokens": total_input_tokens,
        "total_output_tokens": total_output_tokens,
        "total_tokens": total_input_tokens + total_output_tokens,
        "total_estimated_usd": round(total_usd, 6),
        "out_path": str(resolved_out),
        "notes_path": str(resolved_notes),
        "per_deck": per_deck,
    }


def _build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Compile Hearthstone Wild deck strategy plans into TwoLayerPlanBook JSON."
    )
    parser.add_argument("--deck-name", default="", help="Deck display name (for --deck-code or --cards).")
    parser.add_argument("--deck-code", default="", help="Hearthstone deckstring (AAE...).")
    parser.add_argument("--cards", default="", help="Comma-separated CardIDs (optional alternative to --deck-code).")
    parser.add_argument("--decks-json", type=Path, default=None, help="Path to JSON file containing decks.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT_PATH, help="Output TwoLayerPlanBook JSON path.")
    parser.add_argument("--notes-out", type=Path, default=None, help="Sidecar strategy notes JSON path.")
    parser.add_argument("--hsdata-dir", type=Path, default=None, help="Optional local hsdata directory.")
    parser.add_argument("--hsdata-cache", type=Path, default=None, help="Optional hsdata_index.json path.")
    parser.add_argument(
        "--max-tokens",
        type=int,
        default=DEFAULT_MAX_TOKENS,
        help="Max completion tokens per deck (strictly capped at 1000).",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SEC, help="HTTP timeout seconds.")
    parser.add_argument("--model", type=str, default=None, help="Optional offline LLM model override.")
    parser.add_argument("--force", action="store_true", help="Recompile decks even if already present in --out.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    decks: list[DeckSpec] = []

    if args.decks_json is not None:
        decks.extend(load_decks_from_json(args.decks_json))

    if args.deck_code or args.cards:
        cards = tuple(c.strip() for c in args.cards.split(",") if c.strip()) if args.cards else ()
        name = args.deck_name.strip()
        if not name and args.deck_code:
            # Allow ### deck name header inside pasted deck text.
            for line in args.deck_code.splitlines():
                stripped = line.strip()
                if stripped.startswith("###"):
                    name = stripped.lstrip("#").strip()
                    break
        if not name:
            raise ValueError("--deck-name is required when using --deck-code or --cards")
        decks.append(DeckSpec(name=name, deck_code=args.deck_code.strip() or None, cards=cards))

    if not decks:
        raise ValueError("Specify --deck-code/--cards or --decks-json")

    catalog = HsdataCatalog(hsdata_dir=args.hsdata_dir, cache_path=args.hsdata_cache)
    summary = compile_deck_plans(
        decks,
        out_path=args.out,
        notes_path=args.notes_out,
        catalog=catalog,
        model=args.model,
        force=args.force,
        max_tokens=args.max_tokens,
        timeout_sec=args.timeout,
    )

    print(
        f"Deck plan compilation done: compiled={len(summary['compiled'])}, "
        f"cached={len(summary['cached'])}, "
        f"tokens={summary['total_input_tokens']}in+{summary['total_output_tokens']}out "
        f"(total={summary['total_tokens']}), est_usd=${summary['total_estimated_usd']:.6f}"
    )
    for name, info in summary["per_deck"].items():
        plan = info["plan"]
        print(
            f"  - [{info['status']}] {name}: role={plan['default_role']}, "
            f"setup={len(plan['setup_cards'])}, threats={len(plan['must_kill_threats'])}, "
            f"guards={len(plan['avoid_blunder_cards'])}"
        )
        if info.get("strategy_notes"):
            print(f"    notes: {info['strategy_notes']}")
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="backslashreplace")
    raise SystemExit(main())
