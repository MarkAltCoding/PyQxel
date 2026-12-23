import { describe, expect, it } from 'vitest'
import { pageTitle } from './pageTitle'

describe('pageTitle', () => {
  it('names each page, and a stock by its symbol', () => {
    expect(pageTitle('/')).toBe('PyQxel')
    expect(pageTitle('/markets')).toBe('Markets · PyQxel')
    expect(pageTitle('/portfolio/risk')).toBe('Portfolio · PyQxel')
    expect(pageTitle('/screener/refresh')).toBe('Refresh Schedule · PyQxel')
    expect(pageTitle('/screener')).toBe('Screener · PyQxel')
    expect(pageTitle('/picks/new')).toBe('Claude’s Picks · PyQxel')
    expect(pageTitle('/signin/recover')).toBe('Two-factor recovery · PyQxel')
    expect(pageTitle('/stocks/brk.b/news')).toBe('BRK.B · PyQxel')
    expect(pageTitle('/stocks/%E0%A4')).toBe('%E0%A4 · PyQxel')
  })

  it('does not take a longer word for a page', () => {
    expect(pageTitle('/marketsplace')).toBe('PyQxel')
  })
})
