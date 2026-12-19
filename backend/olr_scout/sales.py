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


def check_lot(s: Session, lot: Lot, sources: dict) -> dict:
    """Search Top Pigeon for this lot's ring (its own search reaches far further back than the
    past-auctions page), keep any earlier sales found, and say what was found. On request only:
    one search, a few seconds."""
    from .sources.registry import disabled_keys

    tp = sources.get("toppigeon")
    if tp is None or "toppigeon" in disabled_keys(s):
        raise ValueError("Top Pigeon is switched off in Settings → Auction sites")
    if not lot.ring_raw:
        raise ValueError("this lot has no ring to search for")
    s.commit()  # nothing held while the site answers
    hits = [h for h in tp.search_sales(lot.ring_raw) if h.lot_key != lot.url]
    added = _store(s, "toppigeon", hits)
    lot.extra = {**(lot.extra or {}), "sale_search_at": now_utc().isoformat()}
    s.commit()
    if added:
        _INDEX.clear()
    return {"found": len(hits), "searched_at": lot.extra["sale_search_at"], "sales": previous_sales(s, lot)}


# ring key → earlier sales (see _index)
_INDEX: dict = {}
CHECK_EVERY = 5.0  # seconds


def _index(s: Session) -> dict[str, list[dict]]:
    """ring key → earlier sales. Built once and rebuilt only when sold lots change; whether they
    changed is asked at most every few seconds (every card on a page uses it)."""
    bind = id(s.get_bind())
    if _INDEX.get("bind") == bind and time.monotonic() - _INDEX.get("checked", 0) < CHECK_EVERY:
        return _INDEX["by_ring"]
    stamp = (bind, *s.execute(select(func.count(Lot.id), func.max(Lot.id))
                              .where(Lot.sale_status == "sold")).one())
    _INDEX.update(bind=bind, checked=time.monotonic())
    if _INDEX.get("stamp") == stamp:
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


def highest_sale(s: Session, lot: Lot) -> int | None:
    """The highest price this bird sold for before (None: no earlier sale known)."""
    return max((x["price"] for x in previous_sales(s, lot)), default=None)


RECHECK_AFTER = timedelta(days=7)
# The one auction being checked now (one at a time), for the page to show progress.
AUCTION_CHECK: dict = {}


def check_auction(source: str, auction_id: str, sources: dict) -> dict:
    """'Check earlier sales for this auction': search Top Pigeon for the ring of every lot of one
    auction (one request a second), skipping lots checked in the last week. Runs in the
    background; AUCTION_CHECK holds the progress."""
    from .db import SessionLocal

    with SessionLocal() as s:
        lots = list(s.scalars(select(Lot).where(Lot.source == source, Lot.auction_id == auction_id,
                                                Lot.status.in_(("live", "upcoming")), Lot.ring_raw.is_not(None))
                              .order_by(Lot.lot_no)))
        cutoff = now_utc() - RECHECK_AFTER
        todo = [l for l in lots if not ((_parse((l.extra or {}).get("sale_search_at")) or cutoff) > cutoff)]
        name = lots[0].auction_name if lots else auction_id
        AUCTION_CHECK.clear()
        AUCTION_CHECK.update(running=True, key=f"{source}:{auction_id}", auction=name, total=len(todo),
                             skipped=len(lots) - len(todo), done=0, sold_before=0, failed=0,
                             started=now_utc().isoformat(), finished=None, error=None)
        try:
            for lot in todo:
                try:
                    r = check_lot(s, lot, sources)
                    AUCTION_CHECK["sold_before"] += 1 if r["sales"] else 0
                except ValueError as exc:  # Top Pigeon switched off: stop, say why
                    AUCTION_CHECK["error"] = str(exc)
                    break
                except Exception as exc:  # one slow or failed search doesn't stop the rest
                    s.rollback()
                    AUCTION_CHECK["failed"] += 1
                    log.info("checking %s: %s", lot.ring_raw, exc)
                AUCTION_CHECK["done"] += 1
        finally:
            AUCTION_CHECK.update(running=False, finished=now_utc().isoformat())
    return dict(AUCTION_CHECK)

