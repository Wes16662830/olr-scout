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
PAST_NOTE = "winning bid as listed on Top Pigeon's past auctions page"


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
    known = {l.lot_key: l for l in s.scalars(select(Lot).where(Lot.source == src.key,
                                                              Lot.lot_key.in_([x.lot_key for x in lots])))}
    n = 0
    for x in lots:
        row = known.get(x.lot_key)
        if row is not None:
            if x.current_bid and not row.final_read and row.status != "live":
                row.final_price, row.sale_status = x.current_bid, "sold"
                row.sale_note = PAST_NOTE
                n += 1
            continue
        s.add(Lot(source=x.source, auction_id=x.auction_id, auction_name=x.auction_name, lot_key=x.lot_key,
                  url=x.url, title=x.title, lot_no=x.lot_no, status="closed", image_url=x.image_url,
                  ring_raw=x.ring_raw, ring_norm=x.ring_norm, year=x.year, olr_tag=x.olr_tag, olr_year=x.olr_year,
                  current_bid=x.current_bid, final_price=x.current_bid,
                  sale_status="sold" if x.current_bid else "unsold",
                  sale_note=PAST_NOTE if x.current_bid else "no winning bid listed",
                  fetched_at=now_utc(), extra={"imported": "past-auctions"}))
        n += 1
    h = s.get(SourceHealth, src.key) or SourceHealth(source_id=src.key, status="unknown", detail={})
    h.detail = {**(h.detail or {}), "past_at": now_utc().isoformat(), "past_lots": len(lots)}
    s.add(h)
    s.commit()
    _INDEX.clear()
    return n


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
                "source": l.source, "url": l.url, "closed_at": as_aware(l.closed_at).isoformat() if l.closed_at else None,
                "note": l.sale_note, "order": (as_aware(l.closed_at) or as_aware(l.fetched_at) or now_utc()).timestamp()})
    for v in by.values():
        v.sort(key=lambda x: -x["order"])
    _INDEX.update(stamp=stamp, at=time.monotonic(), by_ring=by)
    return by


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
