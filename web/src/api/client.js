// mock/真实后端切换层。报告页开发只依赖 report.schema 的 mock 数据，前后端并行。
import reportDemo from '../mock/report_demo.json'
import historyDemo from '../mock/history_demo.json'
import topicsDemo from '../mock/topics.json'

const USE_MOCK = import.meta.env.VITE_USE_MOCK === 'true'
const j = async (response) => {
  const body = await response.json().catch(() => null)
  if (!response.ok) {
    const message = typeof body?.detail === 'string'
      ? body.detail
      : `请求失败（${response.status}）`
    throw new Error(message)
  }
  return body
}

export const api = {
  useMock: USE_MOCK,
  drawTopic: () => USE_MOCK
    ? Promise.resolve({ topic: topicsDemo.topics[Math.floor(Math.random() * topicsDemo.topics.length)], requirements: topicsDemo.default_requirements })
    : fetch('/api/topics/draw').then(j),
  listTopics: () => USE_MOCK ? Promise.resolve(topicsDemo) : fetch('/api/topics').then(j),
  createSession: (payload) => USE_MOCK
    ? Promise.resolve({ session_id: 'demo-session', state: 'draw' })
    : fetch('/api/sessions', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) }).then(j),
  advance: (sid, to) => USE_MOCK
    ? Promise.resolve({ session_id: sid, state: to })
    : fetch(`/api/sessions/${sid}/advance`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ to }) }).then(j),
  uploadAudio: (sid, blob, userEvents) => {
    if (USE_MOCK) return Promise.resolve({ session_id: sid, state: 'processing' })
    const fd = new FormData()
    const originalName = typeof blob.name === 'string' ? blob.name : null
    const extension = blob.type?.includes('ogg')
      ? 'ogg'
      : blob.type?.includes('mp4')
        ? 'm4a'
        : blob.type?.includes('webm')
          ? 'webm'
          : 'bin'
    fd.append('file', blob, originalName || `lecture.${extension}`)
    fd.append('user_events', JSON.stringify(userEvents || []))
    return fetch(`/api/sessions/${sid}/audio`, { method: 'POST', body: fd }).then(j)
  },
  // 返回 EventSource 或 mock 定时器句柄；onStage(stage), onDone(reportId), onError(error)
  subscribeProgress: (sid, onStage, onDone, onError = console.error) => {
    if (USE_MOCK) {
      const stages = ['asr', 'acoustic', 'segmenter', 'judge', 'patterns', 'report']
      let i = 0
      const t = setInterval(() => {
        if (i < stages.length) onStage(stages[i++])
        else { clearInterval(t); onDone('demo-001') }
      }, 800)
      return () => clearInterval(t)
    }
    const es = new EventSource(`/api/sessions/${sid}/progress`)
    let connectionFailures = 0
    es.onopen = () => { connectionFailures = 0 }
    es.onerror = () => {
      connectionFailures += 1
      if (connectionFailures >= 3) {
        es.close()
        onError({ message: '无法连接处理服务，请确认 FastAPI 后端已启动。' })
      }
    }
    es.addEventListener('stage_started', (e) => onStage(e.data))
    es.addEventListener('done', (e) => { es.close(); onDone(e.data) })
    es.addEventListener('pipeline_failed', (e) => {
      es.close()
      try { onError(JSON.parse(e.data)) } catch { onError({ message: e.data }) }
    })
    return () => es.close()
  },
  getReport: (rid) => USE_MOCK ? Promise.resolve(reportDemo) : fetch(`/api/reports/${rid}`).then(j),
  setAttribution: (rid, pinId, choice) => USE_MOCK
    ? Promise.resolve({ pin_id: pinId, choice, variant: reportDemo.sound_page.pins.find(p => p.id === pinId)?.attribution.variants[choice] })
    : fetch(`/api/reports/${rid}/attribution`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ pin_id: pinId, choice }) }).then(j),
  getHistory: () => USE_MOCK ? Promise.resolve(historyDemo) : fetch('/api/history').then(j),
}
