import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import type { ClaudePick } from '../api/types'
import { saysReturns } from '../lib/pickOrders'
import { PickCard } from './PickCard'

const PICK: ClaudePick = {
  symbol: 'ACME',
  name: 'Acme',
  kind: 'stock',
  conviction: 'high',
  weight: 0.25,
  thesis: 't',
  risk: 'r',
  entry: 'e',
  exit: 'x',
  order: {
    order_type: 'limit',
    limit_price: 101.5,
    time_in_force: 'gtc',
    if_unfilled: 'skip',
    return_at_limit: 0.03,
    upside_at_limit: 0.07,
    downside_at_limit: -0.04,
    limit_check: 'At $101.50 it still expects +3% over the week, against +7% and -4%.',
  },
}

const card = (over: object = {}) =>
  render(
    <MemoryRouter>
      <PickCard
        pick={PICK}
        rank={1}
        figures={undefined}
        amount={1_000}
        scale={0.25}
        units="dollars"
        placed={[{ name: 'Roth IRA', dollars: 250, weight: 0.25 }]}
        {...over}
      />
    </MemoryRouter>,
  )

describe('a pick’s card', () => {
  it('gives the returns behind the price once', () => {
    card()
    expect(screen.queryByText(/^Expected/)).not.toBeInTheDocument()
    expect(saysReturns(PICK.order!)).toBe(true)
    // Told apart by their digits, and kept when the text leaves one out.
    expect(saysReturns({ ...PICK.order!, limit_check: 'It expects +3%, with +7% at best.' })).toBe(
      false,
    )
    expect(saysReturns({ ...PICK.order!, return_at_limit: 0.031 })).toBe(true)
    expect(saysReturns({ ...PICK.order!, return_at_limit: 0.13 })).toBe(false)
    expect(saysReturns({ ...PICK.order!, limit_check: null })).toBe(false)
  })

  it('is labeled as a holding when nothing is bought', () => {
    const { unmount } = card()
    expect(screen.getByText('How to buy')).toBeInTheDocument()
    expect(screen.getByText('Bought in')).toBeInTheDocument()
    unmount()
    card({ buys: false })
    expect(screen.getByText('What to do')).toBeInTheDocument()
    expect(screen.getByText('Held in')).toBeInTheDocument()
    expect(screen.queryByText('How to buy')).not.toBeInTheDocument()
  })
})
