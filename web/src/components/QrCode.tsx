import { useMemo } from 'react'
import { encode } from 'uqr'

/**
 * A QR code of `text`, drawn as one SVG path from the code's grid of dark squares. Drawn
 * here rather than as markup a library writes, so nothing is injected as HTML; dark on a
 * white square in both themes, since scanners need the contrast.
 */
export function QrCode({
  text,
  label,
  size = 184,
}: {
  text: string
  label: string
  size?: number
}) {
  const { path, width } = useMemo(() => {
    const code = encode(text, { ecc: 'M', border: 2 })
    const squares: string[] = []
    code.data.forEach((row, y) =>
      row.forEach((dark, x) => {
        if (dark) squares.push(`M${x} ${y}h1v1h-1z`)
      }),
    )
    return { path: squares.join(''), width: code.data.length }
  }, [text])
  return (
    <svg
      className="qr-code"
      role="img"
      aria-label={label}
      width={size}
      height={size}
      viewBox={`0 0 ${width} ${width}`}
      shapeRendering="crispEdges"
    >
      <rect width={width} height={width} fill="#ffffff" />
      <path d={path} fill="#000000" />
    </svg>
  )
}
