// The code of each page, fetched when the page is first opened or, once the first page has
// settled, in the background, so a tap on a tab shows its page at once instead of waiting
// for a download. Only code is fetched ahead, never data, which could spend requests on
// the person's keys.

import type { ComponentType } from 'react'

export interface PageCode {
  /** The page, once its code is in. */
  loaded: ComponentType | null
  /** Fetches the code, once; after a failure the next call tries again. */
  load: () => Promise<ComponentType>
}

/** The code of the page exported as `name` by the module `load` imports. */
export function pageCode<M extends Record<string, unknown>>(
  load: () => Promise<M>,
  name: keyof M,
): PageCode {
  let loading: Promise<ComponentType> | null = null
  const code: PageCode = {
    loaded: null,
    load: () => {
      loading ??= load().then(
        (module) => (code.loaded = module[name] as ComponentType),
        (error: unknown) => {
          loading = null
          throw error
        },
      )
      return loading
    },
  }
  return code
}

/** Runs `work` when the browser has nothing better to do. */
function whenIdle(work: () => void): void {
  if (typeof window.requestIdleCallback === 'function')
    window.requestIdleCallback(work, { timeout: 3_000 })
  else window.setTimeout(work, 200)
}

/** Whether the person asked their browser to use less data. */
const savingData = (): boolean =>
  (navigator as { connection?: { saveData?: boolean } }).connection?.saveData === true

/** Fetches each page's code in turn, when the browser is idle, until `stopped`. A failure,
 * as when the connection drops, ends it: each page still fetches its own when opened. */
export async function fetchAhead(pages: readonly PageCode[], stopped: () => boolean) {
  if (savingData()) return
  for (const page of pages) {
    if (page.loaded) continue
    await new Promise<void>((go) => whenIdle(go))
    if (stopped()) return
    try {
      await page.load()
    } catch {
      return
    }
  }
}
