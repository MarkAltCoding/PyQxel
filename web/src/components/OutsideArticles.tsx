import { useEffect, useId, useState } from 'react'
import { ApiError } from '../api/client'
import { checkArticleBatch } from '../api/endpoints'
import type {
  ArticleAnswer,
  ArticleBatch,
  ArticleBatchCount,
  OutsideArticles as OutsideArticlesPlan,
} from '../api/types'
import { CLAUDE_ADVICE } from '../lib/claudeAdvice'
import { listed } from '../lib/format'
import {
  ARTICLE_WRITERS,
  batchNames,
  dropBatchAnswers,
  keepBatchAnswers,
  keptBatchAnswers,
  rateLimitedNote,
  type ArticleWriter,
} from '../lib/outsideArticles'
import {
  OUTSIDE_EFFORTS,
  storeOutsideEffort,
  storedOutsideEffort,
  type OutsideEffort,
} from '../lib/outsideClaude'
import { promptTokens } from '../lib/promptSize'
import { InfoTip } from './InfoTip'
import type { InfoKey } from '../lib/glossary'
import { Segmented } from './Segmented'
import { ErrorNotice, Notice } from './Notice'

/** How long after typing or pasting stops an answer is counted. */
const COUNT_AFTER_MS = 600

/**
 * The news articles of a picks prompt, written up in Claude outside the app before the main
 * prompt: one prompt per batch, each pasted into its own chat (Sonnet does it well), and
 * each answer pasted back and counted. `onBuild` completes the main prompt with them; a
 * batch left empty keeps its stocks' headlines only. With `keepAs`, the answers are kept in
 * this browser for the same batches until the main prompt is built, so they outlast the
 * step being hidden or the page being reloaded.
 */
export function OutsideArticles({
  plan,
  onBuild,
  initial,
  keepAs,
}: {
  plan: OutsideArticlesPlan
  /** Completes the main prompt with the answers pasted, by batch, and the effort noted. */
  onBuild: (answers: ArticleAnswer[], effort: OutsideEffort | null) => Promise<void>
  /** Answers pasted before, by batch number, as when coming back to this step. */
  initial?: Record<number, string>
  /** The name the answers are kept under in this browser, one per kind of prompt. */
  keepAs?: string
}) {
  const [answers, setAnswers] = useState<Record<number, string>>(() => {
    const kept = keepAs ? keptBatchAnswers(keepAs, plan) : {}
    return initial && Object.keys(initial).length > 0 ? initial : kept
  })
  const answer = (number: number, text: string) => {
    const next = { ...answers, [number]: text }
    setAnswers(next)
    if (keepAs) keepBatchAnswers(keepAs, plan, next)
  }
  const [effort, setEffort] = useState(storedOutsideEffort)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const effortId = useId()
  const batches = plan.batches
  const missing = batches.filter((batch) => !(answers[batch.number] ?? '').trim())

  const build = async () => {
    setBusy(true)
    setError(null)
    try {
      await onBuild(
        batches
          .filter((batch) => (answers[batch.number] ?? '').trim())
          .map((batch) => ({
            number: batch.number,
            response: answers[batch.number] ?? '',
            groups: batch.groups,
          })),
        effort,
      )
      if (keepAs) dropBatchAnswers(keepAs)
    } catch (failure) {
      setError(failure)
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="outside-step stack outside-articles" style={{ gap: 10 }}>
      <div className="heading-with-info">
        <strong>
          First, the news articles: {batches.length === 1 ? 'one chat' : `${batches.length} chats`}{' '}
          in Sonnet
        </strong>
        <InfoTip topic="picksOutsideArticles" />
      </div>
      <p className="disclaimer">
        Paste each batch into a new chat on claude.ai with web search on, so Claude can open the
        links. {CLAUDE_ADVICE.articles} is enough and uses less of your plan. You can run every
        batch at once. Then paste Claude’s whole answer back here.
      </p>
      {batches.map((batch) => (
        <BatchStep
          key={batch.number}
          batch={batch}
          answer={answers[batch.number] ?? ''}
          onAnswer={(text) => answer(batch.number, text)}
        />
      ))}
      <div className="field">
        <span className="heading-with-info">
          <label htmlFor={effortId}>Articles’ effort</label>
          <InfoTip topic="outsideSettings" />
        </span>
        <select
          id={effortId}
          value={effort ?? ''}
          onChange={(event) => {
            const next = (event.target.value || null) as OutsideEffort | null
            setEffort(next)
            storeOutsideEffort(next)
          }}
        >
          {OUTSIDE_EFFORTS.map((choice) => (
            <option key={choice.value} value={choice.value}>
              {choice.label}
            </option>
          ))}
        </select>
      </div>
      {missing.length > 0 && missing.length < batches.length && (
        <Notice tone="warning">
          {missing.length === 1 ? 'Batch' : 'Batches'}{' '}
          {listed(missing.map((batch) => String(batch.number)))}{' '}
          {missing.length === 1 ? 'has' : 'have'} no answer: those stocks will have headlines only.
        </Notice>
      )}
      <div className="filter-row">
        <button
          type="button"
          className="button primary small"
          disabled={busy || missing.length === batches.length}
          onClick={() => void build()}
        >
          {busy ? 'Building…' : 'Build the main prompt'}
        </button>
      </div>
      {error !== null && <ErrorNotice error={error} />}
    </section>
  )
}

/** One batch: its prompt to copy, and the answer pasted back, counted as it comes. */
function BatchStep({
  batch,
  answer,
  onAnswer,
}: {
  batch: ArticleBatch
  answer: string
  onAnswer: (text: string) => void
}) {
  const [copied, setCopied] = useState(false)
  const [count, setCount] = useState<ArticleBatchCount | null>(null)
  const [problem, setProblem] = useState<unknown>(null)
  const names = batch.groups.map((group) => group.name)

  useEffect(() => {
    if (!answer.trim()) return
    let current = true
    const timer = window.setTimeout(() => {
      checkArticleBatch(batch.groups, answer)
        .then((found) => {
          if (current) setCount(found)
        })
        .catch((failure: unknown) => {
          if (current) setProblem(failure)
        })
    }, COUNT_AFTER_MS)
    return () => {
      current = false
      window.clearTimeout(timer)
    }
  }, [answer, batch.groups])

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(batch.prompt)
      setCopied(true)
    } catch {
      setProblem(new Error('Copying was blocked by the browser; download the batch instead.'))
    }
  }

  const download = () => {
    const url = URL.createObjectURL(new Blob([batch.prompt], { type: 'text/markdown' }))
    const link = document.createElement('a')
    link.href = url
    link.download = batch.filename
    link.click()
    URL.revokeObjectURL(url)
  }

  return (
    <div className="stack" style={{ gap: 6 }}>
      <span>
        <strong>
          Batch {batch.number} of {batch.of}
        </strong>
        : {batch.asked.toLocaleString()} {batch.asked === 1 ? 'article' : 'articles'} for{' '}
        {batchNames(names)}; about {promptTokens(batch.prompt).toLocaleString()} tokens
      </span>
      <div className="filter-row">
        <button type="button" className="button primary small" onClick={() => void copy()}>
          {copied ? 'Copied' : `Copy batch ${batch.number}`}
        </button>
        <button type="button" className="button ghost small" onClick={download}>
          Download
        </button>
      </div>
      <label className="field">
        <span>Claude’s answer to batch {batch.number}</span>
        <textarea
          rows={3}
          placeholder="Paste Claude’s whole answer here"
          value={answer}
          onChange={(event) => {
            onAnswer(event.target.value)
            setCount(null)
            setProblem(null)
          }}
        />
      </label>
      {answer.trim() && count && <BatchCount count={count} />}
      {problem !== null &&
        (problem instanceof ApiError || !(problem instanceof Error) ? (
          <ErrorNotice error={problem} />
        ) : (
          <Notice tone="error">{problem.message}</Notice>
        ))}
    </div>
  )
}

