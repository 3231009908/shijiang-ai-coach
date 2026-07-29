// P2 备课：仅计时。教案速记仅存本地，不上传不评分。
import { useEffect, useMemo, useState } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { api } from '../api/client.js'
import { fmtTime } from '../util.js'
import Icon from '../components/Icon.jsx'
import FlowSteps from '../components/FlowSteps.jsx'
import { resolveSessionContext, saveSessionContext, sessionRoute } from '../sessionContext.js'

export default function Prep() {
  const nav = useNavigate()
  const location = useLocation()
  const sessionContext = useMemo(() => resolveSessionContext(location), [location])
  const { session_id, topic, focus } = sessionContext
  const noteKey = `prep_note.${session_id || 'draft'}`
  const [left, setLeft] = useState(20 * 60)
  const [paused, setPaused] = useState(false)
  const [note, setNote] = useState(() => localStorage.getItem(noteKey) || '')
  const [error, setError] = useState(session_id ? null : '缺少会话编号，请返回练习台重新开始。')

  useEffect(() => {
    if (session_id) saveSessionContext({ session_id, topic, focus, phase: 'prep' })
  }, [session_id, topic, focus])
  useEffect(() => {
    if (paused) return undefined
    const timer = setInterval(() => setLeft(value => Math.max(0, value - 1)), 1000)
    return () => clearInterval(timer)
  }, [paused])
  useEffect(() => { localStorage.setItem(noteKey, note) }, [noteKey, note])

  const go = async () => {
    if (!session_id) {
      setError('缺少会话编号，请返回练习台重新开始。')
      return
    }
    try {
      await api.advance(session_id, 'lecture')
      const context = saveSessionContext({ session_id, topic, focus, phase: 'lecture' })
      nav(sessionRoute('/session/lecture', session_id), { state: context })
    } catch (advanceError) {
      setError(`无法进入试讲：${advanceError?.message || '请稍后重试。'}`)
    }
  }
  useEffect(() => { if (left === 0) go() }, [left])

  const timerTone = left <= 60 ? ' timer--over' : left <= 300 ? ' timer--warn' : ''

  return (
    <main className="page flow">
      <FlowSteps active={1} />

      <header className="page-head">
        <h1>{topic?.title || '准备你的试讲'}</h1>
      </header>

      <div className="prep-layout">
        <section className="card-1 prep-timer">
          <span className="prep-timer__state">
            <i className={paused ? '' : 'is-live'} />
            {paused ? '计时已暂停' : '备课计时中'}
          </span>
          <div className={`timer${timerTone}`}>{fmtTime(left)}</div>
          <div className="meter meter--progress" aria-hidden="true">
            <i style={{ width: `${(left / (20 * 60)) * 100}%` }} />
          </div>
          <div className="btn-row btn-row--center">
            <button className="btn btn--ghost" type="button" onClick={() => setPaused(!paused)}>
              {paused ? '继续计时' : '暂停计时'}
            </button>
            <button className="btn" type="button" onClick={go} disabled={!session_id}>
              进入试讲<Icon name="arrow" size={16} />
            </button>
          </div>
          <p className="micro">归零后自动进入试讲</p>
          {error && <p className="form-error">{error}</p>}
        </section>

        <section className="card-1 prep-note">
          <div className="prep-note__head">
            <h2>教案速记</h2>
            {/* 产品要求明示，用于降低心理负担，因此保持可见、不收进详情层。 */}
            <span className="tag tag--green">
              <Icon name="check" size={12} />仅存本机 · 不上传 · 不评分
            </span>
          </div>
          <textarea
            className="prep-note__area"
            value={note}
            onChange={event => setNote(event.target.value)}
            placeholder={'教学目标\n\n教学重难点\n\n导入 → 新授 → 巩固 → 小结'}
          />
        </section>
      </div>
    </main>
  )
}
