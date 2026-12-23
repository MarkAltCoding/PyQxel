import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import type { OutsideArticles as Plan } from '../api/types'
import { keptBatchAnswers } from '../lib/outsideArticles'
import { OutsideArticles } from './OutsideArticles'

const plan = (links: string[]): Plan =>
  ({
    asked: links.length * 2,
    pending: true,
    jobs: [],
    batches: links.map((link, index) => ({
      number: index + 1,
      of: links.length,
      asked: 2,
      groups: [{ name: `STOCK${index + 1}`, count: 2, links: [link] }],
      prompt: `# Batch ${index + 1}`,
      filename: `batch-${index + 1}.md`,
    })),
  }) as unknown as Plan

const PLAN = plan(['https://news.example.com/a', 'https://news.example.com/b'])

describe('OutsideArticles', () => {
  beforeEach(() => {
    // Counting a pasted answer asks the server; it answers nothing of use here.
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(JSON.stringify({ found: 0, asked: 2 }), { status: 200 }),
    )
  })
  afterEach(() => vi.restoreAllMocks())

  it('keeps pasted answers for the same batches until the main prompt is built', async () => {
    const onBuild = vi.fn(async () => undefined)
    const { unmount } = render(<OutsideArticles plan={PLAN} keepAs="picks" onBuild={onBuild} />)
    await userEvent.click(screen.getByLabelText('Claude’s answer to batch 1'))
    await userEvent.paste('=== https://news.example.com/a\nIt beat.\n=== END')
    unmount()

    // Hidden and shown again, or after a reload: the answer is back.
    const again = render(<OutsideArticles plan={PLAN} keepAs="picks" onBuild={onBuild} />)
    expect(screen.getByLabelText('Claude’s answer to batch 1')).toHaveValue(
      '=== https://news.example.com/a\nIt beat.\n=== END',
    )
    again.unmount()

    // Other batches do not take it.
    const other = plan(['https://news.example.com/c', 'https://news.example.com/d'])
    const elsewhere = render(<OutsideArticles plan={other} keepAs="picks" onBuild={onBuild} />)
    expect(screen.getByLabelText('Claude’s answer to batch 1')).toHaveValue('')
    elsewhere.unmount()

    render(<OutsideArticles plan={PLAN} keepAs="picks" onBuild={onBuild} />)
    await userEvent.click(screen.getByRole('button', { name: 'Build the main prompt' }))
    await waitFor(() => expect(onBuild).toHaveBeenCalled())
    expect(keptBatchAnswers('picks', PLAN)).toEqual({})
  })

  it('says every batch can run at once, and how many links were rate limited', async () => {
    vi.mocked(globalThis.fetch).mockResolvedValue(
      new Response(
        JSON.stringify({ found: 1, asked: 2, unreadable: { rate_limited: 3, paywall: 1 } }),
        { status: 200 },
      ),
    )
    render(<OutsideArticles plan={PLAN} onBuild={vi.fn()} />)
    expect(screen.getByText(/You can run every batch at once/)).toBeInTheDocument()
    expect(screen.queryByText(/one or two/)).not.toBeInTheDocument()
    await userEvent.click(screen.getByLabelText('Claude’s answer to batch 1'))
    await userEvent.paste('=== https://news.example.com/a\nUNREADABLE: rate limited')
    expect(
      await screen.findByText(
        /^3 links were not opened because claude\.ai was asked for too many pages at once\. Running fewer chats at the same time/,
      ),
    ).toBeInTheDocument()
    expect(
      screen.getByRole('button', { name: 'About Links not opened: too many at once' }),
    ).toBeInTheDocument()
  })

  it('keeps nothing without a name to keep it under', async () => {
    const { unmount } = render(<OutsideArticles plan={PLAN} onBuild={vi.fn()} />)
    await userEvent.click(screen.getByLabelText('Claude’s answer to batch 2'))
    await userEvent.paste('=== https://news.example.com/b\nIt missed.')
    unmount()
    render(<OutsideArticles plan={PLAN} onBuild={vi.fn()} />)
    expect(screen.getByLabelText('Claude’s answer to batch 2')).toHaveValue('')
  })
})
