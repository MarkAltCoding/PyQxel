import { useEffect } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { getFollows, syncFollows } from '../api/endpoints'
import type { FollowedPortfolio, FollowStatus, PicksResponse } from '../api/types'

/** The query that holds which portfolios follow a list of picks. */
export const FOLLOW_KEY = ['picks-follow'] as const

/** How often a page asks the server to bring followed portfolios up to date; the server
 * writes each one at most once a trading day anyway. */
const SYNC_EVERY_MS = 10 * 60 * 1000
let lastSync = 0

/** Whether a list's rebuild can keep its portfolios in step, as the server's
 * `app/stats/follow.py: followable` says: one known portfolio, or several planned for
 * each account with every pick placed in its accounts. */
export function followable(picks: PicksResponse | null | undefined): boolean {
  const context = picks?.context
  const portfolios = context?.portfolios ?? []
  if (!picks || !context?.rebuild || !context.portfolio_value || portfolios.length === 0)
    return false
  if (portfolios.length === 1) return true
  if (!context.per_account || !(context.accounts ?? []).length) return false
  return picks.report.picks.every((pick) => pick.weight <= 0 || (pick.allocations ?? []).length > 0)
}

/** The portfolio `portfolio`'s follow, if it follows a list. */
export function followOf(
  status: FollowStatus | undefined,
  portfolio: number,
): FollowedPortfolio | undefined {
  return status?.portfolios?.find((item) => item.portfolio === portfolio)
}

/** Which portfolios follow a list, brought up to the latest closes once when a page that
 * shows them opens (not more than every few minutes); holdings rewritten load again. */
export function useFollows() {
  const queryClient = useQueryClient()
  const status = useQuery({ queryKey: FOLLOW_KEY, queryFn: getFollows })
  const sync = useMutation({
    mutationFn: syncFollows,
    onSuccess: (data) => {
      queryClient.setQueryData(FOLLOW_KEY, data)
      for (const portfolio of data.updated ?? []) {
        void queryClient.invalidateQueries({ queryKey: ['holdings', portfolio] })
        void queryClient.invalidateQueries({ queryKey: ['saved-holdings', portfolio] })
      }
    },
  })
  const following = (status.data?.portfolios ?? []).some((item) => !item.final)
  const { mutate } = sync
  useEffect(() => {
    if (!following || Date.now() - lastSync < SYNC_EVERY_MS) return
    lastSync = Date.now()
    mutate()
  }, [following, mutate])
  return { status, sync }
}

/** Starts a sync now, after a list began to be followed. */
export function resetFollowSync() {
  lastSync = 0
}
