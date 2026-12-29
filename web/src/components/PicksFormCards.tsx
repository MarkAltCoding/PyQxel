import { useId } from 'react'
import { Link } from 'react-router'
import { estimateFirstPass } from '../api/endpoints'
import type { PicksRequest, PortfolioSummary, WaitPlans } from '../api/types'
import { accountTypeLabel, CAPPED_ACCOUNT_TYPES } from '../lib/accounts'
import { money, percent } from '../lib/format'
import {
  PICKS_KINDS as KINDS,
  PICKS_RISKS as RISKS,
  horizonOf,
  horizonWeeks,
  typedDollars,
  type PicksForm,
  type PicksKinds,
  type PicksMoney,
  type PicksSizing,
  type PicksWeights,
  canSkipSmallTrades,
  stockSizingOf,
} from '../lib/picks'
import { AiOptions } from './AiOptions'
import { AutomaticChecksOption } from './PicksChecks'
import { Card } from './Card'
import { InfoTip } from './InfoTip'
import { MultiToggle } from './MultiToggle'
import { Notice } from './Notice'
import { PicksCandidates } from './PicksCandidates'
import { Segmented } from './Segmented'
import { WholeScreenerOption } from './WholeScreenerOption'

// The four cards of the Make New Picks form: what to pick for, money and accounts, what
// Claude chooses from, and research and context. ClaudesPicks holds the form's state and
// makes the request; each card shows and changes its part.

const SIZINGS: { value: PicksSizing; label: string }[] = [
  { value: 'amount', label: 'An amount' },
  { value: 'percent', label: 'Percentages only' },
]

const WEIGHTS: { value: PicksWeights; label: string }[] = [
  { value: 'ideal', label: 'Ideal' },
  { value: 'clean', label: 'Clean (5% steps)' },
]

const STOCK_SIZINGS: { value: 'risk' | 'claude'; label: string }[] = [
  { value: 'risk', label: 'By risk' },
  { value: 'claude', label: 'As Claude weighs them' },
]

/** Holding periods one click away; any other is typed. */
const PRESETS: { label: string; years: string; months: string; weeks: string }[] = [
  { label: '1 week', years: '', months: '', weeks: '1' },
  { label: '1 month', years: '', months: '1', weeks: '' },
  { label: '6 months', years: '', months: '6', weeks: '' },
  { label: '1 year', years: '1', months: '', weeks: '' },
  { label: '5 years', years: '5', months: '', weeks: '' },
]

/** What the form's cards share: the form, how to change it, and whether a list is being
 * written, which locks the choices that would change it. */
interface FormProps {
  form: PicksForm
  change: (next: Partial<PicksForm>) => void
  writing: boolean
}

/** How long to hold the picks, the risk taken, what to pick from, whether picks may be
 * kept past the period, and whether the list gets automatic checks. */
