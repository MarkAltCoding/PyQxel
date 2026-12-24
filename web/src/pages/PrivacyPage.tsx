import type { ReactNode } from 'react'
import { ContactLink, LegalFooter } from '../components/LegalSection'

const UPDATED = 'December 9, 2026'

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="stack" style={{ gap: 8 }}>
      <h2>{title}</h2>
      {children}
    </section>
  )
}

/** What PyQxel keeps about the people who use it, and why. Public, so it can be read
 * before signing in, as Google's sign-in requires. */
export function PrivacyPage() {
  return (
    <>
      <article className="card privacy stack" style={{ gap: 20 }}>
        <header>
          <h1>Privacy Policy</h1>
          <p className="subtitle">Last updated {UPDATED}</p>
        </header>
        <p>
          PyQxel is a personal research project run by Mark Altreuter. This page explains what it
          keeps about you when you use it, why, and who else sees it. It keeps only what it needs to
          run your account, and it never sells data, shows ads, or uses analytics or tracking.
        </p>

        <Section title="When You Sign In">
          <p>
            Signing in with GitHub, Google, or Apple (where offered) gives PyQxel two things: that
            provider’s permanent ID for your account, and your verified email address. They identify
            your PyQxel account, so the same person signing in with either provider reaches the same
            account. PyQxel asks for nothing else, not even your name or profile picture, and does
            not keep the access token the provider issues, which it uses once and discards. PyQxel
            does not log who signs in.
          </p>
          <p>
            Signing in with an email and password (where offered) keeps your email address and a
            one-way Argon2id hash of your password, never the password itself. Your email address is
            proven before it is used: PyQxel emails you a link, and only when you open it and choose
            a password is your account made, or the password added to the account already using that
            address. PyQxel keeps a hash of the link’s code until it is used, replaced, or an hour
            has passed. The emails come from PyQxel’s Gmail account, pyqxel.app@gmail.com, so Google
            handles them. PyQxel also emails you when two-factor sign-in is turned on or off, a
            recovery code signs in, or you ask to turn it off by email (and when that finishes),
            when a GitHub or Google account is first used to sign in to your account, and on an
            evening when automatic checks you turned on flag something in your picks. It sends no
            other email and no newsletters.
          </p>
          <p>
            If you turn on two-factor sign-in, PyQxel keeps the secret your authenticator app shares
            with it, encrypted, until you turn it off; one-way hashes of your unused recovery codes;
            and, to stop guessing, the times of wrong codes tried on your account for a day. A
            sign-in waiting for its code is kept, as a hash, for up to ten minutes, and a request to
            turn two-factor sign-in off by email, as hashes of its links, for up to eight days.
          </p>
          <p>
            Signing in gives your browser a PyQxel API key that works for 30 days, and PyQxel stores
            only a one-way hash of it. A cookie holds the sign-in in progress for up to ten minutes
            and is then deleted; PyQxel sets no other cookies. The PyQxel app signs in through your
            device’s browser, which hands the app a one-time code; PyQxel keeps a hash of that code
            for up to five minutes, until the app trades it for its key.
          </p>
          <p>
            To slow down abuse, sign-in attempts and emailed links are counted by IP address and by
            email address for up to a day, then forgotten. To stay within Gmail’s daily limit,
            PyQxel also records the time and kind of each email it sends, without the address, for
            two days. Google Cloud, which hosts PyQxel, records the IP address and page of each
            request in its access logs.
          </p>
          <p>
            The PyQxel app sends its version number with each request, so PyQxel can ask an app too
            old to work to update. Settings shows the version each signed-in app last used.
          </p>
        </Section>

        <Section title="What Your Account Holds">
          <ul>
            <li>
              What you save: your portfolio holdings, backtests (with the code of custom
              strategies), simulations, AI research reports, AI reviews of your portfolio, and
              Claude’s Picks, including answers you paste from Claude outside the app, and what
              those reports found on the web when you let Claude search it. Only your account can
              see them.
            </li>
            <li>
              What you enter and choose in the app, so it is there on every device and after every
              update: the strategy code you are writing, your screens, the goals you give for a
              review or for Claude’s Picks, and choices such as your theme and which pages load
              without asking. Your keys are never among them.
            </li>
            <li>
              Counts of your recent AI requests, to apply the limits you set. Your conversations
              with the strategy coding assistant are not stored: only that an answer was written.
            </li>
            <li>
              Daily prices fetched on your own keys, kept so later pages and backtests reuse them
              instead of spending your plans’ requests again. Only your account can see them. They
              are deleted when unused for 30 days, when you delete them in Settings, or with your
              account.
            </li>
            <li>
              How many requests PyQxel sent on each of your keys, by hour for about 40 days, and
              which symbols it asked Tiingo for each month, so Settings can show how much of each
              plan is used. They are filed under a one-way hash of the key, never the key itself.
            </li>
          </ul>
          <p>
            When you paste back Claude’s write-ups of news articles, PyQxel counts, for each news
            site, how many of its articles were read and how many it refused, with nothing about you
            or which articles they were, so sites that nearly always refuse can be left out of
            everyone’s next articles.
          </p>
          <p>
            Keys you add for Anthropic, Tiingo, Financial Modeling Prep, EODHD, Alpha Vantage, or
            Finnhub stay in your browser, and PyQxel does not store them unless you turn on the
            nightly screener refresh. Each of your requests carries them over an encrypted
            connection, and the server uses them for that request only, keeps them out of its logs
            and error messages, and forgets them when it answers. Those services bill your usage to
            you. Signing out removes them from your browser, as does a sign-in that ends otherwise:
            revoked from another device, expired, or not kept once its tab is closed. The PyQxel app
            keeps them, and its sign-in, in the iPhone’s Keychain, on that device only, or on a Mac
            in a file only your account can read. On an iPhone, signing out or deleting the app
            removes them. On a Mac, sign out before deleting the app: moving it to the Trash leaves
            that file behind, in ~/Library/Application Support/com.markaltcoding.pyqxel (inside
            ~/Library/Containers/com.markaltcoding.pyqxel for the Mac App Store version), so delete
            that folder too if you already have. The app’s sign-in key expires 30 days after the app
            was last used, and you can revoke it sooner under Signed-In Devices in Settings, from
            any device.
          </p>
          <p>
            The nightly screener refresh, which is off unless you turn it on in Settings, builds
            your own stock screener while your browser is closed, so it needs your keys when you are
            not there. Turning it on stores your Finnhub key and the Tiingo, Financial Modeling
            Prep, EODHD, and Alpha Vantage keys you choose to let it use on PyQxel’s server,
            encrypted, along with the time you chose, your time zone, and how many stocks it may
            fetch prices for. The refresh never stores your Anthropic key. The keys are decrypted
            only to run your refresh, used only for your own screener, and kept out of logs. Each
            time you change a key in Settings, the stored copy is replaced. Turning the refresh off,
            or deleting your account, deletes the stored keys at once. Your screener’s results, and
            a record of each refresh (when it ran, how many stocks it found, and any error), are
            kept with your account, seen only by you, until you delete it.
          </p>
          <p>
            Scheduled Claude’s Picks, also off unless you turn them on, have Claude make picks
            weekly or monthly while your browser is closed. Turning them on stores your Anthropic
            key and your market data keys on PyQxel’s server, encrypted, along with the days and
            times you chose, your time zone, and the settings the picks are made with. The keys are
            decrypted only to make your picks, which are billed to your Anthropic key and kept with
            your other picks, and are kept out of logs. Turning scheduled picks off, or deleting
            your account, deletes the stored keys at once.
          </p>
          <p>
            A list of Claude’s Picks made in the background, which you ask for when gathering all
            the data would take longer than the app can wait, stores your Anthropic key and your
            market data keys on PyQxel’s server, encrypted, along with the list’s settings, only
            until that list is made, fails, or is canceled. Then the keys are deleted. They are
            decrypted only to make that list, and kept out of logs. The prompt for Claude outside
            the app can be built in the background the same way; it stores only your market data
            keys, never your Anthropic key, and keeps the prompt until you make another.
          </p>
          <p>
            Automatic checks on a list of Claude’s Picks, also off unless you turn them on, look at
            its prices, news, earnings dates, and SEC filings each trading evening while your
            browser is closed. They never use your Anthropic key. They use the market data keys the
            nightly refresh or scheduled picks already store, if either is on. Otherwise, and only
            if you agree when turning them on, your market data keys are stored on PyQxel’s server,
            encrypted, and decrypted only to check your picks; without them, only SEC filings are
            checked. What each check flags is kept with the list. Those stored keys are deleted once
            no list has checks on, when you turn them off, or when you delete your account. A Claude
            check, which you run yourself, works like the other AI features: it uses the keys your
            browser sends with that request, sends the list’s holdings and their news to Anthropic
            on your Anthropic key, stores no key, and keeps its advice with the list.
          </p>
          <p>
            If you pay for the nightly refresh, you pay on Stripe’s pages, and your card or bank
            details go to Stripe, never to PyQxel. PyQxel keeps your Stripe customer ID, your credit
            left, your automatic top-up choices and the saved card’s brand and last four digits (the
            card itself stays with Stripe), any subscription’s state (how often it bills, and when
            it renews or ends), and a history of your top-ups, refunds, and each refresh’s cost,
            with your account, seen only by you.
          </p>
          <p>
            Custom strategy code runs in your own browser. When you backtest it, its code and the
            positions it produced are sent to PyQxel to score and save.
          </p>
        </Section>

        <Section title="Who Else Sees It">
          <ul>
            <li>
              PyQxel runs on Google Cloud, keeps its database at Neon and its cache at Upstash, and
              sends sign-in emails through Gmail.
            </li>
            <li>
              Payments for the nightly refresh go through Stripe, which receives your email address,
              your payment details, your billing address (to work out sales tax or VAT), any tax ID
              you give, and what you pay, under Stripe’s privacy policy. PyQxel does not keep your
              address.
            </li>
            <li>
              The symbols you look up are sent to market data providers with your own keys: Tiingo,
              Financial Modeling Prep, EODHD, Alpha Vantage, and Finnhub. If you turn on the nightly
              screener refresh, it requests every listed US stock from Finnhub, and as many as you
              choose from the price-history providers you choose, on your keys. Company filings come
              from the SEC, and exchange rates from the European Central Bank.
            </li>
            <li>
              When you use an AI feature, what it needs is sent to Anthropic with your own key,
              under Anthropic’s terms: a company’s data for a research report, your holdings, their
              statistics, and the goals you enter for a portfolio review, the screener’s figures and
              the goals you enter for Claude’s Picks, and your strategy code, its last run’s output,
              and your questions for the coding assistant. When you let Claude search the web,
              Anthropic runs the searches, on queries Claude writes from that same data.
            </li>
          </ul>
          <p>
            Google Cloud keeps request logs, including your IP address and browser, for 30 days, for
            running and securing the service.
          </p>
        </Section>

        <Section title="In Your Browser">
          <p>
            Your browser keeps your API key if you choose to stay signed in, your provider keys, and
            a copy of what you enter and choose in the app, which is also saved with your account as
            described above. Signing out removes all of it from the browser; signing in again brings
            back what your account holds.
          </p>
        </Section>

        <Section title="Deleting Your Data">
          <p>
            To delete your account and everything it holds, including any keys the nightly screener
            refresh, scheduled picks, or automatic checks stored, use Delete account in Settings. It
            takes effect at once and cannot be undone. It also ends any subscription at the end of
            its period, billing the refreshes up to then, has Stripe forget any saved card, and
            refunds the credit you have left to the card that paid for it; Stripe keeps its own
            records of payments, as the law requires. To delete only the stored keys, turn off the
            nightly refresh, scheduled picks, and automatic checks. If you can no longer sign in,
            email <ContactLink /> and I will delete it for you. Removing PyQxel’s access in your
            GitHub or Google settings stops it signing you in, but does not by itself delete your
            account.
          </p>
        </Section>

        <Section title="Children and Changes">
          <p>
            PyQxel is not meant for children under 13. If this policy changes, this page will say
            so, with a new date above.
          </p>
        </Section>

        <LegalFooter />
      </article>
    </>
  )
}
