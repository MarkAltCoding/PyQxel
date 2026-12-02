import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { deleteSimulation, listSimulations } from '../api/endpoints'
import { dateTime, listed, percent, signedPercent } from '../lib/format'
import { InfoTip } from './InfoTip'
import { ErrorNotice } from './Notice'

const SAVED_SIMULATIONS_KEY = ['saved-simulations'] as const

const MODELS: Record<string, string> = {
  gaussian: 'Gaussian copula',
  student_t: 'Student t copula',
  empirical: 'Historical days',
}

/** Every Monte Carlo simulation the account has run, newest first: a row opens it in the
 * card above, and any can be deleted. */
export function SavedSimulations({
  openedId,
  onOpen,
  onDeleted,
}: {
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
  const items = saved.data?.items ?? []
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
      {saved.data && items.length === 0 && <div className="empty">No saved simulations.</div>}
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
      {total > items.length && (
        <p className="disclaimer">
          The newest {items.length} of {total} are shown.
        </p>
      )}
    </details>
  )
}
