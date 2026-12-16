"""Read-only Hearthstone Power*.log missing-card heatmap analyzer for Wild mode."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Any
import unicodedata

from .hsdata_catalog import (
    CARD_TYPE_ZH,
    DEFAULT_FACTS_PATH,
    EXCLUDED_COLLECTIBLE_SETS,
    PLAYABLE_CARD_TYPES,
    HsdataCatalog,
    clean_card_text,
)
from .llm_client import redact_secrets, sanitize_player_names


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_WILD_SCRIPTS_PATH = REPO_ROOT / "exp/WildCardScripts.cs"
DEFAULT_CARDSETS_DIR = REPO_ROOT / "fasterstone/engine/SabberStoneCore/src/CardSets"

_RE_GAME_STATE_POWER = re.compile(
    r"GameState\.(?:DebugPrintPower|DebugPrintEntityChoices)\(\)\s*-\s*(.*)$"
)
_RE_GAME_META = re.compile(r"GameState\.DebugPrintGame\(\)\s*-\s*(GameType|FormatType)=(\S+)")
_RE_POWER_FORMAT_TYPE = re.compile(r"\btag=FORMAT_TYPE\s+value=(\S+)")
_RE_CARD_ID = re.compile(r"\b(?:CardID|cardId)=([^\s\]]+)")
_RE_VALID_CARD_ID = re.compile(r"^[A-Za-z0-9_]+$")

_RE_SCRIPT_ENSURE = re.compile(
    r'EnsureCard\([^,]+,\s*[^,]+,\s*(?:cardId:\s*)?"([A-Za-z0-9_]+)"'
)
_RE_SCRIPT_ENCHANT = re.compile(r'RegisterEnchantment\([^,]+,\s*"([A-Za-z0-9_]+)"')
_RE_SCRIPT_ALIAS_CALL = re.compile(
    r'(?:Ensure|Register|Add|Clone|Copy|Alias)\w*\([^;]*?"([A-Za-z0-9_]+)"'
)
_RE_SCRIPT_ALIAS_PAIR = re.compile(r'\{\s*"([A-Za-z0-9_]+)"\s*,\s*"[A-Za-z0-9_]+"\s*\}')
_RE_SCRIPT_DICT_ASSIGN = re.compile(
    r'byCardId(?:\[\s*"([A-Za-z0-9_]+)"\s*\]\s*=|\.(?:TryAdd|AddOrUpdate)\(\s*"([A-Za-z0-9_]+)")'
)

_RE_CARDDEF_ENTRY = re.compile(r'cards(?:\.Add\(\s*|\[\s*)"([A-Za-z0-9_]+)"')
_RE_NEW_POWER = re.compile(r"\bnew\s+(?:[\w.]+\.)?Power\b")
_RE_POWER_IMPLEMENTED_PROP = re.compile(
    r"\b(?:PowerTask|DeathrattleTask|ComboTask|TopdeckTask|OverkillTask|Aura|Trigger|Enchant)\s*="
)
_RE_EXPLICIT_IMPL_FALSE = re.compile(r"\bImplemented\s*=\s*false\b")
_RE_EXPLICIT_IMPL_TRUE = re.compile(r"\bImplemented\s*=\s*true\b")
_RE_VAR_CARD_INIT = re.compile(
    r'\b(?:var|Card)\s+([A-Za-z_][A-Za-z0-9_]*)\s*=\s*[^;]*?"([A-Za-z0-9_]+)"'
)
_RE_VAR_IMPL_FALSE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.Implemented\s*=\s*false\b")
_RE_CLIENT_REGISTER_WITH_CFG = re.compile(
    r'\bregister\(\s*[^,]+,\s*"([A-Za-z0-9_]+)"\s*,\s*[^)]+\)', re.IGNORECASE
)
_RE_STANDARD_CARD_ATTR = re.compile(r'\[StandardCard\(\s*"([A-Za-z0-9_]+)"')


def _strip_cs_comments(src: str) -> str:
    """Strip C# // and /* */ comments while preserving string literals."""
    out: list[str] = []
    i = 0
    n = len(src)
    in_str = False
    esc = False
    while i < n:
        ch = src[i]
        if in_str:
            out.append(ch)
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
            i += 1
        elif ch == '"':
            in_str = True
            out.append(ch)
            i += 1
        elif src[i : i + 2] == "//":
            nl = src.find("\n", i)
            i = n if nl == -1 else nl
        elif src[i : i + 2] == "/*":
            end = src.find("*/", i + 2)
            i = n if end == -1 else end + 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _scan_cs_statement_end(src: str, pos: int) -> int:
    """Scan forward from a C# statement start to its terminating semicolon."""
    depth_p = 0
    depth_b = 0
    in_str = False
    in_lc = False
    in_bc = False
    esc = False
    i = pos
    n = len(src)
    while i < n:
        ch = src[i]
        if in_lc:
            if ch == "\n":
                in_lc = False
        elif in_bc:
            if src[i : i + 2] == "*/":
                in_bc = False
                i += 1
        elif in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        else:
            if src[i : i + 2] == "//":
                in_lc = True
                i += 1
            elif src[i : i + 2] == "/*":
                in_bc = True
                i += 1
            elif ch == '"':
                in_str = True
            elif ch == "(":
                depth_p += 1
            elif ch == ")":
                depth_p -= 1
            elif ch == "{":
                depth_b += 1
            elif ch == "}":
                depth_b -= 1
            elif ch == ";" and depth_p <= 0 and depth_b <= 0:
                return i + 1
        i += 1
    return n


