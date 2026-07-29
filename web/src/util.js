export const fmtTime = (s) => {
  if (s == null) return ''
  const m = Math.floor(s / 60), sec = Math.floor(s % 60)
  return `${m}:${String(sec).padStart(2, '0')}`
}
export const LEVEL_TAG = { green: 'tag green', yellow: 'tag yellow', orange: 'tag orange' }
