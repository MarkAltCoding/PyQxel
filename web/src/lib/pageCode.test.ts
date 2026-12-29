import { describe, expect, it, vi } from 'vitest'
import { fetchAhead, pageCode } from './pageCode'

const Page = () => null

describe('page code', () => {
  it('is fetched once, and tried again after a failure', async () => {
    const load = vi
      .fn<() => Promise<{ Page: typeof Page }>>()
      .mockRejectedValueOnce(new Error('offline'))
      .mockResolvedValue({ Page })
    const code = pageCode(load, 'Page')
    await expect(code.load()).rejects.toThrow('offline')
    expect(code.loaded).toBeNull()
    await Promise.all([code.load(), code.load()])
    expect(code.loaded).toBe(Page)
    expect(load).toHaveBeenCalledTimes(2)
  })

  it('is fetched ahead in turn, until stopped or a fetch fails', async () => {
    const order: string[] = []
    const named = (name: string, fails = false) =>
      pageCode(async () => {
        order.push(name)
        if (fails) throw new Error('offline')
        return { Page }
      }, 'Page')
    await fetchAhead([named('one'), named('two', true), named('three')], () => false)
    expect(order).toEqual(['one', 'two'])
    await fetchAhead([named('four')], () => true)
    expect(order).toEqual(['one', 'two'])
  })
})
