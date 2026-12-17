import { FormEvent, ReactNode, useEffect, useId, useRef } from 'react'

export function CreateDialog({
  title,
  children,
  submitLabel,
  submitDisabled = false,
  busy,
  error,
  onClose,
  onSubmit,
}: {
  title: string
  children: ReactNode
  submitLabel: string
  submitDisabled?: boolean
  busy: boolean
  error?: string
  onClose: () => void
  onSubmit: (event: FormEvent<HTMLFormElement>) => void
}) {
  const dialog = useRef<HTMLDialogElement>(null)
  const heading = useId()

  useEffect(() => {
    const element = dialog.current
    const opener = document.activeElement
    element?.showModal()
    return () => {
      element?.close()
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus({ preventScroll: true })
    }
  }, [])

  return (
    <dialog
      ref={dialog}
      aria-labelledby={heading}
      className="m-auto w-[calc(100%-2rem)] max-w-lg rounded-2xl border border-slate-200 bg-white p-6 shadow-xl backdrop:bg-slate-950/45"
      onCancel={(event) => {
        event.preventDefault()
        if (!busy) onClose()
      }}
    >
      <h2 id={heading} className="mb-4 text-xl font-semibold text-slate-900">
        {title}
      </h2>
      <form className="space-y-4" onSubmit={onSubmit}>
        <fieldset className="space-y-4" disabled={busy}>
          {children}
        </fieldset>
        {error && (
          <p role="alert" className="text-sm text-red-700">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" className="button-secondary" onClick={onClose} disabled={busy}>
            Cancel
          </button>
          <button type="submit" className="button-primary" disabled={busy || submitDisabled}>
            {busy ? 'Saving…' : submitLabel}
          </button>
        </div>
      </form>
    </dialog>
  )
}
