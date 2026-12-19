"""Assign each lot an evidence tier and a score, then rank suggestions.

Tier A  bird's own ring matched to OLR results          → Bid Score
Tier B  sire/dam/grandparents verified in OLR results   → ancestors' verified results
Tier C  seller text/image only                          → bloodline + seller record, capped at 60
Tier D  no usable data                                  → shown, never suggested

A higher tier always outranks a lower tier.
"""

from __future__ import annotations

import time

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..models import AncestorClaim, Bird, FamilyStat, Flight, Lot
from ..rings import RingIndex, ResultRing, normalise, parse_ring
from . import pedigree, preferences, progeny, seller
from ..util.timeutil import as_aware, now_utc
from .tier_a import field_size, bid_score

TIER_ORDER = {"A": 0, "B": 1, "C": 2, "D": 3}


@dataclass
class Context:
    prefs: dict
    family_rate: dict[str, tuple[float, int]]  # family key → (shrunk rate, entries) all seasons
    season_has_final: dict[int, bool]
    index: RingIndex
    birds: dict[int, Bird]
    birds_by_ring: dict[str, list[Bird]]
    best_pct: dict[int, float | None]
    progeny: "progeny.ProgenyIndex | None" = None
    # (source, auction, ring) → lot numbers, for rings found on more than one lot of one auction
    dup_rings: dict = field(default_factory=dict)


def build_context(s: Session, prefs: dict | None = None) -> Context:
    prefs = prefs or preferences.load(s)
    fam = {f.family_key: (f.ace_rate_shrunk, f.entries) for f in s.scalars(select(FamilyStat).where(FamilyStat.season_id.is_(None)))}
    finals = defaultdict(bool)
    for f in s.scalars(select(Flight).where(Flight.is_final.is_(True))):
        finals[f.season_id] = True
    birds = {b.id: b for b in s.scalars(select(Bird))}
    by_ring: dict[str, list[Bird]] = defaultdict(list)
    rings = []
    for b in birds.values():
        by_ring[b.ring_norm].append(b)
        rings.append(ResultRing(b.id, b.ring_norm, b.ring_raw))
    # Best single-race percentile per bird, in one query (was one query per bird).
    from sqlalchemy import func

    from ..models import BirdResult

    best: dict[int, float | None] = {b: None for b in birds}
    field = func.max(Flight.arrived, func.coalesce(Flight.basketed, 0))  # see tier_a.field_size
    result = func.coalesce(BirdResult.result_pct, BirdResult.position * 1.0 / field)
    q = (select(BirdResult.bird_id, func.min(result))
         .join(Flight, Flight.id == BirdResult.flight_id)
         .where(BirdResult.position.is_not(None), Flight.arrived > 0)
         .group_by(BirdResult.bird_id))
    for bird_id, pct in s.execute(q):
        best[bird_id] = pct
    return Context(prefs, fam, finals, RingIndex(rings), birds, by_ring, best)


# ----------------------------------------------------------------- matching

