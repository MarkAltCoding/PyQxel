import { retryDelay, retryQuery } from '../lib/retry'
import { useState } from 'react'
import { Link } from 'react-router'
import { keepPreviousData, useQueries, useQuery } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { getMarketCalendar, getMarketNews } from '../api/endpoints'
import type { MarketCalendar, MarketNewsCategory, NewsArticle } from '../api/types'
import { calendarRows, marketStatusText, type CalendarRow } from '../lib/calendar'
import { InfoTip } from '../components/InfoTip'
import { MultiToggle } from '../components/MultiToggle'
import { LoadGate } from '../components/LoadGate'
import { ErrorNotice, Notice } from '../components/Notice'
import { Pager } from '../components/Pager'
import { PresetOrCustom } from '../components/PresetOrCustom'
import { Segmented } from '../components/Segmented'
import { NEWS_ORDERS, sortNews, type NewsOrder } from '../lib/newsOrder'
import { dateTime, listed, marketDay, timeAgo } from '../lib/format'
import { DATA_PROVIDER_NAMES } from '../lib/keyCoverage'
import { safeUrl } from '../lib/safeUrl'
import { PAGE_SIZES, storedPageSize } from '../lib/paging'
import { writeStored } from '../lib/storage'
import { Card } from '../components/Card'

const WINDOWS = [
  { value: 14, label: '2 weeks' },
  { value: 30, label: '30 days' },
  { value: 60, label: '60 days' },
] as const

/** Longest window the calendar may cover, as the API allows. */
const MAX_DAYS = 90

type Kind = CalendarRow['kind']

const KINDS: { value: Kind; label: string }[] = [
  { value: 'fomc', label: 'Fed meetings' },
  { value: 'earnings', label: 'Earnings' },
  { value: 'ipo', label: 'IPOs' },
  { value: 'holiday', label: 'Holidays' },
]

const ALL_KINDS = KINDS.map((kind) => kind.value)

const SIZES = [
  { value: 10e9, label: '$10B' },
  { value: 50e9, label: '$50B' },
  { value: 100e9, label: '$100B' },
  { value: 500e9, label: '$500B' },
] as const

/** Whether the market cap chosen is a floor or a ceiling. */
type SizeSide = 'above' | 'below'

const SIZE_SIDES: { value: SizeSide; label: string }[] = [
  { value: 'above', label: 'At least' },
  { value: 'below', label: 'Less than' },
]

/** Range of a custom market cap, in billions of dollars, as the API allows. */
const MIN_CAP_BILLIONS = 1
const MAX_CAP_BILLIONS = 5000

const CATEGORIES: { value: MarketNewsCategory; label: string }[] = [
  { value: 'general', label: 'Markets' },
  { value: 'merger', label: 'Mergers' },
  { value: 'forex', label: 'Forex' },
  { value: 'crypto', label: 'Crypto' },
]

const PAGE_SIZE_KEY = 'pyqxel.marketNewsPerPage'

const KIND_LABELS: Record<CalendarRow['kind'], string> = {
  fomc: 'Fed',
  earnings: 'Earnings',
  ipo: 'IPO',
  holiday: 'Holiday',
}

const dayName = (day: string) => {
  const name = new Date(`${day}T00:00:00`).toLocaleDateString('en-US', {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
  })
  return day === marketDay(new Date()) ? `Today, ${name}` : name
}

export function MarketsPage() {
  return (
    <LoadGate
      page="markets"
      signature="markets"
      title="Markets"
      what="the market calendar and news"
      fetches={[{ kind: 'calendar' }, { kind: 'market_news' }]}
    >
      <MarketsDetails />
    </LoadGate>
  )
}

