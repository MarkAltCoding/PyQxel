// Which Claude model and effort PyQxel suggests for each prompt taken outside the app, by
// the model's general name: a version would soon be out of date. Every place that gives
// this advice reads it here, so they always agree.

const SONNET = 'Sonnet at High effort'
const OPUS = 'Opus at High effort'

export const CLAUDE_ADVICE = {
  /** The whole screener's first pass, for picks and for reviews. */
  firstPass: SONNET,
  /** The batches of news articles. */
  articles: SONNET,
  /** The main prompts: picks, stock reports, portfolio reviews, and checks on picks. */
  main: OPUS,
} as const
