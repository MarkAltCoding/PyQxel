import { describe, expect, it } from 'vitest'
import { idleText, quickChoices, toggled } from './picksRecord'

const lists = [
  { id: 'a', horizon: '1 week', ended: true },
  { id: 'b', horizon: '1 year', ended: false },
  { id: 'c', horizon: '1 week', ended: true },
  { id: 'd', horizon: '10 years', ended: false },
  { id: 'e', horizon: '1 week', ended: false },
]

describe('quickChoices', () => {
  it('offers all, none, each holding period held twice or more, and the ended ones', () => {
    const choices = quickChoices(lists)
    expect(choices.map((choice) => choice.label)).toEqual([
      'All (5)',
      'None',
      'All held 1 week (3)',
      'Ended only (2)',
    ])
    expect(choices.find((choice) => choice.key === 'h:1 week')?.ids).toEqual(['a', 'c', 'e'])
  })

  it('leaves out choices that would equal all', () => {
    const weekly = lists.filter((list) => list.horizon === '1 week' && list.ended)
    expect(quickChoices(weekly).map((choice) => choice.key)).toEqual(['all', 'none'])
  })
})

describe('toggled', () => {
  it('adds a list not chosen and takes out one chosen', () => {
    expect(toggled(['a'], 'b')).toEqual(['a', 'b'])
    expect(toggled(['a', 'b'], 'a')).toEqual(['b'])
  })
})

describe('idleText', () => {
  it('says how much money sat idle and for how long', () => {
    expect(idleText(0.12, 1.5)).toBe('12% for 1.5 sessions')
    expect(idleText(0.5, 1)).toBe('50% for 1 session')
    expect(idleText(0, null)).toBe('None')
    expect(idleText(null, null)).toBe('—')
  })
})
