import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { AiOptions } from './AiOptions'

const noop = () => undefined

describe('AiOptions', () => {
  it('says what is chosen while folded', () => {
    const { rerender } = render(
      <AiOptions
        webSearch
        onWebSearch={noop}
        wait={300}
        onWait={noop}
        context=""
        onContext={noop}
      />,
    )
    expect(
      screen.getByText('Web search and your own context').closest('details'),
    ).not.toHaveAttribute('open')
    // How long to wait stays in view, outside the folded options.
    expect(
      screen.getByRole('combobox', { name: 'Wait for more data' }).closest('details'),
    ).toBeNull()
    expect(screen.getByText('Web search on · No added context')).toBeInTheDocument()

    rerender(
      <AiOptions
        webSearch={false}
        onWebSearch={noop}
        wait={0}
        onWait={noop}
        context="A note."
        onContext={noop}
      />,
    )
    expect(screen.getByText('Web search off · 7 characters of context')).toBeInTheDocument()
  })
})
