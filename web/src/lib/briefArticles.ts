// Whether the articles read for portfolio reviews are written up briefly (the facts that
// matter most, about 160 words) instead of in full (about 650 words), remembered for this
// account. Off until the person turns it on. Claude's Picks always writes them up briefly.

import { useState } from 'react'
import { readStored, writeStored } from './storage'

const KEY = 'pyqxel.briefArticles'

export function useBriefArticlesChoice(): [boolean, (on: boolean) => void] {
  const [on, setOn] = useState(() => readStored(KEY) === 'on')
  return [
    on,
    (next) => {
      writeStored(KEY, next ? 'on' : null)
      setOn(next)
    },
  ]
}
