// A small spinner with an optional label (respects reduced motion via CSS).

export interface SpinnerProps {
  label?: string
  size?: 'small' | 'medium' | 'large'
}

export default function Spinner({ label, size = 'medium' }: SpinnerProps) {
  return (
    <span className={`spinner-wrap spinner-${size}`} role="status">
      <span className="spinner" aria-hidden="true" />
      {label ? <span className="spinner-label">{label}</span> : <span className="visually-hidden">Loading</span>}
    </span>
  )
}
