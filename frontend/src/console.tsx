import { useEffect, useRef, useState } from 'react'
import type { ReactNode } from 'react'

export const sidebarDrawer = '(width < 720px)'
export const inspectorDrawer = '(width < 1000px)'

export function useMedia(query: string) {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches)
  useEffect(() => {
    const media = window.matchMedia(query)
    const update = () => setMatches(media.matches)
    media.addEventListener('change', update)
    update()
    return () => media.removeEventListener('change', update)
  }, [query])
  return matches
}

export function KonturMark() {
  return <span className="brand-mark" aria-hidden="true"><span /><span /></span>
}

export function ConsolePane({ id, label, className, drawer, onClose, children }: {
  id: string
  label: string
  className: string
  drawer: boolean
  onClose: () => void
  children: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    if (drawer && ref.current && !ref.current.open) ref.current.showModal()
  }, [drawer])

  if (!drawer) return <aside id={id} aria-label={label} className={className}>{children}</aside>

  return (
    <dialog id={id} ref={ref} aria-label={label} className={`console-drawer ${className}`}
      onCancel={event => { event.preventDefault(); onClose() }}
      onClick={event => { if (event.target === event.currentTarget) onClose() }}>
      <div className="drawer-content">{children}</div>
    </dialog>
  )
}
