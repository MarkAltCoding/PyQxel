import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { offerTwoFactor } from '../lib/twoFactorPrompt'
import { useQueryClient } from '@tanstack/react-query'
import { configureClient } from '../api/client'
import { getAccount, renewSignIn, revokeSignIn } from '../api/endpoints'
import { SignOutDialog } from '../components/SignOutDialog'
import { forgetExports, unsavedExports } from '../lib/exportedPrompts'
import { clearProviderKeys } from '../lib/providerKeys'
import { holdsAccountValues, stopSavedState } from '../lib/savedState'
import { readStored, writeStored } from '../lib/storage'
import { AuthContext } from './useAuth'

const STORAGE_KEY = 'pyqxel.apiKey'

/** How often a key in use is offered for renewal; the server renews it at most daily. */
const RENEW_EVERY_MS = 6 * 60 * 60 * 1000

/**
 * Removes what a sign-in left in this browser: the provider keys and the account's saved
 * values. Every way a sign-in ends does this, so each leaves the browser alike: signing
 * out here, the sign-in being revoked from another device or expiring, and a sign-in not
 * kept ("Keep me signed in" off) once its tab is closed. A lost or shared device then
 * keeps no keys to spend once its sign-in is cut off; signing in again brings back the
 * saved values from the account, and the keys are added again in Settings. Work for Claude
 * outside the app that is not saved yet stays, for the account that made it alone
 * (`exportedPrompts.ts`): it is nowhere else, so only its owner may remove it.
 */
function clearSignedInData(): void {
  clearProviderKeys()
  // A visitor's own choices made while signed out, such as the theme, belong to no
  // account and stay.
  if (holdsAccountValues()) void stopSavedState(true, false)
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient()
  const [apiKey, setApiKey] = useState<string | null>(() => {
    const stored = readStored(STORAGE_KEY)
    // No sign-in kept here: whatever an ended one left behind is not this visitor's.
    if (stored === null) clearSignedInData()
    configureClient(stored)
    return stored
  })

  /** Drops the key from this browser when the API no longer accepts it (revoked from
   * another device, or expired), and with it what the sign-in left, as signing out does. */
  const forget = useCallback(() => {
    clearSignedInData()
    writeStored(STORAGE_KEY, null)
    configureClient(null)
    setApiKey(null)
    queryClient.clear()
  }, [queryClient])

  const endSignIn = useCallback(() => {
    // What was entered here is saved to the account one last time, while the key still
    // works, and then removed from this browser with the provider keys, so the next
    // person to use it neither sees nor spends them. Signing in again brings it back.
    void stopSavedState(true).finally(() => {
      // Best effort: signing out of this browser does not wait on the server.
      if (apiKey) revokeSignIn(apiKey).catch(() => {})
      clearSignedInData()
      writeStored(STORAGE_KEY, null)
      configureClient(null)
      setApiKey(null)
      queryClient.clear()
    })
  }, [apiKey, queryClient])

  // Work for Claude outside the app that is in no saved list or report, asked about.
  const [unsaved, setUnsaved] = useState<ReturnType<typeof unsavedExports> | null>(null)
  const leave = useCallback(() => {
    setUnsaved(null)
    forgetExports()
    endSignIn()
  }, [endSignIn])
  const signOut = useCallback(() => {
    const found = unsavedExports()
    // What is saved to the account need not stay in this browser.
    if (found.answers || found.prompts) setUnsaved(found)
    else leave()
  }, [leave])

  // A sign-in key lasts 30 days, so someone who keeps using PyQxel is kept signed in by
  // trading it for a new one: on opening, every few hours while open, and on coming
  // back to it. The server renews a key once it is a day old and leaves keys made for
  // scripts alone. A failure changes nothing; the next attempt may succeed.
  const lastRenewal = useRef(0)
  useEffect(() => {
    if (!apiKey) return
    let stopped = false
    const renew = () => {
      if (Date.now() - lastRenewal.current < RENEW_EVERY_MS) return
      lastRenewal.current = Date.now()
      // Another tab of this browser renewed the key already: this one takes its new key
      // rather than trading the old one again, which would leave a second sign-in.
      const stored = readStored(STORAGE_KEY)
      if (stored && stored !== apiKey) {
        configureClient(stored)
        setApiKey(stored)
        return
      }
      renewSignIn(apiKey)
        .then(({ key }) => {
          if (stopped || !key) return
          // Kept only where the old one was, so "Keep me signed in" off still holds.
          if (readStored(STORAGE_KEY) === apiKey) writeStored(STORAGE_KEY, key)
          configureClient(key)
          setApiKey(key)
        })
        .catch(() => {})
    }
    renew()
    const timer = window.setInterval(renew, RENEW_EVERY_MS)
    const onVisible = () => {
      if (document.visibilityState === 'visible') renew()
    }
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      stopped = true
      window.clearInterval(timer)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [apiKey])

  // Configured during render, not in an effect, so the first queries already send the key.
  configureClient(apiKey, forget)

  const signIn = useCallback(async (key: string, remember: boolean) => {
    const trimmed = key.trim()
    const account = await getAccount(trimmed)
    writeStored(STORAGE_KEY, remember ? trimmed : null)
    // Each sign-in asks once about two-factor sign-in, unless the account has it.
    offerTwoFactor()
    configureClient(trimmed)
    setApiKey(trimmed)
    return account
  }, [])

  const value = useMemo(
    () => ({ apiKey, signIn, signOut, leave }),
    [apiKey, signIn, signOut, leave],
  )
  return (
    <AuthContext.Provider value={value}>
      {children}
      {unsaved && apiKey && (
        <SignOutDialog
          unsaved={unsaved}
          onKeep={() => {
            setUnsaved(null)
            endSignIn()
          }}
          onRemove={leave}
          onCancel={() => setUnsaved(null)}
        />
      )}
    </AuthContext.Provider>
  )
}
