import { useState } from 'react'
import { Link } from 'react-router'
import { useQuery } from '@tanstack/react-query'
import { ApiError } from '../api/client'
import { getNews } from '../api/endpoints'
import type { NewsArticle } from '../api/types'
import { ChartCard } from '../charts/ChartCard'
import { NewsChart, NewsTable } from '../charts/NewsChart'
import { dateTime, number, shortDate, timeAgo } from '../lib/format'
import { DATA_PROVIDER_NAMES } from '../lib/keyCoverage'
import { PAGE_SIZES, storedPageSize } from '../lib/paging'
import { writeStored } from '../lib/storage'
import { InfoTip } from './InfoTip'
import { Notice } from './Notice'
import { Pager } from './Pager'
import { Stat } from './Stat'
import { safeUrl } from '../lib/safeUrl'
import { NEWS_ORDERS, sortNews, type NewsOrder } from '../lib/newsOrder'
import { Segmented } from './Segmented'

/** Shared with the market news, so a viewer's choice of page size holds for both. */
const PAGE_SIZE_KEY = 'pyqxel.marketNewsPerPage'

/**
 * The last two weeks of news about a stock, from Finnhub on the account's own key (or a paid
 * Tiingo or FMP plan's news, EODHD's, or a paid Alpha Vantage plan's market-wide feed, which
 * covers the most talked-about companies): how
 * much coverage it drew, from whom, and its headlines, the most important or the newest
 * first.
 */
export function NewsCard({ symbol }: { symbol: string }) {
  const news = useQuery({
    queryKey: ['news', symbol],
    queryFn: () => getNews(symbol),
    retry: (count, error) => !(error instanceof ApiError && error.status < 500) && count < 2,
  })
  const [order, setOrder] = useState<NewsOrder>('importance')
  const [page, setPage] = useState(1)
  const [pageSize, setPageSize] = useState(() => storedPageSize(PAGE_SIZE_KEY))
  const noKey = news.error instanceof ApiError && news.error.status === 403
  const data = news.data
  const overview = data?.overview
  // Newest lists only the articles about the company; Most important ranks those that only
  // mention it last.
  const all = data?.articles ?? []
  const mentions = all.filter((a) => a.about_company === false).length
  const articles = sortNews(
    order === 'newest' ? all.filter((a) => a.about_company !== false) : all,
    order,
  )
  const pages = Math.max(1, Math.ceil(articles.length / pageSize))
  const current = Math.min(page, pages)
  const shown = articles.slice((current - 1) * pageSize, current * pageSize)

  return (
    <ChartCard
      id="news"
      info="newsChart"
      title="News"
      subtitle={
        overview
          ? `Last two weeks from ${DATA_PROVIDER_NAMES[data.provider ?? 'finnhub']} · ${overview.total_articles.toLocaleString('en-US')} articles about ${symbol}`
          : 'Last two weeks of company news'
      }
      loading={news.isLoading}
      error={noKey ? undefined : (news.error ?? undefined)}
      chart={overview && overview.total_articles > 0 && <NewsChart daily={overview.daily} />}
      table={overview && <NewsTable daily={overview.daily} />}
      empty={
        noKey ? (
          <>
            Add a Finnhub key in <Link to="/settings">Settings</Link> to see company news here and
            give it to AI reports. The free plan is enough. An EODHD key (free, a few companies a
            day) or a paid Tiingo, Financial Modeling Prep, or Alpha Vantage plan also works.
          </>
        ) : symbol.startsWith('^') ? (
          <>
            {symbol} is an index, which has no company news of its own. Market-wide news is on the{' '}
            <Link to="/markets#market-news">Markets</Link> page.
          </>
        ) : (
          `No news about ${symbol} in the last two weeks.`
        )
      }
      footer={
        data &&
        overview && (
          <div className="stack" style={{ gap: 14, marginTop: overview.total_articles ? 14 : 0 }}>
            {data.notice && <Notice tone="warning">{data.notice}</Notice>}
            {overview.counted_from && (
              <p className="muted">
                Counts begin {dateTime(overview.counted_from)}:{' '}
                {DATA_PROVIDER_NAMES[data.provider ?? 'finnhub']} sent only its newest articles, so
                earlier days are not counted.
              </p>
            )}
            {overview.total_articles > 0 && (
              <>
                <div className="stats">
                  <Stat
                    info="newsLastDay"
                    label="Last 24 hours"
                    value={overview.last_day_articles}
                  />
                  <Stat
                    info="newsLastWeek"
                    label="Last 7 days"
                    value={overview.last_week_articles}
                  />
                  <Stat
                    info="newsPerDay"
                    label="Per day"
                    value={number(overview.daily_average, 1)}
                    detail="Two-week average"
                  />
                  <Stat
                    info="newsBusiestDay"
                    label="Busiest day"
                    value={
                      overview.busiest_day
                        ? shortDate(overview.busiest_day.day).replace(/, \d{4}$/, '')
                        : '—'
                    }
                    detail={overview.busiest_day && `${overview.busiest_day.articles} articles`}
                  />
                </div>
                <div className="filter-row" aria-label="Top publishers">
                  {overview.sources.map((source) => (
                    <span key={source.source} className="badge">
                      {source.source} · {source.articles}
                    </span>
                  ))}
                </div>
                <span className="control-with-info" style={{ alignSelf: 'flex-start' }}>
                  <Segmented
                    label="Order"
                    value={order}
                    options={NEWS_ORDERS}
                    onChange={(next) => {
                      setPage(1)
                      setOrder(next)
                    }}
                  />
                  <InfoTip topic="companyNewsOrder" />
                </span>
                {mentions > 0 && (
                  <p className="muted">
                    {order === 'newest'
                      ? mentions === 1
                        ? `1 article that only mentions ${symbol} is left out.`
                        : `${mentions.toLocaleString('en-US')} articles that only mention ${symbol} are left out.`
                      : mentions === 1
                        ? `Listed after the rest: 1 article that only mentions ${symbol}, not counted above.`
                        : `Listed after the rest: ${mentions.toLocaleString('en-US')} articles that only mention ${symbol}, not counted above.`}
                  </p>
                )}
                <p className="muted heading-with-info">
                  <span>
                    Articles are marked as good or bad news for the company where their words say
                    so.
                  </span>
                  <InfoTip topic="newsSentiment" />
                </p>
                <ul className="news-list">
                  {shown.map((article) => (
                    <Article key={article.url} article={article} />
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
              </>
            )}
          </div>
        )
      }
    />
  )
}

function Article({ article }: { article: NewsArticle }) {
  return (
    <li>
      <a href={safeUrl(article.url)} target="_blank" rel="noopener noreferrer">
        {article.headline}
      </a>
      <div className="news-meta">
        {article.sentiment_label === 'positive' && <span className="badge good">Good news</span>}
        {article.sentiment_label === 'negative' && (
          <span className="badge critical">Bad news</span>
        )}{' '}
        {article.source} ·{' '}
        <time dateTime={article.published_at} title={dateTime(article.published_at)}>
          {timeAgo(article.published_at)}
        </time>
      </div>
      {article.summary && <p className="news-summary">{article.summary}</p>}
    </li>
  )
}
