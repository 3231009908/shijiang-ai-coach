// P4 生成中：把六个后端阶段聚合成四个用户可理解的步骤。
import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { api } from '../api/client.js'
import { COPY } from '../copy/zh.js'
import Icon from '../components/Icon.jsx'
import { resolveSessionContext, saveSessionContext } from '../sessionContext.js'

const ORDER = ['asr', 'acoustic', 'segmenter', 'judge', 'patterns', 'report']
const GROUPS = [
  { key: 'listen', label: '听清录音', note: '转写你的试讲内容', stages: ['asr'] },
  { key: 'structure', label: '识别课堂结构', note: '定位环节与表达节奏', stages: ['acoustic', 'segmenter'] },
  { key: 'evaluate', label: '评估教学表现', note: '结合证据分析五个维度', stages: ['judge', 'patterns'] },
  { key: 'report', label: '生成训练处方', note: '提炼焦点与下一步动作', stages: ['report'] },
]

export default function Processing() {
  const nav = useNavigate()
  const location = useLocation()
  const sessionContext = useMemo(() => resolveSessionContext(location), [location])
  const { session_id, topic, focus } = sessionContext
  const [stage, setStage] = useState(null)
  const [error, setError] = useState(session_id ? null : '缺少会话编号，无法查询处理进度。')
  const [elapsed, setElapsed] = useState(0)

  useEffect(() => {
    if (session_id) saveSessionContext({ session_id, topic, focus, phase: 'processing' })
  }, [session_id, topic, focus])
  useEffect(
    () => session_id
      ? api.subscribeProgress(
        session_id,
        setStage,
        reportId => nav(`/report/${reportId}`),
        payload => setError(payload?.message || '处理失败，请检查本地 ASR 配置后重试。'),
      )
      : undefined,
    [session_id, nav],
  )
  useEffect(() => {
    if (error) return undefined
    const timer = setInterval(() => setElapsed(value => value + 1), 1000)
    return () => clearInterval(timer)
  }, [error])

  const stageIndex = ORDER.indexOf(stage)
  const groupIndex = GROUPS.findIndex(group => group.stages.includes(stage))
  const progress = stage ? Math.max(8, ((stageIndex + 1) / ORDER.length) * 100) : 4

  return (
    <main className="page page--narrow processing">
      <section className="card-1 processing-card">
        <span className="eyebrow tnum">
          正在分析 · {Math.floor(elapsed / 60)}:{String(elapsed % 60).padStart(2, '0')}
        </span>
        <h1>{error ? '这次分析没有完成' : '正在把录音变成可行动的反馈'}</h1>
        <p className="lede">
          {error || (stage ? COPY.processingLines[stage] : '正在准备分析任务，请保持此页面打开。')}
        </p>

        <div
          className="meter meter--progress"
          role="progressbar"
          aria-valuemin="0"
          aria-valuemax="100"
          aria-valuenow={Math.round(progress)}
          aria-label="分析进度"
        >
          <i style={{ width: `${progress}%` }} />
        </div>

        <ol className="processing-steps">
          {GROUPS.map((group, index) => (
            <li
              key={group.key}
              className={index < groupIndex ? 'is-done' : index === groupIndex ? 'is-active' : ''}
            >
              <i>{index < groupIndex ? <Icon name="check" size={13} /> : index + 1}</i>
              <span>
                <strong>{group.label}</strong>
                <small>{group.note}</small>
              </span>
            </li>
          ))}
        </ol>

        {elapsed >= 180 && !error && (
          <p className="notice">
            <Icon name="clock" size={15} className="notice__icon" />
            录音较长时分析会多花一些时间，任务仍在继续。
          </p>
        )}
      </section>

      {/* 等待期插卡：产品指定的特色，把空等时间变成有用的自查。 */}
      <aside className="v-action wait-card">
        <span className="eyebrow">等待时可以先想一想</span>
        <p className="v-conclusion--lg">{COPY.waitCard}</p>
      </aside>
    </main>
  )
}