def extract_unimplemented_stub_ids(
    cardsets_dir: str | Path | None = DEFAULT_CARDSETS_DIR,
) -> set[str]:
    """Extract card IDs that are unimplemented stubs in SabberStoneCore/src/CardSets/**/*.cs.

    Matches SabberStoneCore CardContainer.Load semantics:
    - cards.Add("ID", new CardDef(..., new Power { ... })) where no PowerTask/DeathrattleTask/
      ComboTask/TopdeckTask/OverkillTask/Aura/Trigger/Enchant property is assigned (e.g. TODO stubs),
    - or any card definition explicitly marked `Implemented = false`,
    minus cards subsequently marked `Implemented = true` via Client modules.
    """
    if cardsets_dir is None:
        return set()
    root = Path(cardsets_dir)
    if not root.is_dir():
        return set()

    stub_ids: set[str] = set()
    impl_ids: set[str] = set()
    client_impl_ids: set[str] = set()
    client_stub_ids: set[str] = set()

    for path in sorted(root.rglob("*.cs")):
        if not path.is_file():
            continue
        try:
            rel_parts = path.relative_to(root).parts
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        is_client = "Client" in rel_parts
        if is_client:
            uncommented = _strip_cs_comments(text)
            if _RE_EXPLICIT_IMPL_FALSE.search(uncommented):
                var_map = {m.group(1): m.group(2) for m in _RE_VAR_CARD_INIT.finditer(uncommented)}
                for m in _RE_VAR_IMPL_FALSE.finditer(uncommented):
                    cid = var_map.get(m.group(1))
                    if cid:
                        client_stub_ids.add(cid)
            for m in _RE_CLIENT_REGISTER_WITH_CFG.finditer(uncommented):
                client_impl_ids.add(m.group(1))
            if _RE_EXPLICIT_IMPL_TRUE.search(uncommented):
                for m in _RE_STANDARD_CARD_ATTR.finditer(uncommented):
                    client_impl_ids.add(m.group(1))
            continue

        has_carddef = False
        for m in _RE_CARDDEF_ENTRY.finditer(text):
            has_carddef = True
            cid = m.group(1)
            end = _scan_cs_statement_end(text, m.start())
            stmt = _strip_cs_comments(text[m.start() : end])
            if _RE_EXPLICIT_IMPL_FALSE.search(stmt):
                stub_ids.add(cid)
                impl_ids.discard(cid)
            elif _RE_NEW_POWER.search(stmt) and not _RE_POWER_IMPLEMENTED_PROP.search(stmt):
                stub_ids.add(cid)
                impl_ids.discard(cid)
            else:
                impl_ids.add(cid)
                stub_ids.discard(cid)

        uncommented = _strip_cs_comments(text)
        if _RE_EXPLICIT_IMPL_FALSE.search(uncommented):
            var_map = {m.group(1): m.group(2) for m in _RE_VAR_CARD_INIT.finditer(uncommented)}
            for m in _RE_VAR_IMPL_FALSE.finditer(uncommented):
                cid = var_map.get(m.group(1))
                if cid:
                    stub_ids.add(cid)
                    impl_ids.discard(cid)
            if not has_carddef and not var_map:
                for cid in re.findall(r'"([A-Za-z0-9_]+)"', uncommented):
                    stub_ids.add(cid)

    return (stub_ids - client_impl_ids) | client_stub_ids


