"""Local hsdata XML streaming parser, persistent index cache, overlay exporter, and deck gap reporter."""

from __future__ import annotations

import argparse
import base64
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Iterable
import xml.etree.ElementTree as ET


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_HSDATA_DIR = REPO_ROOT / "data/hsdata"
DEFAULT_CACHE_PATH = REPO_ROOT / "data/wild_cache/hsdata_index.json"
DEFAULT_FACTS_PATH = REPO_ROOT / "fasterstone/facts/violet-hold-2026-09.json"
DEFAULT_OVERLAY_PATH = REPO_ROOT / "data/wild_cache/wild-metadata-overlay.json"

INDEX_SCHEMA_VERSION = 2
OVERLAY_SCHEMA_VERSION = 1

CARD_TYPE_NAMES: dict[int, str] = {
    0: "INVALID",
    1: "GAME",
    2: "PLAYER",
    3: "HERO",
    4: "MINION",
    5: "SPELL",
    6: "ENCHANTMENT",
    7: "WEAPON",
    8: "ITEM",
    9: "TOKEN",
    10: "HERO_POWER",
    11: "BLANK",
    12: "GAME_MODE_BUTTON",
    22: "MOVE_MINION_HOVER_TARGET",
    39: "LOCATION",
    45: "BATTLEGROUND_SPELL",
}

CARD_TYPE_ZH: dict[str, str] = {
    "HERO": "英雄",
    "MINION": "随从",
    "SPELL": "法术",
    "WEAPON": "武器",
    "HERO_POWER": "英雄技能",
    "LOCATION": "地标",
    "ENCHANTMENT": "附魔",
}

CLASS_NAMES: dict[int, str] = {
    0: "INVALID",
    1: "DEATHKNIGHT",
    2: "DRUID",
    3: "HUNTER",
    4: "MAGE",
    5: "PALADIN",
    6: "PRIEST",
    7: "ROGUE",
    8: "SHAMAN",
    9: "WARLOCK",
    10: "WARRIOR",
    11: "DREAM",
    12: "NEUTRAL",
    13: "WHIZBANG",
    14: "DEMONHUNTER",
}

RARITY_NAMES: dict[int, str] = {
    0: "INVALID",
    1: "COMMON",
    2: "FREE",
    3: "RARE",
    4: "EPIC",
    5: "LEGENDARY",
}

SPELL_SCHOOL_NAMES: dict[int, str] = {
    0: "",
    1: "ARCANE",
    2: "FIRE",
    3: "FROST",
    4: "NATURE",
    5: "HOLY",
    6: "SHADOW",
    7: "FEL",
}

RACE_NAMES: dict[int, str] = {
    0: "",
    1: "BLOODELF",
    2: "DRAENEI",
    3: "DWARF",
    4: "GNOME",
    5: "GOBLIN",
    6: "HUMAN",
    7: "NIGHTELF",
    8: "ORC",
    9: "TAUREN",
    10: "TROLL",
    11: "UNDEAD",
    12: "WORGEN",
    13: "GOBLIN2",
    14: "MURLOC",
    15: "DEMON",
    16: "SCOURGE",
    17: "MECHANICAL",
    18: "ELEMENTAL",
    19: "OGRE",
    20: "BEAST",
    21: "TOTEM",
    22: "NERUBIAN",
    23: "PIRATE",
    24: "DRAGON",
    25: "",
    26: "ALL",
    38: "EGG",
    43: "QUILBOAR",
    92: "NAGA",
}

DEFAULT_RACE_TAG_MAP: dict[int, str] = {
    2522: "PIRATE",
    2523: "DRAGON",
    2524: "BLOODELF",
    2525: "DRAENEI",
    2526: "DWARF",
    2527: "GNOME",
    2528: "GOBLIN",
    2529: "HUMAN",
    2530: "NIGHTELF",
    2531: "ORC",
    2532: "TAUREN",
    2533: "TROLL",
    2534: "UNDEAD",
    2535: "WORGEN",
    2536: "MURLOC",
    2537: "DEMON",
    2538: "SCOURGE",
    2539: "MECHANICAL",
    2540: "ELEMENTAL",
    2541: "OGRE",
    2542: "BEAST",
    2543: "TOTEM",
    2544: "NERUBIAN",
    2545: "EGG",
    2546: "QUILBOAR",
    2547: "CENTAUR",
    2548: "FURBOLG",
    2549: "HIGHELF",
    2550: "TREANT",
    2551: "OWLKIN",
    2552: "HALFORC",
    2553: "NAGA",
    2554: "OLDGOD",
    2555: "PANDAREN",
    2556: "GRONN",
    2584: "CELESTIAL",
    2585: "GNOLL",
    2586: "GOLEM",
    2587: "HARPY",
    2588: "VULPERA",
    4756: "ABERRATION",
}

