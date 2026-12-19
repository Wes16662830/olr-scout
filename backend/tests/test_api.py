import pytest
from fastapi.testclient import TestClient

from olr_scout import refresh
from olr_scout.api import create_app
from olr_scout.sources.registry import build_sources


@pytest.fixture()
def api(session, client):
    refresh.refresh_all(session, build_sources(client))
    app = create_app(start_scheduler=False)
    return TestClient(app)


def login(api):
    r = api.post("/api/login", json={"password": "test-password"})
    assert r.status_code == 200


def test_requires_login(api):
    assert api.get("/api/suggestions").status_code == 401
    assert api.post("/api/login", json={"password": "nope"}).status_code == 401


def test_suggestions_settings_export(api):
    login(api)
    r = api.get("/api/suggestions")
    assert r.status_code == 200
    items = r.json()["items"]
    assert items and all(i["price"] <= i["max"] for i in items)
    assert all(i["tier"] in ("A", "B", "C") for i in items)
    s = api.get("/api/settings").json()
    s["max_bid"] = 1000
    assert api.put("/api/settings", json=s).json()["max_bid"] == 1000
    assert all(i["price"] <= 1000 for i in api.get("/api/suggestions").json()["items"])
    csv = api.get("/api/export.csv")
    assert csv.status_code == 200 and csv.text.startswith("Tier,Combined,Racing,Breeding")
    assert api.get("/api/export.xlsx").content[:2] == b"PK"
    wa = api.get("/api/export/whatsapp").text
    assert wa.startswith("*OLR Scout suggestions*") and "```" in wa


def test_lot_detail_watch_and_sources(api):
    login(api)
    lots = api.get("/api/lots").json()
    lid = lots[0]["id"]
    d = api.get(f"/api/lots/{lid}").json()
    assert "price_history" in d and "claims" in d
    assert api.post(f"/api/lots/{lid}/watch", json={"closes_in": [30, 10]}).json()["ok"]
    assert api.get("/api/watchlist").json()[0]["lot"]["id"] == lid
    srcs = {x["key"]: x for x in api.get("/api/sources").json()}
    assert set(srcs) == {"toppigeon", "elite", "bestpigeon", "afripigeon", "pah", "benzing"}
    assert srcs["pah"]["status"] == "empty"
    assert api.get("/api/closing?hours=99999").status_code == 200


def test_inventory_and_plan(api):
    login(api)
    r = api.post("/api/inventory", json={"ring": "ZA 2024 PORT 1", "sex": "hen", "family": "Alpha Lofts"})
    assert r.status_code == 200
    plan = api.post("/api/builder/plan", json={"pairs": 2, "budget": 10000, "core_families": []}).json()
    assert plan["total_max"] <= 10000


def test_export_limited_to_selected_auctions(api):
    login(api)
    items = api.get("/api/suggestions").json()["items"]
    keys = sorted({f"{i['source']}:{i['auction_id']}" for i in items})
    assert len(keys) >= 2
    one = keys[0]
    csv_all = api.get("/api/export.csv").text.strip().splitlines()
    csv_one = api.get("/api/export.csv", params={"auctions": one}).text.strip().splitlines()
    expected = sum(1 for i in items if f"{i['source']}:{i['auction_id']}" == one)
    assert len(csv_one) - 1 == expected < len(csv_all) - 1


def test_card_shows_latest_bid_and_bidder(api):
    login(api)
    cards = {c["title"]: c for c in api.get("/api/lots").json()}
    tp = next(c for t, c in cards.items() if "7829 (C) – Kittel" in t)
    assert tp["last_bid"]["amount"] == 3500 and tp["last_bid"]["bidder"] == "GeForce RTX"
    assert tp["last_bid"]["at"] and tp["last_bid"]["count"] == 3 and tp["last_bid"]["bidder_shown"]
    elite = next(c for c in cards.values() if c["source"] == "elite" and c["current_bid"] == 1200)
    assert elite["last_bid"] == {"amount": 1200, "bidder": None, "at": None, "count": 4, "bidder_shown": False}


