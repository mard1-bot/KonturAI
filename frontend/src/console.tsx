import { useEffect, useId, useRef, useState } from 'react'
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

// Crew illustrations adapted from Agent Console Template by Kedhareswer Naidu (MIT).
export function ConsoleCrew() {
  const hatch = useId()
  const striped = `url(#${hatch})`
  return (
    <div className="console-crew" aria-hidden="true">
      <svg viewBox="0 0 40 64" focusable="false">
        <defs>
          <pattern id={hatch} width="3" height="3" patternUnits="userSpaceOnUse" patternTransform="rotate(38)">
            <rect width="3" height="3" fill="var(--act-surface)" stroke="none" />
            <path d="M0.75 0V3" strokeWidth="0.75" />
          </pattern>
        </defs>
        <path d="M5 61.5h28" strokeWidth="2.2" />
        <path d="M15.2 23.6c1.6-1.5 7.8-1.5 9.6 0l3.6 36.6H11.4Z" fill={striped} />
        <path d="M12 56.6h16.6" />
        <path d="M15.4 24.2c-.9-6.2 1.3-11.4 4.8-11.4s5.7 5.2 4.8 11.4" fill="var(--act-surface)" />
        <ellipse cx="20.2" cy="19" rx="2.5" ry="3.1" fill="var(--act-surface)" />
        <path d="M24.2 27.8c2.6 1.5 4.7 3.3 6.3 5" />
        <circle cx="30.8" cy="33.2" r="1.3" fill="var(--act-surface)" />
        <path d="M31.6 9.6v51.4" strokeWidth="1.5" />
        <circle cx="31.6" cy="7.4" r="2.5" fill="var(--act-surface)" />
      </svg>
      <svg viewBox="0 0 40 64" focusable="false">
        <path d="M5 61.5h30" strokeWidth="2.2" />
        <path d="M11.4 60.6 13 18.8C13.4 9.2 16.9 4.6 20.2 4.6s6.8 4.6 7.2 14.2l1.6 41.8Z" fill="var(--act-crew-fill)" />
        <path d="M23.8 22.5v33.5M26.2 31v24" strokeWidth="0.7" opacity="0.55" />
        <path d="M15.8 33.5l2.1 3-1.1 4.2" strokeWidth="0.8" />
        <path d="M12.4 58.4c1-1.6 2.2-1.6 3.2 0M24.6 58.6c1-1.5 2.2-1.5 3.2 0" strokeWidth="0.9" />
        <circle cx="20.2" cy="12.5" r="2.3" strokeWidth="1.1" />
        <path d="M17.6 12.5h5.2M20.2 16.4v3" strokeWidth="1.1" />
      </svg>
      <svg viewBox="0 0 40 64" focusable="false">
        <path d="M5 61.5h30" strokeWidth="2.2" />
        <path d="M17 30.5C9 28.5 4.4 35.5 4.8 45.2c.4 8.8 5.2 13.8 11.4 14.2Z" fill={striped} />
        <path d="M23 30.5c8-2 12.6 5 12.2 14.7-.4 8.8-5.2 13.8-11.4 14.2Z" fill={striped} />
        <path d="M16.8 30.6c1.2-2.2 5.2-2.2 6.4 0l1.4 29.2h-9.2Z" fill="var(--act-surface)" />
        <path d="M18.4 59.8v1.6M21.6 59.8v1.6M15.6 17 12.6 12.6M24.4 17l3-4.4M20 15.2v-4.6" />
        <circle cx="12.4" cy="12.2" r="1" fill="currentColor" />
        <circle cx="27.6" cy="12.2" r="1" fill="currentColor" />
        <circle cx="20" cy="10.2" r="1" fill="currentColor" />
        <circle cx="20" cy="22" r="7" fill="var(--act-surface)" />
        <circle cx="20" cy="22" r="3.4" fill="var(--act-raised)" strokeWidth="1.1" />
        <circle cx="20" cy="22" r="1.6" fill="currentColor" />
      </svg>
    </div>
  )
}