MECHANIC_TAG_MAP: dict[int, str] = {
    189: "WINDFURY",
    190: "TAUNT",
    191: "STEALTH",
    192: "SPELLPOWER",
    194: "DIVINE_SHIELD",
    197: "CHARGE",
    215: "OVERLOAD",
    217: "DEATHRATTLE",
    218: "BATTLECRY",
    219: "SECRET",
    220: "COMBO",
    240: "IMMUNE",
    362: "AURA",
    363: "POISONOUS",
    403: "INSPIRE",
    415: "DISCOVER",
    443: "CHOOSE_ONE",
    462: "QUEST",
    685: "LIFESTEAL",
    791: "RUSH",
    846: "ECHO",
    849: "MAGNETIC",
    968: "START_OF_GAME",
    1077: "CASTS_WHEN_DRAWN",
    1085: "REBORN",
    1192: "SIDE_QUEST",
    1193: "TWINSPELL",
    1207: "MEGA_WINDFURY",
    1333: "OUTCAST",
    1518: "DORMANT",
    1720: "TRADEABLE",
    1725: "QUESTLINE",
    2772: "TITAN",
    2785: "FORGE",
    3318: "MINIATURIZE",
}

RELATED_DBF_TAGS: tuple[int, ...] = (380, 1082, 1089, 1452, 1992, 3074)
PLAYABLE_CARD_TYPES = frozenset({"MINION", "SPELL", "WEAPON", "HERO", "LOCATION"})
OVERLAY_CARD_TYPES = frozenset({"MINION", "SPELL", "WEAPON", "HERO", "HERO_POWER", "LOCATION"})
EXCLUDED_COLLECTIBLE_SETS = frozenset({17, 1453, 1646})  # HERO_SKINS, BATTLEGROUNDS, VANILLA

_RE_HTML_TAGS = re.compile(r"<[^>]+>")
_RE_BATTLETAG = re.compile(r"(?<![\w.-])([\w.-]{2,32}#\d{4,8})(?!\d)")
_RE_DECK_HEADER = re.compile(r"^\s*###\s*(.+?)\s*$")
_RE_DECK_CODE_LINE = re.compile(r"^\s*`?(AAE[A-Za-z0-9+/=]{8,})`?\s*$")


def _read_dotenv_var(key: str, env_path: Path | None = None) -> str:
    """Read a single key from .env without adding external dependencies."""
    path = env_path or (REPO_ROOT / ".env")
    if not path.is_file():
        return ""
    try:
        for raw_line in path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[7:].strip()
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() != key:
                continue
            val = v.strip()
            if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
                return val[1:-1]
            if "#" in val:
                val = val.split("#", 1)[0].strip()
            return val
    except OSError:
        return ""
    return ""


def resolve_hsdata_dir(hsdata_dir: str | Path | None = None) -> Path:
    """Resolve local hsdata directory: explicit arg -> HEARTHPILOT_HSDATA_DIR -> repo data/hsdata."""
    raw = str(hsdata_dir).strip() if hsdata_dir is not None else ""
    if not raw:
        raw = os.environ.get("HEARTHPILOT_HSDATA_DIR", "").strip() or _read_dotenv_var("HEARTHPILOT_HSDATA_DIR")
    if raw:
        candidate = Path(raw)
        if not candidate.is_absolute() and not (candidate / "CardDefs.xml").is_file():
            repo_candidate = REPO_ROOT / candidate
            if repo_candidate.exists():
                candidate = repo_candidate
    else:
        candidate = DEFAULT_HSDATA_DIR

    xml_path = candidate / "CardDefs.xml"
    if not xml_path.is_file():
        raise FileNotFoundError(
            f"CardDefs.xml not found under hsdata directory: {candidate} "
            "(pass hsdata_dir or set HEARTHPILOT_HSDATA_DIR)"
        )
    return candidate


def clean_card_text(raw: str | None) -> str:
    """Clean Hearthstone card markup into compact readable text."""
    if not raw:
        return ""
    text = raw.replace("[x]", "")
    text = _RE_HTML_TAGS.sub("", text)
    text = text.replace("\\n", " ").replace("\n", " ").replace("\r", " ")
    text = text.replace("_", " ").replace("$", "").replace("#", "")
    text = re.sub(r"(?<=[,.:;!?，。：；！？])&", " ", text)
    text = text.replace("@", " / 升级: ")
    text = _RE_BATTLETAG.sub("Player", text)
    return " ".join(text.split())


def _load_race_tag_map(hsdata_dir: Path) -> dict[int, str]:
    race_tags = dict(DEFAULT_RACE_TAG_MAP)
    race_xml = hsdata_dir / "RaceTagMap.xml"
    if not race_xml.is_file():
        return race_tags
    try:
        tree = ET.parse(race_xml)
        for node in tree.getroot().findall("Race"):
            race = node.attrib.get("race", "").strip()
            tag_str = node.attrib.get("tag", "").strip()
            if race and tag_str.isdigit():
                race_tags[int(tag_str)] = race
    except ET.ParseError:
        pass
    return race_tags


