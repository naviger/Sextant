import { ReactNode } from 'react'

export function PageFrame({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <div className={`page-frame flex min-w-0 flex-none flex-col overflow-clip ${className}`}>
      {children}
      <footer className="shrink-0 border-t border-slate-200 bg-white px-4 pb-[max(0.5rem,env(safe-area-inset-bottom))] pt-2 text-xs font-semibold text-slate-600 sm:px-6">
        Sextant
      </footer>
    </div>
  )
}

export function PageContent({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <main
      tabIndex={0}
      className="min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-y-contain focus-visible:outline focus-visible:outline-2 focus-visible:-outline-offset-2 focus-visible:outline-sky-700"
    >
      <div className={className}>{children}</div>
    </main>
  )
}
