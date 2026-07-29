// P6 成长档案：叙事主角是「焦点」而非分数。
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../api/client.js'
import Icon from '../components/Icon.jsx'
import InfoTip from '../components/InfoTip.jsx'
import { COPY } from '../copy/zh.js'

const DIMS = [
  ['A1', '结构'], ['A2', '知识'], ['A3', '互动'], ['A4', '表达'], ['A5', '收尾'],
]

export default function History() {
  const [data, setData] = useState(null)
  const [loadError, setLoadError] = useState(null)

  useEffect(() => {
    api.getHistory()
      .then(setData)
      .catch(error => setLoadError(error.message || '档案加载失败'))
  }, [])

  if (loadError) {
    return (
      <div className="empty">
        <Icon name="alert" size={26} />
        <h1>暂时无法打开成长档案</h1>
        <p>{loadError}</p>
      </div>
    )
  }
  if (!data) return <div className="loading">正在读取练习记录…</div>

  const items = Array.isArray(data.items) ? data.items : []
  const radarSeries = Array.isArray(data.radar_series) ? data.radar_series : []
  const focusLoop = Array.isArray(data.focus_loop) ? data.focus_loop : []
  const patterns = Array.isArray(data.pattern_stats) ? data.pattern_stats : []

  if (!items.length) {
    return (
      <div className="empty">
        <Icon name="target" size={26} />
        <h1>还没有练习记录</h1>
        <p>完成第一次试讲后，这里会开始记录你的焦点与变化。</p>
        <Link to="/session/draw" className="btn">开始第一次练习</Link>
      </div>
    )
  }

  return (
    <main className="page">
      <header className="page-head">
        <span className="eyebrow">成长档案</span>
        <h1>我在变好吗</h1>
        <p className="lede">这里跟踪的是每一轮的焦点是否被改掉，而不是分数的涨跌。</p>
      </header>

      {(() => {
        let section = 0
        const no = () => String(++section).padStart(2, '0')
        return (
          <>
            {focusLoop.length > 0 && (
              <section>
                <div className="sect-head">
                  <span className="sect-head__no">{no()}</span>
                  <h2>焦点闭环</h2>
                </div>
                <ol className="loop">
                  {focusLoop.map((entry, index) => (
                    <li key={index} className={entry.resolved ? 'is-resolved' : ''}>
                      <span className="loop__icon">
                        <Icon name={entry.resolved ? 'check' : 'circle'} size={15} />
                      </span>
                      <div>
                        <p className="v-conclusion">{entry.focus}</p>
                        <p className="loop__result">{entry.result_text}</p>
                      </div>
                      <span className={`tag tag--${entry.resolved ? 'green' : 'yellow'}`}>
                        {entry.resolved ? '已改掉' : '待验证'}
                      </span>
                    </li>
                  ))}
                </ol>
              </section>
            )}

            <section>
              <div className="sect-head">
                <span className="sect-head__no">{no()}</span>
                <h2>五维趋势</h2>
                <span className="sect-head__count">
                  <InfoTip text={COPY.tips.scoreScale} label="评分口径" align="end" />
                </span>
              </div>
              {radarSeries.length >= 3
                ? <Trend series={radarSeries} />
                : (
                  <p className="empty-note">
                    再练 {Math.max(0, 3 - radarSeries.length)} 次解锁五维趋势
                  </p>
                )}
            </section>

            {patterns.length > 0 && (
              <section>
                <div className="sect-head">
                  <span className="sect-head__no">{no()}</span>
                  <h2>反复出现的问题</h2>
                </div>
                <ul className="patterns">
                  {patterns.map((item, index) => (
                    <li key={index} className={item.improved ? 'is-improved' : ''}>
                      <span className="patterns__name">{item.pattern}</span>
                      <span className="patterns__count tnum">{item.count} 次</span>
                      {item.improved && <span className="tag tag--green">已改善</span>}
                    </li>
                  ))}
                </ul>
              </section>
            )}

            <section>
              <div className="sect-head">
                <span className="sect-head__no">{no()}</span>
                <h2>练习记录</h2>
                <span className="sect-head__count tnum">{items.length} 次</span>
              </div>
              <ul className="recent">
                {items.map(item => {
                  const inapplicable = item.score_status === '不适用'
                  return (
                    <li key={item.report_id}>
                      <Link to={`/report/${item.report_id}`}>
                        <span className="recent__topic">{item.topic}</span>
                        <span className="recent__meta">
                          {item.created_at?.slice(0, 10)}
                          {inapplicable
                            ? ' · 不适用'
                            : item.score_status === '部分评分' ? ' · 部分评分' : ''}
                          {!inapplicable && item.ref_band ? ` · 参考档 ${item.ref_band}` : ''}
                        </span>
                        <span className="recent__focus">
                          {inapplicable ? '仅保留边界记录' : item.focus_text || '—'}
                        </span>
                        <Icon name="arrow" size={16} />
                      </Link>
                    </li>
                  )
                })}
              </ul>
            </section>
          </>
        )
      })()}

      <footer className="page-foot">
        <span>参考档为本批样本内的相对位置</span>
        <InfoTip text={COPY.tips.band} label="参考档说明" align="start" />
      </footer>
    </main>
  )
}

// 折线走 token 色板；未覆盖维度断线而非补零（三态诚实）。
function Trend({ series }) {
  const width = 620
  const height = 210
  const padX = 34
  const padY = 26
  const ordered = [...series].sort(
    (a, b) => String(a.created_at || '').localeCompare(String(b.created_at || '')),
  )
  const x = (i) => padX + (i * (width - 2 * padX)) / Math.max(1, ordered.length - 1)
  const y = (v) => height - padY - ((v - 1) / 4) * (height - 2 * padY)

  const segments = (dim) => {
    const result = []
    let current = []
    ordered.forEach((sample, i) => {
      const value = sample[dim]
      if (Number.isFinite(value)) current.push(`${x(i)},${y(value)}`)
      else if (current.length) {
        result.push(current)
        current = []
      }
    })
    if (current.length) result.push(current)
    return result
  }

  return (
    <div className="trend">
      <svg
        className="trend__chart"
        viewBox={`0 0 ${width} ${height}`}
        role="img"
        aria-label="五维趋势；未覆盖维度留空"
      >
        {[1, 2, 3, 4, 5].map(v => (
          <g key={v}>
            <line x1={padX} y1={y(v)} x2={width - padX} y2={y(v)} className="trend__grid" />
            <text x={padX - 9} y={y(v)} dominantBaseline="middle" textAnchor="end" className="trend__axis">
              {v}
            </text>
          </g>
        ))}
        {DIMS.map(([dim], di) => (
          <g key={dim} className={`trend__series trend__series--${di + 1}`}>
            {segments(dim).map((points, si) => (
              <polyline key={si} points={points.join(' ')} className="trend__line" />
            ))}
            {ordered.map((sample, i) => Number.isFinite(sample[dim])
              ? <circle key={i} cx={x(i)} cy={y(sample[dim])} r="3" className="trend__node" />
              : null)}
          </g>
        ))}
        {ordered.map((sample, i) => (
          <text key={i} x={x(i)} y={height - 6} textAnchor="middle" className="trend__axis">
            {String(sample.created_at || '').slice(5, 10)}
          </text>
        ))}
      </svg>
      <ul className="trend__legend">
        {DIMS.map(([dim, label], di) => (
          <li key={dim} className={`trend__series--${di + 1}`}>
            <i />
            <span className="dim-row__code">{dim}</span>
            {label}
          </li>
        ))}
      </ul>
    </div>
  )
}
