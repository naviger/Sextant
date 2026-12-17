import { useCallback, useEffect, useState } from 'react'
import { UserPicker } from './UserPicker'
import { getApiInstance, SextantDirectoryUser } from '../services/api'

type Role = 'viewer' | 'contributor' | 'manager'
type Person = { subject_id: string; name: string; role: Role | 'owner' | null; excluded: boolean; reason: string }
type Organization = { id: string; name: string }

export function ResearchWorkspaceAccess({ path, owner, organizationId, onOrganizationChange }: {
  path: string
  owner: boolean
  organizationId: string | null
  onOrganizationChange: () => Promise<void>
}) {
  const [people, setPeople] = useState<Person[]>([])
  const [organizations, setOrganizations] = useState<Organization[]>([])
  const [organization, setOrganization] = useState(organizationId ?? '')
  const [target, setTarget] = useState<string[]>([])
  const [role, setRole] = useState<Role>('viewer')
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [message, setMessage] = useState('')

  const refresh = useCallback(async () => {
    const { data } = await getApiInstance().get<Person[]>(`${path}/access`)
    setPeople(data)
  }, [path])

  useEffect(() => {
    void Promise.all([refresh(), getApiInstance().get<Organization[]>(`${path}/organizations`)
      .then(({ data }) => setOrganizations(data))]).catch(() => setMessage('Could not load workspace access.'))
  }, [path, refresh])

  const search = useCallback(async ({ query, ids }: { query?: string; ids?: string[] }) => {
    const params = new URLSearchParams()
    if (query) params.set('q', query)
    ids?.forEach((id) => params.append('ids', id))
    return (await getApiInstance().get<SextantDirectoryUser[]>(`${path}/directory?${params}`)).data
  }, [path])

  async function update(work: () => Promise<unknown>, confirmation: string) {
    setBusy(true)
    setMessage('')
    try {
      await work()
      await refresh()
      setMessage(confirmation)
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
      setMessage(typeof detail === 'string' ? detail : 'Could not save the access change.')
    } finally {
      setBusy(false)
    }
  }

  const change = (subject: string, patch: { role?: Role | null; excluded?: boolean; reason?: string }) =>
    update(() => getApiInstance().put(`${path}/access/${encodeURIComponent(subject)}`, patch), 'Access updated.')

  return (
    <section className="space-y-4 rounded-2xl border border-slate-200 bg-white p-5">
      <h3 className="text-xl font-semibold">Manage workspace access</h3>
      <p className="text-sm text-slate-700">Current workspace members can see items explicitly shared here. An exclusion blocks workspace access even if a grant exists.</p>
      <fieldset className="space-y-3" disabled={busy}>
        <legend className="font-semibold">Business unit association</legend>
        <label className="block">Business unit
          <select className="input-field" value={organization} onChange={(event) => setOrganization(event.target.value)}>
            <option value="">No business unit</option>
            {organizations.map((unit) => <option key={unit.id} value={unit.id}>{unit.name}</option>)}
          </select>
        </label>
        <p className="text-sm text-slate-600">This association is used to organize the workspace. Access is managed below.</p>
        <button type="button" className="button-secondary"
          onClick={() => void update(async () => {
            await getApiInstance().put(`${path}/organization`, { organization_id: organization || null })
            await onOrganizationChange()
          },
            'Business unit association saved.')}>Save business unit</button>
      </fieldset>
      <fieldset className="space-y-3" disabled={busy}>
        <legend className="font-semibold">Grant or exclude a person</legend>
        <UserPicker label="Person" value={target} onChange={setTarget} search={search} />
        <div className="flex flex-wrap items-end gap-3">
          <label>Workspace role
            <select className="input-field" value={role} onChange={(event) => setRole(event.target.value as Role)}>
              <option value="viewer">Viewer</option>
              <option value="contributor">Contributor</option>
              {owner && <option value="manager">Manager</option>}
            </select>
          </label>
          <button type="button" className="button-primary" disabled={!target.length}
            onClick={() => void change(target[0], { role })}>Save grant</button>
          <label>Reason for exclusion
            <input className="input-field" value={reason} maxLength={2000} onChange={(event) => setReason(event.target.value)} />
          </label>
          <button type="button" className="button-secondary" disabled={!target.length || !reason.trim()}
            onClick={() => void change(target[0], { excluded: true, reason })}>Exclude person</button>
        </div>
      </fieldset>
      <h3 className="font-semibold">Current audience and exclusions</h3>
      <ul className="space-y-2">
        {people.map((person) => (
          <li key={person.subject_id} className="flex flex-wrap items-center gap-2">
            <span>{person.name} · {person.excluded
              ? `Excluded${person.role ? ` (direct ${person.role} grant retained)` : ''}${person.reason ? ` · ${person.reason}` : ''}`
              : `${person.role} · ${person.role === 'owner' ? 'workspace creator' : 'direct grant'}`}</span>
            {person.role && person.role !== 'owner' && (owner || person.role !== 'manager') &&
              <button type="button" className="button-secondary" disabled={busy} aria-label={`Remove grant for ${person.name}`}
                onClick={() => void change(person.subject_id, { role: null })}>Remove grant</button>}
            {person.excluded && (owner || person.role !== 'manager') &&
              <button type="button" className="button-secondary" disabled={busy} aria-label={`Lift exclusion for ${person.name}`}
                onClick={() => void change(person.subject_id, { excluded: false, reason: '' })}>Lift exclusion</button>}
          </li>
        ))}
      </ul>
      <p role="status">{message}</p>
    </section>
  )
}
