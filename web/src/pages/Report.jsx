import { useEffect, useMemo, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../api/client.js'
import Radar from '../components/Radar.jsx'
import ReportDialog from '../components/ReportDialog.jsx'
import ReportAudio from '../components/ReportAudio.jsx'
import StageJourney from '../components/StageJourney.jsx'
import Icon from '../components/Icon.jsx'
import InfoTip from '../components/InfoTip.jsx'
import { fmtTime } from '../util.js'
import { COPY } from '../copy/zh.js'

// 首屏只放这四项，其余指标留在「声音与节奏」章节。
const HERO_METRIC_KEYS = ['duration', 'cpm', 'speech_ratio', 'long_pause']

const LEVEL_TEXT = { green: '保持', yellow: '可优化', orange: '优先处理' }

function shorten(value, max = 42) {
  const text = String(value || '')
  return text.length > max ? `${text.slice(0, max)}…` : text
}

// title_human 是系统写入的规范维度名「短名——副标题」，此处只做展示拆分。
function splitDimTitle(value) {
  const [name, subtitle = ''] = String(value || '').split('——')
  return [name.trim(), subtitle.trim()]
}

function evidenceCount(report) {
  const dimensionEvidence = (report.content_page?.dimensions || []).reduce(
    (total, item) => total + (item.evidence?.length || 0),
    0,
  )
  const timelineEvidence = (report.sound_page?.timeline || []).reduce(
    (total, item) => total + (item.evidence?.length || 0),
    0,
  )
  return dimensionEvidence + timelineEvidence
}

export default function Report() {
  const { id } = useParams()
  const [rep, setRep] = useState(null)
  const [loadError, setLoadError] = useState(null)
  const [modal, setModal] = useState(null)
  const [attr, setAttr] = useState({})
  const [attrError, setAttrError] = useState(null)
  const pageAudioRef = useRef(null)

  useEffect(() => {
    let active = true
    api.getReport(id)
      .then(data => { if (active) setRep(data) })
      .catch(error => { if (active) setLoadError(error.message || '报告加载失败') })
    return () => { active = false }
  }, [id])

  const sections = useMemo(() => {
    if (!rep) return []
    const hasKnowledge = (rep.content_page?.knowledge_cards || []).length > 0
    return [
      { id: 'summary', nav: '结论与机会' },
      hasKnowledge && { id: 'knowledge', nav: '知识风险' },
      { id: 'dimensions', nav: '五维表现' },
      { id: 'structure', nav: '课堂结构' },
      { id: 'sound', nav: '声音与节奏' },
      { id: 'content', nav: '内容参照' },
      { id: 'actions', nav: '训练计划' },
    ].filter(Boolean)
  }, [rep])

  const activeSection = useActiveSection(sections)

  if (loadError) {
    return (
      <div className="empty">
        <Icon name="alert" size={26} />
        <h1>暂时无法打开这份报告</h1>
        <p>{loadError}</p>
        <button className="btn" type="button" onClick={() => window.location.reload()}>重新加载</button>
      </div>
    )
  }
  if (!rep) return <div className="loading">正在生成试讲报告…</div>
  if (rep.score_status === '不适用') return <NotApplicableReport report={rep} />

  const seek = (time) => {
    // 全页共用左侧播放器：弹窗证据也跳这边，避免双播放器不同步。
    const audio = pageAudioRef.current
    if (!audio) return
    const target = Math.max(0, Number(time) - 3)
    if (Number.isFinite(target)) audio.currentTime = target
    audio.play().catch(() => {})
  }

  const jumpTo = (sectionId) => (event) => {
    // HashRouter 下 href="#id" 会抢路由，必须用程序滚动。
    event.preventDefault()
    const node = document.getElementById(sectionId)
    if (!node) return
    node.scrollIntoView({ behavior: 'smooth', block: 'start' })
  }

  const choose = async (pin, choice) => {
    setAttrError(null)
    try {
      const result = await api.setAttribution(rep.report_id, pin.id, choice)
      setAttr(previous => ({ ...previous, [pin.id]: result }))
    } catch (error) {
      setAttrError(error.message || '保存失败，请重试')
    }
  }

  const suggestions = Array.isArray(rep.suggestions) ? rep.suggestions : []
  const stageBar = Array.isArray(rep.stage_bar) ? rep.stage_bar : []
  const soundPage = rep.sound_page || {}
  const contentPage = rep.content_page || {}
  const metrics = Array.isArray(soundPage.metrics) ? soundPage.metrics : []
  const dimensions = Array.isArray(contentPage.dimensions) ? contentPage.dimensions : []
  const knowledgeCards = Array.isArray(contentPage.knowledge_cards) ? contentPage.knowledge_cards : []
  const observedDimensions = dimensions.filter(item => item.covered)
  const evidenceTotal = evidenceCount(rep)
  const quality = rep.data_quality || {}
  const notices = [quality.notice, rep.fragment_notice].filter(Boolean)
  const audioSrc = api.useMock ? null : `/api/audio/${rep.session_id}`
  const timeline = soundPage.timeline || []
  const pins = soundPage.pins || []

  const indexOf = (sectionId) =>
    String(sections.findIndex(item => item.id === sectionId) + 1).padStart(2, '0')

  const qualityTip = [
    COPY.tips.dataQuality,
    Number.isFinite(quality.judges_total)
      ? `本次 ${quality.judges_effective ?? 0}/${quality.judges_total} 位评委输出有效。`
      : '',
  ].filter(Boolean).join('')

  return (
    <main className="report">
      <aside className="report-rail">
        <nav className="report-rail__nav" aria-label="报告章节">
          {sections.map((item, index) => (
            <a
              href={`#${item.id}`}
              key={item.id}
              className={activeSection === item.id ? 'is-on' : undefined}
              aria-current={activeSection === item.id ? 'true' : undefined}
              onClick={jumpTo(item.id)}
            >
              <i>{String(index + 1).padStart(2, '0')}</i>
              <span>{item.nav}</span>
            </a>
          ))}
        </nav>
        <ReportAudio src={audioSrc} audioRef={pageAudioRef} />
      </aside>

      <div className="report-main">
        <header className="report-stage on-stage" id="top">
          <div className="report-stage__bar">
            <span className="report-stage__kicker">试讲诊断报告</span>
            <Link
              className="btn btn--on-stage btn--sm"
              to="/session/draw"
              state={{ focus: rep.focus?.phenomenon?.text }}
            >
              带着焦点再练一次
            </Link>
          </div>

          <div className="report-stage__grid">
            <div className="report-stage__verdict">
              <div className="chip-row">
                <span className="stage-chip">
                  <i className={`dot dot--${rep.headline.duration_level}`} />
                  {rep.score_status}
                </span>
                {rep.ref_band?.band && (
                  <span className="stage-chip">
                    参考档 {rep.ref_band.band}
                    <InfoTip text={COPY.tips.band} label="参考档说明" align="start" />
                  </span>
                )}
                <span className={`stage-chip${quality.confidence === '高' ? '' : ' stage-chip--warn'}`}>
                  可靠度{quality.confidence || '中'}
                  <InfoTip text={qualityTip} label="数据可靠度说明" align="start" />
                </span>
              </div>

              <h1 className="report-stage__topic">{rep.headline.topic}</h1>
              <p className="report-stage__conclusion">{rep.headline.conclusion}</p>

              <div className="chip-row report-stage__proof">
                <span>{observedDimensions.length}/5 维已观察</span>
                <span>{evidenceTotal} 条原话证据</span>
                <span>{stageBar.length} 个课堂环节</span>
              </div>
            </div>

            <button
              type="button"
              className="focus-card"
              onClick={() => setModal({ kind: 'focus' })}
            >
              <span className="focus-card__label">
                <Icon name="target" size={14} />本轮首要机会
              </span>
              <strong className="focus-card__text">{shorten(rep.focus?.phenomenon?.text, 52)}</strong>
              <span className="focus-card__why">{shorten(rep.focus?.why, 64)}</span>
              <span className="focus-card__cta">查看训练处方<Icon name="arrow" size={15} /></span>
            </button>
          </div>

          {notices.length > 0 && (
            <p className="report-stage__notice">
              <Icon name="alert" size={15} />
              {notices.join('；')}。
            </p>
          )}

          <div className="report-stage__facts">
            {HERO_METRIC_KEYS.map(key => {
              const metric = metrics.find(item => item.key === key)
              if (!metric) return null
              return (
                <div className="stage-fact" key={key}>
                  <span className="stage-fact__label">
                    <i className={`dot dot--${metric.level || 'green'}`} />{metric.label}
                  </span>
                  <b className="stage-fact__value">{metric.value_text || '—'}</b>
                </div>
              )
            })}
          </div>
        </header>

        <div className="report-doc">
          <Section id="summary" no={indexOf('summary')} title="结论与机会">
            <div className="verdict-pair">
              {rep.keep && (
                <article className="verdict verdict--keep">
                  <span className="verdict__label">
                    <Icon name="check" size={14} />继续保持
                  </span>
                  <p className="v-conclusion">{rep.keep.text}</p>
                  <Evidence quote={rep.keep.quote} time={rep.keep.t_start} onSeek={seek} />
                </article>
              )}
              <article className="verdict verdict--focus">
                <span className="verdict__label">
                  <Icon name="target" size={14} />优先处理
                </span>
                <p className="v-conclusion">{rep.focus?.phenomenon?.text}</p>
                <p className="verdict__why">{rep.focus?.why}</p>
                <Evidence
                  quote={rep.focus?.phenomenon?.quote}
                  time={rep.focus?.phenomenon?.t_start}
                  onSeek={seek}
                />
              </article>
            </div>
          </Section>

          {knowledgeCards.length > 0 && (
            <Section
              id="knowledge"
              no={indexOf('knowledge')}
              title="需要你回听核对的讲解"
              tip={COPY.tips.asrRisk}
            >
              <div className="stack">
                {knowledgeCards.map((card, index) => (
                  <article
                    key={`${card.t_start}-${index}`}
                    className={`v-risk${card.severity === '红线' ? '' : ' v-risk--soft'}`}
                  >
                    <Icon name="alert" size={17} className="v-risk__icon" />
                    <div className="stack--sm">
                      <span className="tag tag--orange">
                        {card.severity || '风险提示'}
                        {card.needs_audio_review ? ' · 需回听核对' : ''}
                      </span>
                      <p className="v-conclusion">{card.text}</p>
                      <Evidence quote={card.quote} time={card.t_start} onSeek={seek} />
                    </div>
                  </article>
                ))}
              </div>
            </Section>
          )}

          <Section
            id="dimensions"
            no={indexOf('dimensions')}
            title="五维表现"
            tip={COPY.tips.scoreScale}
          >
            <div className="dim-layout">
              <div className="dim-layout__chart">
                {rep.radar
                  ? <Radar scores={rep.radar} size={230} />
                  : <p className="empty-note">本次为部分评分，未覆盖的维度不进入雷达图。</p>}
              </div>
              <div className="dim-list">
                {dimensions.map(item => (
                  <DimensionRow key={item.dim} item={item} />
                ))}
              </div>
            </div>
            <Disclosure label="原话依据" count={`${evidenceTotal} 条`}>
              <DimensionEvidence dimensions={dimensions} onSeek={seek} />
            </Disclosure>
          </Section>

          <Section
            id="structure"
            no={indexOf('structure')}
            title="课堂结构"
            tip={COPY.tips.refRange}
          >
            <StageJourney
              segments={stageBar}
              onSelect={stage => setModal({ kind: 'stage', stage })}
            />
            <StageBalance segments={stageBar} />
            <Disclosure label="逐环节讲评" count={`${timeline.length} 个环节`}>
              <StageTimeline timeline={timeline} onSeek={seek} />
            </Disclosure>
          </Section>

          <Section id="sound" no={indexOf('sound')} title="声音与节奏">
            <MetricGrid metrics={metrics} />
            {pins.length > 0 && (
              <div className="pin-block">
                <h3 className="pin-block__title">
                  需要你确认
                  <InfoTip text={COPY.tips.attribution} label="归因说明" />
                </h3>
                <div className="pin-grid">
                  {pins.map(pin => (
                    <PinCard
                      key={pin.id}
                      pin={pin}
                      chosen={attr[pin.id]}
                      onChoose={choice => choose(pin, choice)}
                      onSeek={seek}
                    />
                  ))}
                </div>
                {attrError && <p className="form-error">{attrError}</p>}
              </div>
            )}
            <Disclosure label="全部指标与参考区间" count={`${metrics.length} 项`}>
              <MetricTable metrics={metrics} />
            </Disclosure>
          </Section>

          <Section
            id="content"
            no={indexOf('content')}
            title="内容参照"
            tip={COPY.tips.neverScored}
          >
            <ContentEvidence content={contentPage} onSeek={seek} />
          </Section>

          <Section id="actions" no={indexOf('actions')} title="训练计划">
            <ActionPlan actions={[rep.focus, ...suggestions].filter(Boolean)} onSeek={seek} />
            <div className="v-action next-step">
              <div>
                <span className="eyebrow">下一步</span>
                <strong className="v-conclusion--lg">
                  只带着第 1 条焦点重录一次，回来核对同一条证据是否变化。
                </strong>
              </div>
              <Link className="btn" to="/session/draw" state={{ focus: rep.focus?.phenomenon?.text }}>
                开始下一次练习<Icon name="arrow" size={16} />
              </Link>
            </div>
          </Section>

          <footer className="report-foot">
            <span>本版本仅评估声音与内容</span>
            <InfoTip text={`${COPY.tips.boundary}${COPY.tips.band}`} label="报告边界说明" align="end" />
          </footer>
        </div>
      </div>

      {modal?.kind === 'stage' && (
        <StageDialog
          stage={modal.stage}
          timeline={timeline}
          onSeek={seek}
          onClose={() => setModal(null)}
        />
      )}

      {modal?.kind === 'focus' && (
        <FocusDialog
          focus={rep.focus}
          onSeek={seek}
          onClose={() => setModal(null)}
        />
      )}
    </main>
  )
}

// 目录高亮：滚动到哪一节，左侧导航就跟到哪一节。
function useActiveSection(sections) {
  const [active, setActive] = useState(null)

  useEffect(() => {
    if (!sections.length) return undefined
    const nodes = sections
      .map(item => document.getElementById(item.id))
      .filter(Boolean)
    if (!nodes.length) return undefined

    const observer = new IntersectionObserver(
      entries => {
        const visible = entries
          .filter(entry => entry.isIntersecting)
          .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)[0]
        if (visible) setActive(visible.target.id)
      },
      { rootMargin: '-96px 0px -60% 0px', threshold: 0 },
    )
    nodes.forEach(node => observer.observe(node))
    return () => observer.disconnect()
  }, [sections])

  return active
}