export function PicksGoalCard({
  form,
  change,
  writing,
  problem,
  holdingsHint,
  taxedRebuild,
}: FormProps & {
  /** What is wrong with the holding period, or null. */
  problem: string | null
  /** Whether to say that a recurring list should see the portfolio it is bought in. */
  holdingsHint: boolean
  /** Whether the list rebuilds a portfolio whose sales are taxed. */
  taxedRebuild: boolean
}) {
  const weekly = horizonWeeks(horizonOf(form)) < 2
  const idBase = useId()
  return (
    <Card id="picks-form" title="What to Pick For">
      <div className="card-header">
        <div>
          <div className="heading-with-info">
            <h2>What to Pick For</h2>
            <InfoTip topic="claudesPicks" />
          </div>
          <div className="subtitle">
            How long you would hold the picks, and how much risk you take.
          </div>
        </div>
      </div>

      <div className="filter-row" style={{ alignItems: 'flex-end' }}>
        <fieldset className="horizon-fields">
          <legend className="heading-with-info">
            Hold for
            <InfoTip topic="picksHorizon" />
          </legend>
          <div className="field-pair">
            {(
              [
                ['years', 'years', 60],
                ['months', 'months', 720],
                ['weeks', 'weeks', 3180],
              ] as const
            ).map(([name, unit, max]) => (
              <label key={name} className="horizon-part" htmlFor={`${idBase}-${name}`}>
                <input
                  id={`${idBase}-${name}`}
                  type="number"
                  inputMode="numeric"
                  min={0}
                  max={max}
                  step={1}
                  aria-label={`Hold for, ${unit}`}
                  aria-invalid={problem !== null ? true : undefined}
                  value={form[name]}
                  onChange={(event) => change({ [name]: event.target.value })}
                />
                <span>{unit}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <div className="field">
          <span>Or choose</span>
          <div className="segmented" role="group" aria-label="Common holding periods">
            {PRESETS.map((preset) => (
              <button
                key={preset.label}
                type="button"
                aria-pressed={
                  form.years === preset.years &&
                  form.months === preset.months &&
                  form.weeks === preset.weeks
                }
                onClick={() =>
                  change({ years: preset.years, months: preset.months, weeks: preset.weeks })
                }
              >
                {preset.label}
              </button>
            ))}
          </div>
        </div>
      </div>
      {problem !== null && (
        <p className="field-problem" role="alert">
          {problem}
        </p>
      )}

      <div className="filter-row" style={{ marginTop: 12, alignItems: 'flex-end' }}>
        <div className="field">
          <span className="heading-with-info">
            Risk tolerance
            <InfoTip topic="picksRisk" />
          </span>
          <Segmented
            label="Risk tolerance"
            value={form.risk}
            options={RISKS}
            onChange={(risk) => change({ risk })}
          />
        </div>
        <label className="field">
          <span>Pick from</span>
          <select
            value={form.kinds}
            onChange={(event) => change({ kinds: event.target.value as PicksKinds })}
          >
            {KINDS.map((kind) => (
              <option key={kind.value} value={kind.value}>
                {kind.label}
              </option>
            ))}
          </select>
        </label>
        <label className="field" style={{ flex: 1, minWidth: 220 }}>
          <span>Anything else</span>
          <input
            type="text"
            maxLength={1000}
            placeholder="e.g. dividends; no tobacco"
            value={form.notes}
            onChange={(event) => change({ notes: event.target.value })}
          />
        </label>
      </div>
      {/* The plan's switches, one to a line. */}
      <div className="stack" style={{ marginTop: 12, gap: 0 }}>
        <span className="heading-with-info">
          <label className="checkbox">
            <input
              type="checkbox"
              checked={!form.sellAtEnd}
              disabled={writing}
              onChange={(event) => change({ sellAtEnd: !event.target.checked })}
            />
            Let Claude keep picks past the holding period when that is best
          </label>
          <InfoTip topic="picksSellAtEnd" />
        </span>
        {!form.sellAtEnd && (
          <span className="heading-with-info">
            <label className="checkbox">
              <input
                type="checkbox"
                checked={form.recurring}
                disabled={writing}
                onChange={(event) => change({ recurring: event.target.checked })}
              />
              I will make new picks each period (recurring)
            </label>
            <InfoTip topic="picksRecurring" />
          </span>
        )}
        {!form.sellAtEnd && form.recurring && holdingsHint && (
          <p className="disclaimer" style={{ margin: '0 0 4px' }}>
            For the next list to follow this one’s handoff, let it see the portfolio you buy these
            picks in, under Money and Accounts.
          </p>
        )}
        {!form.sellAtEnd && form.recurring && weekly && taxedRebuild && (
          <p className="disclaimer" style={{ margin: '0 0 4px' }}>
            A weekly rebuild sells often, and gains held under a year are taxed as ordinary income.
            It suits an account whose sales aren’t taxed, such as an IRA, 401(k), or HSA, best.
          </p>
        )}
        <AutomaticChecksOption
          checked={form.automaticChecks}
          onChange={(automaticChecks) => change({ automaticChecks })}
          disabled={writing}
        />
      </div>
    </Card>
  )
}

/** Says that the last list left cash, beside a form that says there is none to trade. */
function CashLeftNotice({ share }: { share: number }) {
  return (
    <Notice tone="warning">
      Your last list and its checks left about {percent(share, 1)} in cash, but the cash to trade
      here is $0. Type what you still have, unless you spent it or it is in a money-market fund.
    </Notice>
  )
}

/** How much to invest, which portfolios Claude sees and may rebuild, and how each
 * account's sales are taxed. */
export function PicksMoneyCard({
  form,
  change,
  writing,
  withHoldings,
  sizing,
  leftInCash = null,
}: FormProps & {
  /** The saved portfolios that hold something. */
  withHoldings: PortfolioSummary[]
  /** The share of the money the last list and its checks left in cash, when the cash to
   * trade is $0. */
  leftInCash?: number | null
  /** What the money and accounts choices come to. */
  sizing: PicksMoney
}) {
  const { shownHoldings, rebuilding, savedUntaxed, untaxedPortfolios, several } = sizing
  const { cashByAccount, moneyByAccount } = sizing
  return (
    <Card id="picks-money" title="Money and Accounts">
      <div className="card-header">
        <div>
          <h2>Money and Accounts</h2>
          <div className="subtitle">
            How much to invest, and which of your portfolios Claude may see and rebuild.
          </div>
        </div>
      </div>
      <div className="stack" style={{ gap: 12 }}>
        {withHoldings.length > 0 && (
          <div className="field">
            <span className="heading-with-info">
              Show Claude my holdings in
              <InfoTip topic="picksHoldings" />
            </span>
            <MultiToggle
              label="Show Claude my holdings in"
              values={form.holdings
                .filter((n) => withHoldings.some((p) => p.portfolio === n))
                .map(String)}
              options={withHoldings.map((p) => ({ value: String(p.portfolio), label: p.name }))}
              onChange={(next) => change({ holdings: next.map(Number) })}
            />
          </div>
        )}
        {shownHoldings.length === 0 ? (
          <div className="heading-with-info">
            <label className="checkbox">
              <input
                type="checkbox"
                checked={form.untaxed}
                disabled={writing}
                onChange={(event) => change({ untaxed: event.target.checked })}
              />
              I’m buying in an account whose sales aren’t taxed (an IRA, 401(k), HSA, or 529)
            </label>
            <InfoTip topic="picksUntaxedAccount" />
          </div>
        ) : (
          <fieldset className="picks-untaxed">
            <legend className="heading-with-info">
              <span className="disclaimer">Treat as tax-free for these picks (like an IRA)</span>
              <InfoTip topic="picksUntaxedAccount" />
            </legend>
            <div className="filter-row">
              {shownHoldings.map((n) => {
                const portfolio = withHoldings.find((p) => p.portfolio === n)!
                const type = accountTypeLabel(portfolio.account_type) ?? 'Account type not set'
                return (
                  <label key={n} className="checkbox">
                    <input
                      type="checkbox"
                      checked={untaxedPortfolios.includes(n)}
                      disabled={writing || savedUntaxed(n)}
                      onChange={(event) =>
                        change({
                          untaxedNow: event.target.checked
                            ? [...form.untaxedNow, n]
                            : form.untaxedNow.filter((other) => other !== n),
                          untaxedRun: '',
                        })
                      }
                    />
                    {portfolio.name} <span className="muted">({type})</span>
                  </label>
                )
              })}
            </div>
            <p className="disclaimer" style={{ margin: '4px 0 0' }}>
              A tick here counts for these picks alone and clears once they are saved; set each
              account’s type for good on the <Link to="/portfolio">Portfolio page</Link>.
            </p>
          </fieldset>
        )}
        {shownHoldings.length > 0 && (
          <div className="filter-row" style={{ alignItems: 'flex-end' }}>
            <span className="heading-with-info">
              <label className="checkbox">
                <input
                  type="checkbox"
                  checked={form.rebuild}
                  disabled={writing}
                  onChange={(event) => change({ rebuild: event.target.checked })}
                />
                Rebuild {shownHoldings.length === 1 ? 'this portfolio' : 'these portfolios'} into
                the picks, with sell orders
              </label>
              <InfoTip topic="picksRebuild" />
            </span>
            {rebuilding && !cashByAccount && (
              <label className="field" style={{ width: 170 }}>
                <span className="heading-with-info">
                  Cash to trade
                  <InfoTip topic="picksCashToTrade" />
                </span>
                <span className="money-input">
                  <span aria-hidden="true">$</span>
                  <input
                    type="number"
                    min={0}
                    step="any"
                    aria-label="Cash to trade, besides money-market funds, in dollars"
                    value={form.cash}
                    disabled={writing}
                    onChange={(event) => change({ cash: event.target.value })}
                  />
                </span>
              </label>
            )}
          </div>
        )}
        {leftInCash !== null && !cashByAccount && <CashLeftNotice share={leftInCash} />}
        {rebuilding && (
          <span className="heading-with-info">
            <label className="checkbox">
              <input
                type="checkbox"
                checked={form.followPortfolio}
                disabled={writing}
                onChange={(event) => change({ followPortfolio: event.target.checked })}
              />
              Keep {shownHoldings.length === 1 ? 'this portfolio' : 'these portfolios'} in step with
              the list
            </label>
            <InfoTip topic="followRebuild" />
          </span>
        )}
        <div className="filter-row" style={{ alignItems: 'flex-end' }}>
          {!rebuilding && (
            <div className="field">
              <span className="heading-with-info">
                Size the picks by
                <InfoTip topic="picksSizing" />
              </span>
              <Segmented
                label="Size the picks by"
                value={form.sizing}
                options={SIZINGS}
                onChange={(sizing) => change({ sizing })}
              />
            </div>
          )}
          {!rebuilding && several && form.sizing === 'amount' && (
            <div className="field">
              <span className="heading-with-info">
                New money goes into
                <InfoTip topic="picksNewMoneySplit" />
              </span>
              <Segmented
                label="New money goes into"
                value={form.splitAmount ? 'each' : 'one'}
                options={[
                  { value: 'each', label: 'Each account' },
                  { value: 'one', label: 'One combined amount' },
                ]}
                onChange={(next) => change({ splitAmount: next === 'each' })}
              />
            </div>
          )}
          {!rebuilding && form.sizing === 'amount' && !moneyByAccount && (
            <label className="field" style={{ width: 160 }}>
              <span>Amount to invest</span>
              <span className="money-input">
                <span aria-hidden="true">$</span>
                <input
                  type="number"
                  min={0}
                  step="any"
                  aria-label="Amount to invest, in dollars"
                  value={form.amount}
                  onChange={(event) => change({ amount: event.target.value })}
                />
              </span>
            </label>
          )}
          <div className="field">
            <span className="heading-with-info">
              Percentages
              <InfoTip topic="picksWeights" />
            </span>
            <Segmented
              label="Percentages"
              value={form.weights}
              options={WEIGHTS}
              onChange={(weights) => change({ weights })}
            />
          </div>
          <div className="field">
            <span className="heading-with-info">
              Stock sizes
              <InfoTip topic="picksStockSizing" />
            </span>
            <Segmented
              label="Stock sizes"
              value={stockSizingOf(form)}
              options={STOCK_SIZINGS}
              onChange={(stockSizing) => change({ stockSizing })}
            />
          </div>
        </div>
        {rebuilding && canSkipSmallTrades(form) && (
          <span className="heading-with-info">
            <label className="checkbox">
              <input
                type="checkbox"
                checked={form.skipSmallTrades}
                disabled={writing}
                onChange={(event) => change({ skipSmallTrades: event.target.checked })}
              />
              Skip small trades that only sizing makes
            </label>
            <InfoTip topic="picksSkipSmallTrades" />
          </span>
        )}
        {(cashByAccount || moneyByAccount) && (
          <fieldset className="picks-accounts">
            <legend className="heading-with-info">
              <span className="disclaimer">
                {cashByAccount ? 'Cash to trade in each account' : 'New money for each account'}
              </span>
              <InfoTip topic={cashByAccount ? 'picksCashByAccount' : 'picksMoneyByAccount'} />
            </legend>
            <div className="filter-row" style={{ alignItems: 'flex-start' }}>
              {shownHoldings.map((n) => {
                const portfolio = withHoldings.find((p) => p.portfolio === n)!
                const typed = (cashByAccount ? form.cashBy : form.amountBy)[n] ?? ''
                const room =
                  moneyByAccount &&
                  portfolio.account_type != null &&
                  CAPPED_ACCOUNT_TYPES.has(portfolio.account_type)
                    ? portfolio.contribution_room
                    : null
                return (
                  <label key={n} className="field" style={{ width: 190 }}>
                    <span>{portfolio.name}</span>
                    <span className="money-input">
                      <span aria-hidden="true">$</span>
                      <input
                        type="number"
                        min={0}
                        step="any"
                        aria-label={
                          cashByAccount
                            ? `Cash to trade in ${portfolio.name}, besides money-market funds, in dollars`
                            : `New money for ${portfolio.name}, in dollars`
                        }
                        value={typed}
                        disabled={writing}
                        onChange={(event) =>
                          change(
                            cashByAccount
                              ? { cashBy: { ...form.cashBy, [n]: event.target.value } }
                              : { amountBy: { ...form.amountBy, [n]: event.target.value } },
                          )
                        }
                      />
                    </span>
                    {room != null && (
                      <span className="heading-with-info muted">
                        {money(room, 'USD', 0)} room left this year
                        <InfoTip topic="contributionRoom" />
                      </span>
                    )}
                    {room != null && typedDollars(typed) > room && (
                      <span className="field-problem" role="status">
                        More than this year’s room; fine for a rollover.
                      </span>
                    )}
                  </label>
                )
              })}
            </div>
          </fieldset>
        )}
        {leftInCash !== null && cashByAccount && <CashLeftNotice share={leftInCash} />}
      </div>
    </Card>
  )
}

/** The screener's leaders Claude chooses from, tickers added, and the whole screener. */
export function PicksSourcesCard({
  form,
  change,
  writing,
  request,
  planned,
}: FormProps & {
  /** The request the form makes now. */
  request: () => PicksRequest
  /** The part of it that decides what is gathered, for the first pass's estimate. */
  planned: PicksRequest
}) {
  return (
    <Card id="picks-candidates" title="What Claude Chooses From">
      <div className="card-header">
        <div>
          <div className="heading-with-info">
            <h2>What Claude Chooses From</h2>
            <InfoTip topic="pickCandidates" />
          </div>
          <div className="subtitle">
            Your screener’s leaders, plus any tickers you add. Optionally, the whole screener.
          </div>
        </div>
      </div>
      <PicksCandidates
        added={form.added}
        onChange={(added) => change({ added })}
        request={request}
        disabled={writing}
        plusShortlist={form.wholeScreener ? form.shortlist : undefined}
      />
      <WholeScreenerOption
        checked={form.wholeScreener}
        onChange={(wholeScreener) => change({ wholeScreener })}
        shortlist={form.shortlist}
        onShortlist={(shortlist) => change({ shortlist })}
        estimate={() => estimateFirstPass(planned)}
        estimateKey={planned}
        disabled={writing}
      />
      {form.added.length > 0 && (
        <div className="field" style={{ marginTop: 8 }}>
          <span className="heading-with-info">
            Gather data first for
            <InfoTip topic="picksAddedFirst" />
          </span>
          <Segmented
            label="Gather data first for"
            value={form.addedFirst ? 'added' : 'likeliest'}
            options={[
              { value: 'added', label: 'Tickers you added' },
              { value: 'likeliest', label: 'Claude’s 25 likeliest picks' },
            ]}
            onChange={(next) => change({ addedFirst: next === 'added' })}
          />
        </div>
      )}
    </Card>
  )
}

/** How long to gather data, web search, brief articles, and the person's own context. */
export function PicksResearchCard({
  writing,
  webSearch,
  onWebSearch,
  wait,
  onWait,
  plans,
  extra,
  onExtra,
  firstPassSeconds,
  background,
}: {
  writing: boolean
  webSearch: boolean
  onWebSearch: (on: boolean) => void
  wait: number
  onWait: (seconds: number) => void
  plans: WaitPlans | undefined
  extra: string
  onExtra: (text: string) => void
  /** The first pass's estimated time, when the whole screener is weighed. */
  firstPassSeconds: number
  /** Whether "All data" past the app's hour may run in the background. */
  background: boolean
}) {
  return (
    <Card id="picks-research" title="Research and Your Context">
      <div className="card-header">
        <div>
          <h2>Research and Your Context</h2>
          <div className="subtitle">
            How long to gather data, whether Claude searches the web, and anything you want it to
            read.
          </div>
        </div>
      </div>
      <AiOptions
        folded={false}
        webSearch={webSearch}
        onWebSearch={onWebSearch}
        wait={wait}
        onWait={onWait}
        plans={plans}
        context={extra}
        onContext={onExtra}
        disabled={writing}
        firstPassSeconds={firstPassSeconds}
        background={background}
      />
    </Card>
  )
}
