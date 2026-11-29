// Photo pages for the start screen: drag-and-drop or pick, thumbnails in page order, remove and reorder.
// Client-side checks mirror the backend (≤6 images, PNG/JPEG, ≤10 MB each); the server still has the last word.
import { useEffect, useId, useRef, useState, type DragEvent } from 'react'

export const MAX_PHOTOS = 6
export const MAX_PHOTO_BYTES = 10 * 1024 * 1024
const ACCEPTED = ['image/png', 'image/jpeg']

export interface Photo {
  id: string
  file: File
  url: string // object URL for the thumbnail
}

export interface PhotoPickerProps {
  photos: Photo[]
  onChange: (photos: Photo[]) => void
  disabled?: boolean
}

let nextId = 0

function formatBytes(bytes: number): string {
  if (bytes < 1024 * 1024) return `${Math.max(1, Math.round(bytes / 1024))} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function isAccepted(file: File): boolean {
  if (ACCEPTED.includes(file.type)) return true
  // Some systems leave `type` empty: fall back to the extension.
  return file.type === '' && /\.(png|jpe?g)$/i.test(file.name)
}

export default function PhotoPicker({ photos, onChange, disabled = false }: PhotoPickerProps) {
  const [dragging, setDragging] = useState(false)
  const [problems, setProblems] = useState<string[]>([])
  const inputRef = useRef<HTMLInputElement>(null)
  const hintId = useId()

  // Revoke every thumbnail URL when the picker goes away.
  const latest = useRef(photos)
  useEffect(() => {
    latest.current = photos
  })
  useEffect(() => () => latest.current.forEach((p) => URL.revokeObjectURL(p.url)), [])

  const add = (incoming: File[]) => {
    if (disabled || incoming.length === 0) return
    const found: string[] = []
    const accepted: Photo[] = []
    for (const file of incoming) {
      if (!isAccepted(file)) {
        found.push(`“${file.name}” is not a PNG or JPEG photo, so it was left out.`)
        continue
      }
      if (file.size > MAX_PHOTO_BYTES) {
        found.push(`“${file.name}” is ${formatBytes(file.size)}; photos must be 10 MB or less.`)
        continue
      }
      if (photos.length + accepted.length >= MAX_PHOTOS) {
        found.push(`Only ${MAX_PHOTOS} pages fit in one proof, so “${file.name}” was left out.`)
        continue
      }
      accepted.push({ id: `p${nextId++}`, file, url: URL.createObjectURL(file) })
    }
    setProblems(found)
    if (accepted.length > 0) onChange([...photos, ...accepted])
  }

  const remove = (id: string) => {
    const gone = photos.find((p) => p.id === id)
    if (gone) URL.revokeObjectURL(gone.url)
    setProblems([])
    onChange(photos.filter((p) => p.id !== id))
  }

  const move = (index: number, by: -1 | 1) => {
    const to = index + by
    if (to < 0 || to >= photos.length) return
    const next = [...photos]
    ;[next[index], next[to]] = [next[to], next[index]]
    onChange(next)
  }

  const onDrop = (e: DragEvent<HTMLDivElement>) => {
    e.preventDefault()
    setDragging(false)
    add([...e.dataTransfer.files])
  }

  const full = photos.length >= MAX_PHOTOS

  return (
    <div className="stack">
      <div
        className={`dropzone${dragging ? ' dropzone-active' : ''}${disabled || full ? ' dropzone-disabled' : ''}`}
        onDragEnter={(e) => {
          e.preventDefault()
          if (!disabled) setDragging(true)
        }}
        onDragOver={(e) => {
          e.preventDefault()
          e.dataTransfer.dropEffect = disabled || full ? 'none' : 'copy'
        }}
        onDragLeave={(e) => {
          if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setDragging(false)
        }}
        onDrop={onDrop}
      >
        <span className="dropzone-icon" aria-hidden="true">
          ⬒
        </span>
        <p className="dropzone-title">
          {full ? `That's ${MAX_PHOTOS} pages: the most one proof can have.` : 'Drop photos of your proof here'}
        </p>
        <p className="dropzone-hint" id={hintId}>
          PNG or JPEG, up to {MAX_PHOTOS} pages, 10 MB each. Add them in page order; you can reorder below.
        </p>
        <button
          type="button"
          className="btn"
          disabled={disabled || full}
          aria-describedby={hintId}
          onClick={() => inputRef.current?.click()}
        >
          Choose photos…
        </button>
        <input
          ref={inputRef}
          type="file"
          accept="image/png,image/jpeg"
          multiple
          hidden
          onChange={(e) => {
            add(e.target.files ? [...e.target.files] : [])
            e.target.value = '' // picking the same file again still fires
          }}
        />
      </div>

      {problems.length > 0 && (
        <div className="banner banner-warning" role="alert">
          <span className="banner-icon" aria-hidden="true">
            !
          </span>
          <div className="banner-body">
            {problems.map((p) => (
              <p key={p} className="banner-message">
                {p}
              </p>
            ))}
          </div>
          <button type="button" className="banner-close" aria-label="Dismiss" onClick={() => setProblems([])}>
            ×
          </button>
        </div>
      )}

      {photos.length > 0 && (
        <ol className="thumbs" aria-label="Pages, in order">
          {photos.map((p, i) => (
            <li key={p.id} className="thumb">
              <div className="thumb-frame">
                <img src={p.url} alt={`Page ${i + 1}: ${p.file.name}`} />
                <span className="thumb-page">Page {i + 1}</span>
              </div>
              <p className="thumb-name" title={p.file.name}>
                {p.file.name}
              </p>
              <p className="thumb-size faint">{formatBytes(p.file.size)}</p>
              <div className="thumb-actions">
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  disabled={disabled || i === 0}
                  aria-label={`Move page ${i + 1} earlier`}
                  title="Move earlier"
                  onClick={() => move(i, -1)}
                >
                  ↑
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  disabled={disabled || i === photos.length - 1}
                  aria-label={`Move page ${i + 1} later`}
                  title="Move later"
                  onClick={() => move(i, 1)}
                >
                  ↓
                </button>
                <button
                  type="button"
                  className="btn btn-ghost btn-small"
                  disabled={disabled}
                  aria-label={`Remove page ${i + 1}`}
                  title="Remove"
                  onClick={() => remove(p.id)}
                >
                  ✕
                </button>
              </div>
            </li>
          ))}
        </ol>
      )}
    </div>
  )
}