function Section({ id, no, title, tip, count, children }) {
  return (
    <section className="report-sect" id={id}>
      <div className="sect-head">
        <span className="sect-head__no">{no}</span>
        <h2>
          {title}
          {tip && <InfoTip text={tip} label={`${title}说明`} />}
        </h2>
        {count && <span className="sect-head__count">{count}</span>}
      </div>
      <div className="stack--lg">{children}</div>
    </section>
  )
}

function Disclosure({ label, count, children }) {
  return (
    <details className="disclosure">
      <summary>
        <Icon name="chevron" size={13} className="disclosure__chevron" />
        {label}
        {count && <span className="disclosure__count">{count}</span>}
      </summary>
      <div className="disclosure__body">{children}</div>
    </details>
  )
}

function Evidence({ quote, time, onSeek }) {
  if (!quote) return null
  return (
    <button type="button" className="v-quote" onClick={() => onSeek(time)}>
      <q>{quote}</q>
      <span className="v-quote__time">
        <Icon name="play" size={11} />{fmtTime(time)} 定位原音
      </span>
    </button>
  )
}

function DimensionRow({ item }) {
  const score = item.covered && Number.isFinite(item.score) ? item.score : null
  const [name, subtitle] = splitDimTitle(item.title_human)
  return (
    <article className={`dim-row${score === null ? ' is-void' : ''}`}>
      <div className="dim-row__head">
        <span className="dim-row__code">{item.dim}</span>
        <h3 title={subtitle || undefined}>{name}</h3>
        {score === null
          ? <span className="v-void__label">本片段未覆盖</span>
          : <span className="dim-row__score">{score.toFixed(1)}<small>/5</small></span>}
      </div>
      <div
        className="dim-meter"
        role="progressbar"
        aria-label={`${name}评分`}
        aria-valuemin="1"
        aria-valuemax="5"
        aria-valuenow={score ?? undefined}
      >
        <i style={{ width: `${score === null ? 0 : score * 20}%` }} />
      </div>
      <p className="dim-row__line">{item.one_line}</p>
    </article>
  )
}