/** What one pasted answer gave, against what its batch asked, whether it looks cut off,
 * and the links claude.ai's limit on opening pages kept it from. */
function BatchCount({ count }: { count: ArticleBatchCount }) {
  const short = count.short ?? []
  const none = count.found === 0
  const limited = rateLimitedNote(count)
  return (
    <>
      {count.unfinished && !none && (
        <Notice tone="warning">
          This answer looks cut off: its last line, “=== END,” is missing. Copy Claude’s whole
          answer again, or ask Claude to go on where it stopped and paste both parts.
        </Notice>
      )}
      <Notice tone={none ? 'warning' : undefined}>
        Found {count.found.toLocaleString()} of {count.asked.toLocaleString()} write-ups
        {none ? ': is this the answer to this batch?' : '.'}
        {!none && short.length > 0 && ` Fewer than asked for ${batchNames(short)}.`}
        {(count.ignored ?? 0) > 0 &&
          ` ${count.ignored} ${count.ignored === 1 ? 'link was' : 'links were'} not in this batch and ${count.ignored === 1 ? 'is' : 'are'} left out.`}
      </Notice>
      {limited && (
        <Notice tone={limited.rerun ? 'warning' : undefined}>
          <span className="heading-with-info">
            <span>{limited.text}</span>
            <InfoTip topic="outsideRateLimited" />
          </span>
        </Notice>
      )}
    </>
  )
}

/** Where a picks prompt's news articles are written up: on the Anthropic key, as the app
 * has always read them, or in Claude outside the app. */
export function ArticleWriterChoice({
  value,
  onChange,
  hasKey,
  label = 'Write up the news articles',
  topic = 'picksOutsideArticles',
}: {
  value: ArticleWriter
  onChange: (value: ArticleWriter) => void
  /** Whether an Anthropic key is in Settings; without one, the key leaves no articles. */
  hasKey: boolean
  /** What the choice is called, as for a stock report, whose articles are read in place. */
  label?: string
  /** The glossary entry that explains it for this kind of prompt. */
  topic?: InfoKey
}) {
  return (
    <div className="field article-writer">
      <span className="heading-with-info">
        <span>{label}</span>
        <InfoTip topic={topic} />
      </span>
      <Segmented label={label} value={value} options={ARTICLE_WRITERS} onChange={onChange} />
      {value === 'key' && !hasKey && (
        <p className="disclaimer" style={{ margin: 0 }}>
          With no Anthropic key, the prompt would have headlines only: choose Claude outside the
          app, or add a key in Settings.
        </p>
      )}
    </div>
  )
}
