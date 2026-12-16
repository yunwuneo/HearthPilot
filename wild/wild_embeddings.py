"""Low-cost incremental semantic vocabulary expansion and Stage 0 checkpoint builder for Wild."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
from typing import Any, Iterable

import httpx
import numpy as np
import torch

from .hsdata_catalog import HsdataCatalog, clean_card_text
from .llm_client import load_dotenv, redact_secrets


REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_BASE_EMBEDDINGS = REPO_ROOT / "exp/runs/v82-assets/card_text_emb_256.json"
DEFAULT_WILD_EMBEDDINGS_OUT = REPO_ROOT / "data/wild_cache/wild_card_text_emb_256.json"
DEFAULT_EMBED_CACHE = REPO_ROOT / "data/wild_cache/embed_cache.json"
DEFAULT_ANCHOR_CACHE = REPO_ROOT / "data/wild_cache/anchor_embed_cache.json"
DEFAULT_INIT_CKPT = REPO_ROOT / "checkpoints/hearthpilot-r12a-eotv3-mild-18k.pt"
DEFAULT_STAGE0_CKPT = REPO_ROOT / "checkpoints/hearthpilot-wild-stage0.pt"
DEFAULT_ALIGN_LAM_GRID: tuple[float, ...] = (0.1, 0.5, 1.0, 2.0, 5.0)

WILD_GLOBAL_PROMPTS: dict[str, str] = {
    "GLOBAL_QUESTLINE_STAGE": (
        "Global progress counter | Questline stage completed and current step progression in Wild format."
    ),
    "GLOBAL_DISCARD_COUNT": (
        "Global progress counter | Total cards discarded by this player this game for discard synergies and payoffs."
    ),
    "GLOBAL_SELF_DAMAGE": (
        "Global progress counter | Total self-damage taken by your hero on your turns for self-harm and Demon Seed synergies."
    ),
    "GLOBAL_GRAVEYARD_DEMONS": (
        "Global progress counter | Friendly Demon minions that died this game for Demon resurrection and graveyard pools."
    ),
    "GLOBAL_GRAVEYARD_SPELLS": (
        "Global progress counter | Friendly spells cast and in graveyard pool this game for spell replay and resurrection payoffs."
    ),
    "GLOBAL_TITAN_USED": (
        "Global progress counter | Number of Titan abilities already activated by friendly Titans (out of 3 unique abilities)."
    ),
}

WILD_SYNTHETIC_ENCHANT_PROMPTS: dict[str, str] = {
    "CS3_008e": "Bloodsail Deckhand Enchantment (Player Aura): The next weapon you play costs (1) less.",
    "TOY_518e": "Treasure Distributor Enchantment (Minion Buff): +1 Attack granted to a summoned Pirate.",
    "REV_332e": "Anima Extractor Enchantment (Hand/Minion Buff): +1/+1 granted when a friendly minion takes damage.",
    "BT_124e": "Corsair Cache Enchantment (Weapon Buff): +1/+1 (+1 Attack and +1 Durability) on drawn weapon.",
    "VAC_938e": "Hozen Roughhouser Enchantment (Minion Buff): +1/+1 granted when another friendly Pirate attacks.",
    "DMF_119e": (
        "Wicked Whispers Enchantment (Minion Buff): +1/+1 granted to all friendly minions after discarding lowest-cost card."
    ),
}

COST_TYPES = frozenset({"MINION", "SPELL", "WEAPON", "LOCATION", "HERO", "HERO_POWER"})
OVERLAY_TARGET_TYPES = frozenset({"MINION", "SPELL", "WEAPON", "HERO", "HERO_POWER", "LOCATION"})
DEFAULT_EMBED_USD_PER_1M = 0.02  # text-embedding-3-small reference rate


class EmbeddingBudgetError(RuntimeError):
    """Raised when --max-tokens or --max-usd circuit-breaker is exceeded."""


def _import_trainer():
    exp_dir = str(REPO_ROOT / "exp")
    if exp_dir not in sys.path:
        sys.path.insert(0, exp_dir)
    import train_autostone as trainer  # type: ignore[import-not-found]

    return trainer


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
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


def rounded_unit_vector(vector: Iterable[float]) -> list[float]:
    arr = np.asarray(list(vector), dtype=np.float64)
    if arr.ndim != 1 or arr.size == 0 or not np.all(np.isfinite(arr)):
        raise ValueError("Invalid embedding vector")
    norm = float(np.linalg.norm(arr))
    if norm <= 1e-8:
        raise ValueError("Embedding norm is too small to normalize")
    arr = arr / norm
    return [round(float(x), 6) for x in arr]


def build_card_semantic_prompt(card: dict[str, Any], catalog: HsdataCatalog | None = None) -> str:
    """Build an English semantic prompt aligned with exp/build_v82_embeddings.py."""
    cid = card["cardId"]
    name = clean_card_text(card.get("name_en") or card.get("name_zh") or "") or cid
    text = clean_card_text(card.get("text_en") or card.get("text_zh") or "")
    ctype = card.get("cardType", "")

    if ctype == "ENCHANTMENT":
        parts = [name, "Enchantment"]
        if text:
            parts.append(f"Effect: {text}")
        if catalog is not None:
            stem = re.sub(r"e[0-9a-zA-Z]*$", "", cid)
            if stem != cid:
                for candidate in (stem, re.sub(r"[0-9]+$", "", stem)):
                    parent = catalog.get(candidate)
                    if parent is None:
                        continue
                    parent_text = clean_card_text(parent.get("text_en") or parent.get("text_zh") or "")
                    if parent_text:
                        parent_name = clean_card_text(parent.get("name_en") or parent.get("name_zh") or "") or candidate
                        parts.append(f"Source ({parent_name}): {parent_text}")
                        break
        return " | ".join(parts)

    parts = [name, ctype or "CARD"]
    card_class = card.get("cardClass", "")
    if card_class and card_class not in ("INVALID", "NONE"):
        parts.append(card_class)
    if ctype in COST_TYPES:
        parts.append(f"Cost {card.get('cost', 0)}")
    if ctype == "MINION":
        parts.append(f"{card.get('attack', 0)}/{card.get('health', 0)}")
    elif ctype == "WEAPON":
        parts.append(f"{card.get('attack', 0)}/{card.get('durability', 0)} weapon")
    elif ctype == "LOCATION":
        parts.append(f"Durability {card.get('durability', 0)}")
    elif ctype == "HERO" and card.get("armor", 0):
        parts.append(f"Armor +{card.get('armor', 0)}")
    races = card.get("races") or ([card["race"]] if card.get("race") else [])
    if races:
        parts.append(f"Tribe: {', '.join(races)}")
    if card.get("spellSchool"):
        parts.append(f"School: {card['spellSchool']}")
    if card.get("mechanics"):
        parts.append(f"Keywords: {', '.join(card['mechanics'])}")
    if text:
        parts.append(text)
    return " | ".join(parts)


def collect_target_prompts(
    catalog: HsdataCatalog,
    base_embeddings: dict[str, list[float]],
    *,
    scope: str = "all_wild",
    cards: Iterable[str] | None = None,
    deck_code: str | None = None,
    include_wild_globals: bool = True,
    include_synthetic_enchants: bool = True,
) -> dict[str, str]:
    """Collect prompts only for target cards/tokens missing from base_embeddings."""
    targets: dict[str, str] = {}

    if scope == "cards":
        if not cards:
            raise ValueError("--scope cards requires --cards")
        candidate_ids = [c.strip() for c in cards if c.strip()]
    elif scope == "deck":
        if not deck_code and not cards:
            raise ValueError("--scope deck requires --deck-code or --cards")
        candidate_ids, decoded = catalog.resolve_deck_cards(cards=cards, deck_code=deck_code)
        if decoded and decoded.get("hero_dbf"):
            hero = catalog.get_by_dbf(decoded["hero_dbf"])
            if hero and hero["cardId"] not in candidate_ids:
                candidate_ids.append(hero["cardId"])
    elif scope == "all_wild":
        selected: dict[str, dict[str, Any]] = {}
        queue_dbf: list[int] = []
        for card in catalog.collectible_wild_cards():
            cid = card["cardId"]
            selected[cid] = card
            queue_dbf.extend(card.get("relatedDbfIds", []))
        visited: set[int] = set()
        for _ in range(2):
            next_q: list[int] = []
            for dbf in queue_dbf:
                if dbf in visited:
                    continue
                visited.add(dbf)
                rel = catalog.get_by_dbf(dbf)
                if rel is not None and rel.get("cardType") in OVERLAY_TARGET_TYPES:
                    selected.setdefault(rel["cardId"], rel)
                    next_q.extend(rel.get("relatedDbfIds", []))
            queue_dbf = next_q
        candidate_ids = sorted(selected)
    else:
        raise ValueError(f"Unsupported --scope: {scope}")

    for cid in candidate_ids:
        if cid in base_embeddings:
            continue
        if cid in WILD_GLOBAL_PROMPTS:
            targets[cid] = WILD_GLOBAL_PROMPTS[cid]
            continue
        if cid in WILD_SYNTHETIC_ENCHANT_PROMPTS:
            targets[cid] = WILD_SYNTHETIC_ENCHANT_PROMPTS[cid]
            continue
        card = catalog.get(cid)
        if card is None:
            raise KeyError(f"CardID not found in hsdata catalog: {cid}")
        targets[cid] = build_card_semantic_prompt(card, catalog)

    if include_wild_globals:
        for tok_id, tok_prompt in WILD_GLOBAL_PROMPTS.items():
            if tok_id not in base_embeddings and tok_id not in targets:
                targets[tok_id] = tok_prompt

    if include_synthetic_enchants:
        for ench_id, ench_prompt in WILD_SYNTHETIC_ENCHANT_PROMPTS.items():
            if ench_id not in base_embeddings and ench_id not in targets:
                targets[ench_id] = ench_prompt

    return targets


def estimate_prompt_tokens(prompts: dict[str, str]) -> int:
    total = 0
    for text in prompts.values():
        total += max(1, math.ceil(len(text) / 3.5))
    return total


def _hash_ngram_features(texts: list[str], dim: int = 1024) -> np.ndarray:
    """Deterministic TF-IDF signed feature hashing over character & word n-grams (NumPy-only)."""
    mat = np.zeros((len(texts), dim), dtype=np.float32)
    df = np.zeros(dim, dtype=np.float32)

    for row_idx, text in enumerate(texts):
        normed = f" {text.lower()} "
        tokens = re.findall(r"[a-z0-9_/+]+|[\u4e00-\u9fff]", normed)
        grams: list[str] = list(tokens)
        grams.extend(f"{tokens[i]}_{tokens[i + 1]}" for i in range(len(tokens) - 1))
        for n in (3, 4):
            if len(normed) >= n:
                grams.extend(normed[i : i + n] for i in range(len(normed) - n + 1))

        seen_cols: set[int] = set()
        for gram in grams:
            digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
            val = int.from_bytes(digest, "little")
            col = val % dim
            sign = 1.0 if ((val >> 63) & 1) == 0 else -1.0
            mat[row_idx, col] += sign
            seen_cols.add(col)
        for col in seen_cols:
            df[col] += 1.0

    idf = np.log((1.0 + len(texts)) / (1.0 + df)) + 1.0
    mat *= idf[None, :]
    norms = np.linalg.norm(mat, axis=1, keepdims=True)
    norms = np.where(norms > 1e-8, norms, 1.0)
    mat /= norms
    return mat


def compute_offline_fallback_embeddings(
    base_embeddings: dict[str, list[float]],
    target_prompts: dict[str, str],
    catalog: HsdataCatalog | None = None,
    *,
    dimensions: int = 256,
    top_k: int = 16,
    ridge_lambda: float = 10.0,
) -> dict[str, list[float]]:
    """Zero-cost offline semantic projection aligned to existing card_text_emb_256 unit sphere."""
    if not target_prompts:
        return {}

    base_ids: list[str] = []
    base_texts: list[str] = []
    base_vecs: list[list[float]] = []

    for cid in sorted(base_embeddings):
        vec = base_embeddings[cid]
        if len(vec) != dimensions:
            continue
        prompt = ""
        if cid in WILD_GLOBAL_PROMPTS:
            prompt = WILD_GLOBAL_PROMPTS[cid]
        elif cid in WILD_SYNTHETIC_ENCHANT_PROMPTS:
            prompt = WILD_SYNTHETIC_ENCHANT_PROMPTS[cid]
        elif catalog is not None:
            card = catalog.get(cid)
            if card is not None:
                prompt = build_card_semantic_prompt(card, catalog)
        if not prompt:
            prompt = cid
        base_ids.append(cid)
        base_texts.append(prompt)
        base_vecs.append(vec)

    if not base_vecs:
        # Purely deterministic orthogonal fallback if base_embeddings is empty (e.g., synthetic unit test)
        out: dict[str, list[float]] = {}
        for cid, prompt in target_prompts.items():
            seed = int.from_bytes(hashlib.sha256(f"{cid}:{prompt}".encode("utf-8")).digest()[:8], "little")
            rng = np.random.default_rng(seed)
            out[cid] = rounded_unit_vector(rng.standard_normal(dimensions))
        return out

    target_ids = sorted(target_prompts)
    target_texts = [target_prompts[cid] for cid in target_ids]
    all_feats = _hash_ngram_features(base_texts + target_texts, dim=1024)
    x_base = all_feats[: len(base_texts)]
    x_target = all_feats[len(base_texts) :]
    emb_base = np.asarray(base_vecs, dtype=np.float32)

    # 1. Ridge projection X_base -> Emb_base (regularized linear alignment into the 256-d sphere)
    xtx = x_base.T @ x_base
    xtx[np.diag_indices_from(xtx)] += ridge_lambda
    ridge_w = np.linalg.solve(xtx.astype(np.float64), (x_base.T @ emb_base).astype(np.float64)).astype(np.float32)
    ridge_preds = x_target @ ridge_w

    # 2. Top-K nearest base card weighted blend in TF-IDF cosine space
    k = min(top_k, len(base_texts))
    out_embs: dict[str, list[float]] = {}
    batch_size = 256
    for start in range(0, len(target_ids), batch_size):
        end = min(start + batch_size, len(target_ids))
        sims = x_target[start:end] @ x_base.T  # (B, N_base)
        top_idx = np.argpartition(-sims, kth=k - 1, axis=1)[:, :k]
        row_idx = np.arange(end - start)[:, None]
        top_sims = np.clip(sims[row_idx, top_idx], 0.0, None)
        weights = top_sims ** 2
        w_sum = weights.sum(axis=1, keepdims=True)
        knn_preds = np.einsum("bk,bkd->bd", weights, emb_base[top_idx])

        for i, cid in enumerate(target_ids[start:end]):
            v_ridge = ridge_preds[start + i]
            r_norm = float(np.linalg.norm(v_ridge))
            v_ridge_u = v_ridge / r_norm if r_norm > 1e-8 else np.zeros(dimensions, dtype=np.float32)

            if float(w_sum[i, 0]) > 1e-8:
                v_knn = knn_preds[i] / float(w_sum[i, 0])
                k_norm = float(np.linalg.norm(v_knn))
                v_knn_u = v_knn / k_norm if k_norm > 1e-8 else v_ridge_u
                blended = 0.75 * v_knn_u + 0.25 * v_ridge_u
            else:
                blended = v_ridge_u

            if float(np.linalg.norm(blended)) <= 1e-8:
                seed = int.from_bytes(hashlib.sha256(cid.encode("utf-8")).digest()[:8], "little")
                blended = np.random.default_rng(seed).standard_normal(dimensions)

            out_embs[cid] = rounded_unit_vector(blended)

    return out_embs


def _load_embed_cache(cache_path: Path, model: str, dimensions: int) -> dict[str, dict[str, Any]]:
    if not cache_path.is_file():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        entries = data.get("entries", {})
        if not isinstance(entries, dict):
            return {}
        valid: dict[str, dict[str, Any]] = {}
        for cid, rec in entries.items():
            if (
                isinstance(rec, dict)
                and rec.get("model") == model
                and rec.get("dim") == dimensions
                and isinstance(rec.get("text"), str)
                and isinstance(rec.get("embedding"), list)
                and len(rec["embedding"]) == dimensions
            ):
                valid[cid] = rec
        return valid
    except (OSError, ValueError, TypeError):
        return {}


def _save_embed_cache(cache_path: Path, entries: dict[str, dict[str, Any]]) -> None:
    _write_json_atomic(cache_path, {"schemaVersion": 1, "entries": entries})


def _load_anchor_cache(cache_path: Path, model: str, dimensions: int) -> dict[str, list[float]]:
    if not cache_path.is_file():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {}
    if not isinstance(data, dict):
        return {}
    if isinstance(data.get("entries"), dict):
        entries = _load_embed_cache(cache_path, model, dimensions)
        return {cid: list(rec["embedding"]) for cid, rec in entries.items()}
    valid: dict[str, list[float]] = {}
    for cid, vec in data.items():
        if (
            isinstance(cid, str)
            and isinstance(vec, list)
            and len(vec) == dimensions
            and all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in vec)
        ):
            valid[cid] = [float(v) for v in vec]
    return valid


def align_embeddings_to_base_space(
    base_embeddings: dict[str, list[float]],
    raw_new_embeddings: dict[str, list[float]],
    anchor_raw_embeddings: dict[str, list[float]],
    lam_grid: Iterable[float] = DEFAULT_ALIGN_LAM_GRID,
    *,
    val_fraction: float = 0.1,
    seed: int = 42,
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    """Project raw embeddings from another model space into base_embeddings via Ridge on shared anchors."""
    lam_values = [float(lam) for lam in lam_grid]
    if not lam_values:
        raise ValueError("lam_grid must contain at least one regularization value")
    if any(not math.isfinite(lam) or lam < 0.0 for lam in lam_values):
        raise ValueError("lam_grid values must be finite and non-negative")

    anchor_keys = sorted(set(anchor_raw_embeddings) & set(base_embeddings))
    if len(anchor_keys) < 2:
        raise ValueError(
            f"Need at least 2 overlapping anchor embeddings to align spaces, got {len(anchor_keys)}"
        )

    x_all = np.asarray([anchor_raw_embeddings[k] for k in anchor_keys], dtype=np.float64)
    y_all = np.asarray([base_embeddings[k] for k in anchor_keys], dtype=np.float64)
    if x_all.ndim != 2 or y_all.ndim != 2 or x_all.shape[0] != y_all.shape[0]:
        raise ValueError("Anchor and base embedding matrices must be 2D with matching row counts")
    if not np.all(np.isfinite(x_all)) or not np.all(np.isfinite(y_all)):
        raise ValueError("Anchor or base embeddings contain non-finite values")

    n_anchors, d_raw = x_all.shape
    n_val = max(1, min(n_anchors - 1, int(round(n_anchors * val_fraction))))
    perm = np.random.default_rng(seed).permutation(n_anchors)
    val_idx = perm[:n_val]
    train_idx = perm[n_val:]

    x_train, y_train = x_all[train_idx], y_all[train_idx]
    x_val, y_val = x_all[val_idx], y_all[val_idx]
    y_val_norms = np.linalg.norm(y_val, axis=1, keepdims=True)
    y_val_unit = y_val / np.where(y_val_norms > 1e-8, y_val_norms, 1.0)

    xtx_train = x_train.T @ x_train
    xty_train = x_train.T @ y_train
    eye_raw = np.eye(d_raw, dtype=np.float64)

    lam_scores: dict[str, float] = {}
    best_lam = lam_values[0]
    best_val_cos = -math.inf
    for lam in lam_values:
        w = np.linalg.solve(xtx_train + lam * eye_raw, xty_train)
        pred = x_val @ w
        pred_norms = np.linalg.norm(pred, axis=1, keepdims=True)
        pred_unit = pred / np.where(pred_norms > 1e-8, pred_norms, 1.0)
        val_cos = float(np.mean(np.sum(pred_unit * y_val_unit, axis=1)))
        lam_scores[str(lam)] = round(val_cos, 6)
        if val_cos > best_val_cos:
            best_val_cos = val_cos
            best_lam = lam

    w_full = np.linalg.solve(x_all.T @ x_all + best_lam * eye_raw, x_all.T @ y_all)

    aligned: dict[str, list[float]] = {}
    if raw_new_embeddings:
        new_keys = sorted(raw_new_embeddings)
        x_new = np.asarray([raw_new_embeddings[k] for k in new_keys], dtype=np.float64)
        if x_new.ndim != 2 or x_new.shape[1] != d_raw:
            raise ValueError(
                f"raw_new_embeddings dim ({x_new.shape[1] if x_new.ndim == 2 else 'invalid'}) != anchor dim ({d_raw})"
            )
        projected = x_new @ w_full
        for cid, vec in zip(new_keys, projected):
            aligned[cid] = rounded_unit_vector(vec)

    stats: dict[str, Any] = {
        "anchor_count": n_anchors,
        "train_count": int(train_idx.size),
        "val_count": int(val_idx.size),
        "best_lam": best_lam,
        "val_cosine": round(best_val_cos, 4),
        "lam_scores": lam_scores,
    }
    return aligned, stats


def _select_anchor_prompts(
    catalog: HsdataCatalog,
    base_embeddings: dict[str, list[float]],
    anchor_count: int = 1000,
    seed: int = 42,
) -> dict[str, str]:
    """Select deterministic anchor prompts from base_embeddings for cross-space alignment."""
    candidates = sorted(base_embeddings)
    if len(candidates) > anchor_count:
        idx = np.random.default_rng(seed).choice(len(candidates), size=anchor_count, replace=False)
        chosen = [candidates[int(i)] for i in sorted(idx)]
    else:
        chosen = candidates

    prompts: dict[str, str] = {}
    for cid in chosen:
        if cid in WILD_GLOBAL_PROMPTS:
            prompts[cid] = WILD_GLOBAL_PROMPTS[cid]
        elif cid in WILD_SYNTHETIC_ENCHANT_PROMPTS:
            prompts[cid] = WILD_SYNTHETIC_ENCHANT_PROMPTS[cid]
        else:
            card = catalog.get(cid)
            prompts[cid] = build_card_semantic_prompt(card, catalog) if card is not None else cid
    return prompts


def _resolve_embed_credentials(
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    env_path: str | Path | None = None,
) -> tuple[str, str, str]:
    load_dotenv(env_path)
    resolved_url = (
        (base_url if base_url is not None else "")
        or os.environ.get("HEARTHPILOT_EMBED_BASE_URL", "")
        or os.environ.get("HEARTHPILOT_LLM_BASE_URL", "")
        or os.environ.get("OPENAI_BASE_URL", "")
    ).strip().rstrip("/")
    resolved_key = (
        (api_key if api_key is not None else "")
        or os.environ.get("HEARTHPILOT_EMBED_API_KEY", "")
        or os.environ.get("HEARTHPILOT_LLM_API_KEY", "")
        or os.environ.get("OPENAI_API_KEY", "")
    ).strip()
    resolved_model = (
        (model if model is not None else "")
        or os.environ.get("HEARTHPILOT_EMBED_MODEL", "")
        or "text-embedding-3-small"
    ).strip()
    return resolved_url, resolved_key, resolved_model


def fetch_cloud_embeddings(
    prompts: dict[str, str],
    *,
    cache_path: Path = DEFAULT_EMBED_CACHE,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    dimensions: int = 256,
    batch_size: int = 64,
    max_tokens: int = 0,
    max_usd: float = 0.0,
    usd_per_1m: float = DEFAULT_EMBED_USD_PER_1M,
    timeout_sec: float = 30.0,
    dry_run: bool = False,
    transport: httpx.BaseTransport | None = None,
) -> tuple[dict[str, list[float]], dict[str, Any]]:
    """Incrementally embed missing cards via OpenAI-compatible /embeddings with budget & resume cache."""
    resolved_url, resolved_key, resolved_model = _resolve_embed_credentials(
        base_url=base_url, api_key=api_key, model=model
    )
    cache_entries = _load_embed_cache(cache_path, resolved_model, dimensions)

    results: dict[str, list[float]] = {}
    pending: list[str] = []
    for cid in sorted(prompts):
        rec = cache_entries.get(cid)
        if rec is not None and rec.get("text") == prompts[cid]:
            results[cid] = rounded_unit_vector(rec["embedding"])
        else:
            pending.append(cid)

    pending_prompts = {cid: prompts[cid] for cid in pending}
    est_tokens = estimate_prompt_tokens(pending_prompts)
    est_usd = est_tokens * usd_per_1m / 1_000_000.0
    stats: dict[str, Any] = {
        "model": resolved_model,
        "dimensions": dimensions,
        "cached_hits": len(results),
        "pending_count": len(pending),
        "estimated_tokens": est_tokens,
        "estimated_usd": round(est_usd, 6),
        "actual_tokens": 0,
        "actual_usd": 0.0,
        "dry_run": dry_run,
    }

    if dry_run or not pending:
        return results, stats

    if max_tokens > 0 and est_tokens > max_tokens:
        raise EmbeddingBudgetError(
            f"Estimated embedding tokens ({est_tokens:,}) exceed --max-tokens ({max_tokens:,})"
        )
    if max_usd > 0.0 and est_usd > max_usd + 1e-12:
        raise EmbeddingBudgetError(
            f"Estimated embedding cost (${est_usd:.6f}) exceeds --max-usd (${max_usd:.6f})"
        )

    if not resolved_url:
        raise ValueError("Cloud embedding requires HEARTHPILOT_EMBED_BASE_URL or HEARTHPILOT_LLM_BASE_URL")
    if not resolved_key or resolved_key.startswith("sk-your-"):
        raise ValueError("Cloud embedding requires a valid HEARTHPILOT_EMBED_API_KEY or HEARTHPILOT_LLM_API_KEY")

    endpoint = f"{resolved_url}/embeddings"
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {resolved_key}"}
    client_kwargs: dict[str, Any] = {"timeout": httpx.Timeout(timeout_sec)}
    if transport is not None:
        client_kwargs["transport"] = transport

    spent_tokens = 0
    spent_usd = 0.0
    with httpx.Client(**client_kwargs) as client:
        for i in range(0, len(pending), batch_size):
            batch = pending[i : i + batch_size]
            batch_est_tokens = sum(max(1, math.ceil(len(prompts[cid]) / 3.5)) for cid in batch)
            batch_est_usd = batch_est_tokens * usd_per_1m / 1_000_000.0
            if max_tokens > 0 and spent_tokens + batch_est_tokens > max_tokens:
                raise EmbeddingBudgetError(
                    f"Embedding token budget reached ({spent_tokens:,}/{max_tokens:,}); progress saved to {cache_path}"
                )
            if max_usd > 0.0 and spent_usd + batch_est_usd > max_usd + 1e-12:
                raise EmbeddingBudgetError(
                    f"Embedding USD budget reached (${spent_usd:.6f}/${max_usd:.6f}); progress saved to {cache_path}"
                )

            payload = {
                "model": resolved_model,
                "input": [prompts[cid] for cid in batch],
                "dimensions": dimensions,
            }
            resp = client.post(endpoint, json=payload, headers=headers)
            if resp.status_code >= 400:
                msg = redact_secrets(resp.text[:300], [resolved_key])
                raise RuntimeError(f"Embedding HTTP {resp.status_code}: {msg}")

            body = resp.json()
            data = sorted(body["data"], key=lambda item: item["index"])
            if len(data) != len(batch):
                raise ValueError(f"Expected {len(batch)} embeddings, got {len(data)}")

            usage = body.get("usage") if isinstance(body, dict) else None
            raw_tokens = (
                (usage.get("prompt_tokens") or usage.get("total_tokens") or batch_est_tokens)
                if isinstance(usage, dict)
                else batch_est_tokens
            )
            if isinstance(raw_tokens, bool):
                batch_tokens = batch_est_tokens
            else:
                try:
                    batch_tokens = max(0, int(raw_tokens))
                except (ValueError, TypeError, OverflowError):
                    batch_tokens = batch_est_tokens
            spent_tokens += batch_tokens
            spent_usd += batch_tokens * usd_per_1m / 1_000_000.0

            for cid, item in zip(batch, data):
                unit = rounded_unit_vector(item["embedding"])
                results[cid] = unit
                cache_entries[cid] = {
                    "model": resolved_model,
                    "dim": dimensions,
                    "text": prompts[cid],
                    "embedding": unit,
                }
            _save_embed_cache(cache_path, cache_entries)

    stats["actual_tokens"] = spent_tokens
    stats["actual_usd"] = round(spent_usd, 6)
    return results, stats


def generate_wild_embeddings(
    *,
    base_embeddings_path: Path = DEFAULT_BASE_EMBEDDINGS,
    out_path: Path = DEFAULT_WILD_EMBEDDINGS_OUT,
    cache_path: Path = DEFAULT_EMBED_CACHE,
    anchor_cache_path: Path = DEFAULT_ANCHOR_CACHE,
    hsdata_dir: Path | None = None,
    hsdata_cache_path: Path | None = None,
    scope: str = "all_wild",
    cards: Iterable[str] | None = None,
    deck_code: str | None = None,
    offline_fallback: bool = False,
    base_url: str | None = None,
    api_key: str | None = None,
    model: str | None = None,
    dimensions: int = 256,
    batch_size: int = 64,
    max_tokens: int = 0,
    max_usd: float = 0.0,
    usd_per_1m: float = DEFAULT_EMBED_USD_PER_1M,
    dry_run: bool = False,
    include_wild_globals: bool = True,
    include_synthetic_enchants: bool = True,
    align_anchors: bool | None = None,
    anchor_count: int = 1000,
    lam_grid: Iterable[float] = DEFAULT_ALIGN_LAM_GRID,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """Generate incremental Wild embeddings preserving base card_text_emb_256 prefix at zero cost."""
    base_data = json.loads(Path(base_embeddings_path).read_text(encoding="utf-8"))
    base_embeddings: dict[str, list[float]] = dict(base_data["embeddings"])
    base_dim = int(base_data.get("dim", dimensions))
    if base_dim != dimensions:
        raise ValueError(f"Base embeddings dim ({base_dim}) != requested dimensions ({dimensions})")

    catalog = HsdataCatalog(hsdata_dir=hsdata_dir, cache_path=hsdata_cache_path)
    target_prompts = collect_target_prompts(
        catalog,
        base_embeddings,
        scope=scope,
        cards=cards,
        deck_code=deck_code,
        include_wild_globals=include_wild_globals,
        include_synthetic_enchants=include_synthetic_enchants,
    )

    if offline_fallback:
        est_tokens = estimate_prompt_tokens(target_prompts)
        stats: dict[str, Any] = {
            "mode": "offline-fallback",
            "model": f"{base_data.get('model', 'text-embedding-v4')}+offline-tfidf-ridge",
            "dimensions": dimensions,
            "base_count": len(base_embeddings),
            "new_count": len(target_prompts),
            "estimated_tokens": est_tokens,
            "estimated_usd": 0.0,
            "actual_usd": 0.0,
            "dry_run": dry_run,
        }
        if dry_run:
            return stats
        new_embs = compute_offline_fallback_embeddings(
            base_embeddings, target_prompts, catalog=catalog, dimensions=dimensions
        )
        merged = dict(base_embeddings)
        merged.update(new_embs)
        out_payload = {
            "model": stats["model"],
            "dim": dimensions,
            "count": len(merged),
            "embeddings": merged,
        }
        _write_json_atomic(Path(out_path), out_payload)
        stats["total_count"] = len(merged)
        stats["out_path"] = str(out_path)
        return stats

    resolved_url, resolved_key, resolved_model = _resolve_embed_credentials(
        base_url=base_url, api_key=api_key, model=model
    )
    anchor_cache_file = Path(anchor_cache_path)
    cached_anchors = _load_anchor_cache(anchor_cache_file, resolved_model, dimensions)
    overlapping_anchors = {cid: cached_anchors[cid] for cid in cached_anchors if cid in base_embeddings}
    base_model = str(base_data.get("model", "")).strip()
    model_space_differs = bool(base_model) and base_model != resolved_model
    if align_anchors is None:
        should_align = model_space_differs and len(overlapping_anchors) >= 2
    else:
        should_align = bool(align_anchors)

    new_embs, cloud_stats = fetch_cloud_embeddings(
        target_prompts,
        cache_path=cache_path,
        base_url=resolved_url,
        api_key=resolved_key,
        model=resolved_model,
        dimensions=dimensions,
        batch_size=batch_size,
        max_tokens=max_tokens,
        max_usd=max_usd,
        usd_per_1m=usd_per_1m,
        dry_run=dry_run,
        transport=transport,
    )
    cloud_stats["mode"] = "cloud"
    cloud_stats["base_count"] = len(base_embeddings)
    cloud_stats["new_count"] = len(target_prompts)
    cloud_stats["align_anchors_enabled"] = should_align
    cloud_stats["anchor_cached_hits"] = len(overlapping_anchors)

    if dry_run:
        return cloud_stats

    align_stats: dict[str, Any] | None = None
    if should_align and new_embs:
        anchor_raw = overlapping_anchors
        if len(anchor_raw) < 2:
            anchor_prompts = _select_anchor_prompts(catalog, base_embeddings, anchor_count=anchor_count)
            anchor_raw, anchor_fetch_stats = fetch_cloud_embeddings(
                anchor_prompts,
                cache_path=anchor_cache_file,
                base_url=resolved_url,
                api_key=resolved_key,
                model=resolved_model,
                dimensions=dimensions,
                batch_size=batch_size,
                max_tokens=max_tokens,
                max_usd=max_usd,
                usd_per_1m=usd_per_1m,
                dry_run=False,
                transport=transport,
            )
            cloud_stats["anchor_fetched"] = anchor_fetch_stats["pending_count"]
        new_embs, align_stats = align_embeddings_to_base_space(
            base_embeddings, new_embs, anchor_raw, lam_grid=lam_grid
        )

    merged = dict(base_embeddings)
    merged.update(new_embs)
    out_payload: dict[str, Any] = {
        "model": f"{base_data.get('model', 'base')}+{cloud_stats['model']}",
        "dim": dimensions,
        "count": len(merged),
        "embeddings": merged,
    }
    if align_stats is not None:
        out_payload["aligned_to_base_space"] = True
        out_payload["alignment_val_cosine"] = align_stats["val_cosine"]
        out_payload["alignment_best_lambda"] = align_stats["best_lam"]
        cloud_stats["aligned_to_base_space"] = True
        cloud_stats["alignment"] = align_stats
    else:
        cloud_stats["aligned_to_base_space"] = False

    _write_json_atomic(Path(out_path), out_payload)
    cloud_stats["total_count"] = len(merged)
    cloud_stats["out_path"] = str(out_path)
    return cloud_stats


def expand_checkpoint_stage0(
    *,
    init_ckpt: Path = DEFAULT_INIT_CKPT,
    embeddings_path: Path = DEFAULT_WILD_EMBEDDINGS_OUT,
    out_ckpt: Path = DEFAULT_STAGE0_CKPT,
    include_wild_globals: bool = True,
    include_synthetic_enchants: bool = True,
) -> dict[str, Any]:
    """Expand an existing AutoStoneNet checkpoint to Stage 0 Wild vocabulary via train_autostone."""
    trainer = _import_trainer()
    model, old_vocab = trainer.load_checkpoint(Path(init_ckpt), torch.device("cpu"))
    old_vocab_copy = dict(old_vocab)

    emb_data = json.loads(Path(embeddings_path).read_text(encoding="utf-8"))
    extra_embs: dict[str, list[float]] = dict(emb_data["embeddings"])
    dim = int(emb_data.get("dim", model.config.sem_dim))
    if dim != model.config.sem_dim:
        raise ValueError(f"Embedding dim ({dim}) != checkpoint sem_dim ({model.config.sem_dim})")

    extra_prompt_groups: list[dict[str, str]] = []
    if include_wild_globals:
        extra_prompt_groups.append(WILD_GLOBAL_PROMPTS)
    if include_synthetic_enchants:
        extra_prompt_groups.append(WILD_SYNTHETIC_ENCHANT_PROMPTS)

    missing_tokens: dict[str, str] = {}
    for group in extra_prompt_groups:
        for tok, prompt in group.items():
            if tok not in old_vocab_copy and tok not in extra_embs:
                missing_tokens[tok] = prompt
    if missing_tokens:
        extra_embs.update(
            compute_offline_fallback_embeddings(extra_embs, missing_tokens, catalog=None, dimensions=dim)
        )

    expanded_model, expanded_vocab = trainer.expand_vocab_from_embeddings(model, old_vocab_copy, extra_embs)
    if expanded_vocab is old_vocab_copy:
        # Ensure caller still gets a saved Stage 0 copy if vocab already covered all keys
        expanded_model, expanded_vocab = trainer.expand_model_vocab(model, old_vocab_copy, extra_embs)

    # Verify prefix preservation and zero residual initialization for newly added tokens
    for card, idx in old_vocab_copy.items():
        if expanded_vocab.get(card) != idx:
            raise AssertionError(f"Prefix mismatch at {card}: {expanded_vocab.get(card)} != {idx}")

    added_tokens = sorted(expanded_vocab.keys() - old_vocab_copy.keys())
    if added_tokens and hasattr(expanded_model, "card_delta"):
        new_start = len(old_vocab_copy) + 1
        max_delta = float(expanded_model.card_delta.weight[new_start:].abs().max().item())
        if max_delta != 0.0:
            raise AssertionError(f"Expected zero card_delta for new wild tokens, got max {max_delta}")

    trainer.save_checkpoint(Path(out_ckpt), expanded_model, expanded_vocab)
    return {
        "init_ckpt": str(init_ckpt),
        "out_ckpt": str(out_ckpt),
        "old_vocab_size": len(old_vocab_copy),
        "new_vocab_size": len(expanded_vocab),
        "added_count": len(added_tokens),
        "wild_globals_present": [tok for tok in WILD_GLOBAL_PROMPTS if tok in expanded_vocab],
        "synthetic_enchants_present": [tok for tok in WILD_SYNTHETIC_ENCHANT_PROMPTS if tok in expanded_vocab],
    }


def _add_generate_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--base-embeddings", type=Path, default=DEFAULT_BASE_EMBEDDINGS)
    parser.add_argument("--out", type=Path, default=DEFAULT_WILD_EMBEDDINGS_OUT)
    parser.add_argument("--cache", type=Path, default=DEFAULT_EMBED_CACHE)
    parser.add_argument("--anchor-cache", type=Path, default=DEFAULT_ANCHOR_CACHE)
    parser.add_argument("--hsdata-dir", type=Path, default=None)
    parser.add_argument("--hsdata-cache", type=Path, default=None)
    parser.add_argument("--scope", choices=("cards", "deck", "all_wild"), default="all_wild")
    parser.add_argument("--cards", default="", help="Comma-separated CardIDs for --scope cards/deck.")
    parser.add_argument("--deck-code", default="", help="Deckstring or pasted deck text for --scope deck.")
    parser.add_argument("--offline-fallback", action="store_true", help="Zero-cost offline TF-IDF/ridge projection.")
    parser.add_argument("--dry-run", action="store_true", help="Print token/cost estimate without API calls.")
    parser.add_argument("--base-url", default=None)
    parser.add_argument("--api-key", default=None)
    parser.add_argument("--model", default=None)
    parser.add_argument("--dimensions", type=int, default=256)
    parser.add_argument("--batch-size", type=int, default=64)
    parser.add_argument("--max-tokens", type=int, default=0, help="Hard token cap (0 = unlimited).")
    parser.add_argument("--max-usd", type=float, default=0.0, help="Hard USD cap (0 = unlimited).")
    parser.add_argument("--usd-per-1m", type=float, default=DEFAULT_EMBED_USD_PER_1M)
    parser.add_argument("--no-wild-globals", action="store_true")
    parser.add_argument("--no-synthetic-enchants", action="store_true")
    parser.add_argument(
        "--align-anchors",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Ridge-align cloud embeddings into base space using cached anchors (auto-enabled when models differ).",
    )
    parser.add_argument("--anchor-count", type=int, default=1000)


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if args_list and args_list[0] == "expand-ckpt":
        p_exp = argparse.ArgumentParser(prog="wild_embeddings expand-ckpt")
        p_exp.add_argument("--init", type=Path, default=DEFAULT_INIT_CKPT)
        p_exp.add_argument("--embeddings", type=Path, default=DEFAULT_WILD_EMBEDDINGS_OUT)
        p_exp.add_argument("--out", type=Path, default=DEFAULT_STAGE0_CKPT)
        p_exp.add_argument("--no-wild-globals", action="store_true")
        p_exp.add_argument("--no-synthetic-enchants", action="store_true")
        parsed = p_exp.parse_args(args_list[1:])
        info = expand_checkpoint_stage0(
            init_ckpt=parsed.init,
            embeddings_path=parsed.embeddings,
            out_ckpt=parsed.out,
            include_wild_globals=not parsed.no_wild_globals,
            include_synthetic_enchants=not parsed.no_synthetic_enchants,
        )
        print(
            f"Stage 0 checkpoint saved: {info['out_ckpt']} "
            f"(vocab {info['old_vocab_size']:,} -> {info['new_vocab_size']:,}, +{info['added_count']:,}; "
            f"wild globals={len(info['wild_globals_present'])}/{len(WILD_GLOBAL_PROMPTS)}, "
            f"synthetic enchants={len(info['synthetic_enchants_present'])}/{len(WILD_SYNTHETIC_ENCHANT_PROMPTS)})"
        )
        return 0

    if args_list and args_list[0] in ("generate", "build"):
        args_list = args_list[1:]

    p_gen = argparse.ArgumentParser(description="Incremental Wild embedding builder.")
    _add_generate_args(p_gen)
    parsed = p_gen.parse_args(args_list)
    card_list = [c.strip() for c in parsed.cards.split(",") if c.strip()] if parsed.cards else None
    stats = generate_wild_embeddings(
        base_embeddings_path=parsed.base_embeddings,
        out_path=parsed.out,
        cache_path=parsed.cache,
        anchor_cache_path=parsed.anchor_cache,
        hsdata_dir=parsed.hsdata_dir,
        hsdata_cache_path=parsed.hsdata_cache,
        scope=parsed.scope,
        cards=card_list,
        deck_code=parsed.deck_code or None,
        offline_fallback=parsed.offline_fallback,
        base_url=parsed.base_url,
        api_key=parsed.api_key,
        model=parsed.model,
        dimensions=parsed.dimensions,
        batch_size=parsed.batch_size,
        max_tokens=parsed.max_tokens,
        max_usd=parsed.max_usd,
        usd_per_1m=parsed.usd_per_1m,
        dry_run=parsed.dry_run,
        include_wild_globals=not parsed.no_wild_globals,
        include_synthetic_enchants=not parsed.no_synthetic_enchants,
        align_anchors=parsed.align_anchors,
        anchor_count=parsed.anchor_count,
    )
    print(json.dumps(stats, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(errors="backslashreplace")
    raise SystemExit(main())
