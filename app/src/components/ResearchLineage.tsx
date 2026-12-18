import { FormEvent, useEffect, useState } from 'react'
import { getApiInstance } from '../services/api'

type Source = { source_id: string; title: string; audience: 'personal' | 'workspace' }
type Citation = {
  kind: 'search' | 'prompt'; run_id: string; number: number; title: string;
  capture_version: string | null; locator: string | null; original_url: string | null;
  excerpt: string | null; state: 'pinned' | 'superseded' | 'unversioned'; completed_at?: string;
  findings?: { text: string; references: number[] }[];
}
const kinds = {
  syndicated_from: 'Syndicated from (repeated coverage)',
  references: 'References',
  revises: 'Revises',
  corroborates: 'Corroborates',
}
type Relationship = { id: string; source_id: string; related_source_id: string; kind: keyof typeof kinds }
const labels = {
  pinned: 'Pinned capture', superseded: 'Historical capture · newer version available',
  unversioned: 'Original link · no stored capture',
}

export function ResearchLineage({ path, sources, contributor, onReuse }: {
  path: string; sources: Source[]; contributor: boolean; onReuse: () => Promise<void>;
}) {
  const [query, setQuery] = useState('')
  const [citations, setCitations] = useState<Citation[]>([])
  const [relationships, setRelationships] = useState<Relationship[]>([])
  const [opened, setOpened] = useState<{ citation: Citation; text: string }>()
  const [status, setStatus] = useState('')
  const [busy, setBusy] = useState(false)
  const shared = sources.filter((source) => source.audience === 'workspace')
  const api = getApiInstance()

  useEffect(() => {
    let active = true
    const endpoint = getApiInstance()
    Promise.all([endpoint.get<Citation[]>(`${path}/citations`),
      endpoint.get<Relationship[]>(`${path}/source-relationships`)]).then(([references, edges]) => {
      if (active) {
        setCitations(references.data)
        setRelationships(edges.data)
      }
    }).catch(() => { if (active) setStatus('Could not load research lineage.') })
    return () => { active = false }
  }, [path])

  async function act(action: () => Promise<void>) {
    setBusy(true)
    setStatus('')
    try {
      await action()
    } catch (error) {
      const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
      setStatus(typeof detail === 'string' ? detail : 'Could not complete this action.')
    } finally {
      setBusy(false)
    }
  }

  async function search(exportResults = false) {
    await act(async () => {
      const { data } = await api.get<Citation[]>(`${path}/citations`, { params: { q: query } })
      setCitations(data)
      if (exportResults) {
        const url = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }))
        const download = document.createElement('a')
        download.href = url
        download.download = 'research-citations.json'
        download.click()
        setTimeout(() => URL.revokeObjectURL(url), 1000)
      }
    })
  }

  function open(citation: Citation) {
    setOpened(undefined)
    void act(async () => {
      const { data: current } = await api.get<Citation>(
        `${path}/citations/${citation.kind}/${citation.run_id}/${citation.number}`)
      const capture = current.capture_version && await api.get<{ text: string }>(
        `${path}/source-captures/${current.capture_version}`)
      setOpened({ citation: current, text: capture ? capture.data.text : current.excerpt ?? '' })
    })
  }

  function saveRelationship(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const fields = new FormData(event.currentTarget)
    void act(async () => {
      await api.put(`${path}/source-relationships`, Object.fromEntries(fields))
      setRelationships((await api.get<Relationship[]>(`${path}/source-relationships`)).data)
      setStatus('Source relationship saved.')
    })
  }

  function reuse(citation: Citation) {
    void act(async () => {
      await api.put(`${path}/reference-evidence`, {
        kind: citation.kind, run_id: citation.run_id, number: citation.number,
      })
      await onReuse()
      setStatus('Citation saved as workspace evidence.')
    })
  }

  return <div className="space-y-6">
    <section aria-label="Citations" className="space-y-3">
      <h2 className="font-semibold">Citations</h2>
      <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); void search() }}>
        <label>Search citations <input className="field-input" value={query} maxLength={200}
          onChange={(event) => setQuery(event.target.value)} /></label>
        <button className="button-primary" disabled={busy}>Search</button>
        <button type="button" className="button-secondary" disabled={busy} onClick={() => void search(true)}>Export JSON</button>
      </form>
      <p className="text-sm text-slate-600">Up to 100 references from research responses you ran in this workspace.</p>
      {citations.length === 0 && <p>No visible citations match.</p>}
      <ul className="space-y-2">{citations.map((citation) => <li className="rounded border p-3"
        key={`${citation.kind}/${citation.run_id}/${citation.number}`}>
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className="button-secondary" disabled={busy} onClick={() => open(citation)}>
            [{citation.number}] {citation.title}
          </button>
          {contributor && <button type="button" className="button-secondary" title="Save as workspace evidence"
            aria-label={`Save ${citation.title} as workspace evidence`} disabled={busy} onClick={() => reuse(citation)}>+</button>}
        </div>
        <p className="text-sm">{labels[citation.state]}{citation.locator && ` · ${citation.locator}`}</p>
        <p className="break-all text-xs text-slate-600">
          {citation.kind} run {citation.run_id}{citation.completed_at && ` · ${new Date(citation.completed_at).toLocaleString()}`}
        </p>
      </li>)}</ul>
      {opened && <article className="space-y-2 rounded border p-3">
        <header className="flex items-center justify-between gap-2">
          <h3 className="font-semibold">{opened.citation.title}</h3>
          <button type="button" className="button-secondary" aria-label="Close citation" onClick={() => setOpened(undefined)}>×</button>
        </header>
        <p>{labels[opened.citation.state]}{opened.citation.locator && ` · ${opened.citation.locator}`}</p>
        {opened.citation.findings?.map((finding, index) => <div key={index} className="text-sm">
          <p>{finding.text}</p>
          <div className="flex flex-wrap gap-2">{finding.references.map((number) =>
            number === opened.citation.number ? <span key={number}>[{number}]</span>
              : <button key={number} type="button" className="text-indigo-700" disabled={busy}
                onClick={() => open({ ...opened.citation, number })}>[{number}]</button>)}</div>
        </div>)}
        {opened.citation.excerpt && <blockquote className="border-l-2 pl-3">{opened.citation.excerpt}</blockquote>}
        {opened.citation.original_url && <a className="text-indigo-700" href={opened.citation.original_url}
          target="_blank" rel="noreferrer">Open upstream source</a>}
        {opened.citation.capture_version && <>
          <p className="break-all text-xs">Version {opened.citation.capture_version}</p>
          <p className="max-h-72 overflow-auto whitespace-pre-wrap text-sm">{opened.text}</p>
        </>}
      </article>}
    </section>
    <section aria-label="Source relationships" className="space-y-3 border-t pt-4">
      <h2 className="font-semibold">Source relationships</h2>
      <p className="text-sm text-slate-600">Relationships describe shared sources. Syndicated coverage does not add independent evidence to a citation.</p>
      {contributor && shared.length > 1 && <form className="flex flex-wrap items-end gap-2" onSubmit={saveRelationship}>
        {(['source_id', 'kind', 'related_source_id'] as const).map((field) => <label key={field} className="block">
          {{ source_id: 'Source', kind: 'Relationship', related_source_id: 'Related source' }[field]}
          <select name={field} required defaultValue="" className="field-input block max-w-xs">
            <option value="" disabled>Select</option>
            {field === 'kind' ? Object.entries(kinds).map(([key, name]) => <option key={key} value={key}>{name}</option>)
              : shared.map((source) => <option key={source.source_id} value={source.source_id}>{source.title}</option>)}
          </select>
        </label>)}
        <button type="submit" className="button-secondary" aria-label="Add source relationship" title="Add source relationship" disabled={busy}>+</button>
      </form>}
      {relationships.length === 0 && <p>No visible source relationships.</p>}
      <ul className="space-y-2">{relationships.map((edge) => <li key={edge.id} className="rounded border p-2">
        {shared.find((source) => source.source_id === edge.source_id)?.title ?? 'Source'} → {kinds[edge.kind]} →{' '}
        {shared.find((source) => source.source_id === edge.related_source_id)?.title ?? 'Related source'}
      </li>)}</ul>
    </section>
    <p role="status">{status}</p>
  </div>
}