def match_lot(lot: Lot, ctx: Context) -> None:
    if lot.override_none:
        lot.bird_id, lot.match_confidence, lot.match_note = None, "none", "manual: no results for this bird"
        return
    # Only the ring field and the title name the bird itself. Rings the title
    # introduces as ancestors ("son of X") are excluded.
    ancestors = {c.ring_norm for c in pedigree.extract_claims(lot.title) if c.relation != "ancestor"}
    for c in pedigree.extract_claims(lot.title):
        p = parse_ring(c.ring_raw)
        if p and c.relation != "ancestor":
            ancestors.add(p.canonical)
    own = lot.ring_raw
    # The bird on sale is the first ring of the title (the reader may have stored another).
    if lot.override_bird_id is None and lot.title:
        first = pedigree.own_ring(lot.title)
        from_title = own is None or normalise(own) in normalise(lot.title)
        if first is not None and from_title and normalise(first.raw) != normalise(own or ""):
            own = first.raw
            lot.ring_raw, lot.ring_norm = first.raw, normalise(first.raw)
    if own and lot.override_bird_id is None:
        p = parse_ring(own)
        if normalise(own) in ancestors or (p and p.canonical in ancestors):
            own = None  # stored by a reader, but the title calls it a relative ("son of …")
        others = ctx.dup_rings.get((lot.source, lot.auction_id, lot.ring_norm))
        if own and others:
            # One bird can't be two lots of one sale: the ring must be a relative named in the
            # titles. Showing its results on both cards would credit the wrong bird.
            lot.bird_id, lot.match_confidence = None, "none"
            rest = [str(n) for n in others if n != lot.lot_no and n is not None]
            where = ("another lot" if not rest else f"lot {rest[0]}" if len(rest) == 1
                     else "lots " + ", ".join(rest[:-1]) + " and " + rest[-1])
            lot.match_note = (f"ring {own} is also on {where} of this auction — probably a relative named "
                              "in the title, so no race results are shown. Open the lot to set its own ring.")
            return
    # Loose (fuzzy) matches only within the OLR the lot's auction belongs to; an exact
    # ring match may come from any OLR (same ring = same bird).
    allowed = None
    if lot.olr_tag:
        allowed = {b.id for b in ctx.birds.values() if b.season.olr.name == lot.olr_tag}
    res = ctx.index.match(
        own,
        [lot.title],
        year=lot.year,
        override_bird_id=lot.override_bird_id,
        exclude=ancestors,
        fuzzy_allowed=allowed,
    )
    # Prefer the season of the OLR the lot refers to when a ring raced in several.
    if res.bird_id and res.confidence != "manual":
        b = ctx.birds.get(res.bird_id)
        if b and lot.olr_year:
            for alt in ctx.birds_by_ring.get(b.ring_norm, []):
                if alt.season.year == lot.olr_year:
                    res.bird_id = alt.id
    lot.bird_id = res.bird_id
    lot.match_confidence = res.confidence
    note = res.note
    if res.confidence == "fuzzy" and (lot.extra or {}).get("ring_low_confidence"):
        note = (note + "; " if note else "") + "low confidence: short ring (number + club only)"
    if res.candidates:
        note = (note + "; " if note else "") + f"{len(res.candidates)} candidate birds"
    lot.match_note = note or None


# ----------------------------------------------------------------- claims

def refresh_claims(s: Session, lot: Lot, ctx: Context) -> list[AncestorClaim]:
    """Re-extract text claims (keeping user-confirmed/manual and OCR ones), then settle who
    is sire / dam / grandparent (see pedigree.settle_relations)."""
    existing = list(s.scalars(select(AncestorClaim).where(AncestorClaim.lot_id == lot.id)))
    keep = [c for c in existing if c.confirmed_by_user or c.origin in ("manual", "ocr", "pdf")]
    for c in existing:
        if c not in keep:
            s.delete(c)
    kept_rings = {c.ring_norm for c in keep}
    listed: set[str] = set()
    title_roles = pedigree.title_parents(lot.title)
    for c in pedigree.extract_claims(lot.sire and f"Sire: {lot.sire}", lot.dam and f"Dam: {lot.dam}",
                                     lot.pedigree_text, lot.description, lot.performance_claims,
                                     lot.title, own_ring=lot.ring_raw):
        if c.ring_norm in kept_rings:
            # Also named in the listing: the seller's label for it wins over the chart's.
            listed.add(c.ring_norm)
            for k in keep:
                if k.ring_norm == c.ring_norm and not k.confirmed_by_user and k.origin != "manual" \
                        and c.relation != "ancestor":
                    k.relation = c.relation
            continue
        rel = c.relation
        if rel in ("ancestor", "parent") and c.ring_norm in title_roles:
            rel = title_roles[c.ring_norm]  # second ring of the title: the sire (x the dam)
        ac = AncestorClaim(lot_id=lot.id, relation=rel, ring_raw=c.ring_raw, ring_norm=c.ring_norm,
                           name=c.name, claim_text=c.text, origin=c.origin, claims_ace=c.claims_ace)
        s.add(ac)
        keep.append(ac)
    # The bird's age from its own ring field or the listing's year — never the title, which
    # may name a parent ("Son of BE-24-…").
    own = parse_ring(lot.ring_raw)
    pedigree.settle_relations(keep, (own.year if own else None) or lot.year, listed)
    for c in keep:
        verify_claim(c, ctx)
    return keep