function DimensionEvidence({ dimensions, onSeek }) {
  const covered = dimensions.filter(item => (item.evidence?.length || 0) > 0)
  if (!covered.length) return <p className="empty-note">本次没有可引用的原话证据。</p>
  return (
    <div className="evidence-groups">
      {covered.map(item => {
        const [name] = splitDimTitle(item.title_human)
        return (
          <section key={item.dim}>
            <h4 className="evidence-groups__title">
              <span className="dim-row__code">{item.dim}</span>{name}
            </h4>
            {item.evidence.map((quote, index) => (
              <div key={`${quote.t_start}-${index}`}>
                <Evidence quote={quote.quote} time={quote.t_start} onSeek={onSeek} />
                {quote.comment && <p className="v-quote-note">{quote.comment}</p>}
              </div>
            ))}
          </section>
        )
      })}
    </div>
  )
}

function StageBalance({ segments }) {
  const offRange = segments.filter(item => item.level && item.level !== 'green')
  if (!offRange.length) {
    return (
      <p className="stage-balance stage-balance--ok">
        <Icon name="check" size={15} />各环节时间分配都落在参考区间内。
      </p>
    )
  }
  return (
    <div className="stage-balance">
      <Icon name="alert" size={15} />
      <span>偏离参考区间：</span>
      <div className="chip-row">
        {offRange.map(item => {
          const [low, high] = item.ref_range || []
          const ref = Number.isFinite(low) && Number.isFinite(high)
            ? `参考 ${Math.round(low * 100)}–${Math.round(high * 100)}%`
            : '无参考区间'
          return (
            <span className={`tag tag--${item.level}`} key={item.stage}>
              {item.stage} {Math.round((item.ratio || 0) * 100)}%
              <em>{ref}</em>
            </span>
          )
        })}
      </div>
    </div>
  )
}

