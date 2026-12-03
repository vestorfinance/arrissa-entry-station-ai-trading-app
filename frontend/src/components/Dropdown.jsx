import { useState, useRef, useEffect, useLayoutEffect } from 'react'
import { createPortal } from 'react-dom'
import { ChevronDown, Check } from 'lucide-react'

// A custom, fully-styled dropdown that looks identical on every device/browser
// (native <select> menus are rendered by the OS and vary). Drop-in replacement:
//   <Dropdown value={v} onChange={setV} options={[{value,label}] | [string]} />
// onChange receives the selected VALUE (not an event).
//
// The menu is drawn at the top of the page, under its button, not inside the dropdown. Inside,
// any parent that clips (a card has overflow: hidden) cut it off: on the Autopilot page the
// menus opened and could not be seen. Up here nothing can clip it, and it sits above dialogs.
// It opens upward when there is no room below.
const GAP = 6
const MENU_MAX = 300

export default function Dropdown({
  value, onChange, options = [], disabled = false,
  className = '', placeholder = 'Select…', align = 'left', title,
}) {
  const [open, setOpen] = useState(false)
  const [pos, setPos] = useState(null)
  const ref = useRef(null)
  const btnRef = useRef(null)
  const menuRef = useRef(null)

  useEffect(() => {
    if (!open) return
    const inside = (t) => (ref.current && ref.current.contains(t)) || (menuRef.current && menuRef.current.contains(t))
    const onDoc = (e) => { if (!inside(e.target)) setOpen(false) }
    const onKey = (e) => { if (e.key === 'Escape') setOpen(false) }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => { document.removeEventListener('mousedown', onDoc); document.removeEventListener('keydown', onKey) }
  }, [open])

  // Where the menu goes: under the button, or above it when the page has no room below.
  // Followed on scroll and resize, so it stays with its button.
  useLayoutEffect(() => {
    if (!open) return
    const place = () => {
      const b = btnRef.current?.getBoundingClientRect()
      if (!b) return
      const tall = Math.min(MENU_MAX, menuRef.current?.scrollHeight || MENU_MAX)
      const below = window.innerHeight - b.bottom - GAP
      const up = below < tall && b.top - GAP > below
      setPos({
        minWidth: b.width,
        ...(align === 'right' ? { right: Math.max(8, window.innerWidth - b.right) } : { left: Math.max(8, b.left) }),
        ...(up ? { bottom: window.innerHeight - b.top + GAP } : { top: b.bottom + GAP }),
        maxHeight: Math.max(120, Math.min(MENU_MAX, (up ? b.top : window.innerHeight - b.bottom) - GAP - 8)),
      })
    }
    place()
    const raf = requestAnimationFrame(place)   // again once the menu has its real height
    window.addEventListener('scroll', place, true)
    window.addEventListener('resize', place)
    return () => {
      cancelAnimationFrame(raf)
      window.removeEventListener('scroll', place, true)
      window.removeEventListener('resize', place)
    }
  }, [open, align])

  const opts = options.map((o) => (o && typeof o === 'object' ? o : { value: o, label: String(o) }))
  const sel = opts.find((o) => String(o.value) === String(value))

  return (
    <div className={'dd ' + className + (disabled ? ' dd--disabled' : '')} ref={ref}>
      <button type="button" className="dd-btn" disabled={disabled} title={title} ref={btnRef}
              aria-haspopup="listbox" aria-expanded={open}
              onClick={() => !disabled && setOpen((o) => !o)}>
        <span className="dd-label">{sel ? sel.label : placeholder}</span>
        <ChevronDown size={14} strokeWidth={2} className={'dd-caret' + (open ? ' dd-caret--open' : '')} />
      </button>
      {open && createPortal(
        <div ref={menuRef} className={'dd-menu dd-menu--floating ' + (className ? className.split(' ').map((c) => c && c + '-menu').join(' ') : '')}
             role="listbox" style={pos || { visibility: 'hidden' }}>
          {opts.map((o) => {
            const on = String(o.value) === String(value)
            return (
              <button type="button" key={String(o.value)} role="option" aria-selected={on}
                      className={'dd-opt' + (on ? ' dd-opt--on' : '')}
                      onClick={() => { onChange(o.value); setOpen(false) }}>
                <span className="dd-opt-label">{o.label}</span>
                {on && <Check size={14} strokeWidth={2.4} className="dd-opt-check" />}
              </button>
            )
          })}
        </div>,
        document.body,
      )}
    </div>
  )
}
