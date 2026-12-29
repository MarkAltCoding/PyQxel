import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import { ApiError } from '../api/client'
import { READ_WHOLE_ASK } from '../lib/outsideClaude'
import { ExternalClaude } from './ExternalClaude'

const PROMPT = { prompt: '## Instructions\n\nReview this.', filename: 'pyqxel-prompt.md' }

function open() {
  return userEvent.click(screen.getByText(/Use Claude outside the app/))
}

describe('ExternalClaude', () => {
  it('gets and copies the prompt, then saves a pasted answer', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    const onPaste = vi.fn().mockResolvedValue(undefined)
    render(<ExternalClaude getPrompt={async () => PROMPT} onPaste={onPaste} />)
    await open()

    await userEvent.click(screen.getByRole('button', { name: 'Get the prompt' }))
    await userEvent.click(await screen.findByRole('button', { name: 'Copy prompt' }))
    await userEvent.type(screen.getByLabelText('Claude’s answer'), '{{"headline": "x"}')
    await userEvent.click(screen.getByRole('button', { name: 'Save answer' }))

    expect(writeText).toHaveBeenCalledWith(PROMPT.prompt)
    expect(screen.getByRole('button', { name: 'Copied' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Download pyqxel-prompt.md' })).toBeInTheDocument()
    expect(onPaste).toHaveBeenCalledWith('{"headline": "x"}', null)
    expect(screen.queryByLabelText('Effort used')).toBeNull()
    expect(await screen.findByText('Saved.')).toBeInTheDocument()
  })

  it('says a long prompt may be read with code, and what to send with it', async () => {
    const long = { ...PROMPT, prompt_tokens: 835_000 }
    const { unmount } = render(<ExternalClaude getPrompt={async () => long} onPaste={vi.fn()} />)
    await open()
    await userEvent.click(screen.getByRole('button', { name: 'Get the prompt' }))

    expect(await screen.findByText(/This prompt is long, about 835,000 tokens/)).toHaveTextContent(
      'Anthropic publishes no size up to which claude.ai reads a file whole',
    )
    expect(
      screen.getByText(/Pasting the prompt instead of attaching it does not help/),
    ).toBeVisible()
    expect(screen.getByText(READ_WHOLE_ASK)).toBeInTheDocument()
    unmount()

    render(<ExternalClaude getPrompt={async () => PROMPT} onPaste={vi.fn()} />)
    await open()
    await userEvent.click(screen.getByRole('button', { name: 'Get the prompt' }))
    await screen.findByRole('button', { name: 'Copy prompt' })
    expect(screen.queryByText(READ_WHOLE_ASK)).toBeNull()
  })

  it('offers a message to send with the prompt, kept out of the prompt itself', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    const opening = 'I made this prompt with PyQxel.'
    const stale = { ...PROMPT, notice: 'This prompt’s data is from Dec 1.' }
    const { unmount } = render(
      <ExternalClaude getPrompt={async () => stale} onPaste={vi.fn()} opening={opening} />,
    )
    await open()
    await userEvent.click(screen.getByRole('button', { name: 'Get the prompt' }))

    expect(await screen.findByText(opening)).toBeInTheDocument()
    expect(screen.getByText(stale.notice)).toBeInTheDocument()
    expect(screen.queryByText(READ_WHOLE_ASK)).toBeNull()
    await userEvent.click(screen.getByRole('button', { name: 'Copy message' }))
    expect(writeText).toHaveBeenCalledWith(opening)
    expect(screen.getByRole('button', { name: 'Message copied' })).toBeInTheDocument()
    expect(screen.getByLabelText('Prompt for Claude')).toHaveValue(PROMPT.prompt)
    unmount()

    // A long prompt's message also asks Claude to read it whole, and the notice says so.
    const long = { ...PROMPT, prompt_tokens: 600_000 }
    render(<ExternalClaude getPrompt={async () => long} onPaste={vi.fn()} opening={opening} />)
    await open()
    await userEvent.click(screen.getByRole('button', { name: 'Get the prompt' }))
    expect(await screen.findByText(`${opening} ${READ_WHOLE_ASK}`)).toBeInTheDocument()
    expect(screen.getByText(/the message above asks it to read the whole file/)).toBeVisible()
  })

  it('advises Opus at High effort, and turning memory off, once', async () => {
    render(<ExternalClaude getPrompt={async () => PROMPT} onPaste={vi.fn()} askEffort />)
    await open()

    expect(screen.getByText(/Copy the prompt into a new chat/)).toHaveTextContent(
      'Copy the prompt into a new chat on claude.ai, in Opus at High effort, then paste',
    )
    expect(screen.getAllByText(/turn Memory off under the \+ button/)).toHaveLength(1)
  })

  it('keeps the main prompt locked in its own step until the first step is done', async () => {
    const getPrompt = vi.fn(async () => PROMPT)
    const step = <strong>Step 1 of 2: the first pass</strong>
    const { rerender } = render(
      <ExternalClaude
        getPrompt={getPrompt}
        onPaste={vi.fn()}
        firstStep={step}
        waitingForFirstStep
      />,
    )
    await open()

    expect(screen.getByText(/Step 2 of 2: the main pass/)).toBeInTheDocument()
    expect(screen.getByText(/Finish step 1 first/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Get the prompt' })).toBeNull()

    rerender(<ExternalClaude getPrompt={getPrompt} onPaste={vi.fn()} firstStep={step} />)
    await userEvent.click(screen.getByRole('button', { name: 'Get the prompt' }))
    expect(getPrompt).toHaveBeenCalled()
  })

  it('keeps a prompt already had, and its step, when step 1 turns undone', async () => {
    const pending = { ...PROMPT, pending: true }
    const step = <strong>Step 1 of 2: the first pass</strong>
    const props = {
      getPrompt: async () => pending,
      onPaste: vi.fn(),
      firstStep: step,
      promptStep: () => <p>Paste each batch</p>,
    }
    const { rerender } = render(<ExternalClaude {...props} />)
    await open()
    await userEvent.click(screen.getByRole('button', { name: 'Get the prompt' }))
    expect(await screen.findByText('Paste each batch')).toBeInTheDocument()

    // An edit to the form undoes step 1: the batches stay, and only a fresh prompt waits.
    rerender(<ExternalClaude {...props} waitingForFirstStep />)
    expect(screen.getByText('Paste each batch')).toBeInTheDocument()
    expect(screen.queryByText(/Finish step 1 first/)).toBeNull()
    expect(screen.getByText(/Step 1 changed since this prompt was made/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Get a fresh prompt' })).toBeDisabled()
  })

  it('asks an analysis for the effort used, and remembers it', async () => {
    const onPaste = vi.fn(async () => undefined)
    const { unmount } = render(
      <ExternalClaude getPrompt={async () => PROMPT} onPaste={onPaste} askEffort />,
    )
    expect(screen.queryByLabelText('Model used')).toBeNull()
    await userEvent.selectOptions(screen.getByLabelText('Effort used'), 'high')
    await userEvent.type(screen.getByLabelText('Claude’s answer'), '{{}')
    await userEvent.click(screen.getByRole('button', { name: 'Save answer' }))

    expect(onPaste).toHaveBeenCalledWith('{}', 'high')
    unmount()
    render(<ExternalClaude getPrompt={async () => PROMPT} onPaste={onPaste} askEffort />)
    expect(screen.getByLabelText('Effort used')).toHaveValue('high')
  })

  it('shows why an answer was refused, and keeps it to fix', async () => {
    const onPaste = vi
      .fn()
      .mockRejectedValue(new ApiError(422, 'The answer does not match the expected format.'))
    render(<ExternalClaude getPrompt={async () => PROMPT} onPaste={onPaste} />)
    await open()

    await userEvent.type(screen.getByLabelText('Claude’s answer'), 'not json')
    await userEvent.click(screen.getByRole('button', { name: 'Save answer' }))

    expect(await screen.findByText(/does not match the expected format/)).toBeInTheDocument()
    expect(screen.getByLabelText('Claude’s answer')).toHaveValue('not json')
  })

  it('shows problems found in the page plainly', async () => {
    render(
      <ExternalClaude
        getPrompt={async () => {
          throw new Error('Type your question in the box above first.')
        }}
        onPaste={vi.fn()}
      />,
    )
    await open()

    await userEvent.click(screen.getByRole('button', { name: 'Get the prompt' }))

    expect(
      await screen.findByText('Type your question in the box above first.'),
    ).toBeInTheDocument()
  })

  it('warns how the web search differs outside the app', async () => {
    const { rerender } = render(
      <ExternalClaude getPrompt={async () => PROMPT} onPaste={vi.fn()} webSearch />,
    )
    await open()
    expect(screen.getByText(/Turn on web search in that chat/)).toBeInTheDocument()

    rerender(<ExternalClaude getPrompt={async () => PROMPT} onPaste={vi.fn()} webSearch={false} />)
    expect(screen.getByText(/tells Claude to use only PyQxel’s data/)).toBeInTheDocument()
  })
})
