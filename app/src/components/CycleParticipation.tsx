import { useEffect, useState } from 'react'
import { useAuth } from '../context/AuthContext'
import { getPlanningCycleParticipation, searchUserDirectory } from '../services/api'
import { PlanningCycleParticipant, PlanningCycleParticipation } from '../types'

const modeDescriptions: Record<PlanningCycleParticipation['mode'], string> = {
  live: 'This roster uses current group membership. Adding a member includes the organization in the cycle. Removing it removes that route into the cycle. Direct selections and other group memberships still count.',
  snapshot: 'This roster records participation when the cycle closed. Later group membership changes leave it intact.',
  unrecorded: 'This cycle closed before group rosters were recorded. The list shows its owning organization and direct selections.',
}

type Props = {
  cycleId: string
  status: string
  participants: PlanningCycleParticipant[]
}

export function CycleParticipation({ cycleId, status, participants }: Props) {
  const { user } = useAuth()
  const [directoryNames, setDirectoryNames] = useState<Record<string, string>>({})
  const [data, setData] = useState<PlanningCycleParticipation>()
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [refresh, setRefresh] = useState(0)

  useEffect(() => {
    let active = true
    setLoading(true)
    setError('')
    getPlanningCycleParticipation(cycleId)
      .then((result) => { if (active) setData(result) })
      .catch((failure) => {
        if (active) setError(failure instanceof Error ? failure.message : 'Unable to load the participation roster.')
      })
      .finally(() => { if (active) setLoading(false) })
    return () => { active = false }
  }, [cycleId, status, participants, refresh])

  useEffect(() => {
    if (!data || !user?.roles?.includes('admin')) return
    const ids = [...new Set(data.organizations.flatMap((organization) =>
      organization.actors.filter((actor) => actor.name === actor.subject_id).map((actor) => actor.subject_id)))]
    if (!ids.length) return
    let active = true
    const batches = Array.from({ length: Math.ceil(ids.length / 25) }, (_, index) => ids.slice(index * 25, index * 25 + 25))
    Promise.allSettled(batches.map((batch) => searchUserDirectory({ ids: batch }))).then((results) => {
      if (!active) return
      const names = results.flatMap((result) => result.status === 'fulfilled' ? result.value : [])
      setDirectoryNames(Object.fromEntries(names.map(({ id, name }) => [id, name])))
    })
    return () => { active = false }
  }, [data, user])

  return (
    <section aria-labelledby="cycle-roster-title" className="grid gap-4 rounded-2xl border border-slate-200 bg-white p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 id="cycle-roster-title" className="text-lg font-semibold">Organization participation</h3>
        <button type="button" className="button-secondary" disabled={loading} onClick={() => setRefresh((current) => current + 1)}>
          Refresh roster
        </button>
      </div>
      {loading ? <p role="status">Loading participation…</p> : error ? <p role="alert" className="text-rose-700">{error}</p> : data && <>
        <p className="text-sm text-slate-700">{modeDescriptions[data.mode]}</p>
        {data.recorded_at && <p className="text-sm text-slate-600">Roster recorded {new Date(data.recorded_at).toLocaleString()}.</p>}
        <p className="text-sm text-slate-700">
          <strong>Accountable cycle owner</strong> {data.accountable_owner_name ?? 'Unassigned'}
        </p>
        <p className="text-sm text-slate-600">
          The listed people hold current Alignment Access roles. Corporate Owners can update objective alignment.
          Site assignments apply to mapped objectives for that Site. Cycle editing requires planning administration permissions.
        </p>
        {data.groups.length > 0 && <ul aria-label="Selected strategic groups" className="flex flex-wrap gap-2">
          {data.groups.map((group) => (
            <li key={group.id} className="rounded-lg bg-slate-100 px-3 py-2 text-sm">
              <strong>{group.name}</strong> · {group.active ? `${group.active_member_count} active member(s)` : 'Inactive'}
            </li>
          ))}
        </ul>}
        {data.organizations.length === 0 ? <p>No organizations are recorded for this cycle.</p> :
          <div className="overflow-x-auto">
            <table className="w-full text-left text-sm">
              <thead className="border-b"><tr>
                <th scope="col" className="p-2">Organization</th>
                <th scope="col" className="p-2">Why it participates</th>
                <th scope="col" className="p-2">Alignment Access</th>
              </tr></thead>
              <tbody className="divide-y">
                {data.organizations.map((organization) => (
                  <tr key={organization.organization_id} className="align-top">
                    <th scope="row" className="p-2 font-semibold">
                      {organization.name}
                      {!organization.active && <p className="font-normal text-slate-600">Currently inactive or unavailable</p>}
                    </th>
                    <td className="p-2">
                      <ul>{organization.sources.map((source) => (
                        <li key={source.group_id ?? source.kind}>
                          {source.kind === 'owner' ? 'Owning organization' : source.kind === 'direct'
                            ? 'Added directly' : `Member of ${source.group_name}`}
                        </li>
                      ))}</ul>
                    </td>
                    <td className="p-2">
                      {organization.actors.length ? <ul>{organization.actors.map((actor) => (
                        <li key={actor.subject_id}>{directoryNames[actor.subject_id] ?? actor.name} · {actor.role === 'owner' ? 'Owner' : 'Reviewer'}</li>
                      ))}</ul> : 'No scoped assignments'}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>}
      </>}
    </section>
  )
}
