"""Pedigree parsing (Tier B): pull sire/dam/grandparent claims out of seller text.

Seller text is marketing until a claimed ancestor's ring is found in OLR results
with a real position. Nothing here scores an unverified claim.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..rings import find_rings, normalise, parse_ring

ACE_WORDS = re.compile(
    r"\b(ace|winner|won|1st|first\s+prize|champion|olr\s+winner|top\s*\d{1,2}\b|best\s+bird|super\s+breeder|golden)",
    re.I,
)

# (pattern, relation). Order matters: grandparent words before parent words.
RELATION_WORDS: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\b(?:grand\s*son|grand\s*daughter|g\.?\s*son|g\.?\s*daughter|grandchild|kleinseun|kleindogter)\s+of\b", re.I), "grandparent"),
    (re.compile(r"\b(?:sire|father|vader|vater|vader\s*:)\b|\bs\s*:", re.I), "sire"),
    (re.compile(r"\b(?:dam|mother|moeder|mutter)\b|\bd\s*:", re.I), "dam"),
    (re.compile(r"\b(?:son|daughter|seun|dogter|child|kind|direct\s+from|out\s+of|uit)\s+(?:of|van)?\b", re.I), "parent"),
    # Sibling only with "full/half …", "… of/to …" or nestmate: a team called "Alpdağ Brothers"
    # is not a relation.
    (re.compile(r"\b(?:full|half|halwe)[\s-]*(?:brother|sister|broer|suster|sibling)s?\b"
                r"|\b(?:brother|sister|broer|suster|sibling)s?\s+(?:of|to|van)\b|\bnest\s*-?\s*mates?\b",
                re.I), "sibling"),
    (re.compile(r"\b(?:grand\s*sire|grand\s*father|grootvader)\b", re.I), "grandparent"),
    (re.compile(r"\b(?:grand\s*dam|grand\s*mother|grootmoeder)\b", re.I), "grandparent"),
]


@dataclass
class Claim:
    relation: str  # sire | dam | parent | grandparent | sibling | ancestor (no word: may be the bird itself)
    ring_raw: str | None
    ring_norm: str | None
    name: str | None
    text: str
    claims_ace: bool
    origin: str = "text"


def _sentences(text: str) -> list[str]:
    parts = re.split(r"(?<=[.;!?])\s+|\n+", text)
    return [p.strip() for p in parts if p.strip()]


def _relation_before(sentence: str, pos: int) -> str:
    best, best_at = "ancestor", -1
    prefix = sentence[:pos]
    for pat, rel in RELATION_WORDS:
        for m in pat.finditer(prefix):
            if m.end() > best_at:
                best, best_at = rel, m.end()
    return best


_NAME_AFTER = re.compile(r"""^\s*[\(\-–,:]?\s*["'“‘]([^"'”’]{2,40})["'”’]""")


def extract_claims(*texts: str | None, origin: str = "text", own_ring: str | None = None) -> list[Claim]:
    own = normalise(own_ring) if own_ring else None
    claims: list[Claim] = []
    seen: set[str] = set()
    for text in texts:
        if not text:
            continue
        for sent in _sentences(str(text)):
            up = sent.upper()
            located = []
            for ring in find_rings(sent):
                pos = up.find(ring.raw)
                located.append((pos if pos >= 0 else 0, ring))
            located.sort(key=lambda x: x[0])
            for i, (pos, ring) in enumerate(located):
                n = normalise(ring.raw)
                if not n or n == own or n in seen:
                    continue
                seen.add(n)
                rel = _relation_before(sent, pos)
                # "Dam: X daughter of Y" → Y is a grandparent of the lot bird.
                if rel == "parent" and i > 0 and _relation_before(sent, located[i - 1][0]) in ("sire", "dam"):
                    rel = "grandparent"
                prev_end = located[i - 1][0] + len(located[i - 1][1].raw) if i > 0 else 0
                next_start = located[i + 1][0] if i + 1 < len(located) else len(sent)
                segment = sent[prev_end:next_start]
                after = sent[pos + len(ring.raw):next_start]
                nm = _NAME_AFTER.match(after)
                claims.append(Claim(rel, ring.raw, n, nm.group(1).strip() if nm else None, sent[:400],
                                    bool(ACE_WORDS.search(segment)), origin))
    return claims


def generation_weight(relation: str) -> float:
    return {"sire": 1.0, "dam": 1.0, "parent": 1.0, "grandparent": 0.5, "related": 0.0, "sibling": 0.0}.get(relation, 0.35)


NOT_ANCESTORS = ("related", "sibling")  # named in the text, but not in the bird's line
_PAIRING = re.compile(r"(?:^|\s)[x×](?:\s|$)", re.I)
_NAMES = re.compile(r"[“\"'‘(][^”\"'’)]{0,40}[”\"'’)]")


def _joined_by_x(between: str) -> bool:
    """Two rings with nothing but an "x" between them (names in quotes or brackets allowed):
    'ZA-21-AAA-1 "Rocky" x ZA-20-BBB-2'. A long description that happens to contain
    "Kittel × …" before a later ring is not a pairing."""
    return bool(re.fullmatch(r"[\s,–—-]*[x×][\s,–—-]*", _NAMES.sub(" ", between), re.I))


def own_ring(text: str | None):
    """The bird's own ring in a lot title. Auction titles put the bird on sale first and
    usually its sire second ("SA-26-1146 … ZA 24-GPU-9161"), so this is the first ring —
    unless a relation word introduces it ("son of", "sire", "full brother to"…) or it is
    half of a pairing ("ZA-21-… x ZA-20-…"). None if every ring in the title names a relative."""
    found = _own_rings(text)
    return found[0] if found else None


def title_parents(text: str | None) -> dict[str, str]:
    """Normalised ring → "sire" / "dam" for the rings after the bird's own in a title: the
    second ring is usually the sire; "ring x ring" is sire x dam. Rings a word introduces
    keep that word's meaning (left to extract_claims)."""
    own = own_ring(text)
    if not text or own is None:
        return {}
    up = text.upper()
    located = sorted((up.find(r.raw.upper()), r) for r in find_rings(text) if up.find(r.raw.upper()) >= 0)
    start = next((i for i, (_, r) in enumerate(located) if r.raw == own.raw), None)
    if start is None or start + 1 >= len(located):
        return {}
    out: dict[str, str] = {}
    pos, sire = located[start + 1]
    before = text[located[start][0] + len(own.raw):pos]
    if any(p.search(before) and rel not in ("sire", "parent") for p, rel in RELATION_WORDS):
        return {}  # "full brother to …", "grandson of …": not the sire
    out[normalise(sire.raw)] = "sire"
    if start + 2 < len(located):
        pos2, dam = located[start + 2]
        if _joined_by_x(text[pos + len(sire.raw):pos2]):
            out[normalise(dam.raw)] = "dam"
    return out


def _own_rings(text: str | None) -> list:
    if not text:
        return []
    up = text.upper()
    located = []
    for r in find_rings(text):
        pos = up.find(r.raw.upper())
        if pos >= 0:
            located.append((pos, r))
    located.sort(key=lambda x: x[0])
    out = []
    for i, (pos, r) in enumerate(located):
        before = text[(located[i - 1][0] + len(located[i - 1][1].raw)) if i else 0:pos]
        after = text[pos + len(r.raw):located[i + 1][0] if i + 1 < len(located) else len(text)]
        if any(p.search(before) for p, _ in RELATION_WORDS):
            continue
        if (i and _joined_by_x(before)) or (i + 1 < len(located) and _joined_by_x(after)):
            continue
        out.append(r)
    return out


DOCUMENT_ORIGINS = ("pdf", "ocr")


def _year(ring_raw: str | None) -> int | None:
    r = parse_ring(ring_raw) if ring_raw else None
    return r.year if r else None


def settle_relations(claims: list, own_year: int | None, listed: set | None = None) -> None:
    """Make a lot's claimed lineage possible: at most one sire, one dam, two parents in all
    and four grandparents. Labels come from the nearest "Sire"/"Dam" word, which on a
    pedigree chart often belongs to a grandparent, so:

    * user-confirmed and manual claims are never changed and win their role;
    * the seller's own listing text comes next (the first mention when it names several), also
      for a document ring the listing names too (``listed``);
    * a pedigree document (PDF/OCR) is believed only when it gives exactly one candidate;
    * everything else becomes "ancestor" (generation unknown, low weight);
    * a ring the same age as the bird or younger cannot be an ancestor ("related", unscored).
    Mutates ``relation`` on the claim objects (AncestorClaim or Claim-like).
    """
    def locked(c) -> bool:
        return bool(getattr(c, "confirmed_by_user", False)) or getattr(c, "origin", "text") == "manual"

    live = [c for c in claims if getattr(c, "status", None) != "rejected"]
    for c in live:
        if locked(c) or own_year is None:
            continue
        y = _year(c.ring_raw)
        if y is not None and y >= own_year:
            c.relation = "related"

    def settle(role_claims: list, slots: int) -> int:
        """Keep up to ``slots`` claims, in priority order; demote the rest. Returns slots used."""
        lock = [c for c in role_claims if locked(c)]
        from_doc = [c for c in role_claims if not locked(c) and c.origin in DOCUMENT_ORIGINS
                    and c.ring_norm not in (listed or ())]
        text = [c for c in role_claims if not locked(c) and c not in from_doc]
        docs = from_doc
        keep = lock[:]
        keep += text[:max(0, slots - len(keep))]
        free = slots - len(keep)
        if free > 0 and 0 < len(docs) <= free:
            keep += docs
        for c in role_claims:
            if c not in keep and not locked(c):
                c.relation = "ancestor"
        return len(keep)

    used = 0
    for role in ("sire", "dam"):
        used += min(1, settle([c for c in live if c.relation == role], 1))
    settle([c for c in live if c.relation == "parent"], max(0, 2 - used))
    settle([c for c in live if c.relation == "grandparent"], 4)


def is_mismatch(claims_ace: bool, bird_is_ace: bool, best_race_pct: float | None, threshold: float) -> bool:
    """'ace/winner' claimed but the matched bird finished mid-field."""
    if not claims_ace:
        return False
    if bird_is_ace:
        return False
    return best_race_pct is None or best_race_pct > threshold



_LEAD = re.compile(r"^[\s\(\)\-–,:;/|*.]+|[\s\(\)\-–,:;/|*]+$")
_REL_WORD = re.compile(r"\b(?:sire|dam|father|mother|vader|moeder|s|d)\s*[:\-]?\s*$", re.I)


def note_for(claim_text: str | None, ring_raw: str | None, limit: int = 140) -> str | None:
    """What the pedigree / listing says about one ring: the words after it up to the next
    ring (or, if nothing follows, the words before it). Seller text, never verified."""
    if not claim_text or not ring_raw:
        return None
    up = claim_text.upper()
    pos = up.find(ring_raw.upper())
    if pos < 0:
        return None
    spans = sorted((up.find(r.raw.upper()), len(r.raw)) for r in find_rings(claim_text))
    end = next((p for p, _ in spans if p > pos), len(claim_text))
    begin = max([p + n for p, n in spans if 0 <= p < pos] or [0])
    after = _LEAD.sub("", claim_text[pos + len(ring_raw):end])
    if len(after) < 3:
        before = _LEAD.sub("", _REL_WORD.sub("", claim_text[begin:pos]))
        after = before if len(before) >= 3 else ""
    after = re.sub(r"\s+", " ", after).strip()
    if not after:
        return None
    return after if len(after) <= limit else after[: limit - 1].rstrip() + "…"
