import { useEffect, useState } from "react";
import { NavLink, Route, Routes } from "react-router-dom";
import { api } from "./api.js";
import { UserContext, money } from "./hooks.js";
import AuctionList from "./pages/AuctionList.jsx";
import AuctionPage from "./pages/AuctionPage.jsx";
import SellerDashboard from "./pages/SellerDashboard.jsx";
import Admin from "./pages/Admin.jsx";
import Simulator from "./pages/Simulator.jsx";

const ROLES = [["bidder", "Bidders"], ["seller", "Sellers"], ["admin", "Admins"]];

// There is no login: pick which user you are "acting as" in the header.
function UserPicker({ userId, setUserId, user }) {
  const [users, setUsers] = useState([]);
  const [typed, setTyped] = useState("");
  useEffect(() => {
    api.get("/users?limit=30").then((r) => r.ok && setUsers(r.data));
  }, []);
  return (
    <div className="user-picker">
      <label htmlFor="acting">Acting as</label>
      <select id="acting" className={userId ? "" : "unset"} value={userId ?? ""} onChange={(e) => setUserId(Number(e.target.value) || null)}>
        <option value="">choose a user…</option>
        {ROLES.map(([role, title]) => {
          const list = users.filter((u) => u.role === role);
          return list.length ? (
            <optgroup key={role} label={title}>
              {list.map((u) => (
                <option key={u.id} value={u.id}>
                  #{u.id} {u.name}
                </option>
              ))}
            </optgroup>
          ) : null;
        })}
        {user && !users.some((u) => u.id === user.id) && (
          <option value={user.id}>
            #{user.id} {user.name} ({user.role})
          </option>
        )}
      </select>
      <form
        title="Or type any user id and press Enter"
        onSubmit={(e) => {
          e.preventDefault();
          if (Number(typed)) setUserId(Number(typed));
          setTyped("");
        }}
      >
        <input className="narrow" placeholder="or id ↵" aria-label="user id" value={typed} onChange={(e) => setTyped(e.target.value)} />
      </form>
      {user && <span className="role">{user.role}</span>}
      {user && (
        <span className="wallet" title="free = balance minus money held for auctions you are leading">
          Balance {money(user.balance)} · held {money(user.held_amount)} · <strong>free {money(user.free)}</strong>
        </span>
      )}
    </div>
  );
}

export default function App() {
  const [userId, setUserIdState] = useState(() => Number(localStorage.getItem("actingUser")) || null);
  const [user, setUser] = useState(null);
  const [walletTick, setWalletTick] = useState(0);

  const setUserId = (id) => {
    setUserIdState(id);
    if (id) localStorage.setItem("actingUser", String(id));
    else localStorage.removeItem("actingUser");
  };

  useEffect(() => {
    if (!userId) return setUser(null);
    api.get(`/users/${userId}`).then((r) => setUser(r.ok ? r.data : null));
  }, [userId, walletTick]);

  const refreshWallet = () => setWalletTick((t) => t + 1);

  return (
    <UserContext.Provider value={{ userId, user, setUserId, refreshWallet }}>
      <header className="topbar">
        <div className="brand">Auction Engine</div>
        <nav>
          <NavLink to="/" end>Auctions</NavLink>
          <NavLink to="/seller">Seller</NavLink>
          <NavLink to="/admin">Admin</NavLink>
          <NavLink to="/lab">Bidding-war lab</NavLink>
        </nav>
        <UserPicker userId={userId} setUserId={setUserId} user={user} />
      </header>
      <main>
        <Routes>
          <Route path="/" element={<AuctionList />} />
          <Route path="/auctions/:id" element={<AuctionPage />} />
          <Route path="/seller" element={<SellerDashboard />} />
          <Route path="/admin" element={<Admin />} />
          <Route path="/lab" element={<Simulator />} />
          <Route path="*" element={<p>Page not found.</p>} />
        </Routes>
      </main>
    </UserContext.Provider>
  );
}
