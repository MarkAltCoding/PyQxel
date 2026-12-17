// Who writes up a picks prompt's news articles: Claude on the person's Anthropic key (the
// app reads each article, about two cents apiece), or Claude outside the app, where each
// batch of links is pasted into its own chat on claude.ai and the answers pasted back.
// The choice is remembered; without an Anthropic key, outside the app is the default.

import type { OutsideArticles } from '../api/types'
import { listed } from './format'
import { readStored, writeStored } from './storage'

export type ArticleWriter = 'key' | 'outside'

const KEY = 'pyqxel.picksArticleWriter'

export const ARTICLE_WRITERS: { value: ArticleWriter; label: string }[] = [
  { value: 'key', label: 'On my Anthropic key' },
  { value: 'outside', label: 'In Claude outside the app' },
]

/** The remembered choice, else the key when there is one and outside the app when not. */
export function storedArticleWriter(hasKey: boolean): ArticleWriter {
  const stored = readStored(KEY)
  if (stored === 'key' || stored === 'outside') return stored
  return hasKey ? 'key' : 'outside'
}

export function storeArticleWriter(writer: ArticleWriter): void {
  writeStored(KEY, writer)
}

/** A batch's groups by name, the first few and how many more, for one line. */
export function batchNames(names: string[], shown = 4): string {
  if (names.length <= shown + 1) return listed(names)
  return listed([...names.slice(0, shown), `${names.length - shown} more`])
}

/** What the article step gave the main prompt, in a sentence or two. */
export function completedNote(plan: OutsideArticles | null | undefined): string | null {
  if (!plan || plan.pending || plan.asked === 0) return null
  const found = plan.found ?? 0
  const skipped = plan.skipped ?? []
  const parts = [
    `The main prompt holds ${found.toLocaleString()} of the ${plan.asked.toLocaleString()} article write-ups asked for.`,
  ]
  if (skipped.length > 0)
    parts.push(
      `${skipped.length === 1 ? 'Batch' : 'Batches'} ${listed(skipped.map(String))} ${skipped.length === 1 ? 'was' : 'were'} skipped: those stocks have headlines only.`,
    )
  return parts.join(' ')
}