def verify_claim(c: AncestorClaim, ctx: Context) -> None:
    if c.status == "rejected":
        return
    birds = ctx.birds_by_ring.get(c.ring_norm or "", [])
    if not birds and c.ring_raw:
        p = parse_ring(c.ring_raw)
        if p and p.canonical:
            res = ctx.index.match(c.ring_raw, [])
            birds = [ctx.birds[res.bird_id]] if res.bird_id and res.confidence == "exact" else []
    raced = [b for b in birds if ctx.best_pct.get(b.id) is not None]
    if not raced:
        c.bird_id, c.status = None, "claimed"
        return
    best_bird = min(raced, key=lambda b: (b.long_score if b.long_score is not None else 1.0))
    c.bird_id = best_bird.id
    mismatch = pedigree.is_mismatch(
        c.claims_ace, any(b.is_ace for b in raced), min(ctx.best_pct[b.id] for b in raced),
        ctx.prefs.get("mismatch_threshold", 0.20),
    )
    c.status = "mismatch" if mismatch else "verified"


# ----------------------------------------------------------------- scoring

def _long_for(b: Bird, emphasis: str) -> float:
    long_s = b.long_score if b.long_score is not None else 1.0
    all_s = b.all_score if b.all_score is not None else 1.0
    if emphasis == "middle":
        return all_s
    if emphasis == "balanced":
        return (long_s + all_s) / 2
    return long_s


def _consistency(b: Bird, ctx: Context) -> float:
    """Top-quarter results across the season's long and hard races (see tier_a.consistency)."""
    from .tier_a import FlightIn, consistency, field_size, hard_flight_ids, long_flight_ids

    flights = [f for f in b.season.flights if not f.is_training]
    fin = [FlightIn(f.id, f.distance_km, f.arrived, False, f.is_final, f.name, f.basketed, f.race_no) for f in flights]
    ids = set(long_flight_ids(fin)) | set(hard_flight_ids(fin))
    pos = {r.flight_id: r.position for r in b.results}
    scored = {r.flight_id: r.result_pct for r in b.results if r.result_pct is not None}
    pct = {f.id: scored.get(f.id, (min(1.0, pos[f.id] / field_size(f.arrived, f.basketed))
                                   if pos.get(f.id) and f.arrived else 1.0))
           for f in flights}
    return consistency(pct, ids)


def score_bird(b: Bird, ctx: Context, sibling_longs: list[float] | None = None):
    fam = ctx.family_rate.get(b.family_key) if b.family_key else None
    final_pct = None
    if b.final_position:
        finals = [f for f in b.season.flights if f.is_final and f.arrived]
        if finals:
            final_pct = min(1.0, b.final_position / field_size(finals[0].arrived, finals[0].basketed))
    if b.final_score_pct is not None:
        final_pct = b.final_score_pct  # a one-off final (flash or bad day) is scored at the bird's form
    return bid_score(
        _long_for(b, ctx.prefs.get("distance_emphasis", "distance")),
        _consistency(b, ctx),
        final_pct,
        ctx.season_has_final.get(b.season_id, False),
        fam[0] if fam else None,
        sibling_longs,
        ctx.prefs.get("weights"),
        ctx.prefs.get("family_ceiling", 0.20),
        hard_score=b.hard_score,
        arrival_rate=b.arrival_rate,
        speed_pct=b.speed_pct,
    )


def _norm_parent(text: str | None) -> str | None:
    if not text:
        return None
    rings = parse_ring(text)
    return normalise(rings.raw) if rings else " ".join(preferences.fold(text).split())


def sibling_longs(lot: Lot, siblings: dict[str, list[Lot]], ctx: Context) -> list[float]:
    out = []
    for key in (_norm_parent(lot.sire), _norm_parent(lot.dam)):
        for other in siblings.get(key or "", []):
            if other.id != lot.id and other.bird_id and other.bird_id in ctx.birds:
                ob = ctx.birds[other.bird_id]
                if ob.long_score is not None:
                    out.append(ob.long_score)
    return out


