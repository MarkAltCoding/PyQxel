/** A Claude check's summary as blocks to draw: paragraphs, and lists with the heading
 * line above them. The server stores a check's overview, main developments, and what to
 * watch as one text (`app/ai/checks.py: check_summary`), each list under a heading line
 * ending in ":" with an item on each line starting with "- ". An older check's summary
 * may run a list inside a sentence ("watch these: - one - two"), drawn as a list too. */
export type SummaryBlock =
  { kind: 'text'; text: string } | { kind: 'list'; heading: string | null; items: string[] }

const BULLET = /^[-*•–]\s+/
/** A list run inside a sentence: a colon, then items each after " - ". */
const INLINE_LIST = /^(.*?:)\s+-\s+(.+)$/s

export function summaryBlocks(text: string | null | undefined): SummaryBlock[] {
  const blocks: SummaryBlock[] = []
  const lines = (text ?? '')
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
  lines.forEach((line, index) => {
    const last = blocks.at(-1)
    if (BULLET.test(line)) {
      const item = line.replace(BULLET, '')
      if (last?.kind === 'list') last.items.push(item)
      else blocks.push({ kind: 'list', heading: null, items: [item] })
      return
    }
    if (line.endsWith(':') && BULLET.test(lines[index + 1] ?? '')) {
      blocks.push({ kind: 'list', heading: line, items: [] })
      return
    }
    const inline = INLINE_LIST.exec(line)
    if (inline?.[1] && inline[2]) {
      const items = inline[2]
        .split(/\s+-\s+/)
        .map((item) => item.trim())
        .filter(Boolean)
      if (items.length >= 2) {
        blocks.push({ kind: 'text', text: inline[1] })
        blocks.push({ kind: 'list', heading: null, items })
        return
      }
    }
    blocks.push({ kind: 'text', text: line })
  })
  return blocks
}
