// Asking people without two-factor sign-in to set it up, after each sign-in, until they
// do or choose "Don't ask again".

import { readStored, writeLocal, writeStored } from './storage'

/** Set by each sign-in on this device, until the prompt is answered. Kept in this
 * browser alone (savedState's LOCAL_ONLY), since each sign-in asks once. */
export const OFFER_KEY = 'pyqxel.offerTwoFactor'
/** "Don't ask again", which follows the account to every device. */
export const DONT_ASK_KEY = 'pyqxel.twoFactorDontAsk'

/** Marks a sign-in just made on this device, so the prompt asks once after it. */
export function offerTwoFactor(): void {
  writeLocal(OFFER_KEY, '1')
}

/** Whether the prompt should ask now, before checking the account's own setting. */
export function twoFactorOffered(): boolean {
  return readStored(OFFER_KEY) === '1' && readStored(DONT_ASK_KEY) !== '1'
}

/** Answers the prompt: `never` stops it on every device, otherwise only until the next
 * sign-in. */
export function answerTwoFactorPrompt(never: boolean): void {
  writeLocal(OFFER_KEY, null)
  if (never) writeStored(DONT_ASK_KEY, '1')
}
