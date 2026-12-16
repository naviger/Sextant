import { LoginButton } from '../components/LoginButton'
import { FormEvent, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { MainMenu } from '../components/MainMenu'
import { UserDirectory } from '../components/UserDirectory'
import { UserPicker } from '../components/UserPicker'
import { del, get, getOrganizations, put, searchUserDirectory } from '../services/api'
import { OrganizationResponse } from '../types'

type Role = 'owner' | 'reviewer'
type Assignment = { subject_id: string; role: Role }
const labels: Record<Role, string> = { owner: 'Owner', reviewer: 'Reviewer' }
const path = (scope: string) => `/api/v1/organizations/${encodeURIComponent(scope)}/alignment-access`
const errorText = (failure: unknown) => failure instanceof Error ? failure.message : 'Request failed'

export function AlignmentAccess({ view = 'scope' }: { view?: 'scope' | 'users' }) {
  const userFirst = view === 'users'
  const title = userFirst ? 'User management' : 'Alignment Access'
  const [organizations, setOrganizations] = useState<OrganizationResponse[]>([])
  const [scope, setScope] = useState('')
  const [directoryRevision, setDirectoryRevision] = useState(0)
  const [subjects, setSubjects] = useState<string[]>([])
  const [role, setRole] = useState<Role>('reviewer')
  const [assignments, setAssignments] = useState<Assignment[]>([])
  const [names, setNames] = useState<Record<string, string>>({})
  const [loading, setLoading] = useState(false)
  const [saving, setSaving] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')

  useEffect(() => {
    getOrganizations().then((items) => setOrganizations(items.filter((item) => item.status === 'active' && ['Corporate', 'Site'].includes(item.organization_type ?? '')))).catch((failure) => setError(errorText(failure)))
  }, [])

  useEffect(() => {
    if (!scope) return
    let active = true
    get<Assignment[]>(path(scope)).then((result) => {
      if (active) setAssignments(result)
    }).catch((failure) => {
      if (active) setError(errorText(failure))
    }).finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [scope])

  useEffect(() => {
    if (!assignments.length) return
    const ids = assignments.map((assignment) => assignment.subject_id)
    const batches = Array.from({ length: Math.ceil(ids.length / 25) }, (_, index) => ids.slice(index * 25, index * 25 + 25))
    let active = true
    Promise.all(batches.map((batch) => searchUserDirectory({ ids: batch }))).then((results) => {
      if (active) setNames(Object.fromEntries(results.flat().map((user) => [user.id, user.name])))
    }).catch(() => undefined)
    return () => { active = false }
  }, [assignments])

  async function changeAssignment(subject: string, nextRole?: Role) {
    setSaving(true)
    setError('')
    setNotice('')
    try {
      const url = `${path(scope)}/${encodeURIComponent(subject)}`
      if (nextRole) {
        const saved = await put<Assignment>(url, { role: nextRole })
        setAssignments((current) => [...current.filter((assignment) => assignment.subject_id !== subject), saved])
        if (!userFirst) setSubjects([])
        setNotice('Assignment saved.')
      } else {
        await del(url)
        setAssignments((current) => current.filter((assignment) => assignment.subject_id !== subject))
        setNotice('Assignment revoked.')
      }
      setDirectoryRevision((current) => current + 1)
    } catch (failure) {
      setError(errorText(failure))
    } finally {
      setSaving(false)
    }
  }

  function submit(event: FormEvent) {
    event.preventDefault()
    if (scope && subjects[0]) void changeAssignment(subjects[0], role)
  }

  const visibleAssignments = userFirst
    ? assignments.filter((assignment) => assignment.subject_id === subjects[0])
    : assignments
  const showAssignments = scope && (!userFirst || subjects.length > 0)
  return <div className="min-h-screen bg-slate-100">
    <header className="flex items-center justify-between border-b bg-white px-6 py-4">
      <img src="/sextant-logo-horiz.svg" alt="Sextant" className="h-8 w-auto" />
      <LoginButton />
    </header>
    <MainMenu breadcrumb={`Administration / ${userFirst ? 'Users' : title}`} />
    <main className="mx-auto grid max-w-3xl gap-5 px-4 py-8 sm:px-6">
      <header className="flex flex-wrap items-center justify-between gap-3">
        <h1 className="text-3xl font-semibold">{title}</h1>
        {userFirst && <Link className="button-secondary" to="/administration/alignment-access">View all assignments by organization</Link>}
      </header>
      <section className="surface-panel grid gap-4 rounded-2xl p-5">
        {userFirst && <UserDirectory
          selectedId={subjects[0]}
          disabled={saving}
          revision={directoryRevision}
          onSelect={(userId) => {
            setSubjects([userId])
            setNotice('')
          }}
        />}
        <label className="grid gap-1">Organization scope
          <select className="input-field" value={scope} disabled={saving} onChange={(event) => {
            setScope(event.target.value)
            setAssignments([])
            if (!userFirst) setSubjects([])
            setLoading(!!event.target.value)
            setError('')
            setNotice('')
          }}>
            <option value="">Select a Corporate or Site organization</option>
            {organizations.map((organization) => <option value={organization.id} key={organization.id}>
              {organization.name} · {organization.organization_type === 'Corporate' ? 'Corporate' : 'Site'}
            </option>)}
          </select>
        </label>
        {scope && <form onSubmit={submit} className="grid gap-4">
          {!userFirst && <UserPicker key={scope} label="User" value={subjects} onChange={setSubjects} />}
          <label className="grid gap-1">Role
            <select className="input-field" value={role} onChange={(event) => setRole(event.target.value === 'owner' ? 'owner' : 'reviewer')}>
              <option value="reviewer">Reviewer</option><option value="owner">Owner</option>
            </select>
          </label>
          <p className="text-sm text-slate-600">Reviewers can read alignment in this scope. Corporate Owners can also update an objective’s Site mapping.</p>
          <button className="button-primary justify-self-start" disabled={!subjects.length || saving || loading}>Save assignment</button>
        </form>}
        {error && <p role="alert" className="text-red-700">{error}</p>}
        {notice && <p role="status">{notice}</p>}
      </section>
      {showAssignments && <section className="surface-panel rounded-2xl p-5">
        <h2 className="text-lg font-semibold">Current assignments</h2>
        {loading ? <p role="status">Loading assignments…</p> : !visibleAssignments.length ? <p>{userFirst ? 'This user has no assignment for this organization.' : 'No assignments for this organization.'}</p> :
          <ul className="divide-y divide-slate-200">
            {visibleAssignments.map((assignment) => <li key={assignment.subject_id} className="flex flex-wrap items-center justify-between gap-2 py-2">
              <span>{names[assignment.subject_id] ?? 'Unavailable user'} · {labels[assignment.role]}</span>
              <button type="button" className="button-secondary" disabled={saving} onClick={() => void changeAssignment(assignment.subject_id)}>Revoke</button>
            </li>)}
          </ul>}
      </section>}
    </main>
  </div>
}
