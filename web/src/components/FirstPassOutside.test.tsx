import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'
import type { FirstPassPromptExport } from '../api/types'
import { firstPassOpening } from '../lib/outsideClaude'
import { FirstPassOutside } from './FirstPassOutside'

const part = (number: number) => ({
  number,
  of: 2,
  prompt: `## Part ${number}\n\nShortlist these.`,
  filename: `pyqxel-first-pass-${number}.md`,
  quota: 50,
  sectors: ['Technology'],
  securities: 300,
})

const EXPORTED = {
  eligible: 600,
  needed: true,
  parts: [part(1), part(2)],
} as unknown as FirstPassPromptExport

describe('FirstPassOutside', () => {
  it('gives each part its own opening message to copy, kept out of the prompt', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined)
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    render(
      <FirstPassOutside
        exportPrompts={async () => EXPORTED}
        importAnswers={vi.fn()}
        made={null}
        onMade={vi.fn()}
      />,
    )
    expect(screen.getByText(/Sonnet at High effort is enough here/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Get the first-pass prompts' }))

    expect(await screen.findByText(firstPassOpening(1, 2))).toBeInTheDocument()
    expect(screen.getByText(firstPassOpening(2, 2))).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Copy message 2' }))
    expect(writeText).toHaveBeenLastCalledWith(firstPassOpening(2, 2))
    expect(screen.getByRole('button', { name: 'Message copied' })).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Copy part 2' }))
    expect(writeText).toHaveBeenLastCalledWith(EXPORTED.parts[1]!.prompt)
    expect(EXPORTED.parts[1]!.prompt).not.toContain('PyQxel, an investment research app')
  })
})
