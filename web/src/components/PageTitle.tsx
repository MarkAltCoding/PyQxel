import { useEffect } from 'react'
import { useLocation } from 'react-router'
import { pageTitle } from '../lib/pageTitle'

/** Keeps the browser tab's title on the page open now. */
export function PageTitle() {
  const { pathname } = useLocation()
  useEffect(() => {
    document.title = pageTitle(pathname)
  }, [pathname])
  return null
}
