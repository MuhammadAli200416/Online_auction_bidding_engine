import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, describe, qs } from "../api.js";
import { money, timeLeft, useActingUser, useNow } from "../hooks.js";
import QuickUsers from "../components/QuickUsers.jsx";
import CategorySelect from "../components/CategorySelect.jsx";

// Subtype fields per item type (they go to the subtype tables).
const SUBTYPE_FIELDS = {
  electronics: [["brand", "text", true], ["model", "text"], ["warranty_months", "number"]],
  vehicle: [["make", "text", true], ["model", "text", true], ["year", "number"], ["mileage_km", "number"], ["vin", "text"]],
  collectible: [["era", "text"], ["rarity", "select"], ["certified", "checkbox"]],
};
const RARITIES = ["common", "uncommon", "rare", "very_rare", "unique"];

const EMPTY = {
  title: "", description: "", category_id: "", item_type: "electronics",
  start_price: "1000", min_increment: "50", duration_minutes: "10",
  condition: "used", weight_kg: "", dimensions: "",
  snipe_window_seconds: "10", extend_by_seconds: "30", subtype: {},
};

export default function SellerDashboard() {
  const { userId, user } = useActingUser();
  const [form, setForm] = useState(EMPTY);
  const [message, setMessage] = useState(null);
  const [mine, setMine] = useState([]);
  const [status, setStatus] = useState("");
  const now = useNow(1000);

  const loadMine = () =>
    userId && api.get("/auctions" + qs({ seller_id: userId, status, sort: "newest", limit: 100 })).then((r) => r.ok && setMine(r.data));
  useEffect(() => {
    loadMine();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [userId, status]);

  const set = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const setSub = (k, type) => (e) =>
    setForm((f) => ({ ...f, subtype: { ...f.subtype, [k]: type === "checkbox" ? e.target.checked : e.target.value } }));

  async function create(e) {
    e.preventDefault();
    const sub = Object.fromEntries(Object.entries(form.subtype).filter(([, v]) => v !== "" && v !== undefined));
    const r = await api.post("/auctions", {
      seller_id: userId,
      category_id: Number(form.category_id),
      item_type: form.item_type,
      title: form.title,
      description: form.description || null,
      start_price: form.start_price,
      min_increment: form.min_increment,
      duration_minutes: Number(form.duration_minutes),
      details: { condition: form.condition || null, weight_kg: form.weight_kg || null, dimensions: form.dimensions || null },
      subtype: sub,
      snipe_window_seconds: Number(form.snipe_window_seconds),
      extend_by_seconds: Number(form.extend_by_seconds),
    });
    if (r.status === 201) {
      setMessage({ ok: true, text: `Auction #${r.data.id} created.`, id: r.data.id });
      setForm(EMPTY);
      loadMine();
    } else {
      const d = r.data?.detail;
      setMessage({ ok: false, text: typeof d === "string" ? d : Array.isArray(d) ? d.map((x) => `${x.loc?.at(-1)}: ${x.msg}`).join("; ") : describe(r) });
    }
  }

  if (!userId || (user && user.role === "bidder"))
    return (
      <section>
        <h1>Seller dashboard</h1>
        <div className="card">
          <p>{userId ? `User #${userId} is a bidder. Only sellers can create auctions.` : "Choose which seller you are."}</p>
          <QuickUsers role="seller" label="Act as seller:" />
        </div>
      </section>
    );

  return (
    <section>
      <h1>Seller dashboard</h1>
      <div className="two-col">
        <form className="card" onSubmit={create}>
          <h2>New auction</h2>
          <label className="stack">Title<input required value={form.title} onChange={set("title")} /></label>
          <div className="row">
            <label className="stack">
              Category
              <CategorySelect value={form.category_id} onChange={set("category_id")} required />
            </label>
            <label className="stack">
              Item type
              <select value={form.item_type} onChange={(e) => setForm((f) => ({ ...f, item_type: e.target.value, subtype: {} }))}>
                <option>electronics</option>
                <option>vehicle</option>
                <option>collectible</option>
              </select>
            </label>
          </div>
          <div className="row">
            {SUBTYPE_FIELDS[form.item_type].map(([k, type, required]) => (
              <label key={k} className={type === "checkbox" ? "inline" : "stack"}>
                {k.replace(/_/g, " ")}
                {type === "select" ? (
                  <select value={form.subtype[k] || ""} onChange={setSub(k)}>
                    <option value="">–</option>
                    {RARITIES.map((r) => <option key={r}>{r}</option>)}
                  </select>
                ) : type === "checkbox" ? (
                  <input type="checkbox" checked={!!form.subtype[k]} onChange={setSub(k, "checkbox")} />
                ) : (
                  <input type={type} required={!!required} value={form.subtype[k] || ""} onChange={setSub(k)} />
                )}
              </label>
            ))}
          </div>
          <div className="row">
            <label className="stack">Condition<input value={form.condition} onChange={set("condition")} /></label>
            <label className="stack">Weight (kg)<input type="number" step="0.01" value={form.weight_kg} onChange={set("weight_kg")} /></label>
            <label className="stack">Dimensions<input value={form.dimensions} onChange={set("dimensions")} /></label>
          </div>
          <div className="row">
            <label className="stack">Start price<input type="number" step="0.01" value={form.start_price} onChange={set("start_price")} /></label>
            <label className="stack">Min increment<input type="number" step="0.01" value={form.min_increment} onChange={set("min_increment")} /></label>
            <label className="stack">Runs for (minutes)<input type="number" value={form.duration_minutes} onChange={set("duration_minutes")} /></label>
          </div>
          <div className="row">
            <label className="stack">Anti-sniping window (s)<input type="number" value={form.snipe_window_seconds} onChange={set("snipe_window_seconds")} /></label>
            <label className="stack">Extend to (s after bid)<input type="number" value={form.extend_by_seconds} onChange={set("extend_by_seconds")} /></label>
          </div>
          <label className="stack">Description<textarea rows="2" value={form.description} onChange={set("description")} /></label>
          <button className="primary" type="submit">Create auction</button>
          {message && (
            <div className={`message ${message.ok ? "good" : "bad"}`} role="status">
              <span aria-hidden="true">{message.ok ? "✓" : "!"}</span> {message.text}{" "}
              {message.id && <Link to={`/auctions/${message.id}`}>Open it</Link>}
            </div>
          )}
          <p className="muted small">The database checks everything (seller role, future closing time, positive prices) and rejects the whole item if any part fails.</p>
        </form>

        <div className="card">
          <div className="page-head">
            <h2>My auctions</h2>
            <select value={status} onChange={(e) => setStatus(e.target.value)}>
              <option value="">all</option>
              <option value="open">open</option>
              <option value="closed">closed</option>
            </select>
          </div>
          <table className="data compact">
            <thead>
              <tr>
                <th>#</th>
                <th>Item</th>
                <th className="num">High bid</th>
                <th className="num">Bids</th>
                <th>Result</th>
              </tr>
            </thead>
            <tbody>
              {mine.map((a) => (
                <tr key={a.id}>
                  <td>{a.id}</td>
                  <td><Link to={`/auctions/${a.id}`}>{a.title}</Link></td>
                  <td className="num">{money(a.current_high_bid)}</td>
                  <td className="num">{a.bid_count}</td>
                  <td>
                    {a.status === "open"
                      ? timeLeft(new Date(a.ends_at).getTime() - now) + " left"
                      : a.winner_id
                        ? `sold to #${a.winner_id} for ${money(a.final_price)}`
                        : "no bids"}
                  </td>
                </tr>
              ))}
              {mine.length === 0 && (
                <tr><td colSpan="5" className="muted">No auctions yet.</td></tr>
              )}
            </tbody>
          </table>
        </div>
      </div>
    </section>
  );
}
