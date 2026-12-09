import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { deleteAnalysis, listSavedReports } from '../api/endpoints'
import { clipped, dateTime } from '../lib/format'
import { modelName } from '../lib/modelName'
import { InfoTip } from './InfoTip'
import { ErrorNotice } from './Notice'
import { Segmented } from './Segmented'

const KIND_NAMES = { thesis: 'Thesis', risk: 'Risk summary' } as const

type Scope = 'this' | 'all'

/** Every stock report Claude has written for the account, this stock's or every stock's,
 * newest first: a row of this stock opens it in the panel above, and any can be deleted. */
export function SavedReports({
  symbol,
  openedId,
  onOpen,
  onDeleted,
}: {
  symbol: string
  /** The report shown above when it was opened from here; null for the latest. */
  openedId: string | null
  onOpen: (id: string, kind: 'thesis' | 'risk') => void
  onDeleted: (id: string) => void
}) {
  const queryClient = useQueryClient()
  const [scope, setScope] = useState<Scope>('this')
  const key = ['saved-reports', scope === 'this' ? symbol : null]
  const saved = useQuery({
    queryKey: key,
    queryFn: () => listSavedReports(scope === 'this' ? symbol : null),
  })
  const remove = useMutation({
    mutationFn: deleteAnalysis,
    onSuccess: (_, id) => {
      onDeleted(id)
      void queryClient.invalidateQueries({ queryKey: ['saved-reports'] })
      void queryClient.invalidateQueries({ queryKey: ['analyses'] })
    },
  })
  const items = saved.data?.items ?? []
  const total = saved.data?.total ?? 0
  return (
    <details className="saved-reviews" style={{ marginTop: 12 }}>
      <summary>Saved reports{saved.data ? ` (${total})` : ''}</summary>
      <div className="filter-row" style={{ marginTop: 8, alignItems: 'center' }}>
        <span className="heading-with-info">
          <span className="disclaimer">Every report Claude writes for you, newest first.</span>
          <InfoTip topic="savedReports" />
        </span>
        <Segmented
          label="Which reports"
          value={scope}
          options={[
            { value: 'this', label: symbol },
            { value: 'all', label: 'Every stock' },
          ]}
          onChange={setScope}
        />
      </div>
      {saved.error !== null && <ErrorNotice error={saved.error} />}
      {remove.error !== null && <ErrorNotice error={remove.error} />}
      {saved.data && items.length === 0 && <div className="empty">No saved reports.</div>}
      {items.length > 0 && (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Made</th>
                {scope === 'all' && <th>Stock</th>}
                <th>Kind</th>
                <th>Written by</th>
                <th>Headline</th>
                <th>
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => {
                const here = item.symbol === symbol
                return (
                  <tr key={item.id} aria-current={item.id === openedId ? 'true' : undefined}>
                    <td>
                      {here ? (
                        <button
                          type="button"
                          className="link-button"
                          onClick={() => onOpen(item.id, item.kind)}
                        >
                          {dateTime(item.generated_at)}
                        </button>
                      ) : (
                        dateTime(item.generated_at)
                      )}
                    </td>
                    {scope === 'all' && (
                      <td>
                        <Link to={`/stocks/${item.symbol}/report#ai-report`}>{item.symbol}</Link>
                      </td>
                    )}
                    <td>{KIND_NAMES[item.kind]}</td>
                    <td>{modelName(item.model, item.effort)}</td>
                    <td title={item.headline}>{clipped(item.headline, 90)}</td>
                    <td>
                      <button
                        type="button"
                        className="button ghost small danger"
                        disabled={remove.isPending}
                        aria-label={`Delete the ${item.symbol} report of ${dateTime(item.generated_at)}`}
                        onClick={() => remove.mutate(item.id)}
                      >
                        Delete
                      </button>
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      )}
      {total > items.length && (
        <p className="disclaimer">
          The newest {items.length} of {total} are shown.
        </p>
      )}
    </details>
  )
}
