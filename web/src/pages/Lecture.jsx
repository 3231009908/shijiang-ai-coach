import { useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useLocation } from 'react-router-dom'
import { api } from '../api/client.js'
import { fmtTime } from '../util.js'
import { COPY } from '../copy/zh.js'
import Icon from '../components/Icon.jsx'
import InfoTip from '../components/InfoTip.jsx'
import FlowSteps from '../components/FlowSteps.jsx'
import { resolveSessionContext, saveSessionContext, sessionRoute } from '../sessionContext.js'

const MAX_LOCAL_FILE_BYTES = 200 * 1024 * 1024
const ACCEPTED_EXTENSIONS = new Set(['aac', 'caf', 'flac', 'm4a', 'mp3', 'mp4', 'mpeg', 'oga', 'ogg', 'opus', 'wav', 'wave', 'weba', 'webm'])

function readAudioDuration(file) {
  return new Promise(resolve => {
    const url = URL.createObjectURL(file)
    const audio = document.createElement('audio')
    const finish = value => {
      URL.revokeObjectURL(url)
      audio.removeAttribute('src')
      resolve(value)
    }
    audio.preload = 'metadata'
    audio.onloadedmetadata = () => finish(Number.isFinite(audio.duration) ? audio.duration : null)
    audio.onerror = () => finish(null)
    audio.src = url
  })
}

