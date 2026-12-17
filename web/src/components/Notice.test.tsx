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
  return screen.getByRole('alert')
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
})