def score_lot(s: Session, lot: Lot, ctx: Context, siblings: dict[str, list[Lot]], claims=None) -> None:
    prefs = ctx.prefs
    tags = preferences.family_tags(lot, prefs)
    lot.family_tags = tags
    lot.own_lot = preferences.is_own_lot(lot, prefs)
    if claims is None:
        claims = refresh_claims(s, lot, ctx)
    verified = [c for c in claims if c.status in ("verified", "mismatch") and c.bird_id and c.relation not in pedigree.NOT_ANCESTORS]
    lot.claim_mismatch = any(c.status == "mismatch" for c in claims)
    sstat = seller.lookup(s, lot.seller)
    detail: dict = {
        "ancestors": {"verified": sum(c.status == "verified" for c in claims),
                      "mismatch": sum(c.status == "mismatch" for c in claims),
                      "claimed": sum(c.status == "claimed" for c in claims)},
        "seller": {"sold_raced": sstat.sold_raced, "aces": sstat.aces, "ace_rate": round(sstat.ace_rate_shrunk, 4),
                   "factor": round(sstat.factor, 3)} if sstat else None,
        "pref_multiplier": preferences.preference_multiplier(tags),
    }
    bird = ctx.birds.get(lot.bird_id) if lot.bird_id else None
    if bird is not None:
        sib = sibling_longs(lot, siblings, ctx)
        bs = score_bird(bird, ctx, sib)
        lot.tier, lot.score = "A", bs.score
        fam = ctx.family_rate.get(bird.family_key)
        detail.update({
            "label": "raced and verified",
            "components": bs.components, "weights": bs.weights_used, "missing": bs.missing,
            "long_score": bird.long_score, "all_score": bird.all_score, "is_ace": bird.is_ace,
            "final_position": bird.final_position, "family_key": bird.family_key,
            "family_rate": round(fam[0], 4) if fam else None, "family_entries": fam[1] if fam else 0,
            "small_family_sample": (fam[1] if fam else 0) < 20, "siblings": len(sib),
            "olr": bird.season.olr.name, "season": bird.season.year,
        })
    elif verified:
        total_w = 0.0
        acc = 0.0
        parts = []
        for c in verified:
            ab = ctx.birds[c.bird_id]
            w = pedigree.generation_weight(c.relation)
            sc = score_bird(ab, ctx).score
            acc += w * sc
            total_w += w
            parts.append({"relation": c.relation, "ring": c.ring_raw, "score": sc, "is_ace": ab.is_ace,
                          "long_score": ab.long_score, "olr": ab.season.olr.name, "season": ab.season.year,
                          "status": c.status})
        base = acc / total_w if total_w else 0.0
        has_parent = any(c.relation in ("sire", "dam", "parent") for c in verified)
        coverage = 1.0 if has_parent else 0.8
        factor = sstat.factor if sstat else 1.0
        lot.tier, lot.score = "B", round(min(100.0, base * coverage * factor), 1)
        detail.update({"label": "verified parentage", "ancestor_scores": parts, "coverage": coverage,
                       "seller_factor": factor})
    elif tags or lot.pedigree_text or lot.description or lot.bloodline or lot.pedigree_url or lot.performance_claims:
        cap = float(prefs.get("tier_c_cap", 60.0))
        bloodline_comp = 1.0 if tags else (0.5 if lot.bloodline else 0.25)
        seller_comp = min(1.0, sstat.ace_rate_shrunk / prefs.get("family_ceiling", 0.20)) if sstat else 0.25
        lot.tier = "C"
        lot.score = round(min(cap, cap * (0.6 * seller_comp + 0.4 * bloodline_comp)), 1)
        detail.update({"label": "seller-claimed, unverified", "bloodline_component": bloodline_comp,
                       "seller_component": seller_comp, "cap": cap})
    else:
        lot.tier, lot.score = "D", None
        detail.update({"label": "no usable data"})
    detail["breeding"] = _breeding(lot, bird, claims, verified, sstat, ctx)
    lot.breeding_score = detail["breeding"]["score"]
    lot.score_detail = detail


def _rec(r) -> dict | None:
    if r is None:
        return None
    return {"n": r.n, "aces": r.aces, "ace_rate": round(r.ace_rate, 4), "mean_long": round(r.mean_long, 4),
            "birds": r.birds}


