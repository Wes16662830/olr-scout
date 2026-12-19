"""Top Pigeon (toppigeon.co.za) — WooCommerce with an auction plugin.

Each sub-category of "Active Auctions" is one auction. Close times are sequential
with anti-sniping extensions, so the end time is always read from the lot page.
"""

from __future__ import annotations

import re

from ..rings import normalise, parse_ring
from ..scoring.pedigree import own_ring
from .base import Auction, AuctionSource, Lot, parse_sex, tag_olr
from .woo import lot_number, parse_category_page, parse_product_page

MAX_PAGES = 30


class TopPigeonSource(AuctionSource):
    key = "toppigeon"
    name = "Top Pigeon"
    base_url = "https://toppigeon.co.za"
    root = "https://toppigeon.co.za/product-category/active-auctions/"
    # The latest ~800 finished lots with their winning bids (older ones drop off as new
    # auctions end), read once a day to build a sale history. A big, slow page (~1 min).
    past_url = "https://toppigeon.co.za/past-auctions/"
    verified = False  # structure described from manual inspection; fixtures are synthetic until recorded

    def fetch_active(self) -> list[Auction]:
        html = self.client.get_text(self.root)
        subcats, products, _ = parse_category_page(html, self.base_url)
        auctions: list[Auction] = []
        seen: set[str] = set()
        queue = list(subcats)
        depth = {c.url: 0 for c in subcats}
        while queue:
            c = queue.pop(0)
            if c.url in seen:
                continue
            seen.add(c.url)
            # A sub-category may itself have sub-categories (one level deeper is enough).
            sub_html = None
            if depth.get(c.url, 0) == 0:
                try:
                    sub_html = self.client.get_text(c.url)
                    inner, inner_products, _ = parse_category_page(sub_html, self.base_url)
                except Exception:
                    inner, inner_products = [], []
                if inner and not inner_products:
                    for i in inner:
                        depth[i.url] = 1
                        queue.append(i)
                    continue
            olr, year = tag_olr(c.name)
            auctions.append(
                Auction(
                    self.key, c.url, c.name, url=c.url, lot_count=c.count, olr_tag=olr, olr_year=year,
                    status="upcoming" if "upcoming" in c.name.lower() or "pre-bid" in c.name.lower() else "live",
                    extra={"page1": sub_html} if sub_html else {},
                )
            )
        if not auctions and products:
            auctions.append(Auction(self.key, self.root, "Active Auctions", url=self.root))
        return auctions

    def fetch_lots(self, auction: Auction) -> list[Lot]:
        lots: list[Lot] = []
        url = auction.url
        pages = 0
        while url and pages < MAX_PAGES:
            pages += 1
            # Page 1 was already downloaded while listing the auctions.
            html = auction.extra.pop("page1", None) if pages == 1 else None
            html = html or self.client.get_text(url)
            _, products, url = parse_category_page(html, self.base_url)
            for p in products:
                lot = Lot(
                    source=self.key,
                    auction_id=auction.auction_id,
                    auction_name=auction.name,
                    lot_key=p.url,
                    url=p.url,
                    title=p.title,
                    lot_no=lot_number(p.title),
                    current_bid=p.price if p.price_kind in ("current", "winning") else None,
                    starting_bid=p.price if p.price_kind == "starting" else None,
                    image_url=p.image_url,
                    status="closed" if p.ended else auction.status,
                )
                olr, year = tag_olr(p.title)
                lot.olr_tag = olr or auction.olr_tag
                lot.olr_year = year or auction.olr_year
                # The bird's own ring: not a relative the title names ("Son of ZA-24-…").
                ring = own_ring(p.title)
                if ring:
                    lot.ring_raw, lot.year = ring.raw, ring.year
                    lot.sex = (parse_ring(p.title) or ring).sex
                    lot.ring_norm = normalise(ring.raw)
                if self.need_detail(lot):
                    lot = self._load_detail(lot)
                lots.append(lot)
                self.tick(auction=auction.name, done=len(lots), total=auction.lot_count)
        return lots

    def _load_detail(self, lot: Lot) -> Lot:
        html = self.client.get_text(lot.url)
        page = parse_product_page(html, self.base_url, hints=[lot.ring_raw])
        lot.detail_loaded = True
        lot.ends_at = page.ends_at
        if page.price is not None:
            if page.price_kind == "starting":
                lot.starting_bid, lot.current_bid = page.price, lot.current_bid
            else:
                lot.current_bid = page.price
        lot.reserve_met = page.reserve_met
        lot.bids = page.bids
        lot.bid_count = len(page.bids) if page.bids else lot.bid_count
        lot.description = page.description
        lot.pedigree_text = page.description
        lot.pedigree_url = page.pedigree_url
        lot.image_url = page.image_url or lot.image_url
        if page.ended:
            lot.status = "closed"
        attrs = page.attributes
        lot.sex = lot.sex or parse_sex(attrs.get("sex") or attrs.get("gender")) or parse_sex(lot.title)
        m = re.search(r"(?:19|20)\d{2}", attrs.get("year") or "")
        if m:
            lot.year = lot.year or int(m.group(0))
        lot.colour = attrs.get("colour") or attrs.get("color")
        lot.bloodline = attrs.get("bloodline") or attrs.get("strain")
        # A ring field on the lot page is the seller's statement of this bird's ring: it wins
        # over the title. Otherwise the summary text, again skipping rings of relatives.
        field_ring = parse_ring(attrs.get("ring") or attrs.get("ring number") or "")
        if field_ring:
            lot.ring_raw, lot.ring_norm = field_ring.raw, normalise(field_ring.raw)
            lot.year = field_ring.year or lot.year
        elif not lot.ring_raw:
            ring = own_ring(page.summary_text)
            if ring:
                lot.ring_raw, lot.ring_norm, lot.year = ring.raw, normalise(ring.raw), lot.year or ring.year
        if lot.lot_no is None:
            lot.lot_no = lot_number(page.title, page.summary_text)
        lot.seller = lot.seller or attrs.get("seller") or attrs.get("breeder")
        return lot

    def refresh_lot(self, lot: Lot) -> Lot | None:
        return self._load_detail(lot)

    def fetch_past(self) -> list[Lot]:
        """Finished lots from the past-auctions page: title, ring, winning bid (None: unsold)."""
        html = self.client.get_text(self.past_url, timeout=150)
        _, products, _ = parse_category_page(html, self.base_url)
        out = []
        for p in products:
            if not p.ended:
                continue
            m = _PAST_AUCTION.match(p.title or "")
            auction = clean_auction(m.group(1)) if m else "Top Pigeon past auctions"
            lot = Lot(source=self.key, auction_id="past:" + re.sub(r"[^a-z0-9]+", "-", auction.lower()).strip("-"),
                      auction_name=auction, lot_key=p.url, url=p.url, title=p.title, lot_no=lot_number(p.title),
                      current_bid=p.price if p.price_kind in ("current", "winning") else None,
                      image_url=p.image_url, status="closed")
            olr, year = tag_olr(p.title)
            lot.olr_tag, lot.olr_year = olr, year
            ring = own_ring(p.title)
            if ring:
                lot.ring_raw, lot.ring_norm, lot.year = ring.raw, normalise(ring.raw), ring.year
            out.append(lot)
        return out


    def search_sales(self, ring_raw: str) -> list[Lot]:
        """Earlier sales of one ring, found with the site's own search (reaches far further back
        than the past-auctions page). One match: the site jumps to that lot's page; several: a
        results list. Only finished lots with a winning bid and exactly this ring are kept."""
        target = parse_ring(ring_raw)
        if target is None:
            return []
        number = str(target.number_int) if target.number_int is not None else (target.number or "")
        query = f"{target.club} {number}" if target.club else number
        if len(number) < 3:
            return []  # too short a search: would list half the site
        resp = self.client.get(self.base_url + "/", params={"s": query, "post_type": "product"}, timeout=120)
        if resp.status_code >= 400:
            return []
        found = []
        if "/product/" in str(resp.url):
            page = parse_product_page(resp.text, self.base_url)
            if page.title and page.price_kind == "winning":
                at = max((b["at"] for b in page.bids or [] if b.get("at")), default=None)
                found.append((str(resp.url), page.title, page.price, at, page.image_url))
        else:
            _, products, _ = parse_category_page(resp.text, self.base_url)
            for p in products:
                if p.price_kind == "winning":
                    found.append((p.url, p.title, p.price, None, p.image_url))
        out = []
        for url, title, price, at, image in found:
            r = own_ring(title)
            if r is None or r.canonical != target.canonical:
                continue
            m = _PAST_AUCTION.match(title)
            auction = clean_auction(m.group(1)) if m else "Top Pigeon"
            lot = Lot(source=self.key, auction_id="past:" + re.sub(r"[^a-z0-9]+", "-", auction.lower()).strip("-"),
                      auction_name=auction, lot_key=url, url=url, title=title, lot_no=lot_number(title),
                      current_bid=price, image_url=image, status="closed",
                      ring_raw=r.raw, ring_norm=normalise(r.raw), year=r.year)
            lot.extra = {"sale_at": at.isoformat() if at else None}
            out.append(lot)
        return out


# "ZZ..LOT 199 VIC FALLS AUCTION 2- Karoo Million-ZA25 …" / ".LOT 1 BENEKE LOFTS – ZA 26 …"
_PAST_AUCTION = re.compile(r"^\W*(?:ZZ\W*)?LOT\s*\d+\s+(.+?)\s*[-–—]", re.I)


def clean_auction(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip(" -–—").title().replace("Afrikapro", "AfrikaPro")

