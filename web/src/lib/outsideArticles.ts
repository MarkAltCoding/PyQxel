// Who reads a prompt's news articles for Claude outside the app: Claude on the person's
// Anthropic key (the app reads each article, about two cents apiece), or Claude outside
// the app, at nothing on the key. For a list of picks or a review, each batch of links is
// pasted into its own chat on claude.ai and the answers pasted back; a stock report's
// prompt lists its links for Claude to read in the same chat. One choice serves all three,
// remembered; outside the app is the default, so getting a prompt costs nothing.

import type { ArticleBatchCount, OutsideArticles } from '../api/types'
import { keepExport, keptExport } from './exportedPrompts'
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

/** Share of its write-ups below which a batch is well short, and worth running again. */
const WELL_SHORT = 0.85

/** What an answer's rate-limited links cost its batch, or null with none: most are made up
 * for by backups, so running it again is suggested only when the batch is well short. */
export function rateLimitedNote(
  count: ArticleBatchCount,
): { text: string; rerun: boolean } | null {
  const limited = count.unreadable?.rate_limited ?? 0
  if (limited === 0) return null
  const links = limited === 1 ? '1 link' : `${limited.toLocaleString()} links`
  const left = Math.min(limited, Math.max(0, count.asked - count.found))
  const it = limited === 1 ? 'it' : 'them'
  const covered =
    left === 0
      ? `backups covered ${limited === 1 ? 'it' : 'them all'}`
      : left === limited
        ? `no backup was left to cover ${it}`
        : `backups covered ${(limited - left).toLocaleString()}`
  const rerun = count.found < WELL_SHORT * count.asked && left > 0
  return {
    text: `${links} met claude.ai’s limit on opening pages; ${covered}.${rerun ? ' This batch is well short: paste it into a new chat later to fill it in.' : ''}`,
    rerun,
  }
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

/** A short fingerprint of a batch plan: each batch's stocks and links, which say what its
 * answer is for. Two plans with the same links take the same answers. */
export function batchPlanKey(plan: OutsideArticles): string {
  const text = JSON.stringify(
    plan.batches.map((batch) => [
      batch.number,
      batch.groups.map((group) => [group.name, group.links]),
    ]),
  )
  // Two 32-bit FNV-1a hashes with different seeds, enough to tell plans apart.
  let first = 0x811c9dc5
  let second = 0x01000193 ^ text.length
  for (let index = 0; index < text.length; index += 1) {
    const code = text.charCodeAt(index)
    first = Math.imul(first ^ code, 0x01000193)
    second = Math.imul(second ^ code, 0x5bd1e995)
  }
  return `${(first >>> 0).toString(36)}-${(second >>> 0).toString(36)}-${plan.batches.length}`
}

/** Where the answers pasted for one kind of prompt's batches are kept in this browser. */
const answersName = (name: string) => `${name}-article-answers`

/**
 * The answers pasted for `plan`'s batches, by batch number, kept so that they outlast the
 * step being hidden, the page being left, or a reload until the main prompt is built;
 * none when the kept ones were pasted for another plan. They stay in this browser alone
 * (`pyqxel.exportedPrompt.*` is local), as the prompt they belong to does.
 */
export function keptBatchAnswers(name: string, plan: OutsideArticles): Record<number, string> {
  const kept = keptExport<{ key: string; answers: Record<number, string> }>(answersName(name))
  return kept?.key === batchPlanKey(plan) ? kept.answers : {}
}

/** Keeps the answers pasted for `plan`'s batches; none pasted forgets them. */
export function keepBatchAnswers(
  name: string,
  plan: OutsideArticles,
  answers: Record<number, string>,
): void {
  const pasted = Object.values(answers).some((answer) => answer.trim())
  keepExport(answersName(name), pasted ? { key: batchPlanKey(plan), answers } : null)
}

/** Forgets the kept answers, once the main prompt is built from them. */
export function dropBatchAnswers(name: string): void {
  keepExport(answersName(name), null)
}
