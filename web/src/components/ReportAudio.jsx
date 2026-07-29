import { useEffect, useRef, useState } from 'react'
import Icon from './Icon.jsx'
import { fmtTime } from '../util.js'

// 报告页原音播放器：自定义进度条，保证侧栏里也能精确拖到时间点；
// 对外暴露与原生 <audio> 相同的 ref，供证据时间戳 seek 联动。
export default function ReportAudio({ src, audioRef }) {
  const internalRef = useRef(null)
  const trackRef = useRef(null)
  const dragging = useRef(false)
  const [playing, setPlaying] = useState(false)
  const [current, setCurrent] = useState(0)
  const [duration, setDuration] = useState(0)
  const [flash, setFlash] = useState(false)

  // 把内部 audio 节点同步给父级 ref，这样 Evidence 的 onSeek 不用改调用方式。
  useEffect(() => {
    const node = internalRef.current
    if (!node) return undefined
    if (typeof audioRef === 'function') audioRef(node)
    else if (audioRef) audioRef.current = node
    return () => {
      if (typeof audioRef === 'function') audioRef(null)
      else if (audioRef) audioRef.current = null
    }
  }, [audioRef, src])

  useEffect(() => {
    const audio = internalRef.current
    if (!audio) return undefined

    const onTime = () => { if (!dragging.current) setCurrent(audio.currentTime || 0) }
    const onMeta = () => setDuration(Number.isFinite(audio.duration) ? audio.duration : 0)
    const onPlay = () => setPlaying(true)
    const onPause = () => setPlaying(false)
    const onSeeked = () => {
      setCurrent(audio.currentTime || 0)
      setFlash(true)
    }

    audio.addEventListener('timeupdate', onTime)
    audio.addEventListener('loadedmetadata', onMeta)
    audio.addEventListener('durationchange', onMeta)
    audio.addEventListener('play', onPlay)
    audio.addEventListener('pause', onPause)
    audio.addEventListener('seeked', onSeeked)
    return () => {
      audio.removeEventListener('timeupdate', onTime)
      audio.removeEventListener('loadedmetadata', onMeta)
      audio.removeEventListener('durationchange', onMeta)
      audio.removeEventListener('play', onPlay)
      audio.removeEventListener('pause', onPause)
      audio.removeEventListener('seeked', onSeeked)
    }
  }, [src])

  useEffect(() => {
    if (!flash) return undefined
    const timer = setTimeout(() => setFlash(false), 700)
    return () => clearTimeout(timer)
  }, [flash])

  if (!src) return null

  const ratio = duration > 0 ? Math.min(1, Math.max(0, current / duration)) : 0

  const seekFromClientX = (clientX) => {
    const audio = internalRef.current
    const track = trackRef.current
    if (!audio || !track || !duration) return
    const rect = track.getBoundingClientRect()
    const next = ((clientX - rect.left) / rect.width) * duration
    audio.currentTime = Math.min(duration, Math.max(0, next))
    setCurrent(audio.currentTime)
  }

  const onPointerDown = (event) => {
    event.preventDefault()
    dragging.current = true
    seekFromClientX(event.clientX)
    event.currentTarget.setPointerCapture?.(event.pointerId)
  }

  const onPointerMove = (event) => {
    if (!dragging.current) return
    seekFromClientX(event.clientX)
  }

  const onPointerUp = () => { dragging.current = false }

  const toggle = async () => {
    const audio = internalRef.current
    if (!audio) return
    if (audio.paused) await audio.play().catch(() => {})
    else audio.pause()
  }

  const nudge = (delta) => {
    const audio = internalRef.current
    if (!audio) return
    audio.currentTime = Math.min(duration || audio.duration || 0, Math.max(0, audio.currentTime + delta))
    setCurrent(audio.currentTime)
  }

  return (
    <div className={`report-audio${flash ? ' is-seeked' : ''}`}>
      <div className="report-audio__head">
        <Icon name="play" size={12} />
        <span>原音回听</span>
      </div>

      <audio ref={internalRef} src={src} preload="metadata" />

      <button
        type="button"
        className="report-audio__play"
        onClick={toggle}
        aria-label={playing ? '暂停' : '播放'}
      >
        <Icon name={playing ? 'pause' : 'play'} size={16} />
      </button>

      <div className="report-audio__times">
        <b className="tnum">{fmtTime(current)}</b>
        <span className="tnum">{duration ? fmtTime(duration) : '—:—'}</span>
      </div>

      <div
        ref={trackRef}
        className="report-audio__track"
        role="slider"
        tabIndex={0}
        aria-label="播放进度"
        aria-valuemin={0}
        aria-valuemax={Math.round(duration || 0)}
        aria-valuenow={Math.round(current)}
        aria-valuetext={`${fmtTime(current)} / ${fmtTime(duration)}`}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={onPointerUp}
        onKeyDown={(event) => {
          if (event.key === 'ArrowLeft') { event.preventDefault(); nudge(-3) }
          if (event.key === 'ArrowRight') { event.preventDefault(); nudge(3) }
        }}
      >
        <i style={{ width: `${ratio * 100}%` }} />
        <em style={{ left: `${ratio * 100}%` }} />
      </div>

      <div className="report-audio__nudge">
        <button type="button" onClick={() => nudge(-3)} aria-label="回退 3 秒">−3s</button>
        <button type="button" onClick={() => nudge(3)} aria-label="前进 3 秒">+3s</button>
      </div>
    </div>
  )
}
