// 手写SVG五维雷达（无依赖）。scores: {A1..A5} 1-5；null 维度不绘制（三态诚实）。
const DIMS = [
  ['A1', '结构'], ['A2', '知识'], ['A3', '互动'], ['A4', '表达'], ['A5', '收尾'],
]

export default function Radar({ scores, size = 220 }) {
  if (!scores) return <p className="empty-note">本次没有可展示的五维评分。</p>

  const complete = DIMS.every(([key]) => Number.isFinite(scores[key]))

  // 部分评分时不画雷达（避免用缺口暗示低分），退化为诚实的对照列表。
  if (!complete) {
    return (
      <ul className="radar-fallback" aria-label="五维评分，部分维度未覆盖">
        {DIMS.map(([key, label]) => (
          <li key={key}>
            <span>{label}</span>
            {Number.isFinite(scores[key])
              ? <b className="tnum">{scores[key].toFixed(1)} / 5</b>
              : <span className="v-void__label">未覆盖</span>}
          </li>
        ))}
      </ul>
    )
  }

  const c = size / 2
  const r = c - 34
  const pt = (i, v) => {
    const a = -Math.PI / 2 + (i * 2 * Math.PI) / 5
    return [c + Math.cos(a) * r * (v / 5), c + Math.sin(a) * r * (v / 5)]
  }
  const poly = DIMS.map(([key], i) => pt(i, scores[key]).join(',')).join(' ')

  return (
    <svg
      className="radar"
      viewBox={`0 0 ${size} ${size}`}
      style={{ maxWidth: size }}
      role="img"
      aria-label="五维雷达图"
    >
      {[1, 2, 3, 4, 5].map(v => (
        <polygon
          key={v}
          points={DIMS.map((_, i) => pt(i, v).join(',')).join(' ')}
          className="radar__grid"
        />
      ))}
      {DIMS.map((_, i) => {
        const [x, y] = pt(i, 5)
        return <line key={i} x1={c} y1={c} x2={x} y2={y} className="radar__spoke" />
      })}
      <polygon points={poly} className="radar__area" />
      {DIMS.map(([key], i) => {
        const [x, y] = pt(i, scores[key])
        return <circle key={key} cx={x} cy={y} r="3" className="radar__node" />
      })}
      {DIMS.map(([key, label], i) => {
        const [x, y] = pt(i, 6.05)
        return (
          <text key={key} x={x} y={y} textAnchor="middle" dominantBaseline="middle" className="radar__label">
            <tspan>{label}</tspan>
            <tspan x={x} dy="13" className="radar__value">{scores[key].toFixed(1)}</tspan>
          </text>
        )
      })}
    </svg>
  )
}
