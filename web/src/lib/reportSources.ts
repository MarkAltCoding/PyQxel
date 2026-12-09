// What a report found on the web, shared with the parts of the report that show it: the
// tabs add a Sources tab for it, and a citation such as [3] in the text opens that tab at
// the fact it points to.
import { createContext, useContext } from 'react'
import type { WebResearch } from '../api/types'

export interface ReportSourcesValue {
  research: WebResearch
  /** The fact a citation asked for, and a count of the citations clicked so far, so
   * asking again for the same one counts. */
  requested: { id: number; seq: number } | null
  /** Opens the sources at fact `id`. */
  cite: (id: number) => void
}

export const ReportSourcesContext = createContext<ReportSourcesValue | null>(null)

/** The report's web research and how to point at it, or null outside a report that
 * searched the web. */
export function useReportSources(): ReportSourcesValue | null {
  return useContext(ReportSourcesContext)
}

/** Splits text at its citations, "[3]" or "[31][32]", keeping each number as a part of
 * its own: the parts at odd places are the numbers. */
export function splitCitations(text: string): string[] {
  return text.split(/\[(\d{1,3})\]/)
}
