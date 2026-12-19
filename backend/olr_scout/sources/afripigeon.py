"""AfriPigeon (afripigeon.com) — React SPA with a JSON API.

Known: ``GET /api/auctions/active``, ``/api/auctions/upcoming`` and
``/api/auctions/{id}``. The lot-listing endpoint is NOT known
(``/api/auctions/{id}/lots``, ``/api/lots?auctionId=`` and ``/items`` returned
404/errors when checked). Discovery, in order:

1. Read ``/static/js/main.*.js`` and collect ``/api/...`` paths that mention
   lots; try each with the auction id substituted.
2. If none returns a lot list, render the auction page with Playwright and use
   any lot-shaped JSON the page fetches, else scrape the rendered DOM.

The working endpoint is remembered for the process and reported on the
Sources screen so it can be recorded in docs/sources.md.
"""

from __future__ import annotations

import re
from urllib.parse import urljoin

from ..rings import normalise, parse_ring
from ..util.http import SourceUnavailable
from ..util.money import parse_zar
from ..util.timeutil import parse_iso, parse_local_datetime
from .base import Auction, AuctionSource, Lot, clean_text, tag_olr
from .genericjson import first, json_to_lot, looks_like_lot_list
from .render import playwright_available, render
from .woo import soup

_MAIN_JS = re.compile(r"""/static/js/main\.[a-z0-9]+\.js""")
_API_PATH = re.compile(r"""["'`](/api/[A-Za-z0-9_\-/{}$:?=&.]*lot[A-Za-z0-9_\-/{}$:?=&.]*)["'`]""", re.I)
TRIED_AND_FAILED = ["/api/auctions/{id}/lots", "/api/lots?auctionId={id}", "/api/auctions/{id}/items"]


def candidate_endpoints(bundle_js: str) -> list[str]:
    out = []
    for m in _API_PATH.finditer(bundle_js):
        path = m.group(1)
        # Template literal pieces: `/api/auction-lots/${id}` → {id}
        path = re.sub(r"\$\{[^}]*\}|:[A-Za-z_]+", "{id}", path)
        if path.endswith("/") or path.endswith("="):
            path += "{id}"
        if path not in out:
            out.append(path)
    # Paths already shown not to work go last.
    return sorted(out, key=lambda p: p in TRIED_AND_FAILED)


