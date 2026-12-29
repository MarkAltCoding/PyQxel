import { useEffect, useState, type ComponentType } from 'react'
import type { PageCode } from '../lib/pageCode'
import { PageSkeleton } from './PageSkeleton'

/** A page whose code may still be on its way: its heading and outline show at once, and
 * the page takes their place when it arrives. Code that cannot load is thrown to the
 * route's error page, which offers a reload. */
export function LazyPage({ code }: { code: PageCode }) {
  const [Page, setPage] = useState<ComponentType | null>(() => code.loaded)
  const [failure, setFailure] = useState<{ error: unknown } | null>(null)
  useEffect(() => {
    if (Page) return
    let open = true
    code.load().then(
      (loaded) => {
        if (open) setPage(() => loaded)
      },
      (error: unknown) => {
        if (open) setFailure({ error })
      },
    )
    return () => {
      open = false
    }
  }, [Page, code])
  if (failure) throw failure.error
  return Page ? <Page /> : <PageSkeleton />
}