def _text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16] if text else ""


def _write_json_atomic(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, suffix=".tmp", delete=False
        ) as handle:
            tmp_path = Path(handle.name)
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
        tmp_path.replace(path)
    finally:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)


def _read_varint(data: bytes, offset: int) -> tuple[int, int]:
    value = 0
    for shift in range(0, 64, 7):
        if offset >= len(data):
            raise ValueError("Unexpected end of deckstring varint")
        byte = data[offset]
        offset += 1
        value |= (byte & 0x7F) << shift
        if (byte & 0x80) == 0:
            return value, offset
    raise ValueError("Deckstring varint too long")


def decode_deckstring(text_or_code: str) -> dict:
    """Decode a Hearthstone version-1 deckstring (or pasted deck text with ### header)."""
    if not text_or_code or not text_or_code.strip():
        raise ValueError("Empty deckstring")

    deck_name = ""
    code = ""
    lines = [line.strip() for line in text_or_code.splitlines() if line.strip()]
    for line in lines:
        hdr = _RE_DECK_HEADER.match(line)
        if hdr and not deck_name:
            deck_name = hdr.group(1).strip()
            continue
        m_code = _RE_DECK_CODE_LINE.match(line)
        if m_code:
            code = m_code.group(1)
            break
    if not code:
        candidate = text_or_code.strip().strip("`").strip()
        if _RE_DECK_CODE_LINE.match(candidate):
            code = candidate
        else:
            raise ValueError("No valid Hearthstone deckstring (AAE...) found")

    try:
        raw = base64.b64decode(code, validate=True)
    except Exception as exc:
        raise ValueError(f"Invalid base64 deckstring: {exc}") from exc

    if len(raw) < 4 or raw[0] != 0:
        raise ValueError("Invalid deckstring header byte")

    offset = 1
    version, offset = _read_varint(raw, offset)
    if version != 1:
        raise ValueError(f"Unsupported deckstring version: {version}")
    fmt, offset = _read_varint(raw, offset)
    if fmt < 1 or fmt > 4:
        raise ValueError(f"Unsupported deckstring format: {fmt}")

    hero_count, offset = _read_varint(raw, offset)
    if hero_count != 1:
        raise ValueError(f"Expected 1 hero in deckstring, got {hero_count}")
    hero_dbf, offset = _read_varint(raw, offset)

    cards: list[tuple[int, int]] = []
    for copies in (1, 2):
        count, offset = _read_varint(raw, offset)
        if count > 400:
            raise ValueError("Deckstring card count exceeds safety bound")
        for _ in range(count):
            dbf_id, offset = _read_varint(raw, offset)
            cards.append((dbf_id, copies))

    many_count, offset = _read_varint(raw, offset)
    if many_count > 400:
        raise ValueError("Deckstring card count exceeds safety bound")
    for _ in range(many_count):
        dbf_id, offset = _read_varint(raw, offset)
        qty, offset = _read_varint(raw, offset)
        cards.append((dbf_id, qty))

    sideboards: list[tuple[int, int, int]] = []
    if offset < len(raw) and raw[offset] == 1:
        offset += 1
        for copies in (1, 2):
            count, offset = _read_varint(raw, offset)
            if count > 400:
                raise ValueError("Deckstring sideboard count exceeds safety bound")
            for _ in range(count):
                dbf_id, offset = _read_varint(raw, offset)
                owner_dbf, offset = _read_varint(raw, offset)
                sideboards.append((dbf_id, copies, owner_dbf))
        more_count, offset = _read_varint(raw, offset)
        if more_count > 400:
            raise ValueError("Deckstring sideboard count exceeds safety bound")
        for _ in range(more_count):
            qty, offset = _read_varint(raw, offset)
            dbf_id, offset = _read_varint(raw, offset)
            owner_dbf, offset = _read_varint(raw, offset)
            sideboards.append((dbf_id, qty, owner_dbf))

    if hero_dbf <= 0 or any(d <= 0 or q <= 0 for d, q in cards):
        raise ValueError("Deckstring contains invalid card IDs or quantities")

    return {
        "name": deck_name,
        "code": code,
        "format": fmt,
        "hero_dbf": hero_dbf,
        "cards": cards,
        "sideboards": sideboards,
    }


def _extract_classes(card_class: str, multi_class_mask: int) -> list[str]:
    classes: list[str] = []
    if card_class and card_class not in ("INVALID", "NONE") and not card_class.startswith("CLASS_"):
        classes.append(card_class)
    if multi_class_mask > 0:
        for class_id, class_name in sorted(CLASS_NAMES.items()):
            if 1 <= class_id <= 32 and (multi_class_mask & (1 << (class_id - 1))) != 0:
                if class_name not in ("INVALID", "NONE") and class_name not in classes:
                    classes.append(class_name)
    return classes


