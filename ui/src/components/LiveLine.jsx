import { useRef, useState } from "react";

// A small live line chart (one series), drawn as SVG.
// points: [{ t: epoch seconds, v: number }]. Hover shows a crosshair and the value;
// "Show values" opens the same numbers as a table (for screen readers and exact reading).
const W = 600;
const H = 170;
const PAD = { l: 44, r: 12, t: 12, b: 24 };

function niceMax(v) {
  if (v <= 0) return 1;
  const p = Math.pow(10, Math.floor(Math.log10(v)));
  const n = v / p;
  return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
}

export default function LiveLine({ title, unit, points, windowSeconds = 90 }) {
  const svg = useRef(null);
  const [hover, setHover] = useState(null);
  const now = points.length ? points[points.length - 1].t : Date.now() / 1000;
  const t0 = now - windowSeconds;
  const shown = points.filter((p) => p.t >= t0);
  const yMax = niceMax(Math.max(0, ...shown.map((p) => p.v)));
  const x = (t) => PAD.l + ((t - t0) / windowSeconds) * (W - PAD.l - PAD.r);
  const y = (v) => H - PAD.b - (v / yMax) * (H - PAD.t - PAD.b);
  const path = shown.map((p, i) => `${i ? "L" : "M"}${x(p.t).toFixed(1)},${y(p.v).toFixed(1)}`).join(" ");
  const latest = shown.length ? shown[shown.length - 1].v : null;

  function onMove(e) {
    if (!shown.length) return;
    const box = svg.current.getBoundingClientRect();
    const px = ((e.clientX - box.left) / box.width) * W;
    let best = shown[0];
    for (const p of shown) if (Math.abs(x(p.t) - px) < Math.abs(x(best.t) - px)) best = p;
    setHover(best);
  }

  return (
    <figure className="chart">
      <figcaption>
        <span className="chart-title">{title}</span>
        <span className="chart-latest">{latest === null ? "–" : `${latest} ${unit}`}</span>
      </figcaption>
      <div className="chart-box">
        <svg
          ref={svg}
          viewBox={`0 0 ${W} ${H}`}
          role="img"
          aria-label={`${title}, last ${windowSeconds} seconds, latest ${latest ?? "no data"}`}
          onPointerMove={onMove}
          onPointerLeave={() => setHover(null)}
        >
          {[0, 0.5, 1].map((f) => (
            <g key={f}>
              <line className="grid" x1={PAD.l} x2={W - PAD.r} y1={y(yMax * f)} y2={y(yMax * f)} />
              <text className="tick" x={PAD.l - 6} y={y(yMax * f) + 4} textAnchor="end">
                {+(yMax * f).toFixed(1)}
              </text>
            </g>
          ))}
          <line className="axis" x1={PAD.l} x2={W - PAD.r} y1={H - PAD.b} y2={H - PAD.b} />
          <text className="tick" x={PAD.l} y={H - 6}>-{windowSeconds}s</text>
          <text className="tick" x={W - PAD.r} y={H - 6} textAnchor="end">now</text>
          <path className="series" d={path} />
          {hover && (
            <>
              <line className="crosshair" x1={x(hover.t)} x2={x(hover.t)} y1={PAD.t} y2={H - PAD.b} />
              <circle className="dot" cx={x(hover.t)} cy={y(hover.v)} r="4" />
            </>
          )}
        </svg>
        {hover && (
          <div className="tooltip" style={{ left: `${(x(hover.t) / W) * 100}%` }}>
            <strong>{hover.v} {unit}</strong>
            <span>{new Date(hover.t * 1000).toLocaleTimeString()}</span>
          </div>
        )}
      </div>
      <details className="table-view">
        <summary>Show values</summary>
        <table className="data compact">
          <thead><tr><th>Time</th><th className="num">{unit}</th></tr></thead>
          <tbody>
            {[...shown].reverse().map((p) => (
              <tr key={p.t}><td>{new Date(p.t * 1000).toLocaleTimeString()}</td><td className="num">{p.v}</td></tr>
            ))}
          </tbody>
        </table>
      </details>
    </figure>
  );
}
