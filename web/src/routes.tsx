import { NativeSignInLinks } from './auth/NativeSignInLinks'
import { RequireKey } from './components/RequireKey'
import { Layout } from './components/Layout'
import { LazyPage } from './components/LazyPage'
import { MovedTo } from './components/MovedTo'
import { PageTitle } from './components/PageTitle'
import { PublicLayout } from './components/PublicLayout'
import { RouteError } from './components/RouteError'
import { pageCode } from './lib/pageCode'
import { HomePage } from './pages/HomePage'
import { NotFoundPage } from './pages/NotFoundPage'
import { PrivacyPage } from './pages/PrivacyPage'
import { RefundPage } from './pages/RefundPage'
import { TermsPage } from './pages/TermsPage'
import { RecoverPage } from './pages/RecoverPage'
import { SetPasswordPage } from './pages/SetPasswordPage'
import { SignInPage } from './pages/SignInPage'

/** Each page's code is a chunk of its own, so the app's first load carries the page it
 * shows and not every other; the rest are fetched once it has settled, in this order. */
const PAGES = {
  picks: pageCode(() => import('./pages/PicksPage'), 'PicksPage'),
  portfolio: pageCode(() => import('./pages/PortfolioPage'), 'PortfolioPage'),
  markets: pageCode(() => import('./pages/MarketsPage'), 'MarketsPage'),
  screener: pageCode(() => import('./pages/ScreenerPage'), 'ScreenerPage'),
  settings: pageCode(() => import('./pages/SettingsPage'), 'SettingsPage'),
  stock: pageCode(() => import('./pages/StockPage'), 'StockPage'),
  backtest: pageCode(() => import('./pages/BacktestPage'), 'BacktestPage'),
  refresh: pageCode(() => import('./pages/RefreshSchedulePage'), 'RefreshSchedulePage'),
}

/** The page `name`, keyed so that React never takes one page for another that opens in
 * its place. */
const lazyPage = (name: keyof typeof PAGES) => <LazyPage key={name} code={PAGES[name]} />

export const routes = [
  {
    // Every page sits under it, so a sign-in link that opens the app reaches it anywhere,
    // and every page's tab is titled.
    element: (
      <>
        <PageTitle />
        <NativeSignInLinks />
      </>
    ),
    // A page that fails, or whose code cannot load, says so instead of going blank.
    errorElement: <RouteError />,
    children: [
      { path: '/signin', element: <SignInPage /> },
      // Where an emailed link leads, before there is a key.
      { path: '/signin/password', element: <SetPasswordPage /> },
      { path: '/signin/recover', element: <RecoverPage /> },
      // Public, so it can be read before signing in; inside the app's own layout once
      // signed in, so every tab is a tap away.
      {
        element: <PublicLayout />,
        children: [
          { path: '/privacy', element: <PrivacyPage /> },
          { path: '/terms', element: <TermsPage /> },
          { path: '/refunds', element: <RefundPage /> },
        ],
      },
      {
        element: (
          <RequireKey waiting={<Layout waiting />}>
            <Layout pages={Object.values(PAGES)} />
          </RequireKey>
        ),
        children: [
          { path: '/', element: <HomePage /> },
          {
            // Its tabs are children, so the page stays mounted between them.
            path: '/stocks/:symbol',
            element: lazyPage('stock'),
            children: [{ index: true }, { path: 'risk' }, { path: 'news' }, { path: 'report' }],
          },
          { path: '/markets', element: lazyPage('markets') },
          {
            // Its tabs are children, so the page stays mounted between them.
            path: '/portfolio',
            element: lazyPage('portfolio'),
            children: [{ index: true }, { path: 'risk' }, { path: 'review' }],
          },
          { path: '/backtest', element: lazyPage('backtest') },
          { path: '/screener', element: lazyPage('screener') },
          {
            // Its two tabs are children, so the page stays mounted between them.
            path: '/picks',
            element: lazyPage('picks'),
            children: [{ index: true }, { path: 'new' }],
          },
          // Claude's Picks was a tab of the Screener before it had its own page.
          { path: '/screener/picks', element: <MovedTo to="/picks" /> },
          {
            path: '/screener/refresh',
            element: lazyPage('refresh'),
          },
          {
            // Its tabs are children, so the page stays mounted between them.
            path: '/settings',
            element: lazyPage('settings'),
            children: [{ index: true }, { path: 'billing' }, { path: 'account' }],
          },
          { path: '*', element: <NotFoundPage /> },
        ],
      },
    ],
  },
]
