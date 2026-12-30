"""Resolve inline card references into ordered Markdown and tool-backed blocks."""
from __future__ import annotations

from copy import deepcopy
import json
import re
from typing import Any

from . import train_comparison

_DIRECTIVE_RE = re.compile(r"<!--\s*cards\s*:\s*(\{.*?\})\s*-->", re.S | re.I)


def _schedule_items(card):
    """Expose each train in a batch without duplicating the timetable in the prompt."""
    if card.get("kind") == "train_schedule_batch" and card.get("card_id"):
        for index, child in enumerate(card.get("items") or []):
            if isinstance(child, dict) and child.get("kind") == "train_schedule":
                yield {**child, "card_id": f"{card['card_id']}:item:{index}"}


def summarize_cards_for_observation(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Compact summary injected into tool observations so the model knows card/spot IDs."""
    summary: list[dict[str, Any]] = []
    for card in cards:
        item: dict[str, Any] = {
            "card_id": card.get("card_id"),
            "kind": card.get("kind"),
        }
        if card.get("kind") == "train_schedule_batch":
            item["items"] = summarize_cards_for_observation(list(_schedule_items(card)))
        elif card.get("kind") == "photo_spots":
            item["spots"] = [
                {"spot_id": sp.get("spot_id"), "name": sp.get("name"), "city": sp.get("city")}
                for sp in (card.get("clean_spots") or [])
                if isinstance(sp, dict)
            ]
        elif card.get("train_code"):
            for key in ("train_code", "date", "from_station", "to_station"):
                if card.get(key):
                    item[key] = card[key]
        summary.append(item)
    return summary


def _select(directive, by_id):
    """Each insertion selects its own cards. Unknown IDs cannot create a card."""
    show = directive.get("show")
    if not isinstance(show, list):
        return
    limit = directive.get("max")
    if not isinstance(limit, int) or limit < 0:
        limit = None
    keys = list(dict.fromkeys(cid.strip() for cid in show if isinstance(cid, str) and cid.strip() in by_id))
    for key in keys[:limit]:
        card = by_id[key]
        if card.get("kind") == "photo_spots":
            spots = card.get("clean_spots") or []
            refs = directive.get("spots")
            if isinstance(refs, list):
                indexed = {str(spot[field]): spot for spot in spots for field in ("name", "spot_id")
                           if isinstance(spot, dict) and spot.get(field)}
                spots = []
                for ref in refs:
                    if isinstance(ref, str) and ref in indexed and indexed[ref] not in spots:
                        spots.append(indexed[ref])
                if not spots:
                    continue
            if spots:
                if len(keys) == 1:
                    spots = spots[:limit]
                urls = {sp["url"] for sp in spots if sp.get("url")}
                card = {**card, "clean_spots": spots,
                        "documents": [doc for doc in card.get("documents") or [] if doc.get("url") in urls]}
        yield card


def compose(answer: str, cards: list[dict[str, Any]], *, allow_comparison: bool = True) -> list[str | dict[str, Any]]:
    """Read the reply in author order, without guessing layout from its prose."""
    by_id = {c["card_id"]: c for c in cards if c.get("card_id")}
    by_id.update((child["card_id"], child) for card in cards for child in _schedule_items(card))
    blocks = []
    seen = set()
    counts = {}
    cursor = 0
    comparison_count = 0
    for match in _DIRECTIVE_RE.finditer(answer):
        blocks.append(answer[cursor:match.start()])
        cursor = match.end()
        try:
            directive = json.loads(match[1])
        except ValueError:
            continue
        selected = list(_select(directive, by_id))
        if allow_comparison and "compare" in directive:
            comparison_count += 1
            comparison = train_comparison.build(directive["compare"], selected, f"compare:{comparison_count}")
            if comparison:
                blocks.append(comparison)
                continue
        for card in selected:
            cid = card["card_id"]
            # Different selections of the same photo search are separate blocks.
            selection = tuple(sp.get("spot_id") or sp.get("name") for sp in card.get("clean_spots") or [])
            if (cid, selection) in seen:
                continue
            seen.add((cid, selection))
            counts[cid] = counts.get(cid, 0) + 1
            if counts[cid] > 1:
                card = {**card, "card_id": f"{cid}:{counts[cid]}"}
            blocks.append(deepcopy(card))
    blocks.append(answer[cursor:])
    # Preserve Markdown whitespace around insertions. Trim only the outside
    # of the plain-text copy, including blank lines between adjacent cards.
    if cursor:
        for positions, trim in ((range(len(blocks)), str.lstrip), (reversed(range(len(blocks))), str.rstrip)):
            for index in positions:
                if isinstance(blocks[index], str):
                    blocks[index] = trim(blocks[index])
                    if blocks[index]:
                        break
    return [block for block in blocks if block]


def curate(answer: str, cards: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]]:
    """Compatibility view for callers which consume text and cards separately."""
    blocks = compose(answer, cards)
    return ("".join(b for b in blocks if isinstance(b, str)), [b for b in blocks if isinstance(b, dict)])
