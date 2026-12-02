// A browser steps a focused number field up or down when the mouse wheel turns over it,
// so scrolling the page past a share count could quietly change it. Blurring the field as
// the wheel starts stops that, and the wheel scrolls the page instead; the arrows and
// typing still set the number.

/** Whether a wheel over `target` would change a focused number field's value. */
export function wheelWouldStep(target: EventTarget | null, focused: Element | null): boolean {
  return target instanceof HTMLInputElement && target.type === 'number' && target === focused
}

/** Stops the wheel from changing number fields anywhere on the page. Returns the undo. */
export function keepWheelForScrolling(doc: Document = document): () => void {
  const onWheel = (event: WheelEvent) => {
    if (wheelWouldStep(event.target, doc.activeElement)) (event.target as HTMLElement).blur()
  }
  // Passive: it never cancels the scroll, which is what the wheel should do here.
  doc.addEventListener('wheel', onWheel, { passive: true, capture: true })
  return () => doc.removeEventListener('wheel', onWheel, { capture: true })
}
