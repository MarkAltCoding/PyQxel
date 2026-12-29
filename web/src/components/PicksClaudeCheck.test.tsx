import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { keepExport } from '../lib/exportedPrompts'
import { checksKey } from '../lib/checks'
import { RunCheckButton } from './PicksClaudeCheck'

const CONTEXT = { picks_id: 'list-a', today: '2026-12-28' }
let client: QueryClient
let saved: unknown[]
let promptId: string | null

beforeEach(() => {
  localStorage.setItem('pyqxel.saved.owner', 'ann')
  client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity } } })
  for (const id of ['list-a', 'list-b'])
    client.setQueryData(checksKey(id), { running: true, checks: [] })
  saved = []
  promptId = 'prompt-1'
  vi.stubGlobal(
    'fetch',
    vi.fn((url: string, init: RequestInit) => {
      if (String(url).endsWith('/import')) saved.push(JSON.parse(String(init.body)))
      const body = String(url).endsWith('/prompt')
        ? {
            prompt: '# Check',
            filename: 'c.md',
            prompt_tokens: 5,
            context: CONTEXT,
            prompt_id: promptId,
          }
        : {}
      return Promise.resolve(new Response(JSON.stringify(body), { status: 200 }))
    }),
  )
})

afterEach(() => {
  vi.restoreAllMocks()
  vi.unstubAllGlobals()
  localStorage.clear()
})

const ui = (id: string) => (
  <QueryClientProvider client={client}>
    <RunCheckButton id={id} onDone={() => {}} />
  </QueryClientProvider>
)

const open = async () => {
  await userEvent.click(screen.getByRole('button', { name: 'Run a check' }))
  await userEvent.click(screen.getByText(/Run it outside the app/))
}

const getPrompt = async () => {
  await userEvent.click(screen.getByRole('button', { name: 'Get the prompt' }))
  await screen.findByRole('button', { name: 'Copy prompt' })
}

const save = async () => {
  await userEvent.type(screen.getByLabelText('Claude’s answer'), 'the answer')
  await userEvent.click(screen.getByRole('button', { name: 'Save the check' }))
}

describe('a Claude check run outside the app', () => {
  it('is saved with the ID of the data the server kept', async () => {
    render(ui('list-a'))
    await open()
    await getPrompt()
    await save()
    expect(saved).toEqual([
      expect.objectContaining({ prompt_id: 'prompt-1', response: 'the answer' }),
    ])
    expect(saved[0]).not.toHaveProperty('context')
  })

  it('is saved when the browser’s storage is full, even after the page is opened again', async () => {
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new DOMException('full', 'QuotaExceededError')
    })
    const page = render(ui('list-a'))
    await open()
    await getPrompt()
    page.unmount()
    keepExport('picks-check-list-a', null)

    render(ui('list-a'))
    await open()
    await save()
    // The server then takes the list's newest prompt.
    expect(saved).toEqual([expect.objectContaining({ response: 'the answer' })])
    expect(screen.queryByText(/Get the prompt first/)).not.toBeInTheDocument()
  })

  it('sends the data itself when the server could not keep it, or an older version did', async () => {
    promptId = null
    const page = render(ui('list-a'))
    await open()
    await getPrompt()
    await save()
    expect(saved[0]).toMatchObject({ context: CONTEXT })
    page.unmount()

    // Saving asked for the checks again.
    client.setQueryData(checksKey('list-a'), { running: true, checks: [] })
    keepExport('picks-check-list-a', CONTEXT)
    render(ui('list-a'))
    await open()
    await save()
    expect(saved[1]).toMatchObject({ context: CONTEXT })
  })

  it('never shows one list’s prompt under another', async () => {
    const page = render(ui('list-a'))
    await open()
    await getPrompt()
    page.rerender(ui('list-b'))
    expect(screen.queryByRole('button', { name: 'Copy prompt' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Get the prompt' })).toBeInTheDocument()
  })
})
