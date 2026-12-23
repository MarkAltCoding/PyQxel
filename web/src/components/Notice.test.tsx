import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import { ApiError } from '../api/client'
import { ErrorNotice } from './Notice'

function shown(error: ApiError) {
  render(
    <MemoryRouter>
      <ErrorNotice error={error} />
    </MemoryRouter>,
  )
  return screen.getByRole('status')
}

describe('ErrorNotice', () => {
  it('links the Settings a missing-key message names, without saying it twice', () => {
    const alert = shown(
      new ApiError(
        403,
        'Price history comes from your own market data keys: add a Tiingo or EODHD key in Settings.',
      ),
    )
    expect(alert).toHaveTextContent(
      'Price history comes from your own market data keys: add a Tiingo or EODHD key in Settings.',
    )
    expect(alert.textContent?.match(/Settings/g)).toHaveLength(1)
    expect(screen.getByRole('link', { name: 'Settings' })).toHaveAttribute('href', '/settings')
  })

  it('adds where the keys are when the message does not say', () => {
    const alert = shown(new ApiError(402, 'Your plan does not cover this symbol.'))
    expect(alert).toHaveTextContent(
      'Your plan does not cover this symbol. Your provider keys are in Settings.',
    )
    expect(screen.getByRole('link', { name: 'Settings' })).toBeInTheDocument()
  })

  it('shows a key to add as a step to take, and a failure in red', () => {
    const { container } = render(
      <MemoryRouter>
        <ErrorNotice error={new ApiError(403, 'Add a Finnhub key in Settings.')} />
        <ErrorNotice error={new ApiError(500, 'Something went wrong.')} />
      </MemoryRouter>,
    )
    const [key, failure] = container.querySelectorAll('.notice')
    expect(key).toHaveClass('warning')
    expect(key).not.toHaveClass('error')
    expect(failure).toHaveClass('error')
    expect(screen.getByRole('alert')).toHaveTextContent('Something went wrong.')
  })
})
