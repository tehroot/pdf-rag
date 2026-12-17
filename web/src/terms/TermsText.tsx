import { TERMS_VERSION } from './terms'

// The text of the search terms, version TERMS_VERSION (plan search-terms-v1 §2, reviewed by the
// user 2026-12-17). A change of meaning needs a new version (terms.ts and the API's TERMS_VERSIONS).
// No counts that change (pages, documents): tests/terms.test.tsx allows only the version id and the
// firewall's 3 hours.

/** The short text on the gate panel. */
export function TermsSummary() {
  return (
    <p>
      All searches are logged. The log keeps the search text, the time, the settings, the results, and a coded
      key of your network (or of your account, if you sign in). We keep the log to improve and develop this
      service. Do not expect privacy for what you search for. Do not search for anything that you must keep
      private.
    </p>
  )
}

/** The full text (route /terms). */
export function TermsFull() {
  return (
    <>
      <p>Version {TERMS_VERSION}</p>
      <ol>
        <li>
          <strong>All searches are logged.</strong> For each search we keep: the search text; the time; the
          search settings (mode, number of results); the results that we returned; the numeric form of the
          search text that the search engine makes from it; whether you were signed in; and a coded key of the
          caller.
        </li>
        <li>
          <strong>The caller key.</strong> If you are not signed in, the key is a one-way code made from your
          network address (the IPv4 address, or the first half of an IPv6 address) and the date. The key
          changes each day. Your searches from one network on one day have the same key. If you are signed in,
          the key is a one-way code of your account.
        </li>
        <li>
          <strong>IP addresses.</strong> The search log does not keep your IP address. The services that carry
          the request see it, and the site&apos;s firewall keeps a sample of recent requests, with addresses,
          for up to 3 hours.
        </li>
        <li>
          <strong>Use.</strong> We keep and use the log to improve and develop this service: for example to
          measure and tune search quality, to test changes, to develop new features, and to train and evaluate
          search models. People who develop this service can read the log.
        </li>
        <li>
          <strong>Retention.</strong> We keep all searches, with or without sign-in, with no fixed deletion
          date.
        </li>
        <li>
          <strong>No expectation of privacy.</strong> Do not expect privacy for what you search for. Do not
          search for personal, confidential, or classified information, or for anything that you must keep
          private.
        </li>
        <li>
          <strong>Your acceptance is recorded.</strong> Each search record keeps the version of these terms
          that you accepted. If you are signed in, we also record your acceptance once with your account, so
          it covers your searches from any browser.
        </li>
        <li>
          <strong>Changes.</strong> A new version of these terms has a new version number. You must accept
          each new version before your next search.
        </li>
      </ol>
      <p>By selecting Accept, you agree to these terms for your searches on this site.</p>
    </>
  )
}
