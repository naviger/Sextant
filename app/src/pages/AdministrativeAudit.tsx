import { useEffect, useState } from 'react'
import { LoginButton } from '../components/LoginButton'
import { MainMenu } from '../components/MainMenu'
import { get } from '../services/api'

type Category = 'organization' | 'access' | 'participant' | 'cycle'
type AuditEvent = {
  _key: string
  occurred_at: string
  actor_name: string
  category: Category
  action: string
  source: string
  entity_name: string
  before: Record<string, unknown>
  after: Record<string, unknown>
  fields: string[]
}
type AuditPage = { events: AuditEvent[]; has_more: boolean }

const pageSize = 50
const categories: Record<Category, string> = {
  organization: 'Organizations', access: 'Access', participant: 'Participation', cycle: 'Planning cycles',
}

function display(value: unknown) {
  if (value === null || value === undefined || value === '') return '—'
  return typeof value === 'string' ? value : JSON.stringify(value)
}

export function AdministrativeAudit() {
  const [category, setCategory] = useState<Category | ''>('')
  const [page, setPage] = useState(0)
  const [revision, setRevision] = useState(0)
  const [result, setResult] = useState<AuditPage>()
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    const query = new URLSearchParams({ offset: String(page * pageSize), limit: String(pageSize) })
    if (category) query.set('category', category)
    get<AuditPage>(`/api/v1/administrative-audit?${query}`)
      .then((response) => { if (active) setResult(response) })
      .catch((failure) => { if (active) setError(failure instanceof Error ? failure.message : 'Unable to load audit history.') })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [category, page, revision])

  return <div className="min-h-screen bg-slate-100">
    <header className="flex items-center justify-between border-b bg-white px-6 py-4">
      <img src="/sextant-logo-horiz.svg" alt="Sextant" className="h-8 w-auto" />
      <LoginButton />
    </header>
    <MainMenu breadcrumb="Administration / Audit trail" />
    <main className="mx-auto max-w-6xl px-4 py-8 sm:px-6">
      <section className="surface-panel grid gap-4 rounded-2xl p-5">
        <h1 className="text-2xl font-semibold">Administrative audit trail</h1>
        <p className="text-sm text-slate-600">Review saved changes to organizations, access, participation, and planning cycles.</p>
        <div className="flex flex-wrap items-end gap-3">
          <label>Category
            <select className="input-field mt-1" value={category} onChange={(event) => {
              setCategory(event.target.value as Category | '')
              setPage(0)
            }}>
              <option value="">All changes</option>
              {Object.entries(categories).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
          </label>
          <button className="button-secondary" type="button" disabled={loading} onClick={() => setRevision((value) => value + 1)}>Refresh</button>
        </div>
        {loading ? <p role="status">Loading audit history…</p> : error ? <p role="alert" className="text-rose-700">{error}</p> :
          !result?.events.length ? <p>No recorded changes for this selection.</p> :
          <ul aria-label="Audit events" className="divide-y">
            {result.events.map((event) => <li key={event._key} className="py-3">
              <details>
                <summary className="cursor-pointer">
                  <strong>{event.action} · {event.entity_name}</strong>
                  <span className="ml-2 text-sm text-slate-600">{categories[event.category]} · {event.actor_name} · {new Date(event.occurred_at).toLocaleString()}</span>
                </summary>
                <div className="mt-2 overflow-x-auto">
                  <table className="w-full text-left text-sm">
                    <thead><tr><th scope="col" className="p-2">Field</th><th scope="col" className="p-2">Before</th><th scope="col" className="p-2">After</th></tr></thead>
                    <tbody className="divide-y">
                      {event.fields.map((field) => <tr key={field}>
                        <th scope="row" className="p-2 font-medium capitalize">{field.replace(/_/g, ' ')}</th>
                        <td className="break-all p-2">{display(event.before[field])}</td>
                        <td className="break-all p-2">{display(event.after[field])}</td>
                      </tr>)}
                    </tbody>
                  </table>
                </div>
                <p className="mt-1 text-xs text-slate-500">{event.source}</p>
              </details>
            </li>)}
          </ul>}
        {(page > 0 || result?.has_more) && <nav className="flex gap-2" aria-label="Audit pages">
          <button className="button-secondary" type="button" disabled={loading || page === 0} onClick={() => setPage((value) => value - 1)}>Previous</button>
          <button className="button-secondary" type="button" disabled={loading || !result?.has_more || !!error} onClick={() => setPage((value) => value + 1)}>Next</button>
        </nav>}
      </section>
    </main>
  </div>
}