def is_coin_card(card_id: str) -> bool:
    """Return True for The Coin and cosmetic Coin variants handled as GAME_005."""
    if not card_id:
        return False
    upper = card_id.upper()
    return upper == "GAME_005" or "_COIN" in upper or upper.startswith("COIN_")


def load_facts_known_ids(
    facts_path: str | Path = DEFAULT_FACTS_PATH,
    *,
    cardsets_dir: str | Path | None = DEFAULT_CARDSETS_DIR,
) -> set[str]:
    """Load implemented card IDs from violet-hold facts, excluding SabberStoneCore unimplemented stubs."""
    path = Path(facts_path)
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    known: set[str] = set()
    for card in data.get("cards") or []:
        if isinstance(card, dict) and card.get("id"):
            cid = str(card["id"]).strip()
            if _RE_VALID_CARD_ID.fullmatch(cid):
                known.add(cid)
    overlay = data.get("overlay")
    if isinstance(overlay, dict):
        for card in overlay.get("cards") or []:
            if isinstance(card, dict) and card.get("id"):
                cid = str(card["id"]).strip()
                if _RE_VALID_CARD_ID.fullmatch(cid):
                    known.add(cid)
    stub_ids = extract_unimplemented_stub_ids(cardsets_dir)
    if stub_ids:
        known -= stub_ids
    return known


def extract_scripted_card_ids(scripts_path: str | Path = DEFAULT_WILD_SCRIPTS_PATH) -> set[str]:
    """Regex-extract card IDs implemented in exp/WildCardScripts.cs."""
    path = Path(scripts_path)
    if not path.is_file():
        return set()
    text = path.read_text(encoding="utf-8-sig")
    # Restrict to the WildCardScripts static class body when present so test helpers below aren't matched.
    marker_idx = text.find("internal static partial class TurnValueExperiment")
    scope = _strip_cs_comments(text[:marker_idx] if marker_idx != -1 else text)

    ids: set[str] = set()
    ids.update(_RE_SCRIPT_ENSURE.findall(scope))
    ids.update(_RE_SCRIPT_ENCHANT.findall(scope))
    ids.update(_RE_SCRIPT_ALIAS_CALL.findall(scope))
    ids.update(_RE_SCRIPT_ALIAS_PAIR.findall(scope))
    for g1, g2 in _RE_SCRIPT_DICT_ASSIGN.findall(scope):
        if g1:
            ids.add(g1)
        if g2:
            ids.add(g2)
    return {cid for cid in ids if _RE_VALID_CARD_ID.fullmatch(cid)}


def discover_power_logs(log_path: str | Path) -> list[Path]:
    """Discover Power*.log files under a directory (recursively) or validate a single file."""
    target = Path(log_path)
    try:
        exists = target.exists()
    except OSError as exc:
        raise OSError("Failed to inspect log path") from exc
    if not exists:
        raise FileNotFoundError("Log path does not exist")
    try:
        if target.is_file():
            return [target]
    except OSError:
        return []
    found: list[Path] = []
    try:
        for p in target.rglob("Power*.log"):
            try:
                if p.is_file():
                    found.append(p)
            except OSError:
                continue
    except OSError:
        return sorted(found)
    return sorted(found)


