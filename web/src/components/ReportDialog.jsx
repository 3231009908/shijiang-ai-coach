import { useEffect, useId, useRef } from 'react'
import Icon from './Icon.jsx'

export default function ReportDialog({
  title,
  kicker,
  onClose,
  children,
  wide = false,
  audioSrc,
  audioRef,
}) {
  const dialogRef = useRef(null)
  const titleId = useId()

  useEffect(() => {
    const dialog = dialogRef.current
    if (!dialog) return undefined
    dialog.showModal()
    document.body.classList.add('is-modal-open')
    return () => {
      document.body.classList.remove('is-modal-open')
      if (dialog.open) dialog.close()
    }
  }, [])

  return (
    <dialog
      ref={dialogRef}
      className={`dialog${wide ? ' dialog--wide' : ''}`}
      aria-labelledby={titleId}
      onCancel={event => {
        event.preventDefault()
        onClose()
      }}
      onClick={event => {
        if (event.target === event.currentTarget) onClose()
      }}
    >
      <div className="dialog__surface">
        <header className="dialog__header">
          <div>
            {kicker && <span className="eyebrow">{kicker}</span>}
            <h2 id={titleId}>{title}</h2>
          </div>
          <button type="button" className="dialog__close" aria-label="关闭弹窗" onClick={onClose}>
            <Icon name="close" size={17} />
          </button>
        </header>
        {audioSrc && <audio ref={audioRef} className="dialog__audio" controls src={audioSrc} />}
        <div className="dialog__body">{children}</div>
      </div>
    </dialog>
  )
}