def test_best_race_conditions(session):
    from olr_scout.models import BirdResult, Flight
    from olr_scout.serialize import bird_summary

    from .helpers import make_season

    # 6 races at 100..600 km; the bird is near the top in the slow races, mid-field in the fast ones.
    _, birds = make_season(session, "AfrikaPro", 2026, {
        "ZA-26-100": ("A Lofts", [50, 50, 50, 2, 3, 1]),
        "ZA-26-999": ("Winner Lofts", [1, 1, 1, 1, 1, 1]),  # carries each race's winning speed
    }, pad=10)
    bird, winner = birds["ZA-26-100"], birds["ZA-26-999"]
    flights = session.query(Flight).filter(Flight.season_id == bird.season_id).order_by(Flight.id).all()
    for f, sp in zip(flights, [1600, 1550, 1500, 1100, 1050, 1000]):  # races 4-6 were slow
        r = session.query(BirdResult).filter_by(bird_id=winner.id, flight_id=f.id).one()
        r.speed = sp
    session.flush()
    out = bird_summary(session, bird)
    assert out["best_speed"]["best"] == "slow"
    assert out["best_speed"]["by"]["slow"]["races"] == 2  # thirds of 6 races: the 2 slowest
    assert [r["speed_class"] for r in out["races"]] == ["fast", "fast", "medium", "medium", "slow", "slow"]
    assert out["best_distance"]["best"] == "450 km +"


def test_after_an_update_the_browser_never_keeps_a_stale_page(api, tmp_path):
    """Seen live: after update-windows the browser reused its saved page, which named the
    previous build's script (404) — a blank screen. The page must never be cached, and a
    request for a replaced script reloads the page once."""
    from pathlib import Path

    dist = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if not (dist / "index.html").exists():
        import pytest

        pytest.skip("frontend not built")
    assert api.get("/").headers["cache-control"] == "no-cache"
    assert api.get("/sw.js").headers["cache-control"] == "no-cache"
    built = next((dist / "assets").glob("*.js")).name
    assert "immutable" in api.get(f"/assets/{built}").headers["cache-control"]
    old = api.get("/assets/index-ChAW9hF7.js")
    assert old.status_code == 200 and "location.reload" in old.text and old.headers["cache-control"] == "no-store"
    assert api.get("/assets/missing.css").status_code == 404


def test_no_app_folder_is_skipped_by_the_windows_updater():
    """update-windows copies the new version with robocopy /XD <names>, skipping every folder
    of those names (the user's database is in backend/data). An app folder with such a name
    never reaches the user: the jacket standings in olr_scout/data didn't."""
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    bat = (root / "update-windows.bat").read_text(encoding="utf-8", errors="replace")
    skipped = set(re.search(r"/XD\s+(.+?)\s+/XF", bat).group(1).split())
    shipped = [p for base in ("backend/olr_scout", "frontend/src", "frontend/public")
               for p in (root / base).rglob("*") if p.is_dir() and "__pycache__" not in p.parts]
    clashes = [str(p.relative_to(root)) for p in shipped if p.name in skipped]
    assert not clashes, f"update-windows skips these folders: {clashes}"


def test_watch_flag_on_cards_and_clearing_alerts(api, session):
    """Watch showed no change on the card, and alerts could only be greyed out."""
    from olr_scout.models import Alert, Lot

    login(api)
    lot_id = api.get("/api/suggestions").json()["items"][0]["id"]
    assert not next(i for i in api.get("/api/suggestions").json()["items"] if i["id"] == lot_id)["watched"]
    assert api.post(f"/api/lots/{lot_id}/watch", json={}).status_code == 200
    assert next(i for i in api.get("/api/suggestions").json()["items"] if i["id"] == lot_id)["watched"]
    session.add(Alert(lot_id=lot_id, kind="closing", dedupe="t", message="closes soon"))
    session.commit()
    assert len(api.get("/api/alerts?unread=true").json()) == 1
    assert api.post("/api/alerts/clear").json()["cleared"] == 1
    assert api.get("/api/alerts").json() == [] and api.get("/api/alerts?unread=true").json() == []
    assert session.query(Alert).count() == 1  # kept, so the same alert isn't raised again


