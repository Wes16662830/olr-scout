export class AuthError extends Error {}

/** Built with VITE_DEMO=1 (the GitHub Pages build): no backend, synthetic snapshot. */
export const DEMO = import.meta.env.VITE_DEMO === "1";
const API_BASE = (import.meta.env.VITE_API_BASE as string | undefined) || "";

async function req<T>(method: string, path: string, body?: unknown): Promise<T> {
  if (DEMO) return (await import("../demo/mock")).demoRequest<T>(method, path, body);
  // Never wait forever: say so if OLR Scout doesn't answer (busy or the black window closed).
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), method === "GET" ? 90_000 : 30_000);
  let r: Response;
  try {
    r = await fetch(`${API_BASE}/api${path}`, {
      method,
      credentials: "same-origin",
      headers: body !== undefined ? { "Content-Type": "application/json" } : undefined,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: ctrl.signal,
    });
  } catch (e) {
    throw new Error((e as Error).name === "AbortError"
      ? "OLR Scout didn't answer in time — it may be busy refreshing. Try again in a minute."
      : "Can't reach OLR Scout — is the black window still open?");
  } finally {
    clearTimeout(timer);
  }
  if (r.status === 401) throw new AuthError("login required");
  if (!r.ok) {
    let msg = `${r.status}`;
    try {
      const j = await r.json();
      msg = j.detail || j.message || msg;
    } catch {
      /* not json */
    }
    throw new Error(msg);
  }
  const ct = r.headers.get("content-type") || "";
  return (ct.includes("json") ? r.json() : r.text()) as Promise<T>;
}

export const api = {
  get: <T>(p: string) => req<T>("GET", p),
  post: <T>(p: string, b: unknown = {}) => req<T>("POST", p, b),
  put: <T>(p: string, b: unknown) => req<T>("PUT", p, b),
  del: <T>(p: string) => req<T>("DELETE", p),
};

export type Tag = { name: string; weight: string };

export interface LotCard {
  id: number;
  found_by?: string[];
  watched?: boolean;
  source: string;
  auction_id: string;
  auction_name: string | null;
  seller: string | null;
  lot_no: number | null;
  title: string;
  ring: string | null;
  sex: string | null;
  year: number | null;
  bloodline: string | null;
  current_bid: number | null;
  starting_bid: number | null;
  reserve_price: number | null;
  reserve_met: boolean | null;
  bid_count: number | null;
  price: number | null;
  max: number;
  near_max: boolean;
  over_max: boolean;
  ends_at: string | null;
  url: string;
  image_url: string | null;
  status: string;
  olr_tag: string | null;
  tier: "A" | "B" | "C" | "D" | null;
  score: number | null;
  rank_score: number | null;
  tier_label: string | null;
  match_confidence: string;
  match_note: string | null;
  ring_low_confidence: boolean;
  family_tags: Tag[];
  claim_mismatch: boolean;
  own_lot: boolean;
  you_lead: boolean;
  ancestors: { verified: number; mismatch: number; claimed: number } | null;
  seller_stat: { sold_raced: number; aces: number; ace_rate: number; factor: number } | null;
  performance: Record<string, unknown> | null;
  performance_claims: string | null;
  value_rank?: number | null;
  bird_name?: string | null;
  breeding_score?: number | null;
  breeding?: Breeding | null;
  combined?: { score: number | null; racing_share: number | null; breeding_share: number | null; basis: string } | null;
  my_bid?: { status: "leading" | "outbid" | "bid"; your_max: number | null; match: "exact" | "masked" | "manual";
    top: number | null; top_bidder: string | null } | null;
  sale_search_at?: string | null;
  previous_sales?: { lot_id: number; price: number; auction: string | null; lot_no: number | null; source: string;
    url: string; closed_at: string | null; note: string | null }[];
  last_bid?: { amount: number; bidder: string | null; at: string | null; count: number | null; bidder_shown: boolean } | null;
  bird?: BirdSummary | null;
  lineage?: Lineage;
}

export interface RaceChip { label: string; name: string; km: number | null; position: number | null; arrived: number | null; basketed?: number | null; behind_min?: number | null; pct: number | null; long: boolean; final: boolean;
  winner_speed?: number | null; speed_class?: string | null; distance_band?: string | null }
export interface Jackets {
  olr: string; season_year: number; final: boolean; top: number; source: string; captured: string;
  places: { blue?: number; green?: number; brown?: number };
}
export interface BirdSummary {
  jackets?: Jackets | null;
  ring: string; name: string | null; colour: string | null; sex: string | null;
  breeder: string | null; breeder_country: string | null; olr: string; season: number; registered: number | null;
  races: RaceChip[]; arrived_in: number; race_count: number;
  best: { label: string; position: number; arrived: number | null } | null;
  is_ace: boolean; long_score: number | null; final_position: number | null;
  hard_score: number | null; arrival_rate: number | null; lost_after: string | null;
  speed_index: number | null; speed_pct: number | null; final_form?: number | null; final_trust?: number | null;
  best_speed?: ConditionStats | null; best_distance?: ConditionStats | null;
}
export interface ConditionStats { by: Record<string, { races: number; avg: number }>; best: string | null }
export interface OffspringRec { n: number; aces: number; ace_rate: number; mean_long: number;
  birds: { ring: string; name: string | null; olr: string; season: number; long_score: number | null; is_ace: boolean }[] }
export interface Breeding {
  score: number | null; confidence: "none" | "low" | "medium" | "high";
  components?: Record<string, number>; used?: Record<string, number>; missing?: string[];
  progeny?: OffspringRec | null; siblings?: OffspringRec | null; parents_verified?: number; parents_named?: number;
  ancestors_verified?: number;
  pedigree?: { ancestors_named: number; claimed_aces: number; read_from: string | null; read_error: string | null; has_pedigree: boolean };
}
export interface ParentRecord { ring: string; name: string | null; olr: string; season: number; long_score: number | null; is_ace: boolean; breeder: string | null }
export interface Lineage {
  parents: { relation: string; ring: string | null; name: string | null; status: string; claims_ace: boolean;
    note?: string | null; origin?: string; record: ParentRecord | null }[];
  grandparents: { total: number; verified: number };
  other_ancestors?: { total: number; verified: number; from_document: number };
  highlights?: { relation: string; ring: string | null; name: string | null; note: string | null; status: string;
    claims_ace: boolean; record: ParentRecord | null }[];
  families?: { name: string; count: number; where: "pedigree" | "listing" | "both" }[];
  pedigree_url: string | null;
}
