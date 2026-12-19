"""Earlier sales of a bird: the same ring sold before, from lots OLR Scout watched close and
from Top Pigeon's past-auctions page (read once a day; that page keeps only the latest ~800
finished lots, so the history builds up from the day this runs)."""

from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .jackets import ring_key
from .models import Lot, SourceHealth
from .util.timeutil import as_aware, now_utc

log = logging.getLogger(__name__)
PAST_EVERY = timedelta(hours=20)
PAST_NOTE = "winning bid as listed on the site's past auctions"


def import_past(s: Session, src) -> int:
    """Store Top Pigeon's finished lots (once a day). New lots are added as closed with their
    winning bid; a lot OLR Scout already has keeps its own record, but gets the site's final
    price if it closed without a confirmed one. Returns how many lots were added or updated."""
    h = s.get(SourceHealth, src.key)
    past_at = (h.detail or {}).get("past_at") if h else None
    last = as_aware(datetime.fromisoformat(past_at)) if past_at else None
    if last and now_utc() - last < PAST_EVERY:
        return 0
    s.commit()  # nothing held while the slow page downloads
    lots = src.fetch_past()
    n = _store(s, src.key, lots)
    h = s.get(SourceHealth, src.key) or SourceHealth(source_id=src.key, status="unknown", detail={})
    h.detail = {**(h.detail or {}), "past_at": now_utc().isoformat(), "past_lots": len(lots)}
    s.add(h)
    s.commit()
    _INDEX.clear()
    return n


def _store(s: Session, source: str, lots: list) -> int:
    """Keep finished lots read from a site: new ones are added as closed with their winning
    bid; a lot OLR Scout already has keeps its own record, but gets the site's final price if
    it closed without a confirmed one."""
    known = {l.lot_key: l for l in s.scalars(select(Lot).where(Lot.source == source,
                                                              Lot.lot_key.in_([x.lot_key for x in lots])))}
    n, added = 0, set()
    for x in lots:
        if x.lot_key in added:
            continue
        row = known.get(x.lot_key)
        if row is not None:
            if x.current_bid and not row.final_read and row.status != "live" and row.final_price != x.current_bid:
                row.final_price, row.sale_status = x.current_bid, "sold"
                row.sale_note = PAST_NOTE
                n += 1
            sale_at = (x.extra or {}).get("sale_at")
            if sale_at and not row.closed_at and not (row.extra or {}).get("sale_at"):
                row.extra = {**(row.extra or {}), "sale_at": sale_at}
                n += 1
            continue
        aid = x.auction_id if x.auction_id.startswith("past:") else "past:" + x.auction_id
        s.add(Lot(source=x.source, auction_id=aid, auction_name=x.auction_name, lot_key=x.lot_key,
                  url=x.url, title=x.title, lot_no=x.lot_no, status="closed", image_url=x.image_url,
                  ring_raw=x.ring_raw, ring_norm=x.ring_norm, year=x.year, olr_tag=x.olr_tag, olr_year=x.olr_year,
                  current_bid=x.current_bid, final_price=x.current_bid,
                  sale_status="sold" if x.current_bid else "unsold",
                  sale_note=PAST_NOTE if x.current_bid else "no winning bid listed",
                  fetched_at=now_utc(),
                  extra={"imported": "past-auctions", "sale_at": (x.extra or {}).get("sale_at")}))
        n += 1
        added.add(x.lot_key)
    return n


SEARCH_EVERY = timedelta(days=7)
SEARCH_PER_RUN = 120  # ~2-5 s a search at one request a second: a run takes a few minutes


def search_rings(s: Session, sources: dict) -> int:
    """Look up live lots' rings with Top Pigeon's own search (sales older than its past-auctions
    page), soonest-closing lots first, each ring once a week; at most SEARCH_PER_RUN rings per run.
    The site gets one request a second like everywhere else."""
    from .sources.registry import disabled_keys

    tp = sources.get("toppigeon")
    off = disabled_keys(s)
    if tp is None or "toppigeon" in off or not hasattr(tp, "search_sales"):
        return 0
    cutoff = now_utc() - SEARCH_EVERY
    todo, rings = [], set()
    for lot in s.scalars(select(Lot).where(Lot.status.in_(("live", "upcoming")), Lot.ring_raw.is_not(None),
                                           Lot.source.not_in(off)).order_by(Lot.ends_at)):
        at = (lot.extra or {}).get("sale_search_at")
        k = ring_key(lot.ring_raw)
        if k in rings or (at and _parse(at) and _parse(at) > cutoff):
            continue
        rings.add(k)
        todo.append(lot)
        if len(todo) >= SEARCH_PER_RUN:
            break
    s.commit()
    found = 0
    _progress(s, found=0)
    for lot in todo:
        try:
            hits = tp.search_sales(lot.ring_raw)
        except Exception as exc:  # a bonus: never fail the job for one ring
            log.info("ring search %s: %s", lot.ring_raw, exc)
            continue
        hits = [h for h in hits if h.lot_key != lot.url]
        found += _store(s, "toppigeon", hits)
        for other in s.scalars(select(Lot).where(Lot.status.in_(("live", "upcoming")), Lot.ring_raw.is_not(None))):
            if ring_key(other.ring_raw) == ring_key(lot.ring_raw):
                other.extra = {**(other.extra or {}), "sale_search_at": now_utc().isoformat()}
        s.commit()
    _progress(s, found=found)
    if found:
        _INDEX.clear()
    return found