@dataclass
class _MatchAccumulator:
    format_type: str = ""
    game_type: str = ""
    card_counts: Counter[str] = field(default_factory=Counter)


def scan_power_logs(
    log_path: str | Path,
    *,
    wild_only: bool = False,
) -> dict[str, Any]:
    """Read-only streaming scan of Power*.log files for per-match and total card appearances."""
    files = discover_power_logs(log_path)
    total_counts: Counter[str] = Counter()
    match_counts: Counter[str] = Counter()
    format_counts: Counter[str] = Counter()
    files_scanned = 0
    unreadable_files_skipped = 0
    malformed_card_ids_skipped = 0
    matches_scanned = 0

    def _flush(match: _MatchAccumulator | None) -> None:
        nonlocal matches_scanned
        if match is None or not match.card_counts:
            return
        if wild_only and match.format_type != "FT_WILD":
            return
        matches_scanned += 1
        fmt_label = match.format_type or "UNKNOWN"
        format_counts[fmt_label] += 1
        for cid, cnt in match.card_counts.items():
            total_counts[cid] += cnt
            match_counts[cid] += 1

    for file_path in files:
        current: _MatchAccumulator | None = None
        try:
            with file_path.open("r", encoding="utf-8", errors="ignore") as handle:
                for line in handle:
                    meta_m = _RE_GAME_META.search(line)
                    if meta_m:
                        if current is None:
                            current = _MatchAccumulator()
                        if meta_m.group(1) == "FormatType":
                            current.format_type = meta_m.group(2).strip()
                        else:
                            current.game_type = meta_m.group(2).strip()
                        continue

                    pwr_m = _RE_GAME_STATE_POWER.search(line)
                    if not pwr_m:
                        continue
                    body = pwr_m.group(1).strip()
                    if body == "CREATE_GAME":
                        _flush(current)
                        current = _MatchAccumulator()
                        continue

                    if current is None:
                        current = _MatchAccumulator()

                    fmt_m = _RE_POWER_FORMAT_TYPE.search(body)
                    if fmt_m:
                        fmt_val = fmt_m.group(1).strip()
                        if fmt_val:
                            current.format_type = fmt_val

                    for cid_m in _RE_CARD_ID.finditer(body):
                        cid = cid_m.group(1).strip()
                        if not cid:
                            continue
                        if not _RE_VALID_CARD_ID.fullmatch(cid):
                            malformed_card_ids_skipped += 1
                            continue
                        current.card_counts[cid] += 1
        except OSError:
            unreadable_files_skipped += 1
            continue

        _flush(current)
        files_scanned += 1

    return {
        "files_scanned": files_scanned,
        "unreadable_files_skipped": unreadable_files_skipped,
        "malformed_card_ids_skipped": malformed_card_ids_skipped,
        "matches_scanned": matches_scanned,
        "format_counts": dict(sorted(format_counts.items())),
        "total_counts": total_counts,
        "match_counts": match_counts,
    }


def _sanitize_text(text: str) -> str:
    return redact_secrets(sanitize_player_names(clean_card_text(text)))