def _parse_card_defs(xml_path: Path, race_tag_map: dict[int, str]) -> tuple[str, dict[str, dict]]:
    """Stream-parse CardDefs.xml using ElementTree.iterparse and clear every <Entity>."""
    build = ""
    cards: dict[str, dict] = {}
    context = ET.iterparse(str(xml_path), events=("start", "end"))
    for event, elem in context:
        if event == "start":
            if elem.tag == "CardDefs" and not build:
                build = elem.attrib.get("build", "")
            continue
        if elem.tag != "Entity":
            continue

        card_id = elem.attrib.get("CardID", "").strip()
        dbf_raw = elem.attrib.get("ID", "").strip()
        if not card_id or not dbf_raw.isdigit():
            elem.clear()
            continue

        dbf_id = int(dbf_raw)
        name_zh = ""
        name_en = ""
        text_zh = ""
        text_en = ""
        int_tags: dict[int, int] = {}
        refs: list[list[int]] = []

        for child in elem:
            if child.tag == "Tag":
                enum_raw = child.attrib.get("enumID", "")
                if not enum_raw.isdigit():
                    continue
                enum_id = int(enum_raw)
                tag_type = child.attrib.get("type", "")
                if tag_type == "LocString":
                    if enum_id == 185:
                        zh_el = child.find("zhCN")
                        en_el = child.find("enUS")
                        name_zh = (zh_el.text or "").strip() if zh_el is not None and zh_el.text else ""
                        name_en = (en_el.text or "").strip() if en_el is not None and en_el.text else ""
                    elif enum_id == 184:
                        zh_el = child.find("zhCN")
                        en_el = child.find("enUS")
                        text_zh = (zh_el.text or "").strip() if zh_el is not None and zh_el.text else ""
                        text_en = (en_el.text or "").strip() if en_el is not None and en_el.text else ""
                elif "value" in child.attrib:
                    val_str = child.attrib["value"].strip()
                    if val_str.lstrip("-").isdigit():
                        int_tags[enum_id] = int(val_str)
            elif child.tag == "ReferencedTag":
                enum_raw = child.attrib.get("enumID", "")
                if enum_raw.isdigit():
                    val_str = child.attrib.get("value", "1").strip()
                    val = int(val_str) if val_str.lstrip("-").isdigit() else 1
                    refs.append([int(enum_raw), val])

        play_reqs: list[dict[str, int]] = []
        for pr in elem.iter("PlayRequirement"):
            req_raw = pr.attrib.get("reqID", "").strip()
            if not req_raw.lstrip("-").isdigit():
                continue
            param_raw = pr.attrib.get("param", "0").strip()
            param = int(param_raw) if param_raw.lstrip("-").isdigit() else 0
            play_reqs.append({"reqID": int(req_raw), "param": param})

        card_type_id = int_tags.get(202, 0)
        card_type = CARD_TYPE_NAMES.get(card_type_id, f"TYPE_{card_type_id}")
        card_class_id = int_tags.get(199, 0)
        card_class = CLASS_NAMES.get(card_class_id, f"CLASS_{card_class_id}")
        classes = _extract_classes(card_class, int_tags.get(476, 0))
        card_set = int_tags.get(183, 0)
        rarity_id = int_tags.get(203, 0)
        rarity = RARITY_NAMES.get(rarity_id, f"RARITY_{rarity_id}" if rarity_id else "INVALID")
        spell_power = max(0, int_tags.get(192, 0))
        hero_power_dbf = max(0, int_tags.get(380, 0))
        collectible = int_tags.get(321, 0) == 1

        primary_race = RACE_NAMES.get(int_tags.get(200, 0), "")
        races: list[str] = []
        if primary_race:
            races.append(primary_race)
        for tag_id, race_name in sorted(race_tag_map.items()):
            if int_tags.get(tag_id, 0) > 0 and race_name not in races:
                races.append(race_name)

        spell_school = SPELL_SCHOOL_NAMES.get(int_tags.get(1635, 0), "")
        mechanics: list[str] = []
        for tag_id, mech_name in MECHANIC_TAG_MAP.items():
            if int_tags.get(tag_id, 0) > 0 and mech_name not in mechanics:
                mechanics.append(mech_name)
        if card_type == "LOCATION" and "LOCATION" not in mechanics:
            mechanics.append("LOCATION")
        if card_type == "HERO" and card_set != 17 and "HERO" not in mechanics:
            mechanics.append("HERO")

        related_dbfs = []
        for rel_tag in RELATED_DBF_TAGS:
            rel_val = int_tags.get(rel_tag, 0)
            if rel_val > 0 and rel_val not in related_dbfs:
                related_dbfs.append(rel_val)

        cards[card_id] = {
            "cardId": card_id,
            "dbfId": dbf_id,
            "name_zh": name_zh,
            "name_en": name_en,
            "text_zh": text_zh,
            "text_en": text_en,
            "cardType": card_type,
            "cost": int_tags.get(48, 0),
            "attack": int_tags.get(47, 0),
            "health": int_tags.get(45, 0),
            "durability": int_tags.get(187, 0),
            "armor": int_tags.get(292, 0),
            "cardClass": card_class,
            "classes": classes,
            "cardSet": card_set,
            "rarity": rarity,
            "spellPower": spell_power,
            "heroPowerDbfId": hero_power_dbf,
            "collectible": collectible,
            "race": primary_race,
            "races": races,
            "spellSchool": spell_school,
            "mechanics": mechanics,
            "playRequirements": play_reqs,
            "refs": refs,
            "tags": [[k, int_tags[k]] for k in sorted(int_tags)],
            "relatedDbfIds": related_dbfs,
        }
        elem.clear()

    return build, cards