function StageTimeline({ timeline, onSeek }) {
  if (!timeline.length) return <p className="empty-note">未识别出可讲评的教学环节。</p>
  return (
    <ol className="timeline">
      {timeline.map((segment, index) => (
        <li key={`${segment.stage}-${index}`}>
          <div className="timeline__head">
            <strong>{segment.stage}</strong>
            <span className="micro">{fmtTime(segment.start)}–{fmtTime(segment.end)}</span>
          </div>
          <p className="timeline__line">{segment.one_line}</p>
          {(segment.evidence || []).map((quote, position) => (
            <Evidence
              key={`${quote.t_start}-${position}`}
              quote={quote.quote}
              time={quote.t_start}
              onSeek={onSeek}
            />
          ))}
        </li>
      ))}
    </ol>
  )
}

// 结论先行：指标名 → 人话结论 → 数值行。数字不领先于结论，但也不再是括号里的小字。
function MetricGrid({ metrics }) {
  if (!metrics.length) return <p className="empty-note">本次没有可用的声学指标。</p>
  return (
    <div className="metric-grid">
      {metrics.map(metric => (
        <article className={`metric-card metric-card--${metric.level || 'green'}`} key={metric.key}>
          <span className="metric-card__label">
            <i className={`dot dot--${metric.level || 'green'}`} />{metric.label}
            {metric.key === 'filler' && <InfoTip text={COPY.tips.filler} label="口头禅口径" />}
          </span>
          <p className="metric-card__headline">{metric.headline}</p>
          <div className="v-data-row">
            <b>{metric.value_text || '—'}</b>
            <span>{metric.ref_text || '暂无参考区间'}</span>
          </div>
        </article>
      ))}
    </div>
  )
}

