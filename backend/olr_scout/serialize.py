"""JSON shapes for the API."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import object_session

from .models import AncestorClaim, BidHistory, Bird, Flight
import re

from .scoring import engine, pedigree, preferences
from .scoring.tier_a import field_size, long_flight_ids, FlightIn
from .util.timeutil import as_aware


def iso(dt):
    dt = as_aware(dt)
    return dt.isoformat() if dt else None


def _race_label(f: Flight, i: int) -> str:
    if f.is_final:
        return "F"
    return f"R{f.race_no}" if f.race_no else f"R{i}"


SPEED_CLASS_TEXT = {"fast": "fast (likely tailwind)", "medium": "medium", "slow": "slow (likely headwind / hard)"}


def _race_conditions(s, season_id: int, flights: list) -> dict[int, dict]:
    """Per race: winner's speed (m/min, from stored results), its speed class within the
    season (fast / medium / slow by thirds) and distance band."""
    from sqlalchemy import func

    from .models import BirdResult

    speeds = dict(s.execute(select(BirdResult.flight_id, func.max(BirdResult.speed))
                            .where(BirdResult.flight_id.in_([f.id for f in flights]))
                            .group_by(BirdResult.flight_id)).all())
    rated = sorted((v, fid) for fid, v in speeds.items() if v)
    cls: dict[int, str] = {}
    if len(rated) >= 3:
        third = len(rated) / 3
        for i, (_, fid) in enumerate(rated):
            cls[fid] = "slow" if i < third else ("medium" if i < 2 * third else "fast")
    out = {}
    for f in flights:
        km = f.distance_km
        band = None if km is None else ("up to 250 km" if km < 250 else "250–450 km" if km < 450 else "450 km +")
        out[f.id] = {"winner_speed": speeds.get(f.id), "speed_class": cls.get(f.id), "distance_band": band}
    return out


def _best_condition(races: list[dict], key: str) -> dict | None:
    """Average placing per condition (a missed race counts as 100%); the best one is named
    only with 2+ races in it and a clear gap (10 points) to the worst."""
    groups: dict[str, list[float]] = {}
    for r in races:
        k = r.get(key)
        if k:
            groups.setdefault(k, []).append(r["pct"] if r["pct"] is not None else 1.0)
    stats = {k: {"races": len(v), "avg": round(sum(v) / len(v), 4)} for k, v in groups.items()}
    usable = {k: v for k, v in stats.items() if v["races"] >= 2}
    if len(usable) < 2:
        return {"by": stats, "best": None}
    best = min(usable, key=lambda k: usable[k]["avg"])
    worst = max(usable, key=lambda k: usable[k]["avg"])
    clear = usable[worst]["avg"] - usable[best]["avg"] >= 0.10
    return {"by": stats, "best": best if clear else None}


_CONDITIONS: dict[tuple, dict] = {}


def _season_view(s, season) -> tuple[list, set[int], dict[int, dict]]:
    """A season's races, its long races and race conditions. The conditions (winner's speed
    per race, over every result) are the same for every bird of the season, so they are worked
    out once (they were per card: half the time of loading Suggestions) and renewed when the
    season is downloaded or re-scored again."""
    flights = s.scalars(select(Flight).where(Flight.season_id == season.id, Flight.is_training.is_(False))
                        .order_by(Flight.flown_at, Flight.id)).all()
    long_ids = set(long_flight_ids([FlightIn(f.id, f.distance_km) for f in flights]))
    key = (season.id, id(s.get_bind()), season.ingested_at, season.metrics_version,
           tuple((f.id, f.distance_km) for f in flights))
    cond = _CONDITIONS.get(key)
    if cond is None:
        cond = _race_conditions(s, season.id, flights)
        for k in [k for k in _CONDITIONS if k[0] == season.id]:
            del _CONDITIONS[k]
        _CONDITIONS[key] = cond
    return flights, long_ids, cond


def bird_summary(s, bird: Bird) -> dict:
    """Who entered the bird and how it did, race by race (from OLR results)."""
    flights, long_ids, cond = _season_view(s, bird.season)
    pos = {r.flight_id: r.position for r in bird.results}
    behind = {r.flight_id: r.behind_min for r in bird.results}
    races = []
    for i, f in enumerate(flights, 1):
        p = pos.get(f.id)
        races.append({"label": _race_label(f, i), "name": f.name, "km": f.distance_km, "position": p,
                      "arrived": f.arrived, "basketed": f.basketed,
                      "behind_min": round(behind[f.id], 1) if behind.get(f.id) is not None else None,
                      "pct": round(p / field_size(f.arrived, f.basketed), 4) if p and f.arrived else None,
                      "long": f.id in long_ids, "final": f.is_final, **cond.get(f.id, {})})
    flown = [r for r in races if r["position"]]
    best = min(flown, key=lambda r: r["pct"] if r["pct"] is not None else 9) if flown else None
    return {
        "ring": bird.ring_raw, "name": bird.name, "colour": bird.colour, "sex": bird.sex,
        "breeder": bird.team, "breeder_country": bird.team_country,
        "olr": bird.season.olr.name, "season": bird.season.year, "registered": bird.season.registered,
        "races": races, "arrived_in": len(flown), "race_count": len(races),
        "best": {"label": best["label"], "position": best["position"], "arrived": best["arrived"]} if best else None,
        "is_ace": bird.is_ace, "long_score": bird.long_score, "final_position": bird.final_position,
        "hard_score": bird.hard_score, "arrival_rate": bird.arrival_rate, "lost_after": bird.lost_after,
        "speed_index": bird.speed_index, "speed_pct": bird.speed_pct,
        "final_form": bird.final_form, "final_trust": bird.final_trust,
        "best_speed": _best_condition(races, "speed_class"),
        "best_distance": _best_condition(races, "distance_band"),
    }


def _record(b: Bird | None) -> dict | None:
    if b is None:
        return None
    return {"ring": b.ring_raw, "name": b.name, "olr": b.season.olr.name, "season": b.season.year,
            "long_score": b.long_score, "is_ace": b.is_ace, "breeder": b.team}


def pedigree_families(lot, prefs: dict | None) -> list[dict]:
    """Families from the user's list (Settings) named in the pedigree document or the listing,
    with how often. Only names on that list are recognised."""
    from .scoring.preferences import SEED_FAMILIES, fold

    fams = (prefs or {}).get("families") or SEED_FAMILIES
    doc = fold((lot.extra or {}).get("ocr_text"))
    listing = fold(" \n ".join(x for x in (lot.bloodline, lot.title, lot.description, lot.pedigree_text) if x))
    out = []
    for fam in fams:
        names = [fold(a).strip() for a in [fam["name"], *fam.get("aliases", [])] if a and a.strip()]
        pat = re.compile(r"(?<![a-z0-9])(?:" + "|".join(re.escape(a) for a in names) + r")(?![a-z0-9])")
        n_doc, n_list = len(pat.findall(doc)), len(pat.findall(listing))
        if n_doc or n_list:
            out.append({"name": fam["name"], "count": n_doc + n_list,
                        "where": "pedigree" if n_doc and not n_list else "listing" if not n_doc else "both"})
    return sorted(out, key=lambda f: -f["count"])


def parents(s, lot, prefs: dict | None = None) -> dict:
    """Sire/dam from the listing's text or pedigree, each verified against OLR results where possible."""
    claims = s.scalars(select(AncestorClaim).where(AncestorClaim.lot_id == lot.id,
                                                   AncestorClaim.status != "rejected")).all()
    order = {"sire": 0, "dam": 1, "parent": 2}
    out = []
    for c in sorted((c for c in claims if c.relation in order), key=lambda c: order[c.relation]):
        out.append({"relation": c.relation, "ring": c.ring_raw, "name": c.name, "status": c.status,
                    "claims_ace": c.claims_ace, "note": pedigree.note_for(c.claim_text, c.ring_raw),
                    "origin": c.origin, "record": _record(s.get(Bird, c.bird_id) if c.bird_id else None)})
    have = {p["relation"] for p in out}
    for rel, text in (("sire", lot.sire), ("dam", lot.dam)):
        if text and rel not in have:
            out.append({"relation": rel, "ring": None, "name": text[:80], "status": "claimed", "claims_ace": False,
                        "note": None, "origin": "text", "record": None})
    grand = [c for c in claims if c.relation == "grandparent"]
    other = [c for c in claims if c.relation == "ancestor"]
    return {"parents": out, "grandparents": {"total": len(grand),
                                             "verified": sum(c.status in ("verified", "mismatch") for c in grand)},
            # Rings a pedigree names without saying which generation (or naming several sires/dams).
            "other_ancestors": {"total": len(other),
                                "verified": sum(c.status in ("verified", "mismatch") for c in other),
                                "from_document": sum(c.origin in ("pdf", "ocr") for c in other)},
            "highlights": _highlights(s, [c for c in claims if c.relation in ("grandparent", "ancestor")]),
            "families": pedigree_families(lot, prefs),
            "pedigree_url": lot.pedigree_url}


