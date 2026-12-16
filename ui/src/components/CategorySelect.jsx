import { useApi } from "../hooks.js";

// The category tree from GET /categories, indented by depth.
export default function CategorySelect({ value, onChange, allowAll = false, leavesOnly = false, id, required }) {
  const { data } = useApi("/categories");
  const cats = data || [];
  const parents = new Set(cats.map((c) => c.parent_id).filter(Boolean));
  return (
    <select id={id} value={value} onChange={onChange} required={required}>
      {allowAll && <option value="">all categories</option>}
      {!allowAll && <option value="">choose…</option>}
      {cats.map((c) => (
        <option key={c.id} value={c.id} disabled={leavesOnly && parents.has(c.id)}>
          {"  ".repeat(c.depth - 1)}
          {c.name}
        </option>
      ))}
    </select>
  );
}