function MarketsDetails() {
  const [days, setDays] = useState(30)
  const [kinds, setKinds] = useState<Kind[]>(ALL_KINDS)
  const [size, setSize] = useState(50e9)
  const [side, setSide] = useState<SizeSide>('above')
  const [categories, setCategories] = useState<MarketNewsCategory[]>(['general'])
  const calendar = useQuery({
    queryKey: ['market-calendar', days, size, side],
    queryFn: () => getMarketCalendar(days, size, side === 'below'),
    placeholderData: keepPreviousData,
  })
  const status = calendar.data?.status

  return (
    <div className="stack">
      <header className="page-header">
        <div>
          <h1>Markets</h1>
          <div className="subtitle">
            {status ? (
              <span className="heading-with-info">
                <span>{marketStatusText(status)}</span>
                <InfoTip topic="marketSessions" />
              </span>
            ) : (
              'Market-moving dates and the latest market news'
            )}
          </div>
        </div>
      </header>
      <Card
        title="Calendar"
        id="calendar"
        aria-busy={calendar.isLoading || calendar.isPlaceholderData}
      >
        <div className="card-header">
          <div>
            <div className="heading-with-info">
              <h2>Calendar</h2>
              <InfoTip topic="marketCalendar" />
            </div>
            <div className="subtitle">
              Fed meetings, earnings of companies {side === 'below' ? 'worth $1B up to' : 'above'}{' '}
              the size chosen, IPOs, and market holidays
            </div>
          </div>
        </div>
        <div className="filter-row card-filters">
          <div className="field">
            <span>Show</span>
            <MultiToggle label="Events" values={kinds} options={KINDS} onChange={setKinds} />
          </div>
          {kinds.includes('earnings') && (
            <div className="field">
              <span>Earnings of companies worth</span>
              <div className="filter-row">
                <Segmented
                  label="Market cap"
                  value={side}
                  options={SIZE_SIDES}
                  onChange={setSide}
                />
                <PresetOrCustom
                  label="Companies reporting, by market cap"
                  presets={SIZES}
                  value={size}
                  onChange={setSize}
                  min={MIN_CAP_BILLIONS}
                  max={MAX_CAP_BILLIONS}
                  unit="$ billions"
                  scale={1e9}
                />
              </div>
            </div>
          )}
          <div className="field">
            <span>Window</span>
            <PresetOrCustom
              label="Window"
              presets={WINDOWS}
              value={days}
              onChange={setDays}
              min={1}
              max={MAX_DAYS}
              unit="days"
            />
          </div>
        </div>
        {calendar.error !== null && <ErrorNotice error={calendar.error} />}
        {calendar.data?.notice && (
          <div style={{ marginBottom: 14 }}>
            <Notice tone="warning">{calendar.data.notice}</Notice>
          </div>
        )}
        {calendar.data ? (
          <CalendarList calendar={calendar.data} kinds={kinds} />
        ) : (
          calendar.isLoading && (
            <div className="empty">
              <div className="spinner" style={{ margin: '0 auto' }} />
            </div>
          )
        )}
      </Card>
      <MarketNewsCard categories={categories} onCategories={setCategories} />
    </div>
  )
}

function CalendarList({ calendar, kinds }: { calendar: MarketCalendar; kinds: Kind[] }) {
  if (kinds.length === 0) {
    return <div className="empty">Choose the kinds of event to show.</div>
  }
  const rows = calendarRows(calendar).filter((row) => kinds.includes(row.kind))
  if (rows.length === 0) {
    return <div className="empty">Nothing on the calendar in this window.</div>
  }
  const days = [...new Set(rows.map((row) => row.date))]
  // With a single kind shown, its badge on every row says nothing.
  return (
    <div className={`calendar${kinds.length === 1 ? ' filtered' : ''}`}>
      {days.map((day) => (
        <div key={day} className="calendar-day">
          <h3>{dayName(day)}</h3>
          <ul>
            {rows
              .filter((row) => row.date === day)
              .map((row, index) => (
                <li key={`${row.kind}-${row.title}-${index}`}>
                  <span className={`badge calendar-kind ${row.kind}`}>{KIND_LABELS[row.kind]}</span>
                  <span className="calendar-title">
                    {row.symbol && row.kind === 'earnings' ? (
                      <Link to={`/stocks/${encodeURIComponent(row.symbol)}`}>{row.title}</Link>
                    ) : (
                      row.title
                    )}
                    {row.detail && <span className="calendar-detail"> · {row.detail}</span>}
                  </span>
                </li>
              ))}
          </ul>
        </div>
      ))}
    </div>
  )
}

/** Letters and digits alone, lowercased, so two texts compare by their words. */
const bare = (text: string) => text.toLowerCase().replace(/[^a-z0-9]+/g, '')

/** Whether an article's summary only repeats its headline, with or without the source's
 * name before or after it, as many feeds write it. */
function repeatsHeadline(article: NewsArticle): boolean {
  const summary = bare(article.summary ?? '')
  const headline = bare(article.headline)
  const source = bare(article.source ?? '')
  if (!summary || !headline) return false
  const trimmed =
    source && summary.endsWith(source)
      ? summary.slice(0, -source.length)
      : source && summary.startsWith(source)
        ? summary.slice(source.length)
        : summary
  return trimmed === headline || summary === headline
}

/** The articles of every category asked for, each once, in `order`. */
function mergeNews(lists: NewsArticle[][], order: NewsOrder): NewsArticle[] {
  const byUrl = new Map<string, NewsArticle>()
  for (const article of lists.flat()) if (!byUrl.has(article.url)) byUrl.set(article.url, article)
  return sortNews([...byUrl.values()], order)
}

