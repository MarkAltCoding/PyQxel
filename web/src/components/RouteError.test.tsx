import { render, screen } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { describe, expect, it, vi } from 'vitest'
import { RouteError } from './RouteError'

function renderFailing(error: Error) {
  const Broken = () => {
    throw error
  }
  const router = createMemoryRouter([
    { path: '/', element: <Broken />, errorElement: <RouteError /> },
  ])
  return render(<RouterProvider router={router} />)
}

describe('RouteError', () => {
  it('says what went wrong, with a way to reload, instead of a blank page', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    renderFailing(new Error('Cannot read properties of undefined'))

    expect(screen.getByRole('heading', { name: 'Something went wrong on this page' })).toBeVisible()
    expect(screen.getByRole('button', { name: 'Reload' })).toBeVisible()
    expect(screen.getByText('Cannot read properties of undefined')).toBeInTheDocument()
  })

  it('asks for a reload when an update left the page’s code behind', () => {
    vi.spyOn(console, 'error').mockImplementation(() => undefined)
    renderFailing(new TypeError('Failed to fetch dynamically imported module: /assets/Stock.js'))

    expect(screen.getByRole('heading', { name: 'This page needs a reload' })).toBeVisible()
  })
})