class HsdataCatalog:
    """Structured local hsdata card catalog backed by an mtime+size validated JSON cache."""

    def __init__(
        self,
        hsdata_dir: str | Path | None = None,
        cache_path: str | Path | None = None,
        *,
        force_rebuild: bool = False,
    ) -> None:
        self.hsdata_dir = resolve_hsdata_dir(hsdata_dir)
        self.xml_path = self.hsdata_dir / "CardDefs.xml"
        self.cache_path = Path(cache_path) if cache_path is not None else DEFAULT_CACHE_PATH
        self.build = ""
        self.cards: dict[str, dict] = {}
        self.by_dbf: dict[int, dict] = {}
        self.cache_hit = False
        self._load_or_build(force_rebuild=force_rebuild)

    def _load_or_build(self, *, force_rebuild: bool) -> None:
        stat = self.xml_path.stat()
        xml_size = stat.st_size
        xml_mtime_ns = stat.st_mtime_ns

        if not force_rebuild and self.cache_path.is_file():
            try:
                cached = json.loads(self.cache_path.read_text(encoding="utf-8"))
                if (
                    cached.get("schemaVersion") == INDEX_SCHEMA_VERSION
                    and cached.get("xml_size") == xml_size
                    and cached.get("xml_mtime_ns") == xml_mtime_ns
                    and isinstance(cached.get("cards"), dict)
                ):
                    self.build = str(cached.get("build", ""))
                    self.cards = cached["cards"]
                    self.by_dbf = {int(card["dbfId"]): card for card in self.cards.values()}
                    self.cache_hit = True
                    return
            except (OSError, ValueError, KeyError, TypeError):
                pass

        race_tag_map = _load_race_tag_map(self.hsdata_dir)
        self.build, self.cards = _parse_card_defs(self.xml_path, race_tag_map)
        self.by_dbf = {int(card["dbfId"]): card for card in self.cards.values()}
        self.cache_hit = False
        _write_json_atomic(
            self.cache_path,
            {
                "schemaVersion": INDEX_SCHEMA_VERSION,
                "build": self.build,
                "xml_size": xml_size,
                "xml_mtime_ns": xml_mtime_ns,
                "count": len(self.cards),
                "cards": self.cards,
            },
        )

    def get(self, card_id: str) -> dict | None:
        return self.cards.get(card_id)

    def get_by_dbf(self, dbf_id: int) -> dict | None:
        return self.by_dbf.get(int(dbf_id))

    def collectible_wild_cards(self) -> list[dict]:
        """Return collectible playable cards (excluding hero skins, Battlegrounds, and Vanilla)."""
        return [
            card
            for card in self.cards.values()
            if card.get("collectible")
            and card.get("cardType") in PLAYABLE_CARD_TYPES
            and card.get("cardSet") not in EXCLUDED_COLLECTIBLE_SETS
        ]

    def resolve_deck_cards(
        self,
        *,
        cards: Iterable[str] | None = None,
        deck_code: str | None = None,
    ) -> tuple[list[str], dict | None]:
        """Resolve card IDs from explicit list and/or Hearthstone deckstring."""
        ordered: list[str] = []
        seen: set[str] = set()
        decoded: dict | None = None

        if deck_code:
            decoded = decode_deckstring(deck_code)
            for dbf_id, _qty in decoded["cards"]:
                entry = self.get_by_dbf(dbf_id)
                cid = entry["cardId"] if entry else f"DBF_{dbf_id}"
                if cid not in seen:
                    seen.add(cid)
                    ordered.append(cid)
            for dbf_id, _qty, _owner in decoded.get("sideboards", []):
                entry = self.get_by_dbf(dbf_id)
                cid = entry["cardId"] if entry else f"DBF_{dbf_id}"
                if cid not in seen:
                    seen.add(cid)
                    ordered.append(cid)

        if cards:
            for cid in cards:
                clean = cid.strip()
                if clean and clean not in seen:
                    seen.add(clean)
                    ordered.append(clean)

        return ordered, decoded

    def export_overlay(
        self,
        out_path: str | Path | None = None,
        *,
        facts_path: str | Path | None = None,
    ) -> dict:
        """Export wild collectible cards and related tokens/heroes absent from violet-hold facts."""
        facts_file = Path(facts_path) if facts_path is not None else DEFAULT_FACTS_PATH
        facts_data = json.loads(facts_file.read_text(encoding="utf-8-sig"))
        known_ids = {card["id"] for card in facts_data.get("cards", [])}

        selected: dict[str, dict] = {}
        collectible_ids: set[str] = set()
        queue_dbf: list[int] = []

        for card in self.collectible_wild_cards():
            cid = card["cardId"]
            collectible_ids.add(cid)
            if cid not in known_ids:
                selected[cid] = card
                queue_dbf.extend(card.get("relatedDbfIds", []))

        # Traverse related entities (tokens, hero powers, quest rewards, forged forms) up to depth 2.
        visited_dbf: set[int] = set()
        for _depth in range(2):
            next_dbf: list[int] = []
            for dbf_id in queue_dbf:
                if dbf_id in visited_dbf:
                    continue
                visited_dbf.add(dbf_id)
                rel = self.get_by_dbf(dbf_id)
                if rel is None:
                    continue
                cid = rel["cardId"]
                if cid in known_ids or rel.get("cardType") not in OVERLAY_CARD_TYPES:
                    continue
                if cid not in selected:
                    selected[cid] = rel
                    next_dbf.extend(rel.get("relatedDbfIds", []))
            queue_dbf = next_dbf

        # Also pick up derivative tokens/powers sharing the exact card stem with missing collectibles.
        missing_collectible_prefixes = tuple(sorted(collectible_ids - known_ids))
        stem_suffix_re = re.compile(r"^(?P<base>.+?)(?:t\d*|p\d*|h\d*|[ab]\d*)$")
        missing_set = set(missing_collectible_prefixes)
        for cid, card in self.cards.items():
            if cid in known_ids or cid in selected:
                continue
            if card.get("cardType") not in OVERLAY_CARD_TYPES or card.get("cardSet") in EXCLUDED_COLLECTIBLE_SETS:
                continue
            match = stem_suffix_re.match(cid)
            if match and match.group("base") in missing_set:
                selected[cid] = card

        overlay_cards = []
        for cid in sorted(selected):
            card = selected[cid]
            text_en = card.get("text_en") or ""
            tag_lookup = {int(pair[0]): int(pair[1]) for pair in (card.get("tags") or []) if len(pair) >= 2}
            rarity = card.get("rarity")
            if not rarity:
                rarity_id = tag_lookup.get(203, 0)
                rarity = RARITY_NAMES.get(rarity_id, f"RARITY_{rarity_id}" if rarity_id else "INVALID")
            spell_power = card.get("spellPower")
            if spell_power is None:
                spell_power = max(0, tag_lookup.get(192, 0))
            classes = card.get("classes")
            if classes is None:
                classes = _extract_classes(card.get("cardClass", ""), tag_lookup.get(476, 0))
            hero_power_dbf = card.get("heroPowerDbfId")
            if hero_power_dbf is None:
                hero_power_dbf = max(0, tag_lookup.get(380, 0))
            entry: dict = {
                "id": cid,
                "dbf": card["dbfId"],
                "name": card.get("name_en") or cid,
                "name_zh": card.get("name_zh") or "",
                "cardType": card.get("cardType", ""),
                "cost": card.get("cost", 0),
                "attack": card.get("attack", 0),
                "health": card.get("health", 0),
                "durability": card.get("durability", 0),
                "armor": card.get("armor", 0),
                "cardClass": card.get("cardClass", ""),
                "classes": classes,
                "cardSet": card.get("cardSet", 0),
                "rarity": rarity,
                "spellPower": int(spell_power),
                "collectible": bool(card.get("collectible", False)),
                "races": card.get("races", []),
                "spellSchool": card.get("spellSchool", ""),
                "mechanics": card.get("mechanics", []),
                "tags": card.get("tags", []),
            }
            if int(hero_power_dbf) > 0:
                entry["heroPowerDbfId"] = int(hero_power_dbf)
            if text_en:
                entry["text"] = text_en
                entry["textHash"] = _text_hash(text_en)
            if card.get("text_zh"):
                entry["text_zh"] = card["text_zh"]
            if card.get("refs"):
                entry["refs"] = card["refs"]
            if card.get("playRequirements"):
                entry["playRequirements"] = card["playRequirements"]
            overlay_cards.append(entry)

        payload = {
            "schemaVersion": OVERLAY_SCHEMA_VERSION,
            "meta": "wild-metadata-overlay",
            "baseMeta": facts_data.get("meta", ""),
            "hsdataBuild": self.build,
            "count": len(overlay_cards),
            "cards": overlay_cards,
        }
        target = Path(out_path) if out_path is not None else DEFAULT_OVERLAY_PATH
        _write_json_atomic(target, payload)
        return payload

    def gap_report(
        self,
        *,
        cards: Iterable[str] | None = None,
        deck_code: str | None = None,
        facts_path: str | Path | None = None,
    ) -> dict:
        """Compare a deck or card list against violet-hold facts and detail missing cards from hsdata."""
        facts_file = Path(facts_path) if facts_path is not None else DEFAULT_FACTS_PATH
        facts_data = json.loads(facts_file.read_text(encoding="utf-8-sig"))
        known_ids = {card["id"] for card in facts_data.get("cards", [])}

        card_ids, decoded = self.resolve_deck_cards(cards=cards, deck_code=deck_code)
        if not card_ids:
            raise ValueError("No cards provided via --cards or --deck-code")

        qty_by_id: Counter[str] = Counter()
        if decoded:
            for dbf_id, qty in decoded["cards"]:
                entry = self.get_by_dbf(dbf_id)
                cid = entry["cardId"] if entry else f"DBF_{dbf_id}"
                qty_by_id[cid] += qty
            for dbf_id, qty, _owner in decoded.get("sideboards", []):
                entry = self.get_by_dbf(dbf_id)
                cid = entry["cardId"] if entry else f"DBF_{dbf_id}"
                qty_by_id[cid] += qty

        present: list[dict] = []
        missing: list[dict] = []
        unresolved: list[str] = []

        for cid in card_ids:
            meta = self.get(cid)
            if meta is None:
                unresolved.append(cid)
                continue
            item = {
                "cardId": cid,
                "dbfId": meta["dbfId"],
                "qty": qty_by_id.get(cid, 1),
                "name_zh": meta.get("name_zh") or meta.get("name_en") or cid,
                "name_en": meta.get("name_en") or cid,
                "cardType": meta.get("cardType", ""),
                "cost": meta.get("cost", 0),
                "attack": meta.get("attack", 0),
                "health": meta.get("health", 0),
                "durability": meta.get("durability", 0),
                "armor": meta.get("armor", 0),
                "races": meta.get("races", []),
                "mechanics": meta.get("mechanics", []),
                "text_zh": clean_card_text(meta.get("text_zh") or meta.get("text_en") or ""),
                "text_en": clean_card_text(meta.get("text_en") or ""),
            }
            if cid in known_ids:
                present.append(item)
            else:
                missing.append(item)

        return {
            "deck_name": decoded["name"] if decoded else "",
            "facts_meta": facts_data.get("meta", ""),
            "total_unique": len(card_ids),
            "present_count": len(present),
            "missing_count": len(missing),
            "unresolved_count": len(unresolved),
            "present": present,
            "missing": missing,
            "unresolved": unresolved,
        }

    def format_cards_for_prompt(
        self,
        card_ids: Iterable[str],
        *,
        locale: str = "zhCN",
        max_cards: int = 40,
        max_chars: int = 3500,
    ) -> str:
        """Format involved cards into a compact, HTML-free, sanitized prompt block."""
        use_zh = locale.lower().startswith("zh")
        lines: list[str] = []
        seen: set[str] = set()
        total_chars = 0

        for raw_cid in card_ids:
            cid = raw_cid.strip()
            if not cid or cid in seen:
                continue
            seen.add(cid)
            card = self.get(cid)
            if card is None:
                continue

            name = (card.get("name_zh") or card.get("name_en") or cid) if use_zh else (card.get("name_en") or card.get("name_zh") or cid)
            name = clean_card_text(name)
            ctype = card.get("cardType", "")
            cost = card.get("cost", 0)

            stat_parts: list[str] = []
            if use_zh:
                type_label = CARD_TYPE_ZH.get(ctype, ctype)
                if card.get("races"):
                    type_label = f"{type_label}/{'·'.join(card['races'])}"
                stat_parts.append(type_label)
                if ctype in PLAYABLE_CARD_TYPES or cost > 0:
                    stat_parts.append(f"{cost}费")
                if ctype == "MINION":
                    stat_parts.append(f"{card.get('attack', 0)}/{card.get('health', 0)}")
                elif ctype == "WEAPON":
                    stat_parts.append(f"{card.get('attack', 0)}/{card.get('durability', 0)}")
                elif ctype == "LOCATION":
                    stat_parts.append(f"耐久{card.get('durability', 0)}")
                elif ctype == "HERO" and card.get("armor", 0):
                    stat_parts.append(f"护甲+{card['armor']}")
                raw_text = card.get("text_zh") or card.get("text_en") or ""
            else:
                type_label = ctype
                if card.get("races"):
                    type_label = f"{type_label}/{' '.join(card['races'])}"
                stat_parts.append(type_label)
                if ctype in PLAYABLE_CARD_TYPES or cost > 0:
                    stat_parts.append(f"{cost} mana")
                if ctype == "MINION":
                    stat_parts.append(f"{card.get('attack', 0)}/{card.get('health', 0)}")
                elif ctype == "WEAPON":
                    stat_parts.append(f"{card.get('attack', 0)}/{card.get('durability', 0)}")
                elif ctype == "LOCATION":
                    stat_parts.append(f"Dur {card.get('durability', 0)}")
                elif ctype == "HERO" and card.get("armor", 0):
                    stat_parts.append(f"+{card['armor']} Armor")
                raw_text = card.get("text_en") or card.get("text_zh") or ""

            text = clean_card_text(raw_text)
            if len(text) > 140:
                text = text[:137].rstrip() + "..."
            header = f"[{cid}] {name} ({', '.join(stat_parts)})"
            line = f"{header}: {text}" if text else header

            projected = total_chars + len(line) + (1 if lines else 0)
            if len(lines) >= max_cards or projected > max_chars:
                break
            lines.append(line)
            total_chars = projected

        return "\n".join(lines)


