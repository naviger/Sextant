import React, { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { LoginButton } from '../components/LoginButton'
import { MainMenu } from '../components/MainMenu'
import { PlanningCycleSetupWizard } from '../components/PlanningCycleSetupWizard'
import { archivePlanningCycle, getOrganizations, getPlanningCycles } from '../services/api'
import { OrganizationResponse, PlanningCycle } from '../types'

export const StrategyPlanningCycles: React.FC = () => {
  const [planningCycles, setPlanningCycles] = useState<PlanningCycle[]>([])
  const [organizations, setOrganizations] = useState<OrganizationResponse[]>([])
  const [draft, setDraft] = useState<PlanningCycle>()
  const [setupVersion, setSetupVersion] = useState(0)
  const [statusMessage, setStatusMessage] = useState('')
  const [error, setError] = useState('')

  const refreshPlanningCycles = async () => {
    const data = await getPlanningCycles()
    setPlanningCycles(data)
  }

  useEffect(() => {
    const load = async () => {
      try {
        const [cycles, orgs] = await Promise.all([
          getPlanningCycles(),
          getOrganizations(),
        ])
        setPlanningCycles(cycles)
        setOrganizations(orgs)
      } catch (loadError) {
        setError(loadError instanceof Error ? loadError.message : 'Unable to load planning cycles')
      }
    }

    void load()
  }, [])

  const organizationLookup = useMemo(() => {
    const lookup = new Map<string, string>()
    organizations.forEach((organization) => {
      lookup.set(organization.id, organization.name)
    })
    return lookup
  }, [organizations])

  const formatDate = (value?: string | null): string => {
    if (!value) {
      return 'Not set'
    }
    const parsed = new Date(value)
    if (Number.isNaN(parsed.getTime())) {
      return value
    }
    return parsed.toISOString().slice(0, 10)
  }

  const onSetupSaved = async (cycle: PlanningCycle) => {
    setDraft(undefined)
    setSetupVersion((current) => current + 1)
    setStatusMessage(cycle.status === 'Planning' ? `${cycle.name} opened for planning.` : `${cycle.name} saved as a draft.`)
    setError('')
    try {
      await refreshPlanningCycles()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Unable to refresh planning cycles')
    }
  }

  const handleArchiveCycle = async (cycle: PlanningCycle) => {
    const confirmed = window.confirm(`Archive ${cycle.name}?`)
    if (!confirmed) {
      return
    }

    setError('')
    setStatusMessage('')

    try {
      await archivePlanningCycle(cycle.id)
      setStatusMessage(`${cycle.name} archived.`)
      await refreshPlanningCycles()
    } catch (archiveError) {
      setError(archiveError instanceof Error ? archiveError.message : 'Unable to archive planning cycle')
    }
  }

  return (
    <div className="min-h-screen bg-[radial-gradient(circle_at_top_left,rgba(0,166,166,0.08),transparent_28%),linear-gradient(180deg,#eef3f7_0%,#e7edf2_100%)] text-slate-800">
      <header className="relative z-[200] border-b border-white/70 bg-white/60 backdrop-blur-xl">
        <div className="mx-auto flex max-w-7xl items-center justify-between px-4 py-4 sm:px-6 lg:px-8">
          <img src="/sextant-logo-horiz.svg" alt="Sextant" className="h-8 w-auto" />
          <LoginButton />
        </div>
      </header>

      <MainMenu breadcrumb="Strategy / Planning Cycles" />

      <main className="mx-auto max-w-7xl space-y-6 px-4 py-8 sm:px-6 lg:px-8">
        {(statusMessage || error) && (
          <section className="surface-panel rounded-[1.5rem] p-5">
            <p role={error ? 'alert' : 'status'} className={`text-sm font-semibold ${error ? 'text-rose-700' : 'text-emerald-700'}`}>
              {error || statusMessage}
            </p>
          </section>
        )}

        <section className="surface-panel rounded-[2rem] p-7">
          <p className="section-kicker mb-2">Strategy Workspace</p>
          <h1 className="text-3xl font-semibold text-slate-900">Planning Cycles</h1>
          <p className="mt-3 text-slate-600">Planning cycles are bounded workspaces where strategic artifacts will be developed and tracked.</p>
        </section>

        <section className="grid gap-6 lg:grid-cols-[1fr_1.2fr]">
          <PlanningCycleSetupWizard key={setupVersion} draft={draft} organizations={organizations}
            onSaved={onSetupSaved} onCancel={() => {
              setDraft(undefined)
              setSetupVersion((current) => current + 1)
            }} />

          <article className="surface-panel rounded-[2rem] p-7">
            <p className="section-kicker mb-2">List</p>
            <h2 className="text-2xl font-semibold text-slate-900">Planning cycle workspace list</h2>

            <div className="mt-6 overflow-x-auto">
              <table className="min-w-full border-collapse text-sm">
                <thead>
                  <tr className="border-b border-slate-200 text-left text-xs uppercase tracking-[0.14em] text-slate-500">
                    <th className="py-3 pr-3">Name</th>
                    <th className="py-3 pr-3">Owner Organization</th>
                    <th className="py-3 pr-3">Status</th>
                    <th className="py-3 pr-3">Start Date</th>
                    <th className="py-3 pr-3">End Date</th>
                    <th className="py-3">Actions</th>
                  </tr>
                </thead>
                <tbody>
                  {planningCycles.length === 0 ? (
                    <tr>
                      <td className="py-6 text-slate-500" colSpan={6}>No planning cycles created yet.</td>
                    </tr>
                  ) : (
                    planningCycles.map((cycle) => (
                      <tr key={cycle.id} className="border-b border-slate-100 align-top">
                        <td className="py-4 pr-3 font-semibold text-slate-900">{cycle.name}</td>
                        <td className="py-4 pr-3 text-slate-600">
                          {cycle.owner_organization_name || organizationLookup.get(cycle.owner_organization_id) || cycle.owner_organization_id}
                          {cycle.accountable_owner_name && <div className="text-xs text-slate-500">{cycle.accountable_owner_name}</div>}
                        </td>
                        <td className="py-4 pr-3 text-slate-600">{cycle.status}</td>
                        <td className="py-4 pr-3 text-slate-600">{formatDate(cycle.start_date)}</td>
                        <td className="py-4 pr-3 text-slate-600">{formatDate(cycle.end_date)}</td>
                        <td className="py-4">
                          <div className="flex flex-wrap gap-2">
                            <Link className="button-secondary" to={`/strategy/planning-cycles/${cycle.id}`}>View</Link>
                            {cycle.status === 'Draft' ? (
                              <button className="button-secondary" type="button" onClick={() => {
                                setDraft(cycle)
                                setSetupVersion((current) => current + 1)
                              }}>Resume setup</button>
                            ) : <Link className="button-secondary" to={`/strategy/planning-cycles/${cycle.id}`}>Edit</Link>}
                            {cycle.status !== 'Archived' && (
                              <button
                                type="button"
                                className="button-secondary text-rose-700 hover:border-rose-200 hover:bg-rose-50"
                                onClick={() => void handleArchiveCycle(cycle)}
                              >
                                Archive
                              </button>
                            )}
                          </div>
                        </td>
                      </tr>
                    ))
                  )}
                </tbody>
              </table>
            </div>
          </article>
        </section>
      </main>
    </div>
  )
}