def check_progress(s: Session) -> dict:
    """How far the earlier-sales search has got over the lots on sale now."""
    from .sources.registry import disabled_keys

    cutoff = now_utc() - SEARCH_EVERY
    total = checked = 0
    rings: dict[str, bool] = {}
    for lot in s.scalars(select(Lot).where(Lot.status.in_(("live", "upcoming")), Lot.ring_raw.is_not(None),
                                           Lot.source.not_in(disabled_keys(s)))):
        k = ring_key(lot.ring_raw)
        at = _parse((lot.extra or {}).get("sale_search_at"))
        rings[k] = rings.get(k, False) or bool(at and at > cutoff)
    total, checked = len(rings), sum(rings.values())
    with_sale = sum(1 for k in rings if k in _index(s))
    return {"checked": checked, "total": total, "with_sale": with_sale}


def _progress(s: Session, found: int) -> None:
    h = s.get(SourceHealth, "toppigeon") or SourceHealth(source_id="toppigeon", status="unknown", detail={})
    h.detail = {**(h.detail or {}), "ring_search_at": now_utc().isoformat(), "ring_search_found": found}
    s.add(h)
    s.commit()


# ring key → earlier sales, rebuilt when lots change (cheap check) or after a minute
_INDEX: dict = {}


def _index(s: Session) -> dict[str, list[dict]]:
    stamp = (id(s.get_bind()), *s.execute(select(func.count(Lot.id), func.max(Lot.id))
                                          .where(Lot.sale_status == "sold")).one())
    if _INDEX.get("stamp") == stamp and time.monotonic() - _INDEX.get("at", 0) < 60:
        return _INDEX["by_ring"]
    by: dict[str, list[dict]] = {}
    for l in s.scalars(select(Lot).where(Lot.sale_status == "sold", Lot.final_price.is_not(None),
                                         Lot.ring_raw.is_not(None))):
        k = ring_key(l.ring_raw)
        if k:
            by.setdefault(k, []).append({
                "lot_id": l.id, "price": l.final_price, "auction": l.auction_name, "lot_no": l.lot_no,
                "source": l.source, "url": l.url, "closed_at": _sale_date(l), "note": l.sale_note,
                "order": (_parse(_sale_date(l)) or as_aware(l.fetched_at) or now_utc()).timestamp()})
    for v in by.values():
        v.sort(key=lambda x: -x["order"])
    _INDEX.update(stamp=stamp, at=time.monotonic(), by_ring=by)
    return by


def _sale_date(l: Lot) -> str | None:
    if l.closed_at:
        return as_aware(l.closed_at).isoformat()
    return (l.extra or {}).get("sale_at")


def _parse(iso: str | None):
    try:
        return as_aware(datetime.fromisoformat(iso.replace("Z", "+00:00"))) if iso else None
    except ValueError:
        return None


def previous_sales(s: Session, lot: Lot) -> list[dict]:
    """Earlier sales of this lot's bird, latest first (this lot itself left out)."""
    keys = {ring_key(lot.ring_raw)}
    if lot.bird is not None:
        keys.add(ring_key(lot.bird.ring_raw))
    idx = _index(s)
    seen, out = set(), []
    for k in keys - {None}:
        for x in idx.get(k, []):
            if x["lot_id"] != lot.id and x["lot_id"] not in seen:
                seen.add(x["lot_id"])
                out.append({k2: v for k2, v in x.items() if k2 != "order"} | {"_o": x["order"]})
    out.sort(key=lambda x: -x["_o"])
    return [{k: v for k, v in x.items() if k != "_o"} for x in out]
