import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { deleteSimulation, listSimulations } from '../api/endpoints'
import { dateTime, listed, percent, signedPercent } from '../lib/format'
import { useState } from 'react'
import { InfoTip } from './InfoTip'
import { ErrorNotice } from './Notice'
import { Segmented } from './Segmented'

const SAVED_SIMULATIONS_KEY = ['saved-simulations'] as const

const MODELS: Record<string, string> = {
  gaussian: 'Gaussian copula',
  student_t: 'Student t copula',
  empirical: 'Historical days',
}

type Shown = 'these' | 'all'

const SHOWN: { value: Shown; label: string }[] = [
  { value: 'these', label: 'These holdings' },
  { value: 'all', label: 'All' },
]

/** The same tickers, in any order. */
const sameSymbols = (a: string[], b: string[]) =>
  a.length === b.length && [...a].sort().join(',') === [...b].sort().join(',')

/** Every Monte Carlo simulation the account has run, newest first: a row opens it in the
 * card above, and any can be deleted. Runs of the portfolio shown come first as a choice,
 * since runs of other portfolios are kept in the same list. */
export function SavedSimulations({
  openedId,
  onOpen,
  onDeleted,
  symbols,
}: {
  /** The holdings of the portfolio shown, to pick out its runs. */
  symbols: string[]
  /** The simulation shown above when it was opened from here; null for the latest run. */
  openedId: string | null
  onOpen: (id: string) => void
  onDeleted: (id: string) => void
}) {
  const queryClient = useQueryClient()
  const saved = useQuery({ queryKey: SAVED_SIMULATIONS_KEY, queryFn: listSimulations })
  const remove = useMutation({
    mutationFn: deleteSimulation,
    onSuccess: (_, id) => {
      onDeleted(id)
      void queryClient.invalidateQueries({ queryKey: SAVED_SIMULATIONS_KEY })
    },
  })
  const [shown, setShown] = useState<Shown>('these')
  const all = saved.data?.items ?? []
  const items = shown === 'these' ? all.filter((item) => sameSymbols(item.symbols, symbols)) : all
  const total = saved.data?.total ?? 0
  return (
    <details className="saved-reviews" style={{ marginTop: 12 }}>
      <summary>Saved simulations{saved.data ? ` (${total})` : ''}</summary>
      <div className="heading-with-info" style={{ marginTop: 8 }}>
        <span className="disclaimer">Every simulation you run is kept, newest first.</span>
        <InfoTip topic="savedSimulations" />
      </div>
      {saved.error !== null && <ErrorNotice error={saved.error} />}
      {remove.error !== null && <ErrorNotice error={remove.error} />}
      {all.length > 0 && (
        <div style={{ marginTop: 8 }}>
          <Segmented label="Saved runs shown" value={shown} options={SHOWN} onChange={setShown} />
        </div>
      )}
      {saved.data && items.length === 0 && (
        <div className="empty">
          {all.length > 0 ? 'No saved runs of these holdings.' : 'No saved simulations.'}
        </div>
      )}
      {items.length > 0 && (
        <div className="table-wrap">
          <table className="data">
            <thead>
              <tr>
                <th>Run</th>
                <th>Holdings</th>
                <th>Horizon</th>
                <th>Model</th>
                <th>Expected return</th>
                <th>Chance of a loss</th>
                <th>
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {items.map((item) => (
                <tr key={item.id} aria-current={item.id === openedId ? 'true' : undefined}>
                  <td>
                    <button type="button" className="link-button" onClick={() => onOpen(item.id)}>
                      {dateTime(item.saved_at)}
                    </button>
                  </td>
                  <td>
                    {item.symbols.length > 4
                      ? `${item.symbols.slice(0, 4).join(', ')}, and ${item.symbols.length - 4} more`
                      : listed(item.symbols)}
                  </td>
                  <td>{item.horizon.toLocaleString()} trading days</td>
                  <td>{MODELS[item.dependence] ?? item.dependence}</td>
                  <td>{signedPercent(item.expected_return)}</td>
                  <td>{percent(item.probability_of_loss, 0)}</td>
                  <td>
                    <button
                      type="button"
                      className="button ghost small danger"
                      disabled={remove.isPending}
                      aria-label={`Delete the simulation of ${dateTime(item.saved_at)}`}
                      onClick={() => remove.mutate(item.id)}
                    >
                      Delete
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {shown === 'all' && total > items.length && (
        <p className="disclaimer">
          The newest {items.length} of {total} are shown.
        </p>
      )}
    </details>
  )
}