def _highlights(s, claims, limit: int = 4) -> list[dict]:
    """The pedigree's own notes on ancestors (results, "sire of …"), verified ones first."""
    rows = []
    for c in claims:
        note = pedigree.note_for(c.claim_text, c.ring_raw)
        if not note and not c.claims_ace:
            continue
        rows.append({"relation": c.relation, "ring": c.ring_raw, "name": c.name, "note": note,
                     "status": c.status, "claims_ace": c.claims_ace,
                     "record": _record(s.get(Bird, c.bird_id) if c.bird_id else None)})
    rows.sort(key=lambda r: (r["status"] not in ("verified", "mismatch"), not r["claims_ace"],
                             r["relation"] != "grandparent"))
    return rows[:limit]


def last_bid(s, lot) -> dict | None:
    """The most recent bid as the site shows it (amount, bidder, time), else what the
    listing gives (current bid and bid count, no bidder)."""
    b = s.scalars(select(BidHistory).where(BidHistory.lot_id == lot.id)
                  .order_by(BidHistory.amount.desc(), BidHistory.at.desc()).limit(1)).first()
    if b is not None and b.amount is not None:
        return {"amount": b.amount, "bidder": b.bidder, "at": iso(b.at), "count": lot.bid_count,
                "bidder_shown": True}
    if lot.current_bid is not None:
        return {"amount": lot.current_bid, "bidder": None, "at": None, "count": lot.bid_count,
                "bidder_shown": False}
    return None


