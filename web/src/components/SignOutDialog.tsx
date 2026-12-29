import { listed } from '../lib/format'
import { useExportRefused, type unsavedExports } from '../lib/exportedPrompts'
import { ConfirmDialog } from './ConfirmDialog'

/** Asks, before signing out, what to do with the work for Claude outside the app that is
 * in this browser alone: keep it for the account to find again, or remove it. */
export function SignOutDialog({
  unsaved,
  onKeep,
  onRemove,
  onCancel,
}: {
  unsaved: ReturnType<typeof unsavedExports>
  onKeep: () => void
  onRemove: () => void
  onCancel: () => void
}) {
  const refused = useExportRefused()
  const what = listed([
    ...(unsaved.answers ? ['an answer from Claude that you have not saved'] : []),
    ...(unsaved.prompts ? ['a prompt whose answer you have not saved'] : []),
  ])
  return (
    <ConfirmDialog
      title="Sign out with unsaved work?"
      confirmLabel="Remove and sign out"
      other={{ label: 'Keep and sign out', onClick: onKeep }}
      onConfirm={onRemove}
      onCancel={onCancel}
    >
      <p>This device holds {what}, with the holdings and notes it was made from.</p>
      <p>
        {refused
          ? 'Its browser refused to store all of it, so what you keep is lost when this page closes: save it first if you can.'
          : 'Keep it, and PyQxel shows it to your account alone when you sign in here again. On a device others use, remove it.'}
      </p>
    </ConfirmDialog>
  )
}