def build_gap_heatmap(
    log_path: str | Path,
    *,
    catalog: HsdataCatalog | Any | None = None,
    hsdata_dir: str | Path | None = None,
    hsdata_cache: str | Path | None = None,
    facts_path: str | Path = DEFAULT_FACTS_PATH,
    scripts_path: str | Path = DEFAULT_WILD_SCRIPTS_PATH,
    cardsets_dir: str | Path | None = DEFAULT_CARDSETS_DIR,
    top_n: int = 20,
    wild_only: bool = False,
    collectible_only: bool = True,
) -> dict[str, Any]:
    """Scan Power*.log files and rank missing Wild cards by match count and total occurrences."""
    cat = catalog if catalog is not None else HsdataCatalog(hsdata_dir=hsdata_dir, cache_path=hsdata_cache)
    facts_ids = load_facts_known_ids(facts_path, cardsets_dir=cardsets_dir)
    scripted_ids = extract_scripted_card_ids(scripts_path)
    known_ids = facts_ids | scripted_ids

    scan = scan_power_logs(log_path, wild_only=wild_only)
    matches_scanned = int(scan["matches_scanned"])
    match_counts: Counter[str] = scan["match_counts"]
    total_counts: Counter[str] = scan["total_counts"]

    entries: list[dict[str, Any]] = []
    for cid, m_count in match_counts.items():
        if cid in known_ids or is_coin_card(cid):
            continue
        meta = cat.get(cid)
        if meta is not None:
            if meta.get("cardSet") in EXCLUDED_COLLECTIBLE_SETS:
                continue
            if meta.get("cardType") not in PLAYABLE_CARD_TYPES:
                continue
            if collectible_only and not meta.get("collectible", False):
                continue

        occ = int(total_counts[cid])
        name_zh = _sanitize_text(str(meta.get("name_zh") or meta.get("name_en") or cid)) if meta else _sanitize_text(cid)
        name_en = _sanitize_text(str(meta.get("name_en") or cid)) if meta else _sanitize_text(cid)
        entries.append(
            {
                "cardId": cid,
                "dbfId": int(meta.get("dbfId", 0)) if meta else 0,
                "name_zh": name_zh,
                "name_en": name_en,
                "cardType": str(meta.get("cardType", "UNKNOWN")) if meta else "UNKNOWN",
                "cardClass": str(meta.get("cardClass", "")) if meta else "",
                "cost": int(meta.get("cost", 0)) if meta else 0,
                "collectible": bool(meta.get("collectible", False)) if meta else None,
                "mechanics": list(meta.get("mechanics") or []) if meta else [],
                "matches": int(m_count),
                "occurrences": occ,
                "match_rate": round(m_count / matches_scanned, 4) if matches_scanned > 0 else 0.0,
            }
        )

    entries.sort(key=lambda item: (-item["matches"], -item["occurrences"], item["cardId"]))
    limited = entries[:top_n] if top_n and top_n > 0 else entries
    for rank, item in enumerate(limited, start=1):
        item["rank"] = rank

    return {
        "schema_version": 1,
        "files_scanned": int(scan["files_scanned"]),
        "unreadable_files_skipped": int(scan["unreadable_files_skipped"]),
        "malformed_card_ids_skipped": int(scan["malformed_card_ids_skipped"]),
        "matches_scanned": matches_scanned,
        "format_counts": scan["format_counts"],
        "wild_only": bool(wild_only),
        "collectible_only": bool(collectible_only),
        "facts_known_count": len(facts_ids),
        "scripted_known_count": len(scripted_ids),
        "total_unique_cards_seen": len(match_counts),
        "total_missing_cards": len(entries),
        "top_n": int(top_n),
        "missing_cards": limited,
    }


def _display_width(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1 for ch in text)


def _pad_display(text: str, width: int) -> str:
    pad = max(0, width - _display_width(text))
    return text + (" " * pad)