def lot_card(lot, prefs: dict, extra: dict | None = None) -> dict:
    tags = lot.family_tags or []
    limit = preferences.lot_max(lot, tags, prefs)
    price = lot.current_bid if lot.current_bid is not None else lot.starting_bid
    d = lot.score_detail or {}
    tier = lot.tier
    card = {
        "id": lot.id, "source": lot.source, "auction_id": lot.auction_id, "auction_name": lot.auction_name,
        "seller": lot.seller, "lot_no": lot.lot_no, "title": lot.title, "ring": lot.ring_raw,
        "sex": lot.sex, "year": lot.year, "colour": lot.colour, "bloodline": lot.bloodline,
        "current_bid": lot.current_bid, "starting_bid": lot.starting_bid, "reserve_price": lot.reserve_price,
        "reserve_met": lot.reserve_met, "bid_count": lot.bid_count, "price": price, "max": limit,
        "near_max": price is not None and limit - int(prefs.get("near_max_buffer", 0)) <= price <= limit,
        "over_max": price is not None and price > limit,
        "ends_at": iso(lot.ends_at), "url": lot.url, "image_url": lot.image_url, "status": lot.status,
        "olr_tag": lot.olr_tag, "olr_year": lot.olr_year,
        "tier": tier, "score": lot.score, "rank_score": engine.rank_score(lot, prefs),
        "tier_label": d.get("label"),
        "match_confidence": lot.match_confidence, "match_note": lot.match_note,
        "ring_low_confidence": bool((lot.extra or {}).get("ring_low_confidence")),
        "family_tags": tags, "claim_mismatch": lot.claim_mismatch, "own_lot": lot.own_lot,
        "you_lead": preferences.user_is_leading(lot, prefs),
        "ancestors": d.get("ancestors"), "seller_stat": d.get("seller"),
        # Performance numbers only where results are verified (Tier A/B).
        "performance": ({k: d.get(k) for k in ("long_score", "all_score", "is_ace", "final_position",
                                                 "family_key", "family_rate", "family_entries",
                                                 "small_family_sample", "components", "missing", "olr", "season")}
                        if tier == "A" else ({"ancestor_scores": d.get("ancestor_scores")} if tier == "B" else None)),
        "performance_claims": lot.performance_claims,
        "fetched_at": iso(lot.fetched_at),
        "breeding_score": lot.breeding_score,
        "breeding": d.get("breeding"),
        "combined": engine.combined_score(lot, prefs),
    }
    sess = object_session(lot)
    if sess is not None:
        card["bird"] = bird_summary(sess, lot.bird) if (tier == "A" and lot.bird is not None) else None
        if card["bird"]:
            from . import jackets

            card["bird"]["jackets"] = jackets.for_bird(lot.bird.season.olr.name, lot.bird.season.year, lot.bird.ring_raw)
        card["lineage"] = parents(sess, lot, prefs)
        card["last_bid"] = last_bid(sess, lot)
        from .sales import previous_sales

        card["previous_sales"] = previous_sales(sess, lot)
        card["sale_search_at"] = (lot.extra or {}).get("sale_search_at")
        from .models import Watch

        card["watched"] = sess.scalar(select(Watch.id).where(Watch.lot_id == lot.id)) is not None
        from .mybids import my_bid

        card["my_bid"] = my_bid(sess, lot, prefs)
        card["bird_name"] = (card["bird"] or {}).get("name") or (lot.extra or {}).get("bird_name")
    if extra:
        card.update(extra)
    return card