class AfriPigeonSource(AuctionSource):
    key = "afripigeon"
    name = "AfriPigeon"
    base_url = "https://afripigeon.com"
    verified = False

    def __init__(self, client):
        super().__init__(client)
        self.lot_endpoint: str | None = None  # discovered template, e.g. "/api/xyz/{id}"
        self.discovery_log: list[str] = []

    def _auction_list(self, path: str, status: str) -> list[Auction]:
        data = self.client.get_json(self.base_url + path)
        rows = data if isinstance(data, list) else first(data, "auctions", "data", default=[]) or []
        out = []
        for r in rows:
            aid = str(first(r, "id", "auction_id"))
            name = clean_text(first(r, "auction_name", "name", default=f"Auction {aid}")) or aid
            olr, year = tag_olr(name)
            fc = parse_local_datetime(f"{r.get('first_lot_end_date', '')} {r.get('first_lot_end_time', '')}")
            out.append(Auction(self.key, aid, name, url=f"{self.base_url}/auctions/{aid}",
                               seller=first(r, "seller_name", "seller"), status=status,
                               lot_count=first(r, "lot_count", "lots_count"), first_close=fc,
                               olr_tag=olr, olr_year=year, extra={"raw": r}))
        return out

    def fetch_active(self) -> list[Auction]:
        auctions = self._auction_list("/api/auctions/active", "live")
        try:
            auctions += self._auction_list("/api/auctions/upcoming", "upcoming")
        except SourceUnavailable:
            pass
        return auctions

    # ----------------------------------------------------------- discovery
    def discover_lot_endpoint(self, auction_id: str) -> str | None:
        html = self.client.get_text(self.base_url + "/auctions")
        m = _MAIN_JS.search(html)
        if not m:
            self.discovery_log.append("main.*.js not referenced from /auctions")
            return None
        js = self.client.get_text(urljoin(self.base_url, m.group(0)))
        for tmpl in candidate_endpoints(js):
            if "{id}" not in tmpl:
                continue
            url = self.base_url + tmpl.format(id=auction_id)
            resp = self.client.get(url)
            ok = resp.status_code == 200 and "json" in resp.headers.get("content-type", "")
            self.discovery_log.append(f"{tmpl} → HTTP {resp.status_code}")
            if ok and looks_like_lot_list(resp.json()) is not None:
                self.lot_endpoint = tmpl
                return tmpl
        return None

    def fetch_lots(self, auction: Auction) -> list[Lot]:
        # Seen live (Dec 2026): the auction itself, /api/auctions/{id}, carries its lots.
        try:
            rows = self._auction_lots(auction.auction_id)
        except SourceUnavailable:
            rows = None
        if rows is not None:
            return [self._detail_lot(r, auction.auction_id, auction.name, auction.seller, auction.olr_tag,
                                     auction.olr_year) for r in rows]
        if self.lot_endpoint is None:
            self.discover_lot_endpoint(auction.auction_id)
        if self.lot_endpoint:
            data = self.client.get_json(self.base_url + self.lot_endpoint.format(id=auction.auction_id))
            rows = looks_like_lot_list(data) or []
            return [self._to_lot(r, auction) for r in rows]
        # Fallback: render the auction page.
        if not playwright_available():
            raise SourceUnavailable(
                "AfriPigeon lot endpoint not found in the JS bundle and Playwright is not installed; "
                "see docs/sources.md §AfriPigeon"
            )
        page = render(auction.url or f"{self.base_url}/auctions/{auction.auction_id}")
        for url, data in page["json"]:
            rows = looks_like_lot_list(data)
            if rows:
                path = url.replace(self.base_url, "")
                self.discovery_log.append(f"lot JSON seen while rendering: {path}")
                if auction.auction_id in path:
                    self.lot_endpoint = path.replace(auction.auction_id, "{id}")
                return [self._to_lot(r, auction) for r in rows]
        return self._from_dom(page["html"], auction)

    def _auction_lots(self, auction_id: str) -> list[dict] | None:
        data = self.client.get_json(f"{self.base_url}/api/auctions/{auction_id}")
        a = data.get("auction") if isinstance(data, dict) else None
        rows = a.get("lots") if isinstance(a, dict) else None
        return rows if isinstance(rows, list) else None

    def _detail_lot(self, r: dict, auction_id: str, auction_name: str | None, seller: str | None,
                    olr_tag: str | None = None, olr_year: int | None = None) -> Lot:
        desc = clean_text(r.get("description") or "") or ""
        first_line = desc.split("\n")[0][:200] if desc else ""
        ring = afripigeon_ring(r.get("ring_number"))
        closed = bool(r.get("is_closed")) or bool(r.get("closed_at"))
        final = parse_zar(r.get("winning_amount") or r.get("final_bid_amount"))
        lot = Lot(
            source=self.key, auction_id=str(auction_id), auction_name=auction_name, lot_key=str(r.get("id")),
            url=f"{self.base_url}/auctions/{auction_id}",
            title=f"Lot {r.get('lot_number')} – {ring or ''} {first_line}".strip(), seller=seller,
            ring_raw=ring, ring_norm=normalise(ring) if ring else None,
            description=desc or None,
            current_bid=final if closed else parse_zar(r.get("current_bid")),
            starting_bid=parse_zar(r.get("opening_bid")),
            bid_count=_int(r.get("bid_count")),
            ends_at=parse_iso(r.get("end_time")) if r.get("end_time") else None,
            image_url=urljoin(self.base_url, r["photo_url"]) if r.get("photo_url") else None,
            pedigree_url=urljoin(self.base_url, r["pedigree_url"]) if r.get("pedigree_url") else None,
            status="closed" if closed else "live",
            olr_tag=olr_tag, olr_year=olr_year,
        )
        if ring:
            pr = parse_ring(ring)
            if pr:
                lot.year = pr.year
        lot.extra = {"lot_number": r.get("lot_number"),
                     "closed_at": r.get("closed_at"), "final": final}
        lot.detail_loaded = True
        return lot

    def fetch_past(self, max_auctions: int = 40) -> list[Lot]:
        """Finished auctions (newest first) with each lot's winning amount and closing time."""
        out: list[Lot] = []
        offset, seen = 0, 0
        while seen < max_auctions:
            data = self.client.get_json(f"{self.base_url}/api/auctions/past", params={"limit": 12, "offset": offset})
            rows = (data or {}).get("auctions") or []
            if not rows:
                break
            for a in rows:
                seen += 1
                lots = self._auction_lots(str(a["id"])) or []
                for r in lots:
                    lot = self._detail_lot(r, str(a["id"]), clean_text(a.get("auction_name")), a.get("seller_name"))
                    lot.status = "closed"
                    lot.extra["sale_at"] = r.get("closed_at") or a.get("closed_at")
                    out.append(lot)
            offset += len(rows)
            if offset >= int((data or {}).get("total") or 0):
                break
        return out

    def _to_lot(self, r: dict, auction: Auction) -> Lot:
        lot = json_to_lot(r, self.key, auction.auction_id, auction.name, auction.url or self.base_url, auction.seller)
        lot.olr_tag, lot.olr_year = auction.olr_tag, auction.olr_year
        if r.get("id"):
            lot.url = f"{self.base_url}/auctions/{auction.auction_id}"
        return lot

    def _from_dom(self, html: str, auction: Auction) -> list[Lot]:
        s = soup(html)
        lots = []
        for card in s.select("[class*=lot-card], [class*=LotCard], [data-lot-id]"):
            text = card.get_text("\n", strip=True)
            lots.append(json_to_lot({"title": text.split("\n")[0], "description": text,
                                     "id": card.get("data-lot-id") or text[:60]},
                                    self.key, auction.auction_id, auction.name, auction.url or self.base_url, auction.seller))
        return lots


_AFP_RING = re.compile(r"^\s*((?:19|20)\d{2})\s+([A-Z][A-Z&]{0,11})\s+(\d{1,8})\s*$", re.I)


def afripigeon_ring(raw) -> str | None:
    """AfriPigeon writes rings without the country, full year first: "2016 NOVPF 1876",
    "2014 ZA 09263". It is a South African site, so these are ZA rings, written the way the
    OLR results do: ZA-16-NOVPF-1876, ZA-14-09263. Anything else is kept as given."""
    raw = clean_text(str(raw or "")) or None
    if not raw:
        return None
    m = _AFP_RING.match(raw)
    if not m:
        return raw
    year, club, number = m.group(1)[2:], m.group(2).upper(), m.group(3)
    return f"ZA-{year}-{number}" if club == "ZA" else f"ZA-{year}-{club}-{number}"


def _int(v) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None

