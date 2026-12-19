import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, RaceChip, BirdSummary, Jackets, Breeding, Lineage, LotCard as Lot } from "../lib/api";
import { countdown, pct, useNow, when, zar } from "../lib/format";

const TIER_TEXT: Record<string, string> = {
  A: "A · raced & verified",
  B: "B · verified parentage",
  C: "C · seller-claimed, unverified",
  D: "D · no usable data",
};

export function TierBadge({ tier }: { tier: Lot["tier"] }) {
  if (!tier) return null;
  return <span className={`badge tier-${tier}`}>{TIER_TEXT[tier]}</span>;
}

/** Value rank (score per R1,000 of the current price), with the bird's last sale price beside
 *  it and how today's price compares: a bird going for far less than it last sold for stands out. */
function ValueBadge({ lot, sales }: { lot: Lot; sales: Sale[] }) {
  const last = sales[0];
  const now = lot.price;
  const vs = last && now ? Math.round(((now - last.price) / last.price) * 100) : null;
  const title = "Value: racing score per R1,000 of the current price, #1 = most score for the money"
    + (last ? `. Last sold for ${zar(last.price)}${last.auction ? ` (${last.auction})` : ""}.` : ". No earlier sale found.");
  return (
    <span className="badge value-badge" title={title}>
      value #{lot.value_rank}
      {last && <> · last sold <b>{zar(last.price)}</b>{vs !== null && (
        <span className={vs <= -25 ? "good" : vs >= 25 ? "warn" : "muted"}>
          {" "}({vs < 0 ? `${-vs}% below` : vs > 0 ? `${vs}% above` : "same"})</span>
      )}</>}
    </span>
  );
}

type Sale = NonNullable<Lot["previous_sales"]>[number];

