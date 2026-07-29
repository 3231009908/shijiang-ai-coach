// P0 练习台：回答“我现在该练什么？”
import { useEffect, useState } from 'react'
import { Link, useNavigate } from 'react-router-dom'
import { api } from '../api/client.js'
import { COPY } from '../copy/zh.js'
import Icon from '../components/Icon.jsx'
import InfoTip from '../components/InfoTip.jsx'

const STEPS = [
  { no: '01', title: '抽取课题', text: '给出年级、课题与试讲要求。' },
  { no: '02', title: '计时备课', text: '20 分钟速记，教案只留在本机。' },
  { no: '03', title: '试讲复盘', text: '录制或上传后生成训练报告。' },
]

export default function Home() {
  const nav = useNavigate()
  const [hist, setHist] = useState(null)
  useEffect(() => { api.getHistory().then(setHist).catch(() => setHist({ items: [] })) }, [])
  const items = hist?.items || []
  const last = items[0]

  const startPractice = () => nav(
    '/session/draw',
    { state: last?.focus_text ? { focus: last.focus_text } : undefined },
  )

  return (
    <main className="page">
      <section className="home-hero">
        <div className="home-hero__copy">
          <span className="eyebrow">教师资格面试 · 小学数学</span>
          <h1>把一次试讲，<br />变成下一次会做的动作</h1>
          <p className="lede">
            录一段真实试讲，获得带时间戳的课堂结构、内容与表达反馈——每条结论都能点回你的原话。
          </p>
          <div className="btn-row">
            <button className="btn btn--lg" type="button" onClick={startPractice}>
              {last?.focus_text ? '带着上次焦点开练' : '开始一次试讲'}
              <Icon name="arrow" size={17} />
            </button>
          </div>
        </div>

        {/* 报告的三类内容签名示意。不使用任何虚构数值。 */}
        <aside className="home-sample" aria-label="报告内容示意">
          <span className="eyebrow">报告由三类内容组成</span>
          <div className="home-sample__row">
            <span className="tag tag--neutral">结论</span>
            <p className="v-conclusion">一句话说清这堂课的主要风险。</p>
          </div>
          <div className="home-sample__row">
            <span className="tag tag--neutral">证据</span>
            <div className="v-quote" aria-hidden="true">
              <q>把 1 平均分成 10 份，每一份就是十分之一</q>
              <span className="v-quote__time"><Icon name="play" size={11} />04:55 定位原音</span>
            </div>
          </div>
          <div className="home-sample__row">
            <span className="tag tag--orange">动作</span>
            <p className="v-conclusion">下一轮只改这一件事。</p>
          </div>
        </aside>
      </section>

      {last?.focus_text && (
        <section className="home-focus">
          <div>
            <span className="eyebrow"><Icon name="target" size={13} /> 上一次的焦点</span>
            <h2>{last.focus_text}</h2>
          </div>
          <div className="home-focus__side">
            <span className={`tag tag--${last.focus_resolved ? 'green' : 'yellow'}`}>
              {last.focus_resolved ? '已验证' : '待再次验证'}
            </span>
            <button
              className="btn btn--ghost"
              type="button"
              onClick={() => nav('/session/draw', { state: { focus: last.focus_text } })}
            >
              就练这一项
            </button>
          </div>
        </section>
      )}

      <section>
        <div className="sect-head">
          <span className="sect-head__no">—</span>
          <h2>三步完成一次闭环</h2>
        </div>
        <ol className="step-grid">
          {STEPS.map(step => (
            <li key={step.no}>
              <span className="step-grid__no">{step.no}</span>
              <h3>{step.title}</h3>
              <p>{step.text}</p>
            </li>
          ))}
        </ol>
      </section>

      {items.length > 0 && (
        <section>
          <div className="sect-head">
            <span className="sect-head__no">—</span>
            <h2>最近练习</h2>
            <Link className="sect-head__count" to="/history">查看全部</Link>
          </div>
          <ul className="recent">
            {items.slice(0, 3).map(item => (
              <li key={item.report_id}>
                <Link to={`/report/${item.report_id}`}>
                  <span className="recent__topic">{item.topic}</span>
                  <span className="recent__meta">
                    {item.created_at?.slice(0, 10)}
                    {item.ref_band ? ` · 参考档 ${item.ref_band}` : ''}
                  </span>
                  <span className="recent__focus">{item.focus_text || '—'}</span>
                  <Icon name="arrow" size={16} />
                </Link>
              </li>
            ))}
          </ul>
        </section>
      )}

      <footer className="page-foot">
        <span>本版本仅评估声音与内容</span>
        <InfoTip text={COPY.tips.boundary} label="评估边界说明" align="start" />
      </footer>
    </main>
  )
}
