import { useState, type ReactNode } from 'react'

/**
 * One tab's content on a page split into tabs. It is first drawn when its tab is opened,
 * so its data loads only then, and is kept (hidden) after, so a result on screen, an
 * unsaved choice, or a report being written survives a visit to another tab. Its children
 * sit in the page's own stack, as though the wrapper were not there.
 */
export function TabPanel({ active, children }: { active: boolean; children: ReactNode }) {
  const [opened, setOpened] = useState(active)
  if (active && !opened) setOpened(true)
  if (!opened) return null
  return (
    <div hidden={!active} style={{ display: active ? 'contents' : 'none' }}>
      {children}
    </div>
  )
}
