import { useEffect, useId, useState } from 'react'
import { searchUserDirectory, SextantDirectoryUser } from '../services/api'

type UserPickerProps = {
  label: string
  value: string[]
  onChange: (ids: string[]) => void
  multiple?: boolean
  search?: typeof searchUserDirectory
}

export function UserPicker({ label, value, onChange, multiple = false, search = searchUserDirectory }: UserPickerProps) {
  const id = useId()
  const [query, setQuery] = useState('')
  const [results, setResults] = useState<SextantDirectoryUser[]>([])
  const [known, setKnown] = useState<Record<string, SextantDirectoryUser>>({})
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const selectedKey = JSON.stringify(value)
  const term = query.trim()

  useEffect(() => {
    const ids: string[] = JSON.parse(selectedKey)
    if (!ids.length) return
    let active = true
    search({ ids }).then((users) => {
      if (active) setKnown((current) => ({ ...current, ...Object.fromEntries(users.map((user) => [user.id, user])) }))
    }).catch(() => undefined)
    return () => { active = false }
  }, [selectedKey, search])

  useEffect(() => {
    if (term.length < 2) return
    let active = true
    const timer = window.setTimeout(() => {
      search({ query: term }).then((users) => {
        if (active) setResults(users)
      }).catch((failure) => {
        if (active) setError(failure instanceof Error ? failure.message : 'Unable to search for users')
      }).finally(() => { if (active) setLoading(false) })
    }, 250)
    return () => { active = false; window.clearTimeout(timer) }
  }, [term, search])

  const available = results.filter((user) => !value.includes(user.id))
  const select = (user: SextantDirectoryUser) => {
    setKnown((current) => ({ ...current, [user.id]: user }))
    onChange(multiple ? [...value, user.id] : [user.id])
    setQuery('')
    setResults([])
    setError('')
  }

  return <div className="grid gap-1">
    <label htmlFor={id}>{label}</label>
    {value.length > 0 && <ul className="flex flex-wrap gap-2" aria-label={`Selected ${label.toLowerCase()}`}>
      {value.map((subject, index) => {
        const name = known[subject]?.name ?? 'Unavailable user'
        return <li key={subject} className="flex items-center gap-2 rounded-lg bg-slate-100 px-2 py-1 text-sm">
          <span>{name}</span>
          <button type="button" className="font-semibold text-slate-700" aria-label={`Remove ${name} from ${label.toLowerCase()} (${index + 1})`}
            onClick={() => onChange(value.filter((item) => item !== subject))}>×</button>
        </li>
      })}
    </ul>}
    <input id={id} type="search" className="input-field w-full" placeholder="Search by name, username, or email" value={query} maxLength={100}
      disabled={multiple && value.length >= 25}
      onChange={(event) => {
        const next = event.target.value
        if (next.trim() !== term) {
          setResults([])
          setError('')
          setLoading(next.trim().length >= 2)
        }
        setQuery(next)
      }} onKeyDown={(event) => { if (event.key === 'Enter') event.preventDefault() }} />
    {term.length >= 2 && <>
      {loading && <p role="status" className="text-sm text-slate-600">Searching users…</p>}
      {error && <p role="alert" className="text-sm text-red-700">{error}</p>}
      {!loading && !error && (available.length ? <ul className="max-h-44 overflow-auto rounded-lg border border-slate-200 bg-white" aria-label={`${label} search results`}>
        {available.map((user) => <li key={user.id}><button className="w-full px-3 py-2 text-left text-sm hover:bg-slate-100 focus-visible:bg-slate-100"
          type="button" onClick={() => select(user)}>{user.name}{user.username !== user.name && <span className="ml-2 text-slate-600">{user.username}</span>}</button></li>)}
      </ul> : <p role="status" className="text-sm text-slate-600">No matching users.</p>)}
    </>}
  </div>
}
