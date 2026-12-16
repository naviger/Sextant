import { useEffect, useState } from 'react'
import { searchUserDirectory, SextantDirectoryUser } from '../services/api'

const pageSize = 25

type Props = {
  selectedId?: string
  disabled: boolean
  revision: number
  onSelect: (userId: string) => void
}

export function UserDirectory({ selectedId, disabled, revision, onSelect }: Props) {
  const [query, setQuery] = useState('')
  const [unassigned, setUnassigned] = useState(false)
  const [page, setPage] = useState(0)
  const [users, setUsers] = useState<SextantDirectoryUser[]>([])
  const [selectedUser, setSelectedUser] = useState<SextantDirectoryUser>()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    const timer = window.setTimeout(() => {
      searchUserDirectory({ query: query.trim(), offset: page * pageSize, limit: pageSize + 1, unassigned })
        .then((result) => { if (active) setUsers(result) })
        .catch((failure) => {
          if (active) setError(failure instanceof Error ? failure.message : 'Unable to load users')
        })
        .finally(() => { if (active) setLoading(false) })
    }, query ? 250 : 0)
    return () => { active = false; window.clearTimeout(timer) }
  }, [query, page, unassigned, revision, retry])

  return (
    <fieldset className="grid min-w-0 gap-3" disabled={disabled}>
      <legend className="text-lg font-semibold">User directory</legend>
      <label className="grid gap-1">
        Search users
        <input className="input-field" type="search" maxLength={100} value={query}
          placeholder="Search by name, username, or email"
          onChange={(event) => { setQuery(event.target.value); setPage(0) }} />
      </label>
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={unassigned}
          onChange={(event) => { setUnassigned(event.target.checked); setPage(0) }} />
        Unassigned only
      </label>
      {unassigned && <p className="text-sm text-slate-600">Users with no Alignment Access assignments in any organization.</p>}
      {selectedId === selectedUser?.id && selectedUser && <p>Selected user: <strong>{selectedUser.name}</strong></p>}
      {loading ? <p role="status">Loading users…</p> : error ? (
        <div className="flex flex-wrap items-center gap-2">
          <p role="alert" className="text-red-700">{error}</p>
          <button type="button" className="button-secondary" onClick={() => setRetry((current) => current + 1)}>Retry</button>
        </div>
      ) : users.length ? (
        <ul aria-label="Directory users" className="max-h-64 divide-y overflow-auto rounded-lg border bg-white">
          {users.slice(0, pageSize).map((user) => (
            <li key={user.id}>
              <button type="button" aria-pressed={selectedId === user.id}
                className="flex w-full flex-wrap gap-x-2 px-3 py-2 text-left hover:bg-slate-100 aria-pressed:bg-sky-50"
                onClick={() => { setSelectedUser(user); onSelect(user.id) }}>
                <span className="font-medium">{user.name}</span>
                {user.username !== user.name && <span className="text-slate-600">{user.username}</span>}
              </button>
            </li>
          ))}
        </ul>
      ) : <p role="status">No users match your filters.</p>}
      {(page > 0 || (!loading && !error && users.length > pageSize)) && (
        <nav aria-label="Directory pages" className="flex items-center gap-3">
          <button type="button" className="button-secondary" disabled={loading || page === 0}
            onClick={() => setPage((current) => current - 1)}>Previous</button>
          <span>Page {page + 1}</span>
          <button type="button" className="button-secondary" disabled={loading || !!error || users.length <= pageSize}
            onClick={() => setPage((current) => current + 1)}>Next</button>
        </nav>
      )}
    </fieldset>
  )
}
