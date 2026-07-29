// P1 抽题：回答“这次讲哪课？”
import { useState } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { api } from '../api/client.js'
import { COPY } from '../copy/zh.js'
import Icon from '../components/Icon.jsx'
import FlowSteps from '../components/FlowSteps.jsx'
import { saveSessionContext, sessionRoute } from '../sessionContext.js'

export default function Draw() {
  const nav = useNavigate()
  const focus = useLocation().state?.focus
  const [topic, setTopic] = useState(null)
  const [reqs, setReqs] = useState([])
  const [n, setN] = useState(0)
  const [error, setError] = useState(null)
  const [busy, setBusy] = useState(false)

  const draw = async () => {
    setBusy(true)
    setError(null)
    try {
      const result = await api.drawTopic()
      setTopic(result.topic)
      setReqs(result.requirements || [])
      setN(value => value + 1)
    } catch (requestError) {
      setError(requestError.message || '抽题失败，请稍后重试。')
    } finally {
      setBusy(false)
    }
  }

  const accept = async () => {
    setBusy(true)
    setError(null)
    try {
      const session = await api.createSession({ topic_id: topic.id, topic: topic.title })
      await api.advance(session.session_id, 'prep')
      const context = saveSessionContext({
        session_id: session.session_id,
        topic,
        focus,
        phase: 'prep',
      })
      nav(sessionRoute('/session/prep', session.session_id), { state: context })
    } catch (requestError) {
      setError(requestError.message || '创建练习失败，请稍后重试。')
      setBusy(false)
    }
  }

  return (
    <main className="page page--narrow flow">
      <FlowSteps active={0} />

      {!topic ? (
        <section className="draw-card">
          <span className="draw-card__orb" aria-hidden="true">?</span>
          <h1>准备好就抽一题</h1>
          {focus && <span className="focus-pill"><Icon name="target" size={13} />本次焦点 · {focus}</span>}
          <button className="btn btn--lg" type="button" onClick={draw} disabled={busy}>
            {busy ? '正在抽题…' : '抽取课题'}
          </button>
        </section>
      ) : (
        <section className="draw-card draw-card--topic">
          <span className="tag tag--accent">{topic.grade || '小学数学'}</span>
          <h1>{topic.title}</h1>
          {focus && <span className="focus-pill"><Icon name="target" size={13} />本次焦点 · {focus}</span>}

          <div className="draw-reqs">
            <span className="eyebrow">试讲要求</span>
            <ul>
              {reqs.map((requirement, index) => (
                <li key={index}><Icon name="check" size={14} />{requirement}</li>
              ))}
            </ul>
          </div>

          <div className="btn-row btn-row--center">
            <button className="btn" type="button" onClick={accept} disabled={busy}>
              {busy ? '正在创建练习…' : '接受课题，开始备课'}
            </button>
            <button className="btn btn--quiet" type="button" onClick={draw} disabled={busy}>
              换一题
            </button>
          </div>
          {n >= 3 && <p className="micro">{COPY.redrawHint}</p>}
        </section>
      )}

      {error && <p className="form-error">{error}</p>}
    </main>
  )
}
