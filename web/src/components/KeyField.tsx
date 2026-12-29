import type { CSSProperties, InputHTMLAttributes } from 'react'

/** Whether this browser can hide what is typed in a plain text field. */
const canMask = (): boolean =>
  typeof CSS !== 'undefined' &&
  typeof CSS.supports === 'function' &&
  CSS.supports('-webkit-text-security', 'disc')

const MASK = { WebkitTextSecurity: 'disc' } as CSSProperties

/**
 * A field for an API key, shown as dots. It is a text field, not a password one: phones
 * and password managers take password fields near each other for a new password and its
 * confirmation, and fill a key pasted into one into the next as well. A browser that
 * cannot hide a text field's contents gets a password field, so a key is never shown.
 */
export function KeyField({
  name,
  ...props
}: Omit<InputHTMLAttributes<HTMLInputElement>, 'type' | 'id' | 'name'> & {
  /** What the field is called in the page, one of a kind, such as "tiingo-key". */
  name: string
}) {
  const masked = canMask()
  // As in a password field, the hidden text cannot be copied out.
  const keep = (event: React.ClipboardEvent) => event.preventDefault()
  return (
    <input
      {...props}
      id={name}
      name={name}
      type={masked ? 'text' : 'password'}
      style={masked ? MASK : undefined}
      onCopy={keep}
      onCut={keep}
      autoComplete="off"
      autoCorrect="off"
      autoCapitalize="none"
      spellCheck={false}
      // Asks 1Password, LastPass, and Bitwarden to leave the field alone.
      data-1p-ignore=""
      data-lpignore="true"
      data-bwignore=""
    />
  )
}
