import { afterEach, describe, expect, it } from 'vitest'
import { keepWheelForScrolling } from './numberWheel'

describe('the wheel over a number field', () => {
  let undo: () => void = () => {}
  afterEach(() => {
    undo()
    document.body.innerHTML = ''
  })

  it('takes focus off a focused number field, so the page scrolls instead', () => {
    undo = keepWheelForScrolling()
    document.body.innerHTML = '<input type="number" value="5" /><input type="text" />'
    const shares = document.querySelector<HTMLInputElement>('input[type=number]')!
    const text = document.querySelector<HTMLInputElement>('input[type=text]')!

    shares.focus()
    shares.dispatchEvent(new WheelEvent('wheel', { bubbles: true, deltaY: 100 }))
    expect(document.activeElement).not.toBe(shares)
    expect(shares.value).toBe('5')

    text.focus()
    text.dispatchEvent(new WheelEvent('wheel', { bubbles: true, deltaY: 100 }))
    expect(document.activeElement).toBe(text)
  })
})
