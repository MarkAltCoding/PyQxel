import { describe, expect, it } from 'vitest'
import type { ApiKeyInfo } from '../api/types'
import { activeKeys, isThisDevice } from './signIns'

const NOW = new Date('2026-12-02T12:00:00Z')

function key(prefix: string, extra: Partial<ApiKeyInfo> = {}): ApiKeyInfo {
  return {
    id: prefix,
    name: 'GitHub sign-in',
    prefix,
    created_at: '2026-11-20T12:00:00Z',
    ...extra,
  }
}

describe('the account’s working keys', () => {
  it('leaves out revoked and expired keys, and puts this device’s first', () => {
    const keys = [
      key('pq_aaaaaaa', { last_used_at: '2026-12-02T11:00:00Z' }),
      key('pq_bbbbbbb', { revoked_at: '2026-11-30T00:00:00Z' }),
      key('pq_ccccccc', { expires_at: '2026-12-01T00:00:00Z' }),
      key('pq_ddddddd', { expires_at: '2026-12-20T00:00:00Z' }),
      key('pq_eeeeeee', { name: 'script' }),
    ]
    const shown = activeKeys(keys, 'pq_dddddddRESTOFTHEKEY', NOW).map((k) => k.prefix)
    expect(shown).toEqual(['pq_ddddddd', 'pq_aaaaaaa', 'pq_eeeeeee'])
  })

  it('never takes the shared pq_ alone for this device', () => {
    expect(isThisDevice(key('pq_'), 'pq_anything')).toBe(false)
    expect(isThisDevice(key('pq_aaaaaaa'), null)).toBe(false)
  })
})
