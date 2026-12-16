import { useEffect, useRef, useState } from 'react'
import { UserPicker } from './UserPicker'
import { useAuth } from '../context/AuthContext'
import {
  checkPlanningCycleSetup, getPlanningCycle, getPlanningCycleParticipants, getPlanningCycleParticipantSuggestions,
  getStrategicGroups, savePlanningCycleSetup,
} from '../services/api'
import {
  OrganizationResponse, PlanningCycle, PlanningCycleReadiness, PlanningCycleSetup,
  PlanningCycleSetupParticipant, StrategicGroup,
} from '../types'

const steps = ['Cycle details', 'Participants', 'Readiness check'] as const
const rowKey = (participant: PlanningCycleSetupParticipant) => `${participant.participant_type}:${participant.participant_id}`

type Props = {
  draft?: PlanningCycle
  organizations: OrganizationResponse[]
  onSaved: (cycle: PlanningCycle) => Promise<void>
  onCancel: () => void
}

export function PlanningCycleSetupWizard({ draft, organizations, onSaved, onCancel }: Props) {
  const { user } = useAuth()
  const [step, setStep] = useState(0)
  const [name, setName] = useState(draft?.name ?? '')
  const [description, setDescription] = useState(draft?.description ?? '')
  const [organizationId, setOrganizationId] = useState(draft?.owner_organization_id ?? '')
  const [ownerIds, setOwnerIds] = useState(draft?.owner_subject_id ? [draft.owner_subject_id] : [])
  const [startDate, setStartDate] = useState(draft?.start_date?.slice(0, 10) ?? '')
  const [endDate, setEndDate] = useState(draft?.end_date?.slice(0, 10) ?? '')
  const [participants, setParticipants] = useState<PlanningCycleSetupParticipant[]>([])
  const [groups, setGroups] = useState<StrategicGroup[]>([])
  const [suggestions, setSuggestions] = useState<string[]>([])
  const [selection, setSelection] = useState('')
  const [readiness, setReadiness] = useState<PlanningCycleReadiness | null>(null)
  const [loadingDraft, setLoadingDraft] = useState(!!draft)
  const [loadAttempt, setLoadAttempt] = useState(0)
  const [savedVersion, setSavedVersion] = useState(draft?.updated_at)
  const [failedSave, setFailedSave] = useState<boolean>()
  const previousRequest = useRef<{ signature: string; id: string }>()
  const [draftError, setDraftError] = useState('')
  const [groupError, setGroupError] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    let active = true
    getStrategicGroups().then((rows) => {
      if (active) setGroups(rows.filter((group) => group.status.toLowerCase() === 'active'))
    }).catch(() => { if (active) setGroupError('Strategic groups could not be loaded. You can still select organizations.') })
    if (draft) {
      setLoadingDraft(true)
      setDraftError('')
      Promise.all([getPlanningCycle(draft.id), getPlanningCycleParticipants(draft.id)])
        .then(([saved, rows]) => {
          if (!active) return
          if (saved.status !== 'Draft') {
            setDraftError('This cycle is no longer a draft. Return to the cycle list to see its current status.')
            return
          }
          setSavedVersion(saved.updated_at)
          setName(saved.name)
          setDescription(saved.description ?? '')
          setOrganizationId(saved.owner_organization_id)
          setOwnerIds(saved.owner_subject_id ? [saved.owner_subject_id] : [])
          setStartDate(saved.start_date?.slice(0, 10) ?? '')
          setEndDate(saved.end_date?.slice(0, 10) ?? '')
          setParticipants(rows.flatMap(({ participant_type, participant_id }) =>
            participant_type === 'organization' || participant_type === 'strategic_group' ? [{ participant_type, participant_id }] : []))
          previousRequest.current = undefined
          setReadiness(null)
          setFailedSave(undefined)
          setStep(0)
        })
        .catch(() => { if (active) setDraftError('The saved draft could not be loaded.') })
        .finally(() => { if (active) setLoadingDraft(false) })
    }
    return () => { active = false }
  }, [draft, loadAttempt])

  useEffect(() => {
    if (!organizationId) return
    let active = true
    getPlanningCycleParticipantSuggestions(organizationId).then((rows) => {
      if (active) setSuggestions(rows.map((row) => row.organization_id))
    }).catch(() => undefined)
    return () => { active = false }
  }, [organizationId])

  const activeOrganizations = organizations.filter((organization) => organization.status?.toLowerCase() === 'active')
  const organizationNames = new Map(organizations.map((organization) => [organization.id, organization.name]))
  const groupNames = new Map(groups.map((group) => [group.id, group.name]))
  const included = new Set(participants.map(rowKey))
  const candidates = [
    ...activeOrganizations.map(({ id, name: label }) => ({ participant_type: 'organization' as const, participant_id: id, label })),
    ...groups.map(({ id, name: label }) => ({ participant_type: 'strategic_group' as const, participant_id: id, label })),
  ].filter((participant) => !included.has(rowKey(participant)))

  function addParticipant(participant: PlanningCycleSetupParticipant) {
    setParticipants((current) => [...current, { participant_type: participant.participant_type, participant_id: participant.participant_id }])
    setSelection('')
  }

  function payload(openCycle = false): PlanningCycleSetup {
    return {
      name: name.trim(), description: description.trim() || undefined, owner_organization_id: organizationId,
      owner_subject_id: ownerIds[0], start_date: startDate ? `${startDate}T00:00:00Z` : null,
      end_date: endDate ? `${endDate}T00:00:00Z` : null, participants,
      open_cycle: openCycle, expected_updated_at: savedVersion,
    }
  }

  async function checkReadiness() {
    setStep(2)
    setFailedSave(undefined)
    setReadiness(null)
    setBusy(true)
    setError('')
    try {
      setReadiness(await checkPlanningCycleSetup(payload()))
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Unable to check readiness')
    } finally {
      setBusy(false)
    }
  }

  async function save(openCycle: boolean) {
    setBusy(true)
    setError('')
    setFailedSave(undefined)
    const setup = payload(openCycle)
    const signature = JSON.stringify(setup)
    if (previousRequest.current?.signature !== signature) {
      previousRequest.current = { signature, id: crypto.randomUUID() }
    }
    try {
      await onSaved(await savePlanningCycleSetup({ ...setup, request_id: previousRequest.current.id }, draft?.id))
    } catch (failure) {
      setFailedSave(openCycle)
      setError(failure instanceof Error ? failure.message : 'Unable to save planning cycle')
    } finally {
      setBusy(false)
    }
  }

  return (
    <article className="surface-panel rounded-[2rem] p-7" aria-labelledby="cycle-setup-title">
      <h2 id="cycle-setup-title" className="text-2xl font-semibold">{draft ? 'Resume planning cycle setup' : 'New planning cycle'}</h2>
      <ol aria-label="Planning cycle setup steps" className="my-4 flex flex-wrap gap-3 text-sm">
        {steps.map((label, index) => <li key={label} aria-current={step === index ? 'step' : undefined}
          className={step === index ? 'font-semibold text-slate-900' : 'text-slate-600'}>{label}</li>)}
      </ol>
      {loadingDraft && <p role="status">Loading draft participants…</p>}
      {(error || draftError) && <p role="alert" className="mb-4 text-rose-700">{error || draftError}</p>}
      {draft && (draftError || failedSave !== undefined) && <button type="button" className="button-secondary mb-4"
        disabled={busy || loadingDraft} onClick={() => {
          if (!draftError && !window.confirm('Reload the saved draft and replace your unsaved edits?')) return
          setError('')
          setLoadAttempt((current) => current + 1)
        }}>{draftError ? 'Retry loading draft' : 'Reload saved draft'}</button>}
      <fieldset disabled={busy || loadingDraft || !!draftError} className="min-w-0 space-y-4">
        {step === 0 && <>
          <label className="block">Cycle name<input className="input-field mt-1" value={name} onChange={(event) => setName(event.target.value)} /></label>
          <label className="block">Description<textarea className="input-field mt-1" value={description} onChange={(event) => setDescription(event.target.value)} /></label>
          <label className="block">Owning organization
            <select className="input-field mt-1" value={organizationId} onChange={(event) => {
              setOrganizationId(event.target.value)
              setSuggestions([])
            }}>
              <option value="">Select an organization</option>
              {activeOrganizations.map(({ id, name: label }) => <option key={id} value={id}>{label}</option>)}
            </select>
          </label>
          {user?.roles?.includes('admin') && <UserPicker label="Accountable owner" value={ownerIds} onChange={setOwnerIds} />}
          <p className="text-sm text-slate-600">
            {ownerIds.length ? (draft?.accountable_owner_name && ownerIds[0] === draft.owner_subject_id ? `Saved owner: ${draft.accountable_owner_name}` : 'The selected account owns the cycle.')
              : `Accountable owner: ${user?.username ?? 'signed-in user'}. ${user?.roles?.includes('admin') ? 'Select a directory account to assign another owner.' : ''}`}
          </p>
          <div className="grid gap-3 sm:grid-cols-2">
            <label className="block">Start date<input type="date" className="input-field mt-1" value={startDate} onChange={(event) => setStartDate(event.target.value)} /></label>
            <label className="block">End date<input type="date" className="input-field mt-1" value={endDate} onChange={(event) => setEndDate(event.target.value)} /></label>
          </div>
        </>}
        {step === 1 && <>
          <h3 className="font-semibold">Choose who participates</h3>
          {groupError && <p className="text-sm text-slate-600">{groupError}</p>}
          <div className="flex flex-wrap items-end gap-2">
            <label className="min-w-48 flex-1">Participant
              <select className="input-field mt-1" value={selection} onChange={(event) => setSelection(event.target.value)}>
                <option value="">Select an organization or group</option>
                {candidates.map((participant) => <option key={rowKey(participant)} value={rowKey(participant)}>
                  {participant.label}{participant.participant_type === 'strategic_group' ? ' · Strategic group'
                    : suggestions.includes(participant.participant_id) ? ' · Suggested' : ''}
                </option>)}
              </select>
            </label>
            <button type="button" className="button-secondary" disabled={!selection} onClick={() => {
              const participant = candidates.find((item) => rowKey(item) === selection)
              if (participant) addParticipant(participant)
            }}>Add participant</button>
          </div>
          {participants.length ? <ul className="divide-y" aria-label="Selected participants">
            {participants.map((participant) => {
              const label = (participant.participant_type === 'organization' ? organizationNames : groupNames).get(participant.participant_id)
                ?? participant.participant_id
              return <li key={rowKey(participant)} className="flex items-center justify-between gap-2 py-2">
                {label}<button type="button" className="button-secondary" aria-label={`Remove ${label}`}
                  onClick={() => setParticipants((current) => current.filter((item) => rowKey(item) !== rowKey(participant)))}>Remove</button>
              </li>
            })}
          </ul> : <p className="text-sm text-slate-600">No participants selected.</p>}
        </>}
        {step === 2 && <>
          {busy && <p role="status">{readiness ? 'Saving cycle…' : 'Checking readiness…'}</p>}
          {readiness && <>
            <p role="status" className="font-semibold">{readiness.ready ? 'Ready to open' : 'Cycle is not ready to open'}</p>
            <ul className="divide-y">
              {readiness.checks.map((check) => <li key={check.label} className="py-2">
                <div className={check.passed ? 'font-medium text-emerald-800' : 'font-medium text-rose-800'}>
                  {check.label} · {check.passed ? 'Ready' : 'Needs attention'}
                </div>
                <div className="text-sm text-slate-600">{check.detail}</div>
              </li>)}
            </ul>
          </>}
        </>}
        <div className="flex flex-wrap gap-2">
          {step > 0 && <button type="button" className="button-secondary" onClick={() => {
            setStep(step - 1)
            setFailedSave(undefined)
            setReadiness(null)
            setError('')
          }}>Back</button>}
          {step === 0 && <button type="button" className="button-primary" onClick={() => setStep(1)}>Next: Participants</button>}
          {step === 1 && <button type="button" className="button-primary" onClick={() => void checkReadiness()}>Check readiness</button>}
          {step === 2 && <>
            {failedSave === undefined ? <>
              <button type="button" className="button-primary" disabled={!readiness?.ready} onClick={() => void save(true)}>Open cycle</button>
              <button type="button" className="button-secondary" disabled={!name.trim() || !organizationId} onClick={() => void save(false)}>Save draft</button>
            </> : <button type="button" className="button-primary" onClick={() => void save(failedSave)}>
              {failedSave ? 'Retry opening cycle' : 'Retry saving draft'}
            </button>}
            <button type="button" className="button-secondary" onClick={() => void checkReadiness()}>Check again</button>
          </>}
        </div>
      </fieldset>
      {draft && <button type="button" className="button-secondary mt-3" disabled={busy} onClick={onCancel}>Cancel setup</button>}
    </article>
  )
}
