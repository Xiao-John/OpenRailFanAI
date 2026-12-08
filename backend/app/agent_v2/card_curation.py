"""AI-controlled card presentation curation.

Allows the model to decide WHICH cards (and how many items inside list-like cards
such as ``photo_spots``) are surfaced to the user, instead of blindly dumping every
raw tool result onto the screen.

Two layers work together with zero extra LLM round-trips:
  1. Explicit control directive: the model may append a hidden HTML comment
     ``<!--cards:{"show":["tc_1:0"],"spots":["spot_id_or_name"],"max":3}-->``
     (or ``<!--cards:{"show":[]}-->`` to suppress cards). The tag is stripped
     cleanly before the prose answer is shown to the user.
  2. Automatic prose alignment fallback: if a model omits the directive on a
     ``photo_spots`` card, we match the spots actually mentioned in the model's
     prose answer (preserving order), or otherwise cap to the tool's ``requested_limit``.
"""
from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Any

_DIRECTIVE_RE = re.compile(r"\s*<!--\s*cards\s*:\s*(\{.*?\})\s*-->\s*", re.S | re.I)


def summarize_cards_for_observation(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compact summary injected into tool observations so the model knows card/spot IDs."""
    summary: list[dict[str, Any]] = []
    for card in cards:
        item: dict[str, Any] = {
            "card_id": card.get("card_id"),
            "kind": card.get("kind"),
        }
        if card.get("kind") == "photo_spots":
            item["spots"] = [
                {"spot_id": sp.get("spot_id"), "name": sp.get("name")}
                for sp in (card.get("clean_spots") or [])
                if isinstance(sp, dict)
            ]
        elif card.get("train_code"):
            item["train_code"] = card.get("train_code")
        summary.append(item)
    return summary


def parse_directive(answer: str) -> tuple[str, dict[str, Any] | None]:
    """Strip any ``<!--cards:{...}-->`` tag from ``answer`` and return parsed dict."""
    if not answer:
        return answer, None
    directive: dict[str, Any] | None = None
    matches = list(_DIRECTIVE_RE.finditer(answer))
    if not matches:
        return answer, None
    # Use the last valid JSON directive if the model emitted more than one.
    for match in reversed(matches):
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                directive = parsed
                break
        except ValueError:
            continue
    cleaned = _DIRECTIVE_RE.sub("", answer).strip()
    return cleaned, directive


def _spot_name_variants(name: str) -> list[str]:
    base = (name or "").strip()
    if not base:
        return []
    variants = [base]
    # Also match without trailing parenthetical qualifier, e.g. "北京西站天桥（南侧）" -> "北京西站天桥"
    stripped = re.sub(r"[（(][^）)]*[）)]\s*$", "", base).strip()
    if stripped and len(stripped) >= 2 and stripped not in variants:
        variants.append(stripped)
    return variants


def _filter_photo_spots_by_refs(card: dict[str, Any], refs: list[str]) -> dict[str, Any]:
    out = deepcopy(card)
    clean_spots = [sp for sp in (out.get("clean_spots") or []) if isinstance(sp, dict)]
    if not clean_spots:
        return out
    selected: list[dict[str, Any]] = []
    used_indices: set[int] = set()
    for raw_ref in refs:
        ref = str(raw_ref or "").strip()
        if not ref:
            continue
        ref_low = ref.lower()
        for idx, sp in enumerate(clean_spots):
            if idx in used_indices:
                continue
            sid = str(sp.get("spot_id") or "").strip().lower()
            name = str(sp.get("name") or "").strip().lower()
            if (sid and ref_low == sid) or (name and (ref_low == name or ref_low in name or name in ref_low)):
                selected.append(sp)
                used_indices.add(idx)
                break
    out["clean_spots"] = selected
    if selected:
        kept_urls = {str(sp.get("url") or "").strip() for sp in selected if sp.get("url")}
        out["documents"] = [
            doc for doc in (out.get("documents") or [])
            if isinstance(doc, dict) and str(doc.get("url") or "").strip() in kept_urls
        ]
    return out


def _align_photo_spots_to_prose(card: dict[str, Any], answer: str) -> dict[str, Any]:
    out = deepcopy(card)
    clean_spots = [sp for sp in (out.get("clean_spots") or []) if isinstance(sp, dict)]
    if not clean_spots:
        return out
    matched: list[tuple[int, int, dict[str, Any]]] = []
    answer_low = (answer or "").lower()
    for idx, sp in enumerate(clean_spots):
        pos = -1
        sid = str(sp.get("spot_id") or "").strip()
        if sid and sid.lower() in answer_low:
            pos = answer_low.find(sid.lower())
        if pos < 0:
            for variant in _spot_name_variants(str(sp.get("name") or "")):
                p = answer_low.find(variant.lower())
                if p >= 0:
                    pos = p
                    break
        if pos >= 0:
            matched.append((pos, idx, sp))
    if matched:
        matched.sort(key=lambda item: (item[0], item[1]))
        selected = [item[2] for item in matched]
        out["clean_spots"] = selected
        kept_urls = {str(sp.get("url") or "").strip() for sp in selected if sp.get("url")}
        out["documents"] = [
            doc for doc in (out.get("documents") or [])
            if isinstance(doc, dict) and str(doc.get("url") or "").strip() in kept_urls
        ]
        return out
    limit = out.get("requested_limit")
    if isinstance(limit, int) and limit > 0 and len(clean_spots) > limit:
        out["clean_spots"] = clean_spots[:limit]
    return out


def curate(answer: str, cards: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Return ``(cleaned_answer, curated_cards)`` honoring AI selection or prose alignment."""
    cleaned, directive = parse_directive(answer)
    if not cards:
        return cleaned, []

    curated = [deepcopy(c) for c in cards]

    if directive is not None:
        show = directive.get("show")
        if show == "none" or (isinstance(show, list) and len(show) == 0):
            return cleaned, []
        if isinstance(show, list):
            by_id = {str(c.get("card_id")): c for c in curated if c.get("card_id")}
            picked = []
            seen_ids: set[str] = set()
            for cid in show:
                key = str(cid or "").strip()
                if key in by_id and key not in seen_ids:
                    picked.append(by_id[key])
                    seen_ids.add(key)
            curated = picked

        spots_sel = directive.get("spots")
        if isinstance(spots_sel, list):
            if len(spots_sel) == 0:
                curated = [c for c in curated if c.get("kind") != "photo_spots"]
            else:
                curated = [
                    _filter_photo_spots_by_refs(c, [str(s) for s in spots_sel])
                    if c.get("kind") == "photo_spots" else c
                    for c in curated
                ]
                curated = [
                    c for c in curated
                    if c.get("kind") != "photo_spots" or c.get("clean_spots") or c.get("documents")
                ]

        max_count = directive.get("max")
        if isinstance(max_count, int) and max_count >= 0:
            if max_count == 0:
                return cleaned, []
            if len(curated) == 1 and curated[0].get("kind") == "photo_spots":
                spots = curated[0].get("clean_spots") or []
                if len(spots) > max_count:
                    curated[0]["clean_spots"] = spots[:max_count]
            elif len(curated) > max_count:
                curated = curated[:max_count]

        return cleaned, curated

    # Fallback when the model did not emit an explicit <!--cards:...--> directive:
    # align photo_spots cards to the spots the model actually discussed in its reply.
    curated = [
        _align_photo_spots_to_prose(c, cleaned) if c.get("kind") == "photo_spots" else c
        for c in curated
    ]
    return cleaned, curated
