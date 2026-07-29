// 内联 SVG 图标集，替代文本符号（✓ ○ ! → × 🎯 ▸）。
// 手写而非引入图标库，避免依赖膨胀。
const PATHS = {
  info: <path d="M8 7.4v4.2M8 4.6h.01" />,
  check: <path d="M3 8.6l3.2 3.2L13 4.8" />,
  alert: (
    <>
      <path d="M8 2.6l6 11.2H2L8 2.6z" />
      <path d="M8 6.6v3.1M8 11.9h.01" />
    </>
  ),
  arrow: <path d="M3 8h9.4M8.8 4.4L12.6 8l-3.8 3.6" />,
  clock: (
    <>
      <circle cx="8" cy="8" r="5.8" />
      <path d="M8 4.9V8l2.3 1.5" />
    </>
  ),
  play: <path d="M5.6 3.9l6.4 4.1-6.4 4.1V3.9z" fill="currentColor" stroke="none" />,
  pause: (
    <>
      <rect x="4.6" y="3.6" width="2.2" height="8.8" rx="0.6" fill="currentColor" stroke="none" />
      <rect x="9.2" y="3.6" width="2.2" height="8.8" rx="0.6" fill="currentColor" stroke="none" />
    </>
  ),
  chevron: <path d="M6.2 3.6L10.6 8l-4.4 4.4" />,
  close: <path d="M4 4l8 8M12 4l-8 8" />,
  minus: <path d="M3.6 8h8.8" />,
  circle: <circle cx="8" cy="8" r="5.4" />,
  target: (
    <>
      <circle cx="8" cy="8" r="5.8" />
      <circle cx="8" cy="8" r="2.2" />
    </>
  ),
  trend: <path d="M2.4 11.6l3.8-4 2.6 2.2 4.8-5.4" />,
  mic: (
    <>
      <path d="M8 2.6a2 2 0 0 1 2 2v3.2a2 2 0 0 1-4 0V4.6a2 2 0 0 1 2-2z" />
      <path d="M4.2 7.6a3.8 3.8 0 0 0 7.6 0M8 11.4v2" />
    </>
  ),
  upload: <path d="M8 12.4V3.6M4.6 7L8 3.6 11.4 7M3.4 12.8h9.2" />,
}

export default function Icon({ name, size = 16, className, ...rest }) {
  const path = PATHS[name]
  if (!path) return null
  return (
    <svg
      className={className}
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      style={{ flex: 'none' }}
      {...rest}
    >
      {path}
    </svg>
  )
}
