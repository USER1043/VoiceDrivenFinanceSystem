import { type ReactNode, useEffect, useRef } from 'react'

/** Native <dialog>: focus trapping, Escape to close and the backdrop come for free. */
export default function Modal({
  title,
  onClose,
  children,
}: {
  title: string
  onClose: () => void
  children: ReactNode
}) {
  const ref = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const dialog = ref.current
    if (dialog && !dialog.open) {
      dialog.showModal()
      // showModal focuses the first button (Close). Prefer the field that asks for focus, and
      // otherwise the dialog itself. React's autoFocus runs too early, while it is still closed.
      const field = dialog.querySelector<HTMLElement>('[data-autofocus]')
      ;(field ?? dialog).focus()
    }
    return () => dialog?.close()
  }, [])

  return (
    <dialog
      ref={ref}
      className="sheet"
      tabIndex={-1}
      aria-label={title}
      onClose={() => {
        // StrictMode closes and reopens the dialog in development; ignore that stale event.
        if (!ref.current?.open) onClose()
      }}
      onClick={(event) => {
        if (event.target === ref.current) onClose() // backdrop tap
      }}
    >
      <div className="sheet-head">
        <h2>{title}</h2>
        <button type="button" className="icon-button" aria-label="Close" onClick={onClose}>
          ✕
        </button>
      </div>
      {children}
    </dialog>
  )
}
