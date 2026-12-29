import { renderHook } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  forgetExports,
  keepExport,
  keptExport,
  markExportSaved,
  settleUnowned,
  unsavedExports,
  useExportRefused,
  useUnownedExports,
} from './exportedPrompts'

const signedIn = (account: string) => localStorage.setItem('pyqxel.saved.owner', account)

afterEach(() => {
  vi.restoreAllMocks()
  for (const account of ['ann', 'bob']) {
    signedIn(account)
    keepExport('picks', null)
  }
})

describe('prompts kept for Claude outside the app', () => {
  it('are read by the account that made them alone, which finds them again', () => {
    signedIn('ann')
    keepExport('picks', { context: 'Ann’s holdings' })
    signedIn('bob')
    expect(keptExport('picks')).toBeNull()
    keepExport('picks', { context: 'Bob’s' })
    signedIn('ann')
    expect(keptExport('picks')).toEqual({ context: 'Ann’s holdings' })
  })

  it('are held for the page when the browser refuses, never beside an older one', () => {
    signedIn('ann')
    keepExport('picks', 'an older prompt')
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })
    keepExport('picks', 'the new prompt')
    const { result } = renderHook(() => useExportRefused())
    expect(result.current).toBe(true)
    expect(keptExport('picks')).toBe('the new prompt')
    expect(localStorage.getItem('pyqxel.exportedPrompt.@ann.picks')).toBeNull()
  })

  it('kept by an older version are asked about, then found or removed', () => {
    const old = 'pyqxel.exportedPrompt.picks'
    localStorage.setItem(old, JSON.stringify('an old prompt'))
    signedIn('ann')
    const { result } = renderHook(() => useUnownedExports())
    expect(result.current).toBe(true)
    expect(keptExport('picks')).toBeNull()
    settleUnowned(true)
    expect(keptExport('picks')).toBe('an old prompt')
    expect(localStorage.getItem(old)).toBeNull()

    signedIn('bob')
    localStorage.setItem(old, JSON.stringify('an old prompt'))
    settleUnowned(false)
    expect(keptExport('picks')).toBeNull()
    expect(localStorage.getItem(old)).toBeNull()
  })
})

describe('work not saved yet', () => {
  afterEach(() => {
    for (const account of ['ann', 'bob']) {
      signedIn(account)
      forgetExports()
    }
  })

  it('is told apart from what a saved answer has used', () => {
    signedIn('ann')
    expect(unsavedExports()).toEqual({ answers: false, prompts: false })
    keepExport('picks-first-pass', { key: 'a' })
    expect(unsavedExports()).toEqual({ answers: true, prompts: false })
    keepExport('picks', { context: 'holdings' })
    expect(unsavedExports()).toEqual({ answers: true, prompts: true })
    markExportSaved('picks')
    expect(unsavedExports()).toEqual({ answers: false, prompts: false })
    // The request behind a background prompt is on the server.
    keepExport('picksBackgroundPrompt', { profile: {} })
    expect(unsavedExports()).toEqual({ answers: false, prompts: false })
    // A fresh prompt has no answer yet.
    keepExport('picks', { context: 'new holdings' })
    expect(unsavedExports()).toEqual({ answers: false, prompts: true })
    keepExport('picks', null)
    keepExport('stock.BIG.report.answer', 'half an answer')
    expect(unsavedExports()).toEqual({ answers: true, prompts: false })
  })

  it('is forgotten for the account signed in alone', () => {
    signedIn('bob')
    keepExport('picks', 'Bob’s')
    signedIn('ann')
    keepExport('picks', 'Ann’s')
    markExportSaved('picks')
    forgetExports()
    expect(keptExport('picks')).toBeNull()
    expect(Object.keys(localStorage).filter((key) => key.includes('@ann'))).toEqual([])
    signedIn('bob')
    expect(keptExport('picks')).toBe('Bob’s')
  })
})