/** The same bird sold before (latest first), and a button to look it up on Top Pigeon now. */
function PreviousSales({ lot, sales, setSales }: { lot: Lot; sales: Sale[]; setSales: (s: Sale[]) => void }) {
  const [checkedAt, setCheckedAt] = useState<string | null>(lot.sale_search_at ?? null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => setCheckedAt(lot.sale_search_at ?? null), [lot.sale_search_at]);
  const check = async () => {
    setBusy(true);
    setErr("");
    try {
      const r = await api.post<{ sales: Sale[]; searched_at: string }>(`/lots/${lot.id}/earlier-sales`);
      setSales(r.sales);
      setCheckedAt(r.searched_at);
    } catch (e) {
      setErr((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  const day = (iso: string) => new Date(iso).toLocaleDateString("en-ZA", { day: "numeric", month: "short", year: "numeric" });
  const where = (x: Sale) => `${x.auction ?? "earlier auction"}${x.lot_no != null ? `, lot ${x.lot_no}` : ""}${x.closed_at ? ` (${day(x.closed_at)})` : ""}`;
  const button = lot.ring ? (
    <button className="link-button" onClick={check} disabled={busy}
      title="Search Top Pigeon for this ring now (also finds sales older than its past-auctions page)">
      {busy ? "Checking Top Pigeon…" : checkedAt ? "check again" : "Check earlier sales"}
    </button>
  ) : null;
  if (!sales.length) {
    return (
      <div className="small prev-sale muted">
        {checkedAt && !busy ? `No earlier sale found (checked ${day(checkedAt)}) · ` : ""}{button}
        {err && <span className="error"> {err}</span>}
      </div>
    );
  }
  const last = sales[0];
  const title = sales.map((x) => `${zar(x.price)} — ${where(x)}${x.note ? ` · ${x.note}` : ""}`).join("\n");
  return (
    <div className="small prev-sale" title={title}>
      <span className="label">Sold before:</span>{" "}
      <a href={last.url} target="_blank" rel="noopener noreferrer"><b>{zar(last.price)}</b></a> — {where(last)}
      {sales.length > 1 && <span className="muted"> · {sales.length - 1} earlier sale{sales.length > 2 ? "s" : ""} (hover)</span>}
      {" · "}{button}
      {err && <span className="error"> {err}</span>}
    </div>
  );
}

function LastBid({ lot }: { lot: Lot }) {
  const b = lot.last_bid;
  if (!b) return <div className="last-bid muted">No bids yet{lot.starting_bid ? ` · starts at ${zar(lot.starting_bid)}` : ""}</div>;
  return (
    <div className={`last-bid ${lot.you_lead ? "you" : ""}`}>
      Latest bid <b>{zar(b.amount)}</b>
      {b.bidder_shown
        ? <> by <b>{b.bidder || "unknown"}</b>{lot.you_lead ? " (you)" : ""}</>
        : <span className="muted"> · bidder not shown by the site</span>}
      {b.at && <span className="muted"> · {when(b.at)}</span>}
      {b.count !== null && b.count !== undefined && <span className="muted"> · {b.count} bid{b.count === 1 ? "" : "s"}</span>}
    </div>
  );
}

export function Countdown({ iso }: { iso: string | null }) {
  const now = useNow();
  const c = countdown(iso, now);
  return <span className={c.urgent ? "countdown urgent" : "countdown"}>{c.text}</span>;
}

function ordinal(n: number): string {
  const s = ["th", "st", "nd", "rd"], v = n % 100;
  return n + (s[(v - 20) % 10] || s[v] || s[0]);
}

function chipClass(pct: number | null): string {
  if (pct === null) return "chip-miss";
  if (pct <= 0.1) return "chip-top";
  if (pct <= 0.33) return "chip-good";
  return "chip-mid";
}

function BirdBlock({ b, seller, lot }: { b: BirdSummary; seller: string | null; lot: Lot }) {
  const same = (x: string | null) => (x || "").toUpperCase().replace(/[^A-Z0-9]/g, "").replace(/(?<=[A-Z])0+(?=\d)/g, "");
  const differs = lot.ring && same(lot.ring) !== same(b.ring);
  return (
    <div className="bird">
      <div className="small">
        Race results for ring <b>{b.ring}</b> ({b.olr} {b.season})
        {lot.match_confidence === "manual" && <span className="muted"> · matched by you</span>}
      </div>
      {(lot.match_confidence === "fuzzy" || (differs && lot.match_confidence !== "manual")) && (
        <div className="warnline small">
          Loose match: the lot says <b>{lot.ring}</b>. If this is not the same bird, open the lot and choose
          “No results for this bird”.
        </div>
      )}
      <div className="bird-line">
        {b.name && <b>“{b.name}” </b>}
        {[b.colour && `colour ${b.colour}`, b.sex].filter(Boolean).join(" · ")}
      </div>
      <div className="bird-line">
        <span className="label">Breeder (OLR entrant):</span> <b>{b.breeder || "not listed"}</b>
        {b.breeder_country ? ` (${b.breeder_country})` : ""}
        {seller && b.breeder && seller.toLowerCase() !== b.breeder.toLowerCase() && <span className="muted"> · seller: {seller}</span>}
      </div>
      <div className="races" title="Position / birds arrived (hover a race for how many started and time behind the winner). Underlined = one of the 5 longest races.">
        {b.races.map((r) => (
          <span key={r.label + r.name} className={`race ${chipClass(r.pct)} ${r.long ? "long" : ""}`}
            title={`${r.name}${r.km ? ` · ${r.km} km` : ""}${r.winner_speed ? ` · winner ${Math.round(r.winner_speed)} m/min (${r.speed_class ?? "?"} race)` : ""}${r.position ? ` · ${ordinal(r.position)} of ${r.arrived ?? "?"} home` : " · did not arrive"}${r.basketed ? `, ${r.basketed} started` : ""}${r.behind_min != null ? ` · ${behindText(r.behind_min)}` : ""}`}>
            <small>{r.label}</small> {r.position ? `${r.position}/${r.arrived ?? "?"}` : "–"}
          </span>
        ))}
      </div>
      <div className="small muted">
        {b.olr} {b.season}: arrived in {b.arrived_in} of {b.race_count}
        {b.best ? ` · best ${ordinal(b.best.position)} of ${b.best.arrived ?? "?"} (${b.best.label})` : ""}
        {b.long_score !== null ? ` · long races avg top ${pct(b.long_score)}` : ""}
        {b.final_position ? ` · final ${ordinal(b.final_position)}` : ""}
        {finalNote(b)}
        {b.is_ace ? " · ACE" : ""}
      </div>
      <div className="small muted">
        {b.arrival_rate !== null && `Arrived ${Math.round(b.arrival_rate * 100)}% of races`}
        {b.lost_after && (b.lost_after === "never" ? " · never arrived" : ` · not seen after ${b.lost_after}`)}
        {b.hard_score !== null && ` · hardest races avg top ${pct(b.hard_score)}`}
        {b.speed_index !== null && ` · ${(b.speed_index * 100).toFixed(1)}% of winner's speed (long races)`}
      </div>
      <JacketLine j={b.jackets} />
      <Conditions b={b} />
    </div>
  );
}

const JACKET_TEXT: [keyof Jackets["places"], string, string][] = [
  ["blue", "Blue", "Ace pigeon over all races"], ["brown", "Brown", "endurance, races 6–10"], ["green", "Green", "sprint, races 1–5"],
];

/** The bird's official jacket places (AfrikaPro final standings), top first. */
function JacketLine({ j }: { j?: Jackets | null }) {
  if (!j) return null;
  const placed = JACKET_TEXT.filter(([k]) => j.places[k]);
  const title = `${j.olr} ${j.season_year} ${j.final ? "final " : ""}jacket standings (top ${j.top} of each), from the official rankings, ${j.captured}. `
    + JACKET_TEXT.map(([, n, d]) => `${n}: ${d}`).join("; ");
  return (
    <div className="small jackets" title={title}>
      <span className="label">{j.olr} {j.season_year} jackets:</span>{" "}
      {placed.length === 0 ? <span className="muted">outside the top {j.top} of Blue, Brown and Green</span> : (
        <>
          {placed.map(([k, n]) => (
            <span key={k} className={`jacket jacket-${k}${(j.places[k] ?? 999) <= 50 ? " top" : ""}`}>{n} {ordinal(j.places[k]!)}</span>
          ))}
          {placed.length < 3 && <span className="muted"> · {JACKET_TEXT.filter(([k]) => !j.places[k]).map(([, n]) => n).join(", ")} outside top {j.top}</span>}
        </>
      )}
    </div>
  );
}

const SPEED_TEXT: Record<string, string> = { fast: "fast races (likely tailwind)", medium: "medium-speed races", slow: "slow, hard races (likely headwind)" };

function Conditions({ b }: { b: BirdSummary }) {
  const sp = b.best_speed, ds = b.best_distance;
  const fmt = (st: { races: number; avg: number }) => `avg top ${pct(st.avg)} over ${st.races}`;
  const bits: string[] = [];
  if (sp?.best) bits.push(`${SPEED_TEXT[sp.best] ?? sp.best} (${fmt(sp.by[sp.best])})`);
  if (ds?.best) bits.push(`${ds.best} (${fmt(ds.by[ds.best])})`);
  if (!bits.length) {
    if (!sp || !Object.keys(sp.by).length) return null;
    return <div className="small muted">Race conditions: no clear preference this season.</div>;
  }
  return (
    <div className="small conditions" title="Races are classed by the winner's speed against the season's other races (thirds) and by distance. One season gives only a few races per class, and weather is mostly luck — a hint, not a prediction for offspring.">
      <span className="label">Best this season in:</span> {bits.join(" · ")}
    </div>
  );
}

const CONF_TEXT: Record<string, string> = { low: "low confidence", medium: "medium confidence", high: "high confidence" };

function PedigreeClaims({ br }: { br: Breeding }) {
  const p = br.pedigree;
  if (!p) return null;
  const how = p.read_from === "ocr" ? "read from the pedigree image" : p.read_from === "pdf" ? "read from the pedigree PDF"
    : p.read_from === "text" ? "from the listing" : null;
  if (!p.ancestors_named) {
    if (p.read_error) return <div className="muted">Pedigree could not be read: {p.read_error}</div>;
    return p.has_pedigree ? <div className="muted">Pedigree not read yet (read automatically in the background).</div> : null;
  }
  return (
    <div className="muted">
      Pedigree claims ({how}): {p.ancestors_named} ancestor ring(s), {br.ancestors_verified ?? 0} found in OLR results
      {p.claimed_aces ? ` · ${p.claimed_aces} described as aces/winners — unverified, not scored` : ""}
    </div>
  );
}

function BreedingBlock({ br }: { br: Breeding }) {
  if (br.score === null || br.confidence === "none") {
    return (
      <div className="breeding small muted">
        Breeding: no offspring, sibling or verified-ancestor results yet — {br.pedigree?.ancestors_named
          ? "none of the named ancestors raced in the downloaded OLR seasons"
          : "no ancestor rings known"}. Own racing is not used as a breeding score.
        <PedigreeClaims br={br} />
      </div>
    );
  }
  const rec = (label: string, r?: { n: number; aces: number; mean_long: number } | null) =>
    r ? `${label}: ${r.n} raced, ${r.aces} ace${r.aces === 1 ? "" : "s"}, avg long top ${pct(r.mean_long)}` : null;
  const others = (br.ancestors_verified ?? 0) - (br.parents_verified ?? 0);
  const parts = [rec("Offspring", br.progeny), rec("Siblings", br.siblings),
    br.parents_verified ? `${br.parents_verified} parent(s) verified` : null,
    others > 0 ? `${others} other ancestor(s) verified` : null].filter(Boolean);
  return (
    <div className="breeding small">
      <span className="label">Breeding evidence</span> <span className={`badge conf-${br.confidence}`}>{CONF_TEXT[br.confidence]}</span>
      <div className="muted">{parts.join(" · ")}</div>
      <PedigreeClaims br={br} />
    </div>
  );
}

const STATUS_TEXT: Record<string, string> = { verified: "verified", mismatch: "claim mismatch", claimed: "seller-claimed" };

function behindText(min: number) {
  if (min < 0.05) return "race winner";
  if (min < 60) return `${min < 10 ? min.toFixed(1) : Math.round(min)} min behind the winner`;
  return `${Math.floor(min / 60)} h ${Math.round(min % 60)} min behind the winner`;
}

/** Whether the final was leaned on: only when it matches the bird's form in the other long races. */
function finalNote(b: { final_position: number | null; final_trust?: number | null; final_form?: number | null; races: RaceChip[] }) {
  if (b.final_trust == null || b.final_form == null || b.final_trust >= 1) return "";
  const fin = b.races.find((r) => r.final);
  const better = fin?.pct != null ? fin.pct < b.final_form : false;
  const form = `form top ${Math.max(1, Math.round(b.final_form * 100))}% in the other long races`;
  const how = b.final_trust <= 0 ? "counted like any other race" : "counted only partly";
  return better
    ? ` · final looks like a one-off (${form}): ${how}`
    : ` · final well below its form (${form}): ${how}`;
}

function Parents({ l }: { l: Lineage }) {
  return (
    <div className="parents">
      {l.parents.length === 0 && (
        <div className="small muted">Parents: not given in the listing{l.pedigree_url ? " — " : "."}
          {l.pedigree_url && <a href={l.pedigree_url} target="_blank" rel="noopener noreferrer">pedigree ↗</a>}</div>
      )}
      {l.parents.map((p, i) => (
        <div key={i} className="small">
          <span className="label">{p.relation === "parent" ? "Parent" : p.relation === "sire" ? "Sire" : "Dam"}:</span>{" "}
          <b>{p.ring || ""}</b>{p.name ? ` “${p.name}”` : ""}{" "}
          <span className={`badge st-${p.status}`}>{STATUS_TEXT[p.status] || p.status}</span>
          {p.record ? (
            <span className="muted"> {p.record.olr} {p.record.season}{p.record.long_score !== null ? `, long top ${pct(p.record.long_score)}` : ""}
              {p.record.is_ace ? ", ACE" : ""}{p.record.breeder ? `, ${p.record.breeder}` : ""}</span>
          ) : (
            p.ring && <span className="muted"> not in OLR results</span>
          )}
          {p.note && <div className="muted ped-note">“{p.note}” <i>— {p.origin === "text" ? "listing" : "pedigree"}, seller's words</i></div>}
        </div>
      ))}
      {l.families && l.families.length > 0 && (
        <div className="small"><span className="label">Families named:</span>{" "}
          {l.families.map((f) => `${f.name}${f.count > 1 ? ` ×${f.count}` : ""}`).join(", ")}
          <span className="muted"> (seller's claim{l.families.every((f) => f.where === "pedigree") ? ", from the pedigree" : ""})</span></div>
      )}
      {l.highlights && l.highlights.length > 0 && (
        <div className="small">
          <span className="label">From the pedigree:</span>
          {l.highlights.map((h, i) => (
            <div key={i} className="ped-note">
              {h.relation === "grandparent" ? "Grandparent" : "Ancestor"} <b>{h.ring}</b>{h.name ? ` “${h.name}”` : ""}
              {h.note ? ` — ${h.note}` : ""}{" "}
              {h.record
                ? <span className="badge st-verified">raced: {h.record.olr} {h.record.season}{h.record.is_ace ? ", ACE" : ""}{h.record.long_score !== null ? `, long top ${pct(h.record.long_score)}` : ""}</span>
                : <span className="badge st-claimed">not checked</span>}
            </div>
          ))}
        </div>
      )}
      {l.grandparents.total > 0 && (
        <div className="small muted">Grandparents named: {l.grandparents.total} ({l.grandparents.verified} verified in OLR results)</div>
      )}
      {l.other_ancestors && l.other_ancestors.total > 0 && (
        <div className="small muted">Other ancestors in the pedigree (generation unknown): {l.other_ancestors.total} ({l.other_ancestors.verified} verified in OLR results)</div>
      )}
      {l.parents.length > 0 && l.pedigree_url && (
        <div className="small"><a href={l.pedigree_url} target="_blank" rel="noopener noreferrer">Pedigree ↗</a></div>
      )}
    </div>
  );
}

function MyBid({ lot, onChange }: { lot: Lot; onChange?: () => void }) {
  const m = lot.my_bid;
  if (!m) return null;
  const probably = m.match === "masked" ? " (probably you — the site masks names)" : "";
  if (m.status === "leading") {
    return <div className="mybid leading">✔ You lead{m.your_max ? ` · ${zar(m.your_max)}` : ""}{probably}</div>;
  }
  if (m.status === "outbid") {
    return (
      <div className="mybid outbid">
        ✖ Outbid{m.your_max ? ` — your ${zar(m.your_max)}` : ""} · now {zar(m.top)}{m.top_bidder ? ` by ${m.top_bidder}` : ""}{probably}
      </div>
    );
  }
  return (
    <div className="mybid bid">
      You bid on this (marked by hand){" "}
      <button className="linklike" onClick={async () => { await api.post(`/lots/${lot.id}/mybid`, { on: false }); onChange?.(); }}>undo</button>
    </div>
  );
}

export default function LotCard({ lot, onWatch }: { lot: Lot; onWatch?: () => void }) {
  const p = lot.performance as Record<string, unknown> | null;
  const [watched, setWatched] = useState(!!lot.watched);
  // Earlier sales: from the server, or found just now with "Check earlier sales"
  const [sales, setSales] = useState<Sale[]>(lot.previous_sales ?? []);
  useEffect(() => setSales(lot.previous_sales ?? []), [lot.previous_sales]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => setWatched(!!lot.watched), [lot.watched]);
  const watch = async () => {
    setBusy(true);
    setErr("");
    try {
      if (watched) await api.del(`/lots/${lot.id}/watch`);
      else await api.post(`/lots/${lot.id}/watch`, {});
      setWatched(!watched);
      onWatch?.();
    } catch (e) {
      setErr((e as Error).message || "Could not reach OLR Scout — is the black window still open?");
    } finally {
      setBusy(false);
    }
  };
  return (
    <article className={`card ${lot.claim_mismatch ? "mismatch" : ""} ${lot.my_bid ? `mine-${lot.my_bid.status}` : ""}`}>
      <MyBid lot={lot} onChange={onWatch} />
      {lot.match_note?.includes("probably a relative") && <div className="redflag">⚠ {lot.match_note}</div>}
      {lot.claim_mismatch && <div className="redflag">⚠ Claim mismatch: the text says ace/winner but the verified result is mid-field.</div>}
      {lot.lot_no !== null && (
        <div className="lot-head">
          <span className="lotno">Lot {lot.lot_no}</span>
          <span className="lot-auction">{lot.auction_name}</span>
        </div>
      )}
      <div className="card-top">
        {lot.image_url ? <img src={lot.image_url} alt="" loading="lazy" /> : <div className="noimg">no photo</div>}
        <div className="card-main">
          <div className="row wrap">
            <TierBadge tier={lot.tier} />
            {lot.combined?.score != null && (
              <span className="score combined" title={`Combined: ${lot.combined.basis}`}>
                <small>Combined </small>{lot.combined.score.toFixed(0)}
              </span>
            )}
            {lot.score !== null && (
              <span className="score sub" title="Racing score: how this bird (or its verified ancestors) raced">
                <small>Racing </small>{lot.rank_score?.toFixed(0)}
              </span>
            )}
            <span className={`score sub breed ${lot.breeding_score == null ? "none" : ""}`}
              title="Breeding score: offspring, siblings and verified parents in OLR results">
              <small>Breeding </small>{lot.breeding_score == null ? "–" : lot.breeding_score.toFixed(0)}
            </span>
            <span className={`badge match-${lot.match_confidence}`}>match: {lot.match_confidence}{lot.ring_low_confidence ? " (low)" : ""}</span>
            {lot.own_lot && <span className="badge own">your loft</span>}
            {lot.you_lead && <span className="badge lead">you lead</span>}
          </div>
          <Link to={`/lot/${lot.id}`} className="title">{lot.ring || lot.title}{lot.bird_name && !lot.bird ? ` “${lot.bird_name}”` : ""}</Link>
          <div className="muted">
            {lot.lot_no === null ? `${lot.auction_name} · ` : ""}{lot.seller || "seller ?"} · {lot.source}
          </div>
          <LastBid lot={lot} />
          <PreviousSales lot={lot} sales={sales} setSales={setSales} />
          <div className="row wrap price-row">
            <span className={lot.over_max ? "price over" : lot.near_max ? "price near" : "price"}>
              {zar(lot.price)} <small>/ max {zar(lot.max)}</small>
            </span>
            <Countdown iso={lot.ends_at} />
            {lot.reserve_met === false && <span className="badge">reserve not met</span>}
            {lot.value_rank && <ValueBadge lot={lot} sales={sales} />}
          </div>
        </div>
      </div>
      {lot.bird && <BirdBlock b={lot.bird} seller={lot.seller} lot={lot} />}
      {lot.lineage && <Parents l={lot.lineage} />}
      {lot.breeding && <BreedingBlock br={lot.breeding} />}
      <div className="facts">
        {lot.tier === "A" && p && (
          <span>
            family {String(p.family_key ?? "")}: {pct(p.family_rate)} aces{p.small_family_sample ? " (small sample)" : ""}
          </span>
        )}
        {lot.ancestors && (
          <span>ancestors: {lot.ancestors.verified} verified, {lot.ancestors.claimed} claimed{lot.ancestors.mismatch ? `, ${lot.ancestors.mismatch} mismatch` : ""}</span>
        )}
        <span>
          {lot.seller_stat
            ? `Seller: ${lot.seller_stat.sold_raced} sold birds raced, ${lot.seller_stat.sold_raced ? Math.round((lot.seller_stat.aces / lot.seller_stat.sold_raced) * 100) : 0}% aces`
            : "Seller: no OLR record yet"}
        </span>
        {lot.family_tags.length > 0 && (
          <span className="tags">{lot.family_tags.map((t) => <span key={t.name} className={`tag w-${t.weight}`}>{t.name}</span>)}</span>
        )}
      </div>
      <div className="row actions">
        <a className="btn" href={lot.url} target="_blank" rel="noopener noreferrer">Open lot ↗</a>
        <button className={`btn ${watched ? "" : "ghost"}`} onClick={watch} disabled={busy}
          title={watched ? "On your watchlist — click to remove" : "Add to your watchlist"}>
          {busy ? "…" : watched ? "★ Watching" : "☆ Watch"}
        </button>
        {!lot.my_bid && (
          <button className="btn ghost" title="For sites that don't show bidder names: marks your bid and watches the lot"
            onClick={async () => {
              const v = window.prompt("Your bid on this lot (R) — leave empty if unsure:", lot.current_bid ? String(lot.current_bid) : "");
              if (v === null) return;
              await api.post(`/lots/${lot.id}/mybid`, { on: true, amount: v ? Number(v.replace(/[^0-9]/g, "")) || null : null });
              onWatch?.();
            }}>I bid on this</button>
        )}
      </div>
      {err && <div className="small error">{err}</div>}
    </article>
  );
}