def _breeding(lot: Lot, bird: Bird | None, claims, verified, sstat, ctx: Context) -> dict:
    """Breeding score from offspring, siblings, verified parents, breeder record, own racing."""
    idx = ctx.progeny
    if idx is None:
        return {"score": None, "confidence": "none", "missing": list(progeny.LAYER_WEIGHTS)}
    own_ring = bird.ring_norm if bird is not None else lot.ring_norm
    parents = {c.ring_norm for c in claims
               if c.relation in progeny.PARENT_RELATIONS and c.status != "rejected" and c.ring_norm}
    prog = idx.progeny(own_ring)
    sibs = idx.siblings(own_ring, parents)
    # Verified ancestors (from listing text or a read pedigree), weighted by generation.
    anc = [(score_bird(ctx.birds[c.bird_id], ctx).score, pedigree.generation_weight(c.relation))
           for c in verified if c.bird_id in ctx.birds]
    parent_scores = [a for a, _ in anc]
    parent_weights = [w for _, w in anc]
    breeder_rate = None
    if bird is not None and bird.family_key in ctx.family_rate:
        breeder_rate = ctx.family_rate[bird.family_key][0]
    elif sstat is not None and sstat.sold_raced:
        breeder_rate = sstat.ace_rate_shrunk
    own = lot.score if lot.tier == "A" else None
    out = progeny.breeding_score(prog, sibs, parent_scores, breeder_rate, own, ctx.prefs.get("breeding_weights"),
                                 parent_weights)
    named = [c for c in claims if c.status != "rejected"]
    read = (lot.extra or {}).get("ped_read") or {}
    out.update({"progeny": _rec(prog), "siblings": _rec(sibs),
                "parents_verified": sum(1 for c in verified if c.relation in progeny.PARENT_RELATIONS),
                "ancestors_verified": len(anc), "parents_named": len(parents),
                # What the listing / pedigree says, shown as claims only — never scored.
                "pedigree": {"ancestors_named": len(named),
                             "claimed_aces": sum(1 for c in named if c.claims_ace and c.status == "claimed"),
                             "read_from": read.get("origin") or ("text" if named else None),
                             "read_error": read.get("error"),
                             "has_pedigree": bool(lot.pedigree_url)}})
    return out


def rank_score(lot: Lot, prefs: dict) -> float | None:
    if lot.score is None:
        return None
    mult = preferences.preference_multiplier(lot.family_tags or [])
    v = lot.score * mult
    if lot.tier == "C":
        v = min(v, float(prefs.get("tier_c_cap", 60.0)))
    return round(min(100.0, v), 2)


_score_lock = __import__("threading").Lock()


CONFIDENCE_FACTOR = {"high": 1.0, "medium": 0.7, "low": 0.4}


def combined_score(lot: Lot, prefs: dict) -> dict:
    """Racing and breeding in one number for choosing a bird to breed a future winner.

    combined = r·racing + b·breeding, where b = (1 − chosen racing share) × the breeding
    score's confidence factor (high 1.0, medium 0.7, low 0.4) and r = 1 − b. Without a
    breeding score it is the racing score. The family-preference multiplier and the Tier C
    cap apply as for the racing score."""
    racing = rank_score(lot, prefs)
    if racing is None:
        return {"score": None, "racing_share": None, "breeding_share": None, "basis": "no racing score"}
    share = min(100.0, max(50.0, float(prefs.get("combined_racing_weight", 70)))) / 100.0
    br = (lot.score_detail or {}).get("breeding") or {}
    if lot.breeding_score is None:
        return {"score": racing, "racing_share": 1.0, "breeding_share": 0.0,
                "basis": "racing only (no breeding evidence)"}
    b = (1.0 - share) * CONFIDENCE_FACTOR.get(br.get("confidence"), 0.4)
    score = (1.0 - b) * racing + b * lot.breeding_score
    if lot.tier == "C":
        score = min(score, float(prefs.get("tier_c_cap", 60.0)))
    return {"score": round(score, 1), "racing_share": round(1.0 - b, 3), "breeding_share": round(b, 3),
            "basis": f"racing {round(100 * (1 - b))}% · breeding {round(100 * b)}% ({br.get('confidence')} confidence)"}


def score_all(s: Session, lots: list[Lot] | None = None) -> int:
    """Match and score lots. Serialised: settings saves, refreshes and the results
    ingest may all ask for it at once."""
    with _score_lock:
        return _score_all(s, lots)


