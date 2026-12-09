import { useEffect, useState, type FormEvent, type HTMLAttributes, type MouseEvent } from 'react'
import { useLocation } from 'react-router'
import { setCardCollapsed, useCardCollapsed } from '../lib/collapsedCards'

type Props = Omit<HTMLAttributes<HTMLElement>, 'title' | 'onSubmit'> & {
  /** The card's id, so a link ending in #id can point at it, and its minimized state is
   * remembered under it. A card with no id can still be minimized, for this visit. */
  id?: string
  /** The card's name, for its minimize button: "Minimize Analysts, Earnings, and Insiders". */
  title: string
  /** A form card (a backtest's settings) is a form, so Enter runs it. */
  as?: 'section' | 'form'
  onSubmit?: (event: FormEvent<HTMLFormElement>) => void
  /** False for a card too small or too central to set aside. */
  collapsible?: boolean
}

/**
 * A card that can be minimized to its heading. Cards are open by default; the button in
 * the corner (or a click anywhere on a minimized card) puts one away or brings it back,
 * and the choice is remembered for the account. A link that points at a minimized card
 * opens it. The card's first child should be its `.card-header`, which stays in view.
 */
export function Card({
  id,
  title,
  as = 'section',
  className,
  collapsible = true,
  children,
  onClick,
  onSubmit,
  ...rest
}: Props) {
  const remembered = useCardCollapsed(id)
  const [local, setLocal] = useState(false)
  const collapsed = collapsible && (id !== undefined ? remembered : local)
  const setCollapsed = (next: boolean) =>
    id !== undefined ? setCardCollapsed(id, next) : setLocal(next)

  // A link to this card (…#id) means the person wants to see it.
  const { hash } = useLocation()
  useEffect(() => {
    if (id !== undefined && hash === `#${id}` && remembered) setCardCollapsed(id, false)
  }, [hash, id, remembered])

  const classes = [className ?? 'card', collapsible && 'collapsible', collapsed && 'collapsed']
    .filter(Boolean)
    .join(' ')
  const expandOnClick = (event: MouseEvent<HTMLElement>) => {
    onClick?.(event)
    // A minimized card opens from a click anywhere on it, except on its own controls.
    if (collapsed && !(event.target as Element).closest('button, a, input, select, label'))
      setCollapsed(false)
  }
  const toggle = collapsible && (
    <button
      type="button"
      className="card-toggle"
      aria-expanded={!collapsed}
      aria-label={collapsed ? `Show ${title}` : `Minimize ${title}`}
      title={collapsed ? `Show ${title}` : `Minimize ${title}`}
      onClick={() => setCollapsed(!collapsed)}
    >
      <span className="card-toggle-chevron" aria-hidden="true" />
      <span className="card-toggle-text">{collapsed ? 'Show' : 'Hide'}</span>
    </button>
  )
  if (as === 'form')
    return (
      <form id={id} className={classes} onClick={expandOnClick} onSubmit={onSubmit} {...rest}>
        {toggle}
        {children}
      </form>
    )
  return (
    <section id={id} className={classes} onClick={expandOnClick} {...rest}>
      {toggle}
      {children}
    </section>
  )
}
