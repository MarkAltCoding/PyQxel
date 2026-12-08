import { MemoryRouter } from 'react-router'
import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it } from 'vitest'
import { Card } from './Card'

function renderCard(path = '/') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Card id="signals" title="Analysts, Earnings, and Insiders">
        <div className="card-header">
          <h2>Analysts, Earnings, and Insiders</h2>
        </div>
        <p>Ratings and trades</p>
      </Card>
    </MemoryRouter>,
  )
}

describe('Card', () => {
  it('minimizes to its heading, remembers it, and opens again from a click on it', async () => {
    const { unmount } = renderCard()
    const card = screen.getByRole('heading', { name: 'Analysts, Earnings, and Insiders' })
      .parentElement!.parentElement!
    expect(card).not.toHaveClass('collapsed')

    await userEvent.click(
      screen.getByRole('button', { name: 'Minimize Analysts, Earnings, and Insiders' }),
    )
    expect(card).toHaveClass('collapsed')
    expect(JSON.parse(window.localStorage.getItem('pyqxel.collapsedCards')!)).toEqual(['signals'])

    // It stays minimized on the next visit.
    unmount()
    renderCard()
    const again = screen.getByRole('button', { name: 'Show Analysts, Earnings, and Insiders' })
    expect(again).toHaveAttribute('aria-expanded', 'false')

    // A click anywhere on the minimized card brings it back.
    await userEvent.click(screen.getByRole('heading', { name: 'Analysts, Earnings, and Insiders' }))
    expect(
      screen.getByRole('button', { name: 'Minimize Analysts, Earnings, and Insiders' }),
    ).toHaveAttribute('aria-expanded', 'true')
  })

  it('opens when a link points at it', () => {
    window.localStorage.setItem('pyqxel.collapsedCards', JSON.stringify(['signals']))
    renderCard('/stocks/AAPL#signals')
    expect(
      screen.getByRole('button', { name: 'Minimize Analysts, Earnings, and Insiders' }),
    ).toBeInTheDocument()
  })
})
