import { FormEvent, useEffect, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { CreateDialog } from '../components/CreateDialog'
import { MainMenu } from '../components/MainMenu'
import { PageFrame } from '../components/PageFrame'
import { ResearchLineage } from '../components/ResearchLineage'
import { ResearchWorkspaceAccess } from '../components/ResearchWorkspaceAccess'
import { getApiInstance } from '../services/api'

const root = '/api/v1/research'
type WorkspaceOption = { id: string; title: string }
type Source = { id: string; title: string; visibility: 'private' | 'shared'; archived: boolean; can_archive: boolean }
type Attachment = {
  source_id: string; title: string; url: string | null; locator: string; excerpt: string;
  audience: 'personal' | 'workspace'; archived: boolean; capture_version?: string | null; read_error?: string | null
}
type Workspace = WorkspaceOption & {
  scope: string; role: 'owner' | 'manager' | 'contributor' | 'viewer'; organization_id: string | null; attachments: Attachment[]
}
type Dialog = 'workspace' | 'source' | 'capture'
type Section = 'overview' | 'sources' | 'citations' | 'access'

function errorMessage(error: unknown) {
  const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail
  return typeof detail === 'string' ? detail : 'The request could not be completed.'
}

export function ResearchLibrary() {
  const [workspaces, setWorkspaces] = useState<WorkspaceOption[]>([])
  const [params, setParams] = useSearchParams()
  const selected = params.get('workspace') ?? ''
  const sourceLink = params.get('source')
  const linkedAudience = params.get('audience')
  const [workspace, setWorkspace] = useState<Workspace>()
  const [section, setSection] = useState<Section>(sourceLink ? 'sources' : 'overview')
  const [query, setQuery] = useState('')
  const [filter, setFilter] = useState('all')
  const [sources, setSources] = useState<Source[]>([])
  const [revision, setRevision] = useState(0)
  const [catalogStatus, setCatalogStatus] = useState('')
  const [source, setSource] = useState<Source>()
  const [original, setOriginal] = useState<string>()
  const [shared, setShared] = useState(false)
  const [dialog, setDialog] = useState<Dialog>()
  const [title, setTitle] = useState('')
  const [value, setValue] = useState('')
  const [file, setFile] = useState<File>()
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [dialogError, setDialogError] = useState('')
  const [capture, setCapture] = useState<{ title: string; text: string; locator: string }>()
  const [archive, setArchive] = useState<Source>()

  const current = workspace?.id === selected ? workspace : undefined
  const path = `${root}/workspaces/${selected}`
  const manager = current?.role === 'owner' || current?.role === 'manager'
  const contributor = manager || current?.role === 'contributor'
  const linkedAttachment = sourceLink && current?.attachments.find((item) =>
    item.source_id === sourceLink && (!linkedAudience || item.audience === linkedAudience))

  useEffect(() => {
    let live = true
    void getApiInstance().get<WorkspaceOption[]>(`${root}/workspaces`).then(({ data }) => {
      if (live) setWorkspaces(data)
    }).catch((failure) => { if (live) setError(errorMessage(failure)) })
    return () => { live = false }
  }, [])

  useEffect(() => {
    if (!selected) return
    let live = true
    void getApiInstance().get<Workspace>(path).then(({ data }) => {
      if (live) setWorkspace(data)
    }).catch((failure) => { if (live) setError(errorMessage(failure)) })
    return () => { live = false }
  }, [path, selected])

  useEffect(() => {
    let live = true
    setSources([])
    setCatalogStatus('Loading sources…')
    const timer = window.setTimeout(() => {
      void getApiInstance().get<Source[]>(`${root}/sources`, {
        params: { q: query, shared_only: filter === 'shared', archived: filter === 'archived' },
      }).then(({ data }) => {
        if (!live) return
        setSources(data)
        setCatalogStatus(data.length ? '' : 'No matching sources.')
      }).catch((failure) => { if (live) setCatalogStatus(errorMessage(failure)) })
    }, 200)
    return () => { live = false; window.clearTimeout(timer) }
  }, [query, filter, revision])

  function choose(id: string) {
    setParams(id ? { workspace: id } : {})
    setSection(id ? 'overview' : 'sources')
    setSource(undefined)
    setOriginal(undefined)
    setCapture(undefined)
    setShared(false)
    setError('')
    setNotice('')
  }

  function openDialog(kind: Dialog) {
    setTitle('')
    setValue('')
    setFile(undefined)
    setShared(false)
    setDialogError('')
    setDialog(kind)
  }

  async function reloadWorkspace() {
    const { data } = await getApiInstance().get<Workspace>(path)
    setWorkspace(data)
  }

  async function act(work: () => Promise<void>) {
    setBusy(true)
    setError('')
    setNotice('')
    try { await work() }
    catch (failure) { setError(errorMessage(failure)) }
    finally { setBusy(false) }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setDialogError('')
    try {
      if (dialog === 'workspace') {
        const { data } = await getApiInstance().post<Workspace>(`${root}/workspaces`, { title, scope: value })
        setWorkspaces((items) => [...items, { id: data.id, title: data.title }]
          .sort((a, b) => a.title.localeCompare(b.title)))
        choose(data.id)
        setWorkspace(data)
      } else if (dialog === 'source') {
        const { data } = await getApiInstance().post<Source>(`${root}/sources`, {
          title, url: value, visibility: shared ? 'shared' : 'private',
        })
        setSource(data)
        setOriginal(undefined)
        setShared(false)
        setFilter(data.archived ? 'archived' : 'all')
        setQuery(data.title)
        setRevision((previous) => previous + 1)
        setNotice(data.archived ? 'This source is already archived.' : 'Source saved.')
      } else if (dialog === 'capture') {
        const form = new FormData()
        form.set('title', title)
        if (file) form.set('file', file)
        else form.set('url', value)
        await getApiInstance().post(`${path}/source-captures`, form)
        await reloadWorkspace()
        setRevision((previous) => previous + 1)
        setNotice('Capture saved to your workspace evidence.')
      }
      setDialog(undefined)
    } catch (failure) { setDialogError(errorMessage(failure)) }
    finally { setBusy(false) }
  }

  function selectSource(item: Source) {
    setSource(item)
    setOriginal(undefined)
    setShared(false)
    setCapture(undefined)
  }

  function openOriginal(id: string) {
    void act(async () => {
      const { data } = await getApiInstance().get<{ url: string | null }>(`${root}/sources/${id}/url`)
      setOriginal(data.url ?? undefined)
      if (!data.url) setNotice('Open this document from its stored workspace capture.')
    })
  }

  function archiveSource(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!archive) return
    setDialogError('')
    setBusy(true)
    void getApiInstance().put<Source>(`${root}/sources/${archive.id}/archive`).then(({ data }) => {
      setSource(data)
      setArchive(undefined)
      setRevision((previous) => previous + 1)
      if (current) void reloadWorkspace().catch((failure) => setError(errorMessage(failure)))
      setNotice('Source archived. Existing evidence and citations remain available to authorized readers.')
    }).catch((failure) => setDialogError(errorMessage(failure))).finally(() => setBusy(false))
  }

  const tabs: { id: Section; label: string }[] = current ? [
    { id: 'overview', label: 'Overview' }, { id: 'sources', label: 'Sources' }, { id: 'citations', label: 'Citations' },
    ...(manager ? [{ id: 'access' as const, label: 'Access' }] : []),
  ] : []

  return (
    <PageFrame>
      <MainMenu breadcrumb="Research" />
      <div className="flex shrink-0 flex-wrap items-center gap-3 border-b bg-white px-4 py-2">
        <h1 className="font-semibold">{current?.title ?? 'Research Sources'}</h1>
        {tabs.length > 0 && (
          <nav aria-label="Workspace sections" className="flex gap-2 border-l pl-3">
            {tabs.map((tab) => <button key={tab.id} type="button" aria-pressed={section === tab.id}
              className={section === tab.id ? 'button-primary' : 'button-secondary'}
              onClick={() => setSection(tab.id)}>{tab.label}</button>)}
          </nav>
        )}
      </div>
      <div className="grid min-h-0 flex-1 grid-rows-[auto_minmax(0,1fr)] overflow-clip md:grid-cols-[16rem_minmax(0,1fr)] md:grid-rows-1">
        <aside className="max-h-[25dvh] space-y-3 overflow-y-auto overscroll-y-contain border-r bg-white p-4 md:max-h-none" aria-label="Research workspaces" tabIndex={0}>
          <div className="flex items-center justify-between gap-2">
            <h2 className="font-semibold">Workspaces</h2>
            <button type="button" title="New workspace" aria-label="New workspace" className="button-secondary"
              disabled={busy} onClick={() => openDialog('workspace')}>+</button>
          </div>
          <button type="button" className="button-secondary w-full" aria-pressed={!selected} disabled={busy} onClick={() => choose('')}>Source catalog</button>
          <ul className="space-y-1">
            {workspaces.map((item) => <li key={item.id}><button type="button"
              className="block w-full break-words rounded px-2 py-1 text-left hover:bg-slate-100 aria-pressed:bg-sky-100"
              disabled={busy} aria-pressed={selected === item.id} onClick={() => choose(item.id)}>{item.title}</button></li>)}
          </ul>
        </aside>
        <main tabIndex={0} className="min-h-0 min-w-0 space-y-4 overflow-y-auto overscroll-y-contain p-4 sm:p-6">
          {error && <p role="alert" className="text-sm text-rose-800">{error}</p>}
          {notice && <p role="status" className="text-sm text-slate-700">{notice}</p>}
          {selected && !current && !error && <p role="status">Loading workspace…</p>}
          {current && section === 'overview' && (
            <section className="space-y-2 rounded-xl border bg-white p-4">
              <h2 className="font-semibold">Overview</h2>
              <p>{current.scope || 'No research scope provided.'}</p>
              <p className="text-sm">Your role · {current.role}</p>
              <button type="button" className="button-secondary" onClick={() => setSection('sources')}>Browse workspace sources</button>
            </section>
          )}
          {current && section === 'citations' && <ResearchLineage key={selected} path={path}
            sources={current.attachments} contributor={contributor} onReuse={reloadWorkspace} />}
          {current && section === 'access' && manager && (
            <ResearchWorkspaceAccess key={selected} path={path} owner={current.role === 'owner'}
              organizationId={current.organization_id} onOrganizationChange={reloadWorkspace} />
          )}
          {current && sourceLink && (
            <section className="space-y-2 rounded-xl border bg-white p-4" aria-label="Linked evidence">
              <h2 className="font-semibold">{linkedAttachment ? linkedAttachment.title : 'Source unavailable'}</h2>
              {linkedAttachment ? (
                <>
                  {linkedAttachment.locator && <p className="text-sm">{linkedAttachment.locator}</p>}
                  {linkedAttachment.excerpt && <p className="whitespace-pre-wrap break-words">{linkedAttachment.excerpt}</p>}
                  {linkedAttachment.url && <a className="text-sky-800 underline" href={linkedAttachment.url}
                    target="_blank" rel="noreferrer">Open original</a>}
                </>
              ) : <p role="alert">This evidence is unavailable to your account in this workspace.</p>}
            </section>
          )}
          {(!selected || (current && section === 'sources')) && (
            <div className="grid items-start gap-4 xl:grid-cols-2">
              <section className="min-w-0 space-y-3 rounded-xl border bg-white p-4">
                <div className="flex items-center justify-between gap-2">
                  <h2 className="font-semibold">Source catalog</h2>
                  <button type="button" title="Add source" aria-label="Add source" className="button-secondary"
                    disabled={busy} onClick={() => openDialog('source')}>+</button>
                </div>
                <label className="block">Search sources
                  <input type="search" value={query} maxLength={250} className="input-field" onChange={(event) => setQuery(event.target.value)} />
                </label>
                <label className="block">Show
                  <select value={filter} className="input-field" onChange={(event) => setFilter(event.target.value)}>
                    <option value="all">Active sources</option><option value="shared">Shared sources</option>
                    <option value="archived">My archived sources</option>
                  </select>
                </label>
                {catalogStatus && <p role="status" className="text-sm">{catalogStatus}</p>}
                <ul className="divide-y">
                  {sources.map((item) => <li key={item.id}>
                    <button type="button" disabled={busy} aria-pressed={source?.id === item.id}
                      className="block w-full break-words px-2 py-2 text-left hover:bg-slate-50 aria-pressed:bg-sky-100"
                      onClick={() => selectSource(item)}>
                      {item.title} <small className="text-slate-600">· {item.archived ? 'archived' : item.visibility}</small>
                    </button>
                  </li>)}
                </ul>
              </section>
              <div className="min-w-0 space-y-4">
                {source && (
                  <section className="space-y-3 rounded-xl border bg-white p-4" aria-label="Source details">
                    <h2 className="break-words font-semibold">{source.title}</h2>
                    <p className="text-sm capitalize">{source.visibility}{source.archived ? ' · Archived' : ''}</p>
                    <div className="flex flex-wrap gap-2">
                      <button type="button" className="button-secondary" disabled={busy} onClick={() => openOriginal(source.id)}>Find original link</button>
                      {source.can_archive && !source.archived && (
                        <button type="button" className="button-secondary" disabled={busy}
                          onClick={() => { setDialogError(''); setArchive(source) }}>Archive source</button>
                      )}
                    </div>
                    {original && <a className="break-all text-sky-800 underline" href={original} target="_blank" rel="noreferrer">Open original source</a>}
                    {current && !source.archived && (
                      <div className="space-y-2">
                        {contributor && source.visibility === 'shared' && (
                          <label className="flex items-center gap-2"><input type="checkbox" checked={shared}
                            onChange={(event) => setShared(event.target.checked)} /> Share with this workspace</label>
                        )}
                        <button type="button" className="button-primary" disabled={busy} onClick={() => void act(async () => {
                          await getApiInstance().put(`${path}/attachments`, {
                            source_id: source.id, audience: shared && contributor && source.visibility === 'shared' ? 'workspace' : 'personal',
                          })
                          await reloadWorkspace()
                          setNotice('Source attached.')
                        })}>Attach source</button>
                      </div>
                    )}
                  </section>
                )}
                {current && (
                  <section className="space-y-3 rounded-xl border bg-white p-4">
                    <div className="flex items-center justify-between gap-2">
                      <h2 className="font-semibold">Workspace evidence</h2>
                      <button type="button" title="Capture source" aria-label="Capture source" disabled={busy}
                        className="button-secondary" onClick={() => openDialog('capture')}>+</button>
                    </div>
                    {!current.attachments.length && <p>No attached sources.</p>}
                    <ul className="divide-y">
                      {current.attachments.map((item) => <li key={`${item.source_id}/${item.audience}`} className="space-y-1 py-2">
                        <p className="break-words font-medium">{item.title} <small>· {item.audience}{item.archived ? ' · archived' : ''}</small></p>
                        {item.locator && <p className="text-sm">{item.locator}</p>}
                        {item.read_error && <p className="text-sm">{item.read_error}</p>}
                        <div className="flex flex-wrap items-center gap-2">
                          <Link className="text-sky-800 underline" to={{ search: new URLSearchParams({
                            workspace: selected, source: item.source_id, audience: item.audience,
                          }).toString() }} aria-label={`Open evidence ${item.title}`}>Open evidence</Link>
                          {item.capture_version && <button type="button" disabled={busy} className="button-secondary"
                            onClick={() => void act(async () => {
                              const { data } = await getApiInstance().get<NonNullable<typeof capture>>(`${path}/source-captures/${item.capture_version}`)
                              setCapture(data)
                            })}>View capture</button>}
                          {item.url && <a className="text-sky-800 underline" href={item.url} target="_blank" rel="noreferrer">Open original</a>}
                          {item.audience === 'workspace' && contributor && <button type="button" className="button-secondary" disabled={busy}
                            onClick={() => void act(async () => {
                              await getApiInstance().delete(`${path}/attachments/${item.source_id}/share`)
                              setCapture(undefined)
                              await reloadWorkspace()
                              setNotice('Workspace sharing withdrawn.')
                            })}>Withdraw sharing</button>}
                        </div>
                      </li>)}
                    </ul>
                    {capture && <div className="space-y-2 border-t pt-3">
                      <h3 className="font-semibold">{capture.title}</h3><p className="text-sm">{capture.locator}</p>
                      <p className="max-h-64 overflow-y-auto whitespace-pre-wrap break-words text-sm">{capture.text}</p>
                    </div>}
                  </section>
                )}
              </div>
            </div>
          )}
        </main>
      </div>
      {dialog && (
        <CreateDialog title={dialog === 'workspace' ? 'New workspace' : dialog === 'capture' ? 'Capture source' : 'Add source'}
          submitLabel="Save" busy={busy} error={dialogError} onClose={() => setDialog(undefined)} onSubmit={save}>
          <label className="block">Title<input required autoFocus className="input-field" maxLength={250} value={title}
            onChange={(event) => setTitle(event.target.value)} /></label>
          {dialog === 'workspace' ? (
            <label className="block">Scope<textarea className="input-field" maxLength={2000} value={value}
              onChange={(event) => setValue(event.target.value)} /></label>
          ) : (
            <label className="block">Source URL<input type="url" required={!file} disabled={!!file} className="input-field"
              maxLength={2083} value={value} onChange={(event) => setValue(event.target.value)} /></label>
          )}
          {dialog === 'capture' && <label className="block">Or upload a document
            <input type="file" className="input-field" onChange={(event) => setFile(event.target.files?.[0])} /></label>}
          {dialog === 'source' && <label className="flex items-center gap-2">
            <input type="checkbox" checked={shared} onChange={(event) => setShared(event.target.checked)} />
            Make discoverable by signed-in Sextant users
          </label>}
        </CreateDialog>
      )}
      {archive && <CreateDialog title="Archive source" busy={busy} error={dialogError} submitLabel="Archive"
        onClose={() => setArchive(undefined)} onSubmit={archiveSource}>
        <p>{archive.title} will disappear from active search. Existing authorized citations can still open it.</p>
      </CreateDialog>}
    </PageFrame>
  )
}
