#!/usr/bin/env python3
"""Fast multi-layer deduplication index for RailFanLM corpora.

Layers:
  1. Canonical `doc_id` (e.g. bilibili:article:cv123, bilibili:video:BV..., zhwiki:132180)
  2. Raw & normalized text SHA-256 (NFKC, lowercased, punctuation/whitespace stripped)
  3. Optional normalized title dedup (useful within encyclopedia / article sources)
  4. 64-bit SimHash with 4x16-bit band LSH buckets (O(1) near-duplicate check, Hamming <= 3)

Usage (standalone audit/merge across local JSONL / JSONL.GZ files):
    python3 scripts/corpus_dedup.py --inputs round2.jsonl.gz bili.jsonl.gz wiki.jsonl.gz
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import gzip
import hashlib
import json
from pathlib import Path
import re
import unicodedata
from typing import Iterable

_PUNCT_WS_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_TOKEN_LATIN_RE = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)*")
_CJK_SEQ_RE = re.compile(r"[\u4e00-\u9fff]{2,}")


def normalize_text(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").lower()
    return _PUNCT_WS_RE.sub("", s)


def normalize_title(title: str) -> str:
    s = unicodedata.normalize("NFKC", title or "").lower().strip()
    return _PUNCT_WS_RE.sub("", s)


def norm_sha256(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


def raw_sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def _iter_features(text: str, max_features: int = 1200) -> Iterable[str]:
    s = unicodedata.normalize("NFKC", text or "").lower()
    count = 0
    for seq in _CJK_SEQ_RE.findall(s):
        n = len(seq)
        if n <= 5:
            yield seq
            count += 1
        else:
            step = 1 if n < 120 else 2
            for i in range(0, n - 4, step):
                yield seq[i : i + 5]
                count += 1
                if count >= max_features:
                    return
    for tok in _TOKEN_LATIN_RE.findall(s):
        if len(tok) >= 2:
            yield f"w:{tok}"
            count += 1
            if count >= max_features:
                return


def simhash64(text: str) -> int:
    """Compute a 64-bit SimHash over CJK 5-grams and alphanumeric tokens."""
    vec = [0] * 64
    seen_any = False
    for feat in _iter_features(text):
        seen_any = True
        digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
        val = int.from_bytes(digest, "big")
        for bit in range(64):
            if (val >> bit) & 1:
                vec[bit] += 1
            else:
                vec[bit] -= 1
    if not seen_any:
        return 0
    fp = 0
    for bit in range(64):
        if vec[bit] > 0:
            fp |= 1 << bit
    return fp


def _hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _bands(fp: int) -> tuple[int, int, int, int]:
    return (
        fp & 0xFFFF,
        (fp >> 16) & 0xFFFF,
        (fp >> 32) & 0xFFFF,
        (fp >> 48) & 0xFFFF,
    )


class DedupIndex:
    """In-memory multi-layer deduplication index with LSH near-duplicate detection."""

    def __init__(self, max_hamming: int = 3, dedup_titles: bool = False) -> None:
        self.max_hamming = max_hamming
        self.dedup_titles = dedup_titles
        self.doc_ids: set[str] = set()
        self.raw_hashes: set[str] = set()
        self.norm_hashes: set[str] = set()
        self.title_keys: set[str] = set()
        self._buckets: list[dict[int, list[int]]] = [defaultdict(list) for _ in range(4)]
        self.seeded_count = 0

    def check(
        self,
        *,
        doc_id: str = "",
        title: str = "",
        text: str = "",
        raw_hash: str = "",
        norm_hash: str = "",
        simhash: int | None = None,
    ) -> tuple[str | None, int, str, str]:
        """Return (dup_reason_or_None, simhash, raw_hash, norm_hash)."""
        if doc_id and doc_id in self.doc_ids:
            return "doc_id", 0, raw_hash, norm_hash

        rh = raw_hash or (raw_sha256(text) if text else "")
        if rh and rh in self.raw_hashes:
            return "exact_raw", 0, rh, norm_hash

        nh = norm_hash or (norm_sha256(text) if text else "")
        if nh and nh in self.norm_hashes:
            return "exact_norm", 0, rh, nh

        if self.dedup_titles and title:
            tk = normalize_title(title)
            if len(tk) >= 3 and tk in self.title_keys:
                return "exact_title", 0, rh, nh

        fp = simhash if simhash is not None else (simhash64(text) if len(text) >= 120 else 0)
        if fp != 0 and self.max_hamming >= 0:
            checked: set[int] = set()
            for bi, bval in enumerate(_bands(fp)):
                for cand in self._buckets[bi].get(bval, ()):
                    if cand in checked:
                        continue
                    checked.add(cand)
                    if _hamming(fp, cand) <= self.max_hamming:
                        return "near_simhash", fp, rh, nh

        return None, fp, rh, nh

    def add(
        self,
        *,
        doc_id: str = "",
        title: str = "",
        raw_hash: str = "",
        norm_hash: str = "",
        simhash: int = 0,
    ) -> None:
        if doc_id:
            self.doc_ids.add(doc_id)
        if raw_hash:
            self.raw_hashes.add(raw_hash)
        if norm_hash:
            self.norm_hashes.add(norm_hash)
        if self.dedup_titles and title:
            tk = normalize_title(title)
            if len(tk) >= 3:
                self.title_keys.add(tk)
        if simhash != 0:
            for bi, bval in enumerate(_bands(simhash)):
                self._buckets[bi][bval].append(simhash)

    def check_and_add(
        self,
        *,
        doc_id: str = "",
        title: str = "",
        text: str = "",
        raw_hash: str = "",
        norm_hash: str = "",
        simhash: int | None = None,
    ) -> tuple[str | None, int, str, str]:
        reason, fp, rh, nh = self.check(
            doc_id=doc_id,
            title=title,
            text=text,
            raw_hash=raw_hash,
            norm_hash=norm_hash,
            simhash=simhash,
        )
        if reason is None:
            self.add(doc_id=doc_id, title=title, raw_hash=rh, norm_hash=nh, simhash=fp)
        return reason, fp, rh, nh

    def seed_file(self, path: Path) -> int:
        if not path.exists():
            return 0
        opener = gzip.open if path.name.endswith(".gz") else open
        added = 0
        with opener(path, "rt", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                doc_id = str(obj.get("doc_id") or "")
                title = str(obj.get("title") or "")
                txt = str(obj.get("text") or "")
                rh = str(obj.get("text_sha256") or "")
                nh = str(obj.get("norm_sha256") or "")
                sh_raw = obj.get("simhash64")
                sh = int(sh_raw, 16) if isinstance(sh_raw, str) else int(sh_raw or 0)
                if not nh and txt:
                    nh = norm_sha256(txt)
                if not rh and txt:
                    rh = raw_sha256(txt)
                if not sh and len(txt) >= 120:
                    sh = simhash64(txt)
                self.add(doc_id=doc_id, title=title, raw_hash=rh, norm_hash=nh, simhash=sh)
                added += 1
        self.seeded_count += added
        return added


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--inputs", nargs="+", required=True, help="JSONL or JSONL.GZ files to audit")
    p.add_argument("--max-hamming", type=int, default=3)
    p.add_argument("--dedup-titles", action="store_true")
    args = p.parse_args()

    idx = DedupIndex(max_hamming=args.max_hamming, dedup_titles=args.dedup_titles)
    total = 0
    kept = 0
    dups: dict[str, int] = defaultdict(int)
    for raw_path in args.inputs:
        path = Path(raw_path)
        opener = gzip.open if path.name.endswith(".gz") else open
        with opener(path, "rt", encoding="utf-8", errors="ignore") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                total += 1
                reason, *_ = idx.check_and_add(
                    doc_id=str(obj.get("doc_id") or ""),
                    title=str(obj.get("title") or ""),
                    text=str(obj.get("text") or ""),
                    raw_hash=str(obj.get("text_sha256") or ""),
                )
                if reason is None:
                    kept += 1
                else:
                    dups[reason] += 1
    print(json.dumps({"total": total, "kept": kept, "duplicates": dict(dups)}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
