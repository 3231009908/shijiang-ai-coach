// 详情层载体：合规声明、免责与口径说明收进这里，不占展示层版面。
// 替代原生 title 属性——后者在触屏上完全不可用且样式不可控。
import { useEffect, useId, useRef, useState } from 'react'

export default function InfoTip({ text, label = '查看说明', align = 'center' }) {
  const [open, setOpen] = useState(false)
  const wrapRef = useRef(null)
  const panelId = useId()

  useEffect(() => {
    if (!open) return undefined
    const onKeyDown = (event) => { if (event.key === 'Escape') setOpen(false) }
    const onPointerDown = (event) => {
      if (!wrapRef.current?.contains(event.target)) setOpen(false)
    }
    document.addEventListener('keydown', onKeyDown)
    document.addEventListener('pointerdown', onPointerDown)
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.removeEventListener('pointerdown', onPointerDown)
    }
  }, [open])

  if (!text) return null

  return (
    <span className="infotip" ref={wrapRef}>
      <button
        type="button"
        className="infotip__btn"
        aria-expanded={open}
        aria-controls={open ? panelId : undefined}
        aria-label={label}
        onClick={() => setOpen(value => !value)}
      >
        i
      </button>
      {open && (
        <span
          id={panelId}
          role="tooltip"
          className={`infotip__panel${align === 'center' ? '' : ` infotip__panel--${align}`}`}
        >
          {text}
        </span>
      )}
    </span>
  )
}