function MarketNewsCard({
  categories,
  onCategories,
}: {
  categories: MarketNewsCategory[]
  onCategories: (categories: MarketNewsCategory[]) => void
}) {
  const [order, setOrder] = useState<NewsOrder>('importance')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(() => storedPageSize(PAGE_SIZE_KEY))
  const results = useQueries({
    queries: categories.map((category) => ({
      queryKey: ['market-news', category],
      queryFn: () => getMarketNews(category),
      placeholderData: keepPreviousData,
      retry: retryQuery,
      retryDelay,
    })),
  })
  const errors = results.map((result) => result.error).filter((error) => error !== null)
  const noKey = errors.some((error) => error instanceof ApiError && error.status === 403)
  const loading = results.some((result) => result.isLoading)
  const refreshing = results.some((result) => result.isPlaceholderData)
  const articles = mergeNews(
    results.map((result) => result.data?.articles ?? []),
    order,
  )
  const pages = Math.max(1, Math.ceil(articles.length / pageSize))
  const current = Math.min(page, pages)
  const shown = articles.slice((current - 1) * pageSize, current * pageSize)
  const failedAll = errors.length > 0 && errors.length === results.length
  return (
    <Card title="Market News" id="market-news" aria-busy={loading || refreshing}>
      <div className="card-header">
        <div>
          <h2>Market News</h2>
          <div className="subtitle">
            The latest market-wide headlines, from{' '}
            {listed([
              ...new Set(
                results.map((result) => DATA_PROVIDER_NAMES[result.data?.provider ?? 'finnhub']),
              ),
            ])}
            .
          </div>
        </div>
      </div>
      <div className="filter-row card-filters">
        <div className="field">
          <span>Categories</span>
          <MultiToggle
            label="News categories"
            values={categories}
            options={CATEGORIES}
            onChange={(next) => {
              setPage(1)
              onCategories(next)
            }}
          />
        </div>
        <div className="field">
          <span className="heading-with-info">
            Order
            <InfoTip topic="marketNewsOrder" />
          </span>
          <Segmented
            label="Order"
            value={order}
            options={NEWS_ORDERS}
            onChange={(next) => {
              setPage(1)
              setOrder(next)
            }}
          />
        </div>
      </div>
      {categories.length === 0 ? (
        <div className="empty">Choose the kinds of news to show.</div>
      ) : noKey ? (
        <div className="empty">
          Add a Finnhub key in <Link to="/settings">Settings</Link> to see market news (the free
          plan is enough). A paid Tiingo plan gives the general market's news, a paid Financial
          Modeling Prep plan every kind but deals, and a paid Alpha Vantage plan every kind; their
          free plans have no news.
        </div>
      ) : failedAll ? (
        <ErrorNotice error={errors[0]} />
      ) : loading && articles.length === 0 ? (
        <div className="empty">
          <div className="spinner" style={{ margin: '0 auto' }} />
        </div>
      ) : articles.length === 0 ? (
        <div className="empty">No news in the last week.</div>
      ) : (
        <div className={`stack${refreshing ? ' refreshing' : ''}`} style={{ gap: 12 }}>
          {errors.length > 0 && (
            <Notice tone="warning">
              {listed(
                categories
                  .filter((_, index) => results[index]?.error)
                  .map(
                    (category) => CATEGORIES.find((c) => c.value === category)?.label ?? category,
                  ),
              )}{' '}
              could not be loaded and {errors.length === 1 ? 'is' : 'are'} left out:{' '}
              {errors[0] instanceof Error ? errors[0].message : String(errors[0])}
            </Notice>
          )}
          <ul className="news-list">
            {shown.map((article) => (
              <li key={article.url}>
                <a href={safeUrl(article.url)} target="_blank" rel="noopener noreferrer">
                  {article.headline}
                </a>
                <div className="news-meta">
                  {article.source} ·{' '}
                  <time dateTime={article.published_at} title={dateTime(article.published_at)}>
                    {timeAgo(article.published_at)}
                  </time>
                </div>
                {article.summary && !repeatsHeadline(article) && (
                  <p className="news-summary">{article.summary}</p>
                )}
              </li>
            ))}
          </ul>
          <Pager
            page={current}
            pageSize={pageSize}
            total={articles.length}
            sizes={PAGE_SIZES}
            noun="headlines"
            onPage={setPage}
            onPageSize={(size) => {
              writeStored(PAGE_SIZE_KEY, String(size))
              setPageSize(size)
              setPage(1)
            }}
          />
        </div>
      )}
    </Card>
  )
}
