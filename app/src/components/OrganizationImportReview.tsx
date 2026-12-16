import { OrganizationImportImpact, OrganizationImportPreview } from '../types'

function ImpactList({ label, records }: { label: string; records: OrganizationImportImpact[] }) {
  return (
    <section>
      <h4 className="font-semibold">{label} ({records.length})</h4>
      {records.length ? (
        <ul className="mt-1 space-y-2 text-sm">
          {records.map((record) => (
            <li key={record.id}>
              <div className="font-medium">{record.name}</div>
              <div className="text-slate-600">{record.organizations.join(', ')}</div>
            </li>
          ))}
        </ul>
      ) : <p className="text-sm text-slate-600">None affected.</p>}
    </section>
  )
}

export function OrganizationImportReview({ preview, busy, onApply }: {
  preview: OrganizationImportPreview
  busy: boolean
  onApply: () => void
}) {
  return (
    <section aria-labelledby="import-preview-title" className="mt-6 grid gap-4 rounded-3xl border border-slate-200 bg-white p-4">
      <h3 id="import-preview-title" className="text-xl font-semibold">Import preview</h3>
      {preview.errors.length > 0 && (
        <div role="alert" className="text-sm text-rose-700">
          <p>Fix these errors and preview the CSV again.</p>
          <ul className="mt-1 list-disc pl-5">
            {preview.errors.map((error) => <li key={error}>{error}</li>)}
          </ul>
        </div>
      )}
      {preview.changes.length ? (
        <div className="overflow-x-auto">
          <table className="w-full text-left text-sm">
            <thead className="border-b"><tr>
              <th scope="col" className="p-2">Organization</th>
              <th scope="col" className="p-2">Change</th>
              <th scope="col" className="p-2">Parent change</th>
            </tr></thead>
            <tbody className="divide-y">
              {preview.changes.map((change) => (
                <tr key={change.id}>
                  <td className="p-2"><div className="font-medium">{change.name}</div><div className="text-slate-600">{change.id}</div></td>
                  <td className="p-2 capitalize">{change.actions.join(', ')}</td>
                  <td className="p-2">{change.actions.includes('moved')
                    ? <>{change.previous_parent ?? 'Top level'} → {change.next_parent ?? 'Top level'}</>
                    : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : <p className="text-sm text-slate-600">No organization changes found.</p>}
      <div>
        <h4 className="font-semibold">Affected records</h4>
        <p className="text-sm text-slate-600">These records are linked to affected units. Applying the import changes organization records and preserves those links.</p>
      </div>
      <div className="grid gap-4 md:grid-cols-3">
        <ImpactList label="Users" records={preview.users} />
        <ImpactList label="Strategic groups" records={preview.groups} />
        <ImpactList label="Planning cycles" records={preview.cycles} />
      </div>
      <button type="button" className="button-primary justify-self-start"
        disabled={busy || preview.errors.length > 0 || preview.changes.length === 0}
        onClick={onApply}>Apply import</button>
    </section>
  )
}
