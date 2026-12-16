import { useMutation, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router'
import { setFollow } from '../api/endpoints'
import type { PicksResponse } from '../api/types'
import { FOLLOW_KEY, followable, followOf, resetFollowSync, useFollows } from '../lib/follow'
import { listed, shortDate } from '../lib/format'
import { InfoTip } from './InfoTip'
import { ErrorNotice, Notice } from './Notice'

/** On a list that rebuilt portfolios: whether they keep in step with it, switchable. */
export function FollowSwitch({ picks }: { picks: PicksResponse }) {
  const queryClient = useQueryClient()
  const { status } = useFollows()
  const save = useMutation({
    mutationFn: (on: boolean) => setFollow(picks.id!, on),
    onSuccess: (data) => {
      resetFollowSync()
      queryClient.setQueryData(FOLLOW_KEY, data)
    },
  })
  if (!picks.id || !picks.context.rebuild || !status.data) return null
  const portfolios = picks.context.portfolios ?? []
  const mine = (status.data.portfolios ?? []).filter((item) => item.picks_id === picks.id)
  const can = followable(picks)
  const names = portfolios.map(
    (number) =>
      picks.context.accounts?.find((account) => account.portfolio === number)?.name ??
      followOf(status.data, number)?.name ??
      `Portfolio ${number}`,
  )
  return (
    <div className="stack" style={{ gap: 2 }}>
      <span className="heading-with-info">
        <label className="checkbox">
          <input
            type="checkbox"
            checked={mine.length > 0}
            disabled={save.isPending || (!can && mine.length === 0)}
            onChange={(event) => save.mutate(event.target.checked)}
          />
          Keep {portfolios.length === 1 ? 'the portfolio' : 'the portfolios'} in step
        </label>
        <InfoTip topic="followRebuild" />
      </span>
      {(!can || mine.length > 0) && (
        <span className="disclaimer" style={{ margin: 0 }}>
          {!can
            ? portfolios.length === 0
              ? 'Made before PyQxel kept which portfolio a list rebuilt.'
              : 'Its accounts were planned as one, so it can’t be split among them.'
            : mine.some((item) => item.final)
              ? `${listed(names)}: final holdings kept`
              : mine[0]?.followed_on
                ? `${listed(names)}: as of ${shortDate(mine[0].followed_on)}`
                : `${listed(names)}: from the first session’s close`}
        </span>
      )}
      {save.error !== null && <ErrorNotice error={save.error} />}
    </div>
  )
}

/** Above a portfolio's holdings: that they follow a list, and that a hand save stops it. */
export function FollowedNotice({ portfolio, dirty }: { portfolio: number; dirty: boolean }) {
  const queryClient = useQueryClient()
  const { status } = useFollows()
  const follow = followOf(status.data, portfolio)
  const stop = useMutation({
    mutationFn: () => setFollow(follow!.picks_id, false),
    onSuccess: (data) => queryClient.setQueryData(FOLLOW_KEY, data),
  })
  if (!follow) return null
  const made = follow.made_at ? ` of ${shortDate(follow.made_at)}` : ''
  return (
    <Notice tone={dirty ? 'warning' : undefined}>
      {dirty ? (
        <>Saving these changes stops this portfolio following your Claude’s Picks{made}.</>
      ) : (
        <>
          These holdings follow your{' '}
          <Link to={`/picks?list=${follow.picks_id}`}>Claude’s Picks{made}</Link>
          {follow.final
            ? ', as they stood when its period ended.'
            : follow.followed_on
              ? `, as of the close on ${shortDate(follow.followed_on)}, and update each trading day.`
              : ', from its first session’s close, and update each trading day.'}{' '}
          Saving changes by hand stops that. <InfoTip topic="followRebuild" />{' '}
          <button
            type="button"
            className="link-button"
            disabled={stop.isPending}
            onClick={() => stop.mutate()}
          >
            Stop following
          </button>
        </>
      )}
      {stop.error !== null && <ErrorNotice error={stop.error} />}
    </Notice>
  )
}
