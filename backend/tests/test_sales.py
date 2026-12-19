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
    n = sum("toppigeon.co.za/past-auctions" in u for u in client.request_log)
    refresh.refresh_all(session, build_sources(client))
    assert sum("toppigeon.co.za/past-auctions" in u for u in client.request_log) == n == 1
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


def test_previous_sales_from_the_other_sites(session, client):
    """Best Pigeon's past-auctions page and AfriPigeon's past auctions (each auction's lots
    with their winning amount) count too; the same bird written in each site's own style."""
    refresh.refresh_all(session, build_sources(client))
    now = make_lot(session, 50, lot_key="now50", ring_raw="ZA-26-VPU-4741", source="toppigeon", current_bid=2000)
    session.commit()
    sales = {(x["source"], x["price"], x["auction"]) for x in previous_sales(session, now)}
    # Pigeon Auction House writes "4741 ZA VPU 26" and "R3 200,00"
    assert sales == {("bestpigeon", 4500, "Madeleines Loft"), ("afripigeon", 6000, "Demo Dispersal Sale"),
                     ("pah", 3200, "Pigeon Auction House")}
    afp = next(x for x in previous_sales(session, now) if x["source"] == "afripigeon")
    assert afp["closed_at"].startswith("2026-12-14")


def test_afripigeon_rings_without_country():
    from olr_scout.rings import parse_ring
    from olr_scout.sources.afripigeon import afripigeon_ring

    assert afripigeon_ring("2016 NOVPF 1876") == "ZA-16-NOVPF-1876"
    assert afripigeon_ring("2014 ZA 09263") == "ZA-14-09263"
    assert parse_ring(afripigeon_ring("2026 VPU 4741")).canonical == parse_ring("ZA VPU 4741/26").canonical


def _search_site(web, one_hit: bool):
    """Top Pigeon's search: several hits → a results list; one hit → a jump to that lot's page."""
    import httpx

    from .fakeweb import _file, html

    def search(request):
        if one_hit:
            return httpx.Response(302, headers={"location": "https://toppigeon.co.za/product/lot-1-afrikapro-auction-1-za-2026-port-7829/"})
        return html("toppigeon/past-auctions.html")

    web.add("https://toppigeon.co.za", search)
    web.add("https://toppigeon.co.za/product/lot-1-afrikapro-auction-1-za-2026-port-7829", html("toppigeon/sold-lot.html"))


def _api(monkeypatch, client):
    from fastapi.testclient import TestClient

    from olr_scout import scheduler
    from olr_scout.api import create_app

    monkeypatch.setattr(scheduler, "sources", build_sources(client))
    api = TestClient(create_app(start_scheduler=False))
    api.post("/api/login", json={"password": "test-password"})
    return api


def test_check_earlier_sales_button(session, client, web, monkeypatch):
    """Not every bird automatically: the card's 'Check earlier sales' searches Top Pigeon for
    that one ring (reaching sales older than the past-auctions page)."""
    _search_site(web, one_hit=True)
    lot = make_lot(session, 9, lot_key="live9", source="toppigeon", ring_raw="ZA-26-PORT-7829", current_bid=1000,
                   ends_at=now_utc() + timedelta(days=1))
    session.commit()
    api = _api(monkeypatch, client)
    r = api.post(f"/api/lots/{lot.id}/earlier-sales").json()
    sale = r["sales"][0]
    assert r["found"] == 1 and (sale["price"], sale["auction"], sale["closed_at"][:10]) == (150000, "AfrikaPro Auction 1", "2026-10-25")
    q = [u for u in client.request_log if "?s=" in u or "&s=" in u]
    assert len(q) == 1 and "PORT" in q[0] and "7829" in q[0]
    card = api.get(f"/api/lots/{lot.id}").json()
    assert card["previous_sales"][0]["price"] == 150000 and card["sale_search_at"]


def test_check_keeps_only_this_ring_and_says_why_it_cant(session, client, web, monkeypatch):
    _search_site(web, one_hit=False)
    lot = make_lot(session, 9, lot_key="live9", source="toppigeon", ring_raw="ZA 26 PORT 7829", current_bid=1000,
                   ends_at=now_utc() + timedelta(days=1))
    no_ring = make_lot(session, 10, lot_key="live10", source="toppigeon", current_bid=1000)
    session.commit()
    api = _api(monkeypatch, client)
    # The results page also lists ZA 25 ABC 1234: a different bird, left out
    assert [(x["price"], x["lot_no"]) for x in api.post(f"/api/lots/{lot.id}/earlier-sales").json()["sales"]] == [(12500, 7)]
    assert api.post(f"/api/lots/{no_ring.id}/earlier-sales").status_code == 409
    api.put("/api/sources/toppigeon", json={"enabled": False})
    r = api.post(f"/api/lots/{lot.id}/earlier-sales")
    assert r.status_code == 409 and "switched off" in r.json()["detail"]


def test_suggestions_ordered_by_highest_past_price(session):
    from olr_scout.scoring import engine

    for no, ring, price in ((1, "ZA-25-AAA-1001", 3000), (2, "ZA-25-AAA-1002", 15000), (2, "ZA-25-AAA-1002", 9000)):
        make_lot(session, 100 + price, lot_key=f"sold{price}", ring_raw=ring, status="closed", sale_status="sold",
                 final_price=price, closed_at=now_utc() - timedelta(days=30), description="x")
    for no, ring in ((1, "ZA-25-AAA-1001"), (2, "ZA-25-AAA-1002"), (3, "ZA-25-AAA-1003")):
        make_lot(session, no, lot_key=f"live{no}", ring_raw=ring, current_bid=1000, description="Sire: ZA-23-PORT-1111",
                 ends_at=now_utc() + timedelta(days=1))
    session.commit()
    engine.score_all(session)
    p = {**preferences.load(session), "rank_by": "past_price"}
    order = [x["lot"].lot_no for x in engine.suggestions(session, p)]
    assert order[:2] == [2, 1] and order[-1] == 3  # R15,000 (its highest sale), R3,000, then no earlier sale


def test_check_earlier_sales_for_one_auction_only(session, client, web, monkeypatch):
    from olr_scout.sales import AUCTION_CHECK, check_auction

    _search_site(web, one_hit=False)
    for no, auc, ring in ((1, "afp6", "ZA 26 PORT 7829"), (2, "afp6", "ZA 25 ABC 1234"), (3, "other", "ZA 25 ABC 1235")):
        make_lot(session, no, lot_key=f"l{no}", source="toppigeon", auction_id=auc, auction_name=auc.upper(),
                 ring_raw=ring, current_bid=1000, ends_at=now_utc() + timedelta(days=1))
    session.commit()
    srcs = build_sources(client)
    r = check_auction("toppigeon", "afp6", srcs)
    assert (r["total"], r["done"], r["sold_before"], r["running"]) == (2, 2, 2, False)
    searched = [u for u in client.request_log if "?s=" in u or "&s=" in u]
    assert len(searched) == 2 and not any("1235" in u for u in searched)  # the other auction is left alone
    # Checked this week: a second run skips them
    r = check_auction("toppigeon", "afp6", srcs)
    assert (r["total"], r["skipped"]) == (0, 2)
    assert AUCTION_CHECK["auction"] == "AFP6"
