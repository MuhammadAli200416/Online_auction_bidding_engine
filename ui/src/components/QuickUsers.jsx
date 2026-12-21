import { useEffect, useState } from "react";
import { api } from "../api.js";
import { useActingUser } from "../hooks.js";

// One-click buttons to become a user of the given role (there is no login).
export default function QuickUsers({ role, label, limit = 5 }) {
  const { setUserId } = useActingUser();
  const [users, setUsers] = useState([]);
  useEffect(() => {
    api.get(`/users?role=${role}&limit=${limit}`).then((r) => r.ok && setUsers(r.data));
  }, [role, limit]);
  if (users.length === 0) return null;
  return (
    <div className="quick-users">
      <span className="small muted">{label}</span>
      {users.map((u) => (
        <button key={u.id} type="button" onClick={() => setUserId(u.id)}>
          #{u.id} {u.name}
        </button>
      ))}
    </div>
  );
}