def test_switching_an_auction_site_off(api, session, client):
    """Settings → Auction sites: an off site is not contacted and its lots leave the lists."""
    from olr_scout import refresh
    from olr_scout.sources.registry import build_sources

    login(api)
    items = api.get("/api/suggestions").json()["items"]
    site = items[0]["source"]
    watched = next(i["id"] for i in items if i["source"] == site)
    api.post(f"/api/lots/{watched}/watch", json={})
    assert api.put(f"/api/sources/{site}", json={"enabled": False}).json()["enabled"] is False
    assert next(x for x in api.get("/api/sources").json() if x["key"] == site)["enabled"] is False
    assert all(i["source"] != site for i in api.get("/api/suggestions").json()["items"])
    assert all(a["source"] != site for a in api.get("/api/suggestions").json()["auctions"])
    closing = [l for g in api.get("/api/closing?hours=500").json() for l in g["lots"]]
    assert all(l["source"] != site for l in closing)
    w = next(r for r in api.get("/api/watchlist").json() if r["lot"]["id"] == watched)
    assert w["watch"]["site_off"] is True  # kept on the watchlist, marked
    n = len(client.request_log)
    refresh.refresh_all(session, build_sources(client))
    from urllib.parse import urlsplit

    from olr_scout.sources.registry import ADAPTERS

    host = urlsplit(next(c.base_url for c in ADAPTERS if c.key == site)).netloc
    others = [u for u in client.request_log[n:] if urlsplit(u).netloc != host]
    assert others and not [u for u in client.request_log[n:] if urlsplit(u).netloc == host]
    assert api.put(f"/api/sources/{site}", json={"enabled": True}).json()["enabled"] is True
    assert any(i["source"] == site for i in api.get("/api/suggestions").json()["items"])
    assert api.put("/api/sources/nope", json={"enabled": False}).status_code == 404


def test_switched_off_site_raises_no_banner_and_display_settings_skip_rescoring(api, session, monkeypatch):
    from olr_scout import api as api_mod
    from olr_scout.models import SourceHealth

    login(api)
    session.merge(SourceHealth(source_id="elite", status="degraded", message="blocked: bot challenge", detail={}))
    session.commit()
    assert any(b["source"] == "elite" for b in api.get("/api/suggestions").json()["banners"])
    api.put("/api/sources/elite", json={"enabled": False})
    assert not any(b["source"] == "elite" for b in api.get("/api/suggestions").json()["banners"])
    calls = []
    monkeypatch.setattr(api_mod, "_rescore_in_background", lambda: calls.append(1))
    p = api.get("/api/settings").json()
    api.put("/api/settings", json={**p, "rank_by": "jacket_brown", "max_bid": 4000})
    assert calls == []  # order and budget only: nothing to re-score
    api.put("/api/settings", json={**p, "weights": {**p["weights"], "hard": 20}})
    assert calls == [1]


def test_start_windows_rebuilds_a_venv_whose_python_is_gone():
    """Seen live: 'No Python at ...Python312\\python.exe' — .venv was made from a Python that
    was later removed, and start-windows went straight to updating packages with it."""
    from pathlib import Path

    bat = (Path(__file__).resolve().parents[2] / "start-windows.bat").read_bytes()
    assert b"\r\n" in bat and b"\n" not in bat.replace(b"\r\n", b"")  # CRLF only: cmd misreads labels otherwise
    text = bat.decode("ascii")
    health = text.index('".venv\\Scripts\\python.exe" -c "pass" >nul 2>&1 || goto :rebuild')
    assert health < text.index("goto :packages") and health < text.index("goto :screens")
    assert ":rebuild" in text and ":fresh" in text


def test_start_windows_handles_port_8000_in_use():
    """Seen live: '[Errno 10048] … 127.0.0.1:8000' — an earlier OLR Scout still running.
    start-windows now opens the running one, or names what holds the port, before starting."""
    from pathlib import Path

    text = (Path(__file__).resolve().parents[2] / "start-windows.bat").read_bytes().decode("ascii")
    run = text.index("-m uvicorn")
    assert text.index("goto :already") < run and text.index("goto :portbusy") < run
    assert ":already\r\n" in text and ":portbusy\r\n" in text
    assert not [l for l in text.split("\r\n") if l.lstrip().lower().startswith("echo") and any(c in l for c in "<>|")]