function MetricTable({ metrics }) {
  if (!metrics.length) return <p className="empty-note">本次没有可用的声学指标。</p>
  return (
    <table className="metric-table">
      <thead>
        <tr><th>指标</th><th>本次</th><th>参考</th><th>判定</th></tr>
      </thead>
      <tbody>
        {metrics.map(metric => (
          <tr key={metric.key}>
            <th scope="row">{metric.label}</th>
            <td className="tnum">{metric.value_text || '—'}</td>
            <td className="tnum">{metric.ref_text || '—'}</td>
            <td>
              <span className={`tag tag--${metric.level || 'green'}`}>
                {LEVEL_TEXT[metric.level] || '可优化'}
              </span>
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  )
}

function ContentEvidence({ content, onSeek }) {
  const coverage = content.coverage_checklist || []
  const borrowable = content.borrowable_cards || []

  if (!coverage.length && !borrowable.length) {
    return <p className="empty-note">本次没有同课题参照资料，报告只依据你的录音生成。</p>
  }

  const coveredCount = coverage.filter(item => item.covered).length

  return (
    <div className="stack--lg">
      {coverage.length > 0 && (
        <div>
          <h3 className="subhead">
            知识点覆盖
            <span className="subhead__count tnum">{coveredCount}/{coverage.length} 项已找到原话</span>
          </h3>
          <ul className="coverage">
            {coverage.map((item, index) => (
              <li key={`${item.kp}-${index}`} className={item.covered ? 'is-covered' : ''}>
                <Icon name={item.covered ? 'check' : 'minus'} size={15} />
                <span className="coverage__kp">
                  {item.kp}
                  {item.core && <em className="tag tag--neutral">核心</em>}
                </span>
                {item.quote
                  ? (
                    <button type="button" className="coverage__seek" onClick={() => onSeek(item.t_start)}>
                      <Icon name="play" size={11} />{fmtTime(item.t_start)}
                    </button>
                  )
                  : <span className="micro">{item.note || '本次未检出'}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}

      {borrowable.length > 0 && (
        <Disclosure label="同课题可借鉴做法" count={`${borrowable.length} 条`}>
          <div className="stack">
            {borrowable.map((card, index) => (
              <article className="v-ref" key={index}>
                <span className="v-ref__badge">参照 · 永不计分</span>
                <p>{card.text}</p>
                <p className="micro">{card.source_note}</p>
              </article>
            ))}
          </div>
        </Disclosure>
      )}
    </div>
  )
}

function ActionPlan({ actions, onSeek }) {
  return (
    <ol className="plan">
      {actions.map((item, index) => (
        <li className={`plan-card${index === 0 ? ' is-primary' : ''}`} key={item.id || index}>
          <div className="plan-card__aside">
            <span className="plan-card__no">{String(index + 1).padStart(2, '0')}</span>
            {index === 0 && <span className="tag tag--orange">首要焦点</span>}
          </div>
          <div className="plan-card__body">
            <p className="v-conclusion--lg">{item.phenomenon.text}</p>
            <Evidence
              quote={item.phenomenon.quote}
              time={item.phenomenon.t_start}
              onSeek={onSeek}
            />
            <dl className="plan-steps">
              <div><dt>为什么重要</dt><dd>{item.why}</dd></div>
              <div><dt>下次怎么改</dt><dd>{item.how}</dd></div>
              <div className="is-drill"><dt>刻意练习</dt><dd>{item.drill}</dd></div>
            </dl>
          </div>
        </li>
      ))}
    </ol>
  )
}

function StageDialog({ stage, timeline, onSeek, onClose }) {
  const detail = timeline.find(item => item.stage === stage.stage)
  const [low, high] = stage.ref_range || []
  const refText = Number.isFinite(low) && Number.isFinite(high)
    ? `${Math.round(low * 100)}–${Math.round(high * 100)}%`
    : '暂无'
  return (
    <ReportDialog
      title={stage.stage}
      kicker={`第 ${stage.index + 1} 个教学环节`}
      onClose={onClose}
    >
      <div className="dialog-stats">
        <div className="stat"><span className="stat__label">占比</span><b className="stat__value">{Math.round(stage.ratio * 100)}%</b></div>
        <div className="stat">
          <span className="stat__label">参考区间<InfoTip text={COPY.tips.refRange} label="参考区间说明" /></span>
          <b className="stat__value">{refText}</b>
        </div>
        <div className="stat"><span className="stat__label">时长</span><b className="stat__value">{fmtTime(stage.duration)}</b></div>
        <div className="stat"><span className="stat__label">时间</span><b className="stat__value">{fmtTime(stage.start)}–{fmtTime(stage.end)}</b></div>
      </div>
      <p className="v-conclusion--lg">{detail?.one_line || '该环节已完成识别'}</p>
      {detail?.evidence?.length > 0 && (
        <div className="stack">
          <span className="eyebrow">原话依据</span>
          {detail.evidence.map((item, index) => (
            <Evidence
              key={`${item.t_start}-${index}`}
              quote={item.quote}
              time={item.t_start}
              onSeek={onSeek}
            />
          ))}
        </div>
      )}
    </ReportDialog>
  )
}

function FocusDialog({ focus, onSeek, onClose }) {
  return (
    <ReportDialog
      title="本次训练处方"
      kicker="下一次，只改这一件事"
      onClose={onClose}
    >
      <p className="v-conclusion--lg">{focus?.phenomenon?.text}</p>
      <Evidence
        quote={focus?.phenomenon?.quote}
        time={focus?.phenomenon?.t_start}
        onSeek={onSeek}
      />
      <dl className="plan-steps">
        <div><dt>为什么重要</dt><dd>{focus?.why}</dd></div>
        <div><dt>下次怎么改</dt><dd>{focus?.how}</dd></div>
        <div className="is-drill"><dt>刻意练习</dt><dd>{focus?.drill}</dd></div>
      </dl>
    </ReportDialog>
  )
}

function PinCard({ pin, chosen, onChoose, onSeek }) {
  return (
    <article className="pin-card">
      <button type="button" className="pin-card__time" onClick={() => onSeek(pin.t_start)}>
        <Icon name="play" size={11} />{fmtTime(pin.t_start)}
      </button>
      <p className="v-conclusion">{pin.neutral_text}</p>
      {pin.attribution && !chosen && (
        <div className="pin-card__ask">
          <p>{pin.attribution.question}</p>
          <div className="btn-row">
            {pin.attribution.options.map(option => (
              <button
                type="button"
                className="btn btn--ghost btn--sm"
                key={option}
                onClick={() => onChoose(option)}
              >
                {option}
              </button>
            ))}
          </div>
        </div>
      )}
      {chosen?.variant && (
        <div className="pin-card__result">
          <span className="tag tag--accent">已确认 · {chosen.choice}</span>
          <dl className="plan-steps">
            <div><dt>下次怎么改</dt><dd>{chosen.variant.how}</dd></div>
            <div className="is-drill"><dt>刻意练习</dt><dd>{chosen.variant.drill}</dd></div>
          </dl>
        </div>
      )}
    </article>
  )
}

function NotApplicableReport({ report }) {
  const reason = report.inapplicable_reason
    || report.boundary_reason
    || report.fragment_notice
    || report.headline?.conclusion
    || '本次录音不满足单一试讲评估条件，因此不生成评分与训练建议。'
  return (
    <div className="empty">
      <span className="tag tag--neutral">本次试讲 · 不适用</span>
      <h1>这次不生成评分报告</h1>
      <p>{reason}</p>
      <Link className="btn" to="/session/draw">重新开始</Link>
    </div>
  )
}
