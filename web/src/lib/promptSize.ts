// About how many tokens a prompt taken outside the app holds, to warn before it is pasted
// into a chat that may not take it all. The server returns its own count with an exported
// prompt (`prompt_tokens`), which is used where given; this estimate is for the rest.
// PyQxel's prompts, measured with Anthropic's token counting, run about 2.0 characters a
// token: tables about 1.7 and articles about 2.7.

const CHARACTERS_PER_TOKEN = 2.0

/** Above this many tokens, the prompt is flagged as long: claude.ai may then read it with
 * code instead of whole. Anthropic publishes no such threshold; on December 14, 2026 an
 * 835,000-token prompt was read with code, and a list of picks weighing the whole
 * screener runs near 500,000 since its trim (Session 3b). */
export const LONG_PROMPT_TOKENS = 500_000

/** Dollars per million input tokens on Claude Opus 5.5, the dearest model the app offers,
 * at its base price: a long prompt can cost more, never less. */
export const OPUS_INPUT_DOLLARS_PER_MILLION = 4

/** The least a prompt of ``tokens`` costs to send once on an Anthropic key, on Opus 5.5,
 * before Claude's answer and any web search. */
export const leastApiCost = (tokens: number): number =>
  (tokens / 1_000_000) * OPUS_INPUT_DOLLARS_PER_MILLION

export const promptTokens = (prompt: string): number =>
  Math.round(prompt.length / CHARACTERS_PER_TOKEN / 1000) * 1000