def format_gap_heatmap_zh(report: dict[str, Any], *, top_n: int | None = None) -> str:
    """Format gap heatmap report into an easy-to-read Chinese summary table (no PII or paths)."""
    items = list(report.get("missing_cards") or [])
    if top_n is not None and top_n > 0:
        items = items[:top_n]

    matches = int(report.get("matches_scanned", 0))
    unreadable = int(report.get("unreadable_files_skipped", 0))
    malformed = int(report.get("malformed_card_ids_skipped", 0))
    skip_suffix = ""
    if unreadable or malformed:
        skip_suffix = f" | 跳过不可读日志: {unreadable} | 过滤非法CardID: {malformed}"
    lines = [
        "【狂野缺卡热力榜】",
        (
            f"扫描日志数: {report.get('files_scanned', 0)} | "
            f"有效对局数: {matches} | "
            f"已知卡池: facts={report.get('facts_known_count', 0)} + scripts={report.get('scripted_known_count', 0)} | "
            f"出现总卡种: {report.get('total_unique_cards_seen', 0)} | "
            f"缺失可收集/目标卡: {report.get('total_missing_cards', 0)}"
            f"{skip_suffix}"
        ),
    ]
    if not items:
        lines.append("（未发现缺失卡牌）")
        return "\n".join(lines)

    lines.append("")
    lines.append(
        f"{_pad_display('排名', 4)} {_pad_display('CardID', 14)} {_pad_display('中文名', 24)} "
        f"{_pad_display('类型/费用', 12)} {_pad_display('对局数(占比)', 15)} {_pad_display('次数', 6)} 机制"
    )
    lines.append("-" * 96)
    for idx, item in enumerate(items, start=1):
        rank = str(item.get("rank", idx))
        cid = str(item.get("cardId", ""))
        name_zh = str(item.get("name_zh") or cid)
        ctype_zh = CARD_TYPE_ZH.get(str(item.get("cardType", "")), str(item.get("cardType", "")))
        type_cost = f"{ctype_zh}/{item.get('cost', 0)}费"
        m_cnt = int(item.get("matches", 0))
        rate_pct = float(item.get("match_rate", 0.0)) * 100.0
        match_str = f"{m_cnt}/{matches} ({rate_pct:.1f}%)" if matches > 0 else str(m_cnt)
        occ = str(item.get("occurrences", 0))
        mechs = ",".join(item.get("mechanics") or []) or "-"
        lines.append(
            f"{_pad_display(rank, 4)} {_pad_display(cid, 14)} {_pad_display(name_zh, 24)} "
            f"{_pad_display(type_cost, 12)} {_pad_display(match_str, 15)} {_pad_display(occ, 6)} {mechs}"
        )
    return "\n".join(lines)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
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


def _build_cli() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only Hearthstone Power*.log missing Wild card heatmap analyzer."
    )
    parser.add_argument("log_path", type=Path, help="Hearthstone Logs root directory or single Power*.log file.")
    parser.add_argument("--top", type=int, default=20, help="Show top N missing cards (0 = all).")
    parser.add_argument("--json", action="store_true", help="Output JSON instead of Chinese summary table.")
    parser.add_argument("--out", type=Path, default=None, help="Optional path to write JSON report atomically.")
    parser.add_argument("--wild-only", action="store_true", help="Only count matches with FormatType=FT_WILD.")
    parser.add_argument("--include-tokens", action="store_true", help="Include non-collectible tokens/generated cards.")
    parser.add_argument("--hsdata-dir", type=Path, default=None, help="Optional local hsdata directory.")
    parser.add_argument("--hsdata-cache", type=Path, default=None, help="Optional hsdata_index.json path.")
    parser.add_argument("--facts", type=Path, default=DEFAULT_FACTS_PATH, help="Path to violet-hold facts JSON.")
    parser.add_argument("--scripts", type=Path, default=DEFAULT_WILD_SCRIPTS_PATH, help="Path to WildCardScripts.cs.")
    parser.add_argument(
        "--cardsets",
        type=Path,
        default=DEFAULT_CARDSETS_DIR,
        help="Path to SabberStoneCore/src/CardSets directory for unimplemented stub detection.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_cli().parse_args(argv)
    report = build_gap_heatmap(
        args.log_path,
        hsdata_dir=args.hsdata_dir,
        hsdata_cache=args.hsdata_cache,
        facts_path=args.facts,
        scripts_path=args.scripts,
        cardsets_dir=args.cardsets,
        top_n=args.top,
        wild_only=args.wild_only,
        collectible_only=not args.include_tokens,
    )
    if args.out is not None:
        _write_json_atomic(args.out, report)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(format_gap_heatmap_zh(report))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="backslashreplace")
    raise SystemExit(main())