def _format_stats_zh(item: dict) -> str:
    ctype = item["cardType"]
    if ctype == "MINION":
        return f"{item['cost']}费 {item['attack']}/{item['health']}"
    if ctype == "WEAPON":
        return f"{item['cost']}费 {item['attack']}/{item['durability']} 武器"
    if ctype == "LOCATION":
        return f"{item['cost']}费 地标(耐久{item['durability']})"
    if ctype == "HERO":
        return f"{item['cost']}费 英雄(+{item['armor']}护甲)"
    return f"{item['cost']}费 {CARD_TYPE_ZH.get(ctype, ctype)}"


def _build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="HearthPilot local hsdata catalog tool.")
    parser.add_argument("--hsdata-dir", type=Path, default=None, help="Path to local hsdata directory.")
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE_PATH, help="Path to hsdata_index.json cache.")
    parser.add_argument("--rebuild", action="store_true", help="Force rebuild of hsdata_index.json.")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("index", help="Build or verify local hsdata index cache.")

    p_ov = sub.add_parser("export-overlay", help="Export missing wild metadata overlay JSON.")
    p_ov.add_argument("--out", type=Path, default=DEFAULT_OVERLAY_PATH)
    p_ov.add_argument("--facts", type=Path, default=DEFAULT_FACTS_PATH)

    p_gap = sub.add_parser("gap-report", help="Check deck or card list against violet-hold facts.")
    p_gap.add_argument("--cards", default="", help="Comma-separated CardIDs.")
    p_gap.add_argument("--deck-code", default="", help="Hearthstone deckstring or pasted deck text.")
    p_gap.add_argument("--facts", type=Path, default=DEFAULT_FACTS_PATH)
    p_gap.add_argument("--json", action="store_true", help="Output JSON report.")

    p_fmt = sub.add_parser("prompt-summary", help="Format card summaries for LLM prompt injection.")
    p_fmt.add_argument("--cards", required=True, help="Comma-separated CardIDs.")
    p_fmt.add_argument("--locale", default="zhCN")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    catalog = HsdataCatalog(args.hsdata_dir, args.cache, force_rebuild=args.rebuild)

    if args.command == "index":
        print(
            f"hsdata index ready: {len(catalog.cards):,} entities "
            f"(build={catalog.build or 'unknown'}, cache_hit={catalog.cache_hit}, path={catalog.cache_path})"
        )
        return 0

    if args.command == "export-overlay":
        payload = catalog.export_overlay(args.out, facts_path=args.facts)
        print(
            f"Exported {payload['count']:,} overlay entities (hsdata build={payload['hsdataBuild']}) -> {args.out}"
        )
        return 0

    if args.command == "gap-report":
        card_list = [c.strip() for c in args.cards.split(",") if c.strip()] if args.cards else None
        report = catalog.gap_report(cards=card_list, deck_code=args.deck_code or None, facts_path=args.facts)
        if args.json:
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return 0
        title = report["deck_name"] or "Custom Card List"
        print(
            f"[{title}] 共 {report['total_unique']} 种卡牌: "
            f"已收录 {report['present_count']} 张, 缺失 {report['missing_count']} 张"
            + (f", 未解析 {report['unresolved_count']} 张" if report["unresolved_count"] else "")
        )
        for item in report["missing"]:
            stats = _format_stats_zh(item)
            mechs = f" [{', '.join(item['mechanics'])}]" if item["mechanics"] else ""
            text = item["text_zh"] or "(无描述)"
            print(f"  - {item['cardId']} | {item['name_zh']} | {stats}{mechs} | {text}")
        if report["unresolved"]:
            print("  未在 hsdata 中找到:", ", ".join(report["unresolved"]))
        return 0

    if args.command == "prompt-summary":
        card_list = [c.strip() for c in args.cards.split(",") if c.strip()]
        print(catalog.format_cards_for_prompt(card_list, locale=args.locale))
        return 0

    return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="backslashreplace")
    raise SystemExit(main())
