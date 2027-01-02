// HTTP + dial-side routing for the Relay endpoint.
//
// One advertised base derives every route the CLI needs — the same contract
// Android implements in `RelayEndpointContract.kt`:
//
//   base   wss://dash.example/api/plugins/hermes-relay/transport
//   dial   wss://dash.example/api/plugins/hermes-relay/transport/ws
//   http   https://dash.example/api/plugins/hermes-relay/transport + /<route>
//   probe  https://dash.example/api/plugins/hermes-relay/transport/health
//
// Session auth: the Dashboard plugin ingress rejects every route except
// `/health` unless `X-Hermes-Relay-Session` carries the Relay session
// token, and re-derives the upstream `Authorization: Bearer` from it. A
// directly exposed Relay authenticates the bearer form only, so HTTP calls
// send one token under both header names and each server reads the one it
// knows — no call site branches on which shape it is talking to.
//
// A terminal `/ws` or `/health` segment is stripped before routes are
// rebuilt, so all three transforms are idempotent for a stored base, a
// stored dial URL, and a stored probe URL alike.

import { isDashboardRelayIngressUrl } from './endpoint.js'

/** Header the Dashboard plugin ingress requires on every route but `/health`. */
export const RELAY_SESSION_HEADER = 'X-Hermes-Relay-Session'

/**
 * Scheme-swapped `http(s)` origin of `url` with any terminal `/ws` or
 * `/health` segment and trailing slashes removed. Returns null when the
 * input has no http(s)/ws(s) scheme — callers then fall back to the raw
 * string so a malformed URL still fails inside the network call, where the
 * error message already names the offending address.
 */
function routeBase(url: string): string | null {
  const trimmed = url.trim()
  const swapped = /^wss:\/\//i.test(trimmed)
    ? `https://${trimmed.slice(6)}`
    : /^ws:\/\//i.test(trimmed)
      ? `http://${trimmed.slice(5)}`
      : trimmed
  try {
    const parsed = new URL(swapped)
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null
    const segments = parsed.pathname.split('/').filter(Boolean)
    const terminal = segments[segments.length - 1]
    if (terminal === 'ws' || terminal === 'health') segments.pop()
    parsed.pathname = segments.length > 0 ? `/${segments.join('/')}` : ''
    parsed.search = ''
    parsed.hash = ''
    return parsed.toString().replace(/\/+$/, '')
  } catch {
    return null
  }
}

/**
 * Convert a `ws(s)://` Relay URL to the `http(s)://` base that its HTTP
 * routes hang off. Callers append `/sessions`, `/clipboard/inbox`,
 * `/voice/config`, … — for a Dashboard ingress that lands on the matching
 * `/transport/<route>` proxy; for a direct Relay it lands on the same
 * origin the socket used.
 */
export function relayHttpBase(url: string): string {
  return routeBase(url) ?? url.trim()
}

/**
 * Reachability probe URL. `/health` is the single ingress route served
 * without a session ticket, so it stays the unauthenticated probe for both
 * shapes: `<ingress base>/health` or `<direct relay>/health`.
 */
export function relayHealthUrl(url: string): string {
  return `${relayHttpBase(url)}/health`
}

/**
 * Resolve the WebSocket dial for a stored/advertised Relay URL.
 *
 * The Dashboard ingress publishes the bare `…/transport` base but only
 * registers the socket at `…/transport/ws`, so dialing the base verbatim
 * 404s. Direct Relay URLs are returned untouched: a direct listener answers
 * on `/` and `/ws` alike, and rewriting an operator-supplied path would be
 * a silent behavior change for stored sessions.
 */
export function relayWebSocketUrl(url: string): string {
  const trimmed = url.trim()
  if (!isDashboardRelayIngressUrl(trimmed)) return trimmed
  const base = routeBase(trimmed) ?? trimmed
  if (!/^https?:\/\//i.test(base)) return trimmed
  return `${base.replace(/^https:/, 'wss:').replace(/^http:/, 'ws:')}/ws`
}

/**
 * Present a Relay session token to an HTTP route. Both header names carry
 * the same token — the ingress reads `X-Hermes-Relay-Session`, a direct
 * Relay reads `Authorization: Bearer`. The ingress drops the incoming
 * `Authorization` (it is not on the forwarded-header allowlist) and derives
 * its own upstream bearer from the session header, so sending both is
 * harmless against either shape.
 */
export function relaySessionHeaders(token: string): Record<string, string> {
  return { Authorization: `Bearer ${token}`, [RELAY_SESSION_HEADER]: token }
}
