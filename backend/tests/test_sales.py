"""Earlier sale prices of a bird (Top Pigeon's past-auctions page + lots watched to the end)."""

from datetime import timedelta

from olr_scout import refresh
from olr_scout.models import Lot, SourceHealth
from olr_scout.sales import import_past, previous_sales
from olr_scout.serialize import lot_card
from olr_scout.scoring import preferences
from olr_scout.sources.registry import build_sources
from olr_scout.util.timeutil import now_utc

from .helpers import make_lot


def test_previous_sale_from_past_auctions_is_shown_on_the_card(session, client):
    refresh.refresh_all(session, build_sources(client))
    lot = session.query(Lot).filter(Lot.status == "live", Lot.ring_norm.like("%7829%")).first()
    sales = previous_sales(session, lot)
    assert [(x["price"], x["auction"], x["lot_no"]) for x in sales] == [(12500, "AfrikaPro Auction 1", 7)]
    assert "past auctions" in sales[0]["note"]
    assert lot_card(lot, preferences.load(session))["previous_sales"][0]["price"] == 12500
    # Imported once a day: a second refresh doesn't fetch the slow page again
    n = sum("past-auctions" in u for u in client.request_log)
    refresh.refresh_all(session, build_sources(client))
    assert sum("past-auctions" in u for u in client.request_log) == n == 1
    # Unsold past lots are kept but never shown as a sale
    unsold = session.query(Lot).filter(Lot.lot_key.like("%abc-1235%")).one()
    assert unsold.sale_status == "unsold" and unsold.status == "closed"


def test_a_lot_watched_to_the_end_counts_and_the_latest_sale_comes_first(session):
    make_lot(session, 1, lot_key="old", ring_raw="SA-26-1146", status="closed", sale_status="sold", final_price=4000,
             closed_at=now_utc() - timedelta(days=40), auction_name="AfrikaPro Auction 2")
    make_lot(session, 2, lot_key="newer", ring_raw="ZA 26-1146", status="closed", sale_status="sold", final_price=9000,
             closed_at=now_utc() - timedelta(days=5), auction_name="AfrikaPro Auction 4")
    make_lot(session, 3, lot_key="unsold", ring_raw="SA-26-1146", status="closed", sale_status="unsold",
             closed_at=now_utc() - timedelta(days=3))
    now = make_lot(session, 74, lot_key="now", ring_raw="SA-26-1146", current_bid=1500)
    session.commit()
    # SA and ZA are the same country on rings
    assert [x["price"] for x in previous_sales(session, now)] == [9000, 4000]


def test_past_import_failure_never_breaks_the_refresh(session, client, web):
    web.routes.pop("https://toppigeon.co.za/past-auctions")
    refresh.refresh_all(session, build_sources(client))
    assert session.query(Lot).filter(Lot.status == "live").count() > 0
    h = session.get(SourceHealth, "toppigeon")
    assert "past_at" not in (h.detail or {})
