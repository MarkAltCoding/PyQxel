// Who reads a prompt's news articles for Claude outside the app: Claude on the person's
// Anthropic key (the app reads each article, about two cents apiece), or Claude outside
// the app, at nothing on the key. For a list of picks or a review, each batch of links is
// pasted into its own chat on claude.ai and the answers pasted back; a stock report's
// prompt lists its links for Claude to read in the same chat. One choice serves all three,
// remembered; outside the app is the default, so getting a prompt costs nothing.

import type { OutsideArticles } from '../api/types'
import { listed } from './format'
import { readStored, writeStored } from './storage'

export type ArticleWriter = 'key' | 'outside'

const KEY = 'pyqxel.picksArticleWriter'

export const ARTICLE_WRITERS: { value: ArticleWriter; label: string }[] = [
  { value: 'key', label: 'On my Anthropic key' },
  { value: 'outside', label: 'In Claude outside the app' },
]

/** The remembered choice, else outside the app, which costs nothing on the key. */
export function storedArticleWriter(): ArticleWriter {
  const stored = readStored(KEY)
  if (stored === 'key' || stored === 'outside') return stored
  return 'outside'
}

/** What a stock report's prompt asks of Claude when it reads its own articles. */
export function readingNote(count: number | null | undefined): string | null {
  if (!count) return null
  const articles = count === 1 ? 'one news article' : `${count} news articles`
  return `Claude reads ${articles} itself in the same chat, from the links at the end of the prompt: turn web search on in the chat so it can open them.`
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
