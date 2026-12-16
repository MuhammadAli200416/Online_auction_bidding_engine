// Tiny API client. Every call goes to /api/..., which the Vite dev server
// forwards to the FastAPI backend (see vite.config.js).
//
// The API answers rule rejections with 4xx and a body like
// {"status": "too_low", ...}; that is a normal answer, not a crash, so
// request() never throws for it. It returns { ok, status, data }.

const BASE = "/api";

export async function request(method, path, body, headers = {}) {
  let res;
  try {
    res = await fetch(BASE + path, {
      method,
      headers: body !== undefined ? { "Content-Type": "application/json", ...headers } : headers,
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
  } catch (e) {
    return { ok: false, status: 0, data: { status: "network_error", detail: "Cannot reach the API. Is uvicorn running?" } };
  }
  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  return { ok: res.ok, status: res.status, data };
}

export const api = {
  get: (path) => request("GET", path),
  post: (path, body, headers) => request("POST", path, body ?? {}, headers),
};

export function qs(params) {
  const p = Object.entries(params).filter(([, v]) => v !== undefined && v !== null && v !== "");
  return p.length ? "?" + new URLSearchParams(p).toString() : "";
}

export const streamUrl = (path) => BASE + path;

// What each procedure status code means, in words for the user.
export const STATUS_TEXT = {
  accepted: "Your bid is the highest.",
  outbid_by_proxy: "Bid recorded, but another bidder's automatic maximum is higher.",
  too_low: "Bid too low: it must be at least the current high bid plus the increment.",
  insufficient_funds: "Not enough free money in your wallet.",
  auction_closed: "The auction has closed.",
  not_started: "The auction has not started yet.",
  seller_cannot_bid: "Sellers cannot bid on their own auctions.",
  already_leading: "You are already the highest bidder. Use a maximum bid to raise your limit.",
  invalid_amount: "Enter an amount greater than zero.",
  bidder_not_found: "That user does not exist.",
  auction_not_found: "That auction does not exist.",
  rejected_constraint: "The database rejected the bid (a constraint fired).",
  retry_later: "The database was busy (deadlock or serialization failure). Please try again.",
  closed: "Auction closed and settled.",
  closed_no_bids: "Auction closed with no bids.",
  not_ended: "The deadline has not passed yet.",
  already_closed: "The auction was already closed.",
  settlement_failed: "Settlement failed: the winner could not pay.",
  network_error: "Cannot reach the API. Is uvicorn running?",
  ok: "Done.",
};

export function describe(result) {
  const s = result?.data?.status;
  return STATUS_TEXT[s] || result?.data?.detail || s || "Something went wrong.";
}
