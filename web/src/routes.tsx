import { NativeSignInLinks } from './auth/NativeSignInLinks'
import { RequireKey } from './components/RequireKey'
import { Layout } from './components/Layout'
import { MovedTo } from './components/MovedTo'
import { PageTitle } from './components/PageTitle'
import { PublicLayout } from './components/PublicLayout'
import { RouteError } from './components/RouteError'
import { HomePage } from './pages/HomePage'
import { NotFoundPage } from './pages/NotFoundPage'
import { PrivacyPage } from './pages/PrivacyPage'
import { RefundPage } from './pages/RefundPage'
import { TermsPage } from './pages/TermsPage'
import { RecoverPage } from './pages/RecoverPage'
import { SetPasswordPage } from './pages/SetPasswordPage'
import { SignInPage } from './pages/SignInPage'

/** A page loaded only when it is first opened, so the app's first load carries the page
 * it shows and not every other: each is its own chunk. */
function page<M extends Record<string, unknown>>(load: () => Promise<M>, name: keyof M) {
  return async () => ({ Component: (await load())[name] as React.ComponentType })
}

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
          <RequireKey>
            <Layout />
          </RequireKey>
        ),
        children: [
          { path: '/', element: <HomePage /> },
          {
            // Its tabs are children, so the page stays mounted between them.
            path: '/stocks/:symbol',
            lazy: page(() => import('./pages/StockPage'), 'StockPage'),
            children: [{ index: true }, { path: 'risk' }, { path: 'news' }, { path: 'report' }],
          },
          { path: '/markets', lazy: page(() => import('./pages/MarketsPage'), 'MarketsPage') },
          {
            // Its tabs are children, so the page stays mounted between them.
            path: '/portfolio',
            lazy: page(() => import('./pages/PortfolioPage'), 'PortfolioPage'),
            children: [{ index: true }, { path: 'risk' }, { path: 'review' }],
          },
          { path: '/backtest', lazy: page(() => import('./pages/BacktestPage'), 'BacktestPage') },
          { path: '/screener', lazy: page(() => import('./pages/ScreenerPage'), 'ScreenerPage') },
          {
            // Its two tabs are children, so the page stays mounted between them.
            path: '/picks',
            lazy: page(() => import('./pages/PicksPage'), 'PicksPage'),
            children: [{ index: true }, { path: 'new' }],
          },
          // Claude's Picks was a tab of the Screener before it had its own page.
          { path: '/screener/picks', element: <MovedTo to="/picks" /> },
          {
            path: '/screener/refresh',
            lazy: page(() => import('./pages/RefreshSchedulePage'), 'RefreshSchedulePage'),
          },
          {
            // Its tabs are children, so the page stays mounted between them.
            path: '/settings',
            lazy: page(() => import('./pages/SettingsPage'), 'SettingsPage'),
            children: [{ index: true }, { path: 'billing' }, { path: 'account' }],
          },
          { path: '*', element: <NotFoundPage /> },
        ],
      },
    ],
  },
]
