import { X } from 'lucide-react'
import { useLayoutEffect, useRef, type ReactNode } from 'react'

/** Native dialog: keeps keyboard focus inside, closes on Escape, returns focus afterwards. */
export function Drawer({
  title,
  subtitle,
  onClose,
  children,
}: {
  title: string
  subtitle?: string
  onClose: () => void
  children: ReactNode
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  // Layout effect: it must close while still on the page, or focus would not go back.
  useLayoutEffect(() => {
    const element = dialog.current
    if (element && !element.open) element.showModal()
    return () => element?.close()
  }, [])
  return (
    <dialog
      ref={dialog}
      aria-labelledby="drawer-title"
      onCancel={(event) => {
        event.preventDefault()
        onClose()
      }}
      onClick={(event) => {
        if (event.target === dialog.current) onClose() // the backdrop
      }}
      className="ml-auto h-dvh max-h-none w-full max-w-xl bg-white p-0 shadow-2xl backdrop:bg-black/35"
    >
      <div className="flex min-h-full flex-col p-6">
        <div className="mb-5 flex items-start justify-between gap-4">
          <div>
            <h2 id="drawer-title" className="text-lg font-semibold">
              {title}
            </h2>
            {subtitle && <p className="text-muted">{subtitle}</p>}
          </div>
          <button
            type="button"
            aria-label="Close"
            onClick={onClose}
            className="hover:bg-accent-soft -mt-1 -mr-2 rounded-lg p-2.5"
          >
            <X size={20} aria-hidden />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  )
}