export default function Lecture() {
  const nav = useNavigate()
  const location = useLocation()
  const sessionContext = useMemo(() => resolveSessionContext(location), [location])
  const { session_id, topic, focus } = sessionContext
  const [state, setState] = useState('idle')
  const [sec, setSec] = useState(0)
  const [board, setBoard] = useState(false)
  const [level, setLevel] = useState(0)
  const [error, setError] = useState(session_id ? null : '缺少会话编号，请返回练习台重新开始。')
  const [recordedBlob, setRecordedBlob] = useState(null)
  const [sourceKind, setSourceKind] = useState(null)
  const [preparedName, setPreparedName] = useState('')
  const [previewUrl, setPreviewUrl] = useState(null)
  const rec = useRef(null)
  const chunks = useRef([])
  const events = useRef([])
  const audioCtx = useRef(null)
  const mediaStream = useRef(null)
  const animationFrame = useRef(null)
  const fileInput = useRef(null)
  const previewUrlRef = useRef(null)

  useEffect(() => {
    if (session_id) saveSessionContext({ session_id, topic, focus, phase: 'lecture' })
  }, [session_id, topic, focus])

  useEffect(() => {
    if (state !== 'recording') return undefined
    const timer = setInterval(() => setSec(value => value + 1), 1000)
    return () => clearInterval(timer)
  }, [state])

  const replacePreview = blob => {
    if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current)
    const next = blob ? URL.createObjectURL(blob) : null
    previewUrlRef.current = next
    setPreviewUrl(next)
  }

  const releaseMedia = () => {
    if (animationFrame.current != null) {
      cancelAnimationFrame(animationFrame.current)
      animationFrame.current = null
    }
    const stream = mediaStream.current
    mediaStream.current = null
    stream?.getTracks().forEach(track => track.stop())
    const context = audioCtx.current
    audioCtx.current = null
    if (context && context.state !== 'closed') context.close().catch(() => {})
  }

  useEffect(() => () => {
    const recorder = rec.current
    rec.current = null
    if (recorder && recorder.state !== 'inactive') {
      recorder.ondataavailable = null
      recorder.onstop = null
      try { recorder.stop() } catch { /* recorder already stopped */ }
    }
    releaseMedia()
    if (previewUrlRef.current) URL.revokeObjectURL(previewUrlRef.current)
  }, [])

  const clearPrepared = () => {
    setRecordedBlob(null)
    setSourceKind(null)
    setPreparedName('')
    setSec(0)
    setError(null)
    replacePreview(null)
    setState('idle')
  }

  const start = async () => {
    if (!session_id) {
      setError('缺少会话编号，请返回练习台重新开始。')
      return
    }
    clearPrepared()
    setBoard(false)
    events.current = []
    chunks.current = []
    let stream
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true })
    } catch {
      setError('无法访问麦克风，请允许浏览器使用麦克风后重试。')
      return
    }
    mediaStream.current = stream
    try {
      audioCtx.current = new AudioContext()
      const source = audioCtx.current.createMediaStreamSource(stream)
      const analyser = audioCtx.current.createAnalyser()
      source.connect(analyser)
      const data = new Uint8Array(analyser.frequencyBinCount)
      const tick = () => {
        if (audioCtx.current?.state === 'running') {
          analyser.getByteFrequencyData(data)
          setLevel(Math.min(100, Math.round(data.reduce((sum, value) => sum + value, 0) / data.length * 1.5)))
          animationFrame.current = requestAnimationFrame(tick)
        }
      }
      tick()
      rec.current = new MediaRecorder(stream)
      rec.current.ondataavailable = event => { if (event.data?.size) chunks.current.push(event.data) }
      rec.current.start(1000)
      setState('recording')
    } catch {
      releaseMedia()
      setError('当前浏览器无法开始录音，请更换支持录音的浏览器后重试。')
    }
  }

  const selectLocalFile = async event => {
    const file = event.target.files?.[0]
    event.target.value = ''
    if (!file) return
    if (!session_id) {
      setError('缺少会话编号，无法上传录音。')
      return
    }
    const extension = file.name.split('.').pop()?.toLowerCase()
    if (!ACCEPTED_EXTENSIONS.has(extension)) {
      setError('暂不支持这个文件格式，请选择 MP3、M4A、WAV、OGG 或 WebM 等常见音频。')
      return
    }
    if (!file.size) {
      setError('这个录音文件是空的，请重新选择。')
      return
    }
    if (file.size > MAX_LOCAL_FILE_BYTES) {
      setError('录音文件超过 200 MB，请压缩后再上传。')
      return
    }
    setError(null)
    setState('preparing')
    events.current = []
    const duration = await readAudioDuration(file)
    setSec(duration ? Math.round(duration) : 0)
    setRecordedBlob(file)
    setPreparedName(file.name)
    setSourceKind('upload')
    replacePreview(file)
    setState('ready')
  }

  const toggleBoard = () => {
    const time = sec
    if (!board) events.current.push({ type: 'board_writing', start: time })
    else {
      const last = events.current[events.current.length - 1]
      if (last?.type === 'board_writing' && last.end == null) last.end = time
    }
    setBoard(!board)
  }

  const closeOpenBoardEvent = end => {
    for (let index = events.current.length - 1; index >= 0; index -= 1) {
      const event = events.current[index]
      if (event.type === 'board_writing' && event.end == null) {
        event.end = end
        break
      }
    }
    setBoard(false)
  }

  const uploadRecording = async blob => {
    if (!blob) return
    if (!session_id) {
      setError('录音已保留，但缺少会话编号，无法上传。')
      setState('ready')
      return
    }
    setState('uploading')
    setError(null)
    try {
      await api.uploadAudio(session_id, blob, events.current)
      setRecordedBlob(null)
      const context = saveSessionContext({ session_id, topic, focus, phase: 'processing' })
      nav(sessionRoute('/session/processing', session_id), { state: context })
    } catch (uploadError) {
      setError(`提交失败：${uploadError?.message || '请检查分析服务后重试。'}`)
      setState('ready')
    }
  }

  const submitPrepared = () => {
    if (sec > 0 && sec < 120 && !confirm(`${COPY.shortRecording} 确定提交分析？`)) return
    uploadRecording(recordedBlob)
  }

  const stop = () => {
    if (sec < 120 && !confirm(`${COPY.shortRecording} 确定结束？`)) return
    const recorder = rec.current
    if (!recorder) return
    closeOpenBoardEvent(sec)
    setState('preparing')
    recorder.onstop = () => {
      const mimeType = recorder.mimeType || chunks.current[0]?.type || 'application/octet-stream'
      const blob = new Blob(chunks.current, { type: mimeType })
      rec.current = null
      setRecordedBlob(blob)
      setPreparedName('刚刚录制的试讲')
      setSourceKind('recorded')
      replacePreview(blob)
      setState('ready')
    }
    try {
      recorder.stop()
    } catch {
      setError('录音结束失败，请刷新页面后重新开始。')
      setState('idle')
    } finally {
      releaseMedia()
    }
  }

  const over = sec >= 600
  const warn = sec >= 540
  const fileSize = recordedBlob?.size
    ? `${(recordedBlob.size / 1024 / 1024).toFixed(recordedBlob.size > 10 * 1024 * 1024 ? 1 : 2)} MB`
    : null

  return (
    <main className="page page--narrow flow">
      <FlowSteps active={2} />

      <header className="page-head center">
        <h1>{topic?.title || '开始你的试讲'}</h1>
        {focus && <span className="focus-pill"><Icon name="target" size={13} />本次焦点 · {focus}</span>}
      </header>

      {state === 'idle' && (
        <div className="mode-grid">
          <button className="mode-card mode-card--primary" type="button" onClick={start} disabled={!session_id}>
            <span className="mode-card__icon"><Icon name="mic" size={20} /></span>
            <strong>现在开始录</strong>
            <span className="mode-card__hint">浏览器麦克风 · 支持板书标记与计时</span>
          </button>
          <button className="mode-card" type="button" onClick={() => fileInput.current?.click()} disabled={!session_id}>
            <span className="mode-card__icon"><Icon name="upload" size={20} /></span>
            <strong>上传本地录音</strong>
            <span className="mode-card__hint">MP3 / M4A / WAV / OGG / WebM，最大 200 MB</span>
          </button>
          <input
            ref={fileInput}
            className="visually-hidden"
            type="file"
            accept="audio/*,video/mp4,video/webm,.m4a,.mp3,.wav,.ogg,.webm,.aac,.flac"
            onChange={selectLocalFile}
          />
        </div>
      )}

      {state === 'recording' && (
        <section className="card-1 recorder">
          <span className="recorder__state"><i />正在录音</span>
          <div className={`timer${over ? ' timer--over' : warn ? ' timer--warn' : ''}`}>
            {fmtTime(sec)}<small>/ 10:00</small>
          </div>
          <div className="meter" aria-label={`当前收音强度 ${level}%`}>
            <i style={{ width: `${level}%` }} />
          </div>
          {over && (
            <p className="notice">
              <Icon name="clock" size={15} className="notice__icon" />
              已超过 10 分钟；真实考场可能在此处打断，本次仍会完整分析。
            </p>
          )}
          <div className="btn-row btn-row--center">
            <button className="btn btn--stop" type="button" onClick={stop}>结束录音</button>
            <button
              className={`btn btn--ghost${board ? ' is-active' : ''}`}
              type="button"
              onClick={toggleBoard}
            >
              {board ? '写板书中 · 点击结束' : '标记正在写板书'}
            </button>
            <InfoTip text={COPY.tips.attribution} label="板书标记的作用" align="end" />
          </div>
        </section>
      )}

      {state === 'preparing' && <div className="loading">正在读取录音信息…</div>}

      {(state === 'ready' || state === 'uploading') && recordedBlob && (
        <section className="card-1 prepared">
          <span className="prepared__icon">
            <Icon name={sourceKind === 'upload' ? 'upload' : 'check'} size={20} />
          </span>
          <div className="prepared__head">
            <span className="eyebrow">{sourceKind === 'upload' ? '本地录音已就绪' : '录音已安全保留'}</span>
            <h2>{preparedName}</h2>
            <p className="meta tnum">
              {sec ? fmtTime(sec) : '时长将在服务端识别'}{fileSize ? ` · ${fileSize}` : ''}
            </p>
          </div>
          {previewUrl && <audio className="prepared__player" controls src={previewUrl} />}
          <div className="btn-row btn-row--center">
            <button className="btn" type="button" onClick={submitPrepared} disabled={state === 'uploading'}>
              {state === 'uploading' ? '正在提交…' : '提交并开始分析'}
              <Icon name="arrow" size={16} />
            </button>
            <button
              className="btn btn--quiet"
              type="button"
              onClick={clearPrepared}
              disabled={state === 'uploading'}
            >
              换一个录音
            </button>
          </div>
          <p className="micro">上传完成前请勿离开此页</p>
        </section>
      )}

      {error && <p className="form-error">{error}</p>}
    </main>
  )
}