def _score_all(s: Session, lots: list[Lot] | None = None) -> int:
    ctx = build_context(s)
    lots = lots if lots is not None else list(s.scalars(select(Lot).where(Lot.auction_id.not_like("past:%"))))
    by_ring: dict[tuple, list] = defaultdict(list)
    for src, auc, ring, no in s.execute(select(Lot.source, Lot.auction_id, Lot.ring_norm, Lot.lot_no)
                                        .where(Lot.ring_norm.is_not(None))):
        by_ring[(src, auc, ring)].append(no)
    ctx.dup_rings = {k: v for k, v in by_ring.items() if len(v) > 1}
    for lot in lots:
        match_lot(lot, ctx)
    s.commit()  # see BATCH
    siblings: dict[str, list[Lot]] = defaultdict(list)
    for lot in s.scalars(select(Lot).where((Lot.sire.is_not(None)) | (Lot.dam.is_not(None)))):
        for key in (_norm_parent(lot.sire), _norm_parent(lot.dam)):
            if key:
                siblings[key].append(lot)
    # Read every lot's parent claims first, so the progeny index sees this run's links.
    claims_of = {}
    for i, lot in enumerate(lots, 1):
        claims_of[lot.id] = refresh_claims(s, lot, ctx)
        if i % BATCH == 0:
            _pause(s)
    s.commit()
    ctx.progeny = progeny.ProgenyIndex(s)
    for i, lot in enumerate(lots, 1):
        score_lot(s, lot, ctx, siblings, claims_of[lot.id])
        if i % BATCH == 0:
            _pause(s)
    s.commit()
    return len(lots)


# Scoring every lot takes a while on a big database (many OLR seasons, hundreds of lots).
# Saving in batches keeps each database write short, so a click in the app (a Settings
# tick, Watch) never waits behind the whole run ("Saving…" that seemed to hang).
BATCH = 50
BATCH_PAUSE = 0.2  # seconds between batches: a waiting write retries every ~100 ms and must get a turn


def _pause(s: Session) -> None:
    s.commit()
    time.sleep(BATCH_PAUSE)


# ----------------------------------------------------------------- suggestions

def passes_filters(lot: Lot, prefs: dict, ctx_birds: dict[int, Bird] | None = None) -> tuple[bool, str]:
    if lot.tier in (None, "D"):
        return False, "no usable data"
    if lot.tier == "C" and not prefs.get("include_tier_c", True):
        return False, "Tier C excluded in settings"
    if preferences.preference_multiplier(lot.family_tags or []) == 0.0:
        return False, "avoided family"
    if lot.own_lot and prefs.get("own", {}).get("exclude_own"):
        return False, "own lot"
    sex = prefs.get("sex", "any")
    if sex in ("cock", "hen") and lot.sex and lot.sex != sex:
        return False, "sex"
    if prefs.get("year_min") and lot.year and lot.year < int(prefs["year_min"]):
        return False, "year"
    if prefs.get("year_max") and lot.year and lot.year > int(prefs["year_max"]):
        return False, "year"
    if prefs.get("ace_only") and not (lot.score_detail or {}).get("is_ace"):
        return False, "not an ace"
    mr = int(prefs.get("min_races") or 0)
    if mr and lot.tier == "A" and lot.bird is not None and len([r for r in lot.bird.results if r.position]) < mr:
        return False, "too few races"
    return True, ""


