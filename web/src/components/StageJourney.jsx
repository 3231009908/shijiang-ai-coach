import { fmtTime } from '../util.js'

// 环节配色是「顺序」而非「评价」，因此走独立的蓝紫序列，
// 不与绿/黄/橙评价语义共用色域。评价等级由 .dot 表达。
export const STAGE_COLORS = {
  开场: '#8ea6d8',
  导入: '#6f90d4',
  新授: '#2f57c9',
  巩固: '#4f74c4',
  小结收尾: '#7d93c2',
  其他: '#a6b0c1',
}

export default function StageJourney({ segments = [], onSelect }) {
  const usable = segments.filter(item => item.stage !== '其他' && item.end > item.start)
  if (!usable.length) return <p className="empty-note">未识别出教学环节</p>

  const total = usable.reduce((sum, item) => sum + item.end - item.start, 0)

  return (
    <div className="journey" role="list" aria-label="课堂结构">
      {usable.map((item, index) => {
        // ratio 由后端确定性写入；缺失时才按本地时长回退。
        const ratio = Number.isFinite(item.ratio)
          ? item.ratio
          : (total ? (item.end - item.start) / total : 0)
        const percent = Math.round(ratio * 100)
        const [low, high] = item.ref_range || []
        const refLabel = Number.isFinite(low) && Number.isFinite(high)
          ? `参考 ${Math.round(low * 100)}–${Math.round(high * 100)}%`
          : '暂无参考区间'
        return (
          <button
            type="button"
            role="listitem"
            key={`${item.stage}-${item.start}`}
            className="journey__seg"
            style={{
              flexGrow: Math.max(ratio * 100, 12),
              '--seg-color': STAGE_COLORS[item.stage] || STAGE_COLORS.其他,
            }}
            onClick={() => onSelect?.({
              ...item,
              ratio,
              index,
              duration: item.end - item.start,
            })}
            aria-label={`${item.stage}，占比${percent}%，${refLabel}，时长${fmtTime(item.end - item.start)}`}
          >
            <span className="journey__bar" />
            <span className="journey__name">
              <i className={`dot dot--${item.level || 'green'}`} />
              {item.stage}
            </span>
            <span className="journey__pct">{percent}%</span>
            <span className="journey__dur">{fmtTime(item.end - item.start)}</span>
          </button>
        )
      })}
    </div>
  )
}