def suggestions(s: Session, prefs: dict | None = None, include_over_max: bool = False) -> list[dict]:
    prefs = prefs or preferences.load(s)
    out = []
    stale = now_utc() - timedelta(minutes=5)  # anti-sniping can extend a little past the listed end
    from ..sources.registry import disabled_keys

    for lot in s.scalars(select(Lot).where(Lot.status.in_(("live", "upcoming")), Lot.source.not_in(disabled_keys(s)))):
        if lot.ends_at is not None and as_aware(lot.ends_at) < stale:
            continue
        ok, why = passes_filters(lot, prefs)
        if not ok:
            continue
        limit = preferences.lot_max(lot, lot.family_tags or [], prefs)
        price = lot.current_bid if lot.current_bid is not None else (lot.starting_bid or 0)
        if price > limit and not include_over_max:
            continue
        rs = rank_score(lot, prefs)
        out.append({"lot": lot, "max": limit, "price": price, "rank_score": rs,
                    "near_max": price >= limit - int(prefs.get("near_max_buffer", 0)),
                    "value": round(rs / max(price, 100) * 1000, 2) if rs is not None else None})
    for x in out:
        x["combined"] = combined_score(x["lot"], prefs)
    if prefs.get("rank_by", "combined") == "combined":
        out.sort(key=lambda x: (TIER_ORDER.get(x["lot"].tier, 9), -(x["combined"]["score"] or 0), x["price"]))
    elif prefs.get("rank_by") == "past_price":
        # Highest earlier sale price first (lots with no known earlier sale after, by combined score).
        from ..sales import highest_sale

        for x in out:
            x["past_price"] = highest_sale(s, x["lot"])
        out.sort(key=lambda x: (x["past_price"] is None, -(x["past_price"] or 0),
                                TIER_ORDER.get(x["lot"].tier, 9), -(x["combined"]["score"] or 0), x["price"]))
    elif prefs.get("rank_by") == "scenario" and prefs.get("scenario"):
        # Place in the race scenario chosen on the Rankings screen; the rest by combined score.
        from ..scenario import rank_of_birds

        try:
            places = rank_of_birds(s, prefs["scenario"])
        except (ValueError, KeyError, TypeError):
            places = {}
        for x in out:
            x["scenario_place"] = places.get(x["lot"].bird_id)
        out.sort(key=lambda x: (x["scenario_place"] is None, x["scenario_place"] or 0,
                                TIER_ORDER.get(x["lot"].tier, 9), -(x["combined"]["score"] or 0), x["price"]))
    elif str(prefs.get("rank_by", "")).startswith("jacket_"):
        # Official jacket place first (best place on top), then the combined score for the rest.
        from .. import jackets

        for x in out:
            x["jacket_place"] = jackets.place_for_lot(x["lot"], prefs["rank_by"])
        out.sort(key=lambda x: (x["jacket_place"] is None, x["jacket_place"] or 0,
                                TIER_ORDER.get(x["lot"].tier, 9), -(x["combined"]["score"] or 0), x["price"]))
    elif prefs.get("rank_by") == "breeding":
        # Breeding evidence first (highest breeding score), then the usual order for the rest.
        out.sort(key=lambda x: (x["lot"].breeding_score is None, -(x["lot"].breeding_score or 0),
                                TIER_ORDER.get(x["lot"].tier, 9), -(x["rank_score"] or 0), x["price"]))
    else:
        out.sort(key=lambda x: (TIER_ORDER.get(x["lot"].tier, 9), -(x["rank_score"] or 0), x["price"]))
    # Value rank within budget (higher score per R1,000 = better value).
    by_value = sorted([x for x in out if x["value"] is not None], key=lambda x: -x["value"])
    for i, x in enumerate(by_value, 1):
        x["value_rank"] = i
    return out


REASON_TEXT = {
    "no usable data": "no usable data (Tier D: ring not in the downloaded OLR results, no pedigree or seller text)",
    "Tier C excluded in settings": "seller-claimed only, and Tier C is switched off in Settings",
    "avoided family": "a bloodline you marked Avoid",
    "own lot": "your own lots (hidden in Settings)",
    "sex": "wrong sex for your Settings",
    "year": "outside your year range",
    "not an ace": "not an ace (aces-only is on)",
    "too few races": "fewer races than your minimum",
    "over max": "current bid above your max",
    "closed": "closing time has passed",
}


def auction_overview(s: Session, prefs: dict | None = None) -> list[dict]:
    """Every running auction with its lot count, how many are suggested, and why the
    rest are not — so an auction never silently disappears from the filter."""
    prefs = prefs or preferences.load(s)
    stale = now_utc() - timedelta(minutes=5)
    out: dict[str, dict] = {}
    from ..sources.registry import disabled_keys

    for lot in s.scalars(select(Lot).where(Lot.status.in_(("live", "upcoming")), Lot.source.not_in(disabled_keys(s)))):
        key = f"{lot.source}:{lot.auction_id}"
        a = out.setdefault(key, {"key": key, "source": lot.source, "auction_id": lot.auction_id,
                                 "auction_name": lot.auction_name, "olr_tag": lot.olr_tag, "lots": 0,
                                 "suggested": 0, "tiers": {}, "hidden": {}})
        a["lots"] += 1
        a["tiers"][lot.tier or "?"] = a["tiers"].get(lot.tier or "?", 0) + 1
        if lot.ends_at is not None and as_aware(lot.ends_at) < stale:
            why = "closed"
        else:
            ok, why = passes_filters(lot, prefs)
            if ok:
                limit = preferences.lot_max(lot, lot.family_tags or [], prefs)
                price = lot.current_bid if lot.current_bid is not None else (lot.starting_bid or 0)
                why = "over max" if price > limit else ""
        if why:
            text = REASON_TEXT.get(why, why)
            a["hidden"][text] = a["hidden"].get(text, 0) + 1
        else:
            a["suggested"] += 1
    return sorted(out.values(), key=lambda a: (-a["suggested"], -a["lots"]))
