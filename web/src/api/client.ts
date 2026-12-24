// A small fetch wrapper: sends the API key and this browser's provider keys, encodes
// JSON, and turns error responses into ApiError with the server's message.

import { APP_VERSION } from '../lib/appVersion'
import { featureOf, heldBackNote, keysOff, limitsHeader } from '../lib/keyFeatures'
import { isNativeApp } from '../lib/native'
import { plansHeader } from '../lib/usage'
import {
  PROVIDER_HEADERS,
  providerKeyHeaders,
  providerKeys,
  type ProviderName,
} from '../lib/providerKeys'

/** The server's origin, empty when the server also serves the app (see `env.d.ts`). */
const API_ORIGIN = (import.meta.env.VITE_API_ORIGIN ?? '').replace(/\/+$/, '')

/** The full address of an API path, for requests and for links that leave the app. */
export function apiUrl(path: string): string {
  return API_ORIGIN + path
}

let apiKey: string | null = null
let onUnauthorized: (() => void) | null = null

/** Sets the key sent with every request, and what to do when the server rejects it. */
export function configureClient(key: string | null, unauthorized?: () => void): void {
  apiKey = key
  onUnauthorized = unauthorized ?? null
}

export class ApiError extends Error {
  readonly status: number
  readonly retryAfter: number | null

  constructor(status: number, message: string, retryAfter: number | null = null) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.retryAfter = retryAfter
  }
}

/** Thrown when the request never reached PyQxel, or what answered was not PyQxel: the
 * connection dropped or changed (Wi-Fi to cellular, a tunnel), or a hotel's or airport's
 * Wi-Fi sign-in page answered in its place. Nothing was changed on the server. */
export class NetworkError extends Error {
  constructor(message: string) {
    super(message)
    this.name = 'NetworkError'
  }
}

export const OFFLINE_MESSAGE =
  'Your connection dropped or changed before PyQxel answered. Check that you are online, then try again.'

export const CAPTIVE_MESSAGE =
  'Something other than PyQxel answered, likely a Wi-Fi sign-in page (as in a hotel or airport). Open any website to sign in to the Wi-Fi, then try again.'

type Query = Record<string, string | number | boolean | string[] | null | undefined>

export interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
  query?: Query
  body?: unknown
  signal?: AbortSignal
  /** Overrides the configured key, e.g. to check a key before keeping it. */
  key?: string
  /** Lets the request finish after the page is closed or left, as a last save does. */
  keepalive?: boolean
}

export function buildUrl(path: string, query?: Query): string {
  const params = new URLSearchParams()
  for (const [name, value] of Object.entries(query ?? {})) {
    // A list is sent as the name repeated, as FastAPI reads a list.
    if (Array.isArray(value)) for (const item of value) params.append(name, item)
    else if (value !== null && value !== undefined && value !== '') params.set(name, String(value))
  }
  const search = params.toString()
  return search ? `${path}?${search}` : path
}

/** Reads FastAPI's error body: a string `detail`, or a list of validation errors. */
export async function errorMessage(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json()
    if (body && typeof body === 'object' && 'detail' in body) {
      const detail = (body as { detail: unknown }).detail
      if (typeof detail === 'string') return detail
      if (Array.isArray(detail)) {
        return detail
          .map((item: { loc?: unknown[]; msg?: string }) => {
            const where = (item.loc ?? []).filter((part) => part !== 'body').join('.')
            return where ? `${where}: ${item.msg ?? ''}` : (item.msg ?? '')
          })
          .join('; ')
      }
    }
  } catch {
    // Not JSON; fall through to the status text.
  }
  return response.statusText || `Request failed with status ${response.status}.`
}

/** The page the app shows, by which a request's part of the app is told. */
function currentPage(): string {
  try {
    return window.location.pathname
  } catch {
    return ''
  }
}

const HELD_BACK_HEADER = 'X-PyQxel-Held-Back'

export async function send(path: string, options: RequestOptions = {}): Promise<Response> {
  const headers: Record<string, string> = { Accept: 'application/json', ...providerKeyHeaders() }
  // A part of the app may be kept from some keys, or capped in what it spends of them a
  // day, in Settings: those keys are not sent, and the server keeps the caps.
  const feature = featureOf(path, currentPage())
  const held = keysOff(feature).filter((name) => providerKeys()[name])
  for (const name of held) delete headers[PROVIDER_HEADERS[name]]
  const limits = limitsHeader(feature)
  if (feature !== null) headers['X-PyQxel-Feature'] = feature
  if (limits !== null) headers['X-PyQxel-Key-Limits'] = limits
  const plans = plansHeader(Object.keys(providerKeys()))
  if (plans !== null) headers['X-PyQxel-Key-Plans'] = plans
  // The apps say which version they are, so the server can ask one too old to update; the
  // website is always the server's own.
  if (isNativeApp()) headers['X-PyQxel-Version'] = APP_VERSION
  const key = options.key ?? apiKey
  if (key) headers.Authorization = `Bearer ${key}`
  if (options.body !== undefined) headers['Content-Type'] = 'application/json'
  let response: Response
  try {
    response = await fetch(apiUrl(buildUrl(path, options.query)), {
      method: options.method ?? 'GET',
      headers,
      body: options.body === undefined ? undefined : JSON.stringify(options.body),
      signal: options.signal,
      keepalive: options.keepalive,
    })
  } catch (failure) {
    // A request the page canceled is not a network fault; the caller expects the abort.
    if (
      options.signal?.aborted ||
      (failure instanceof DOMException && failure.name === 'AbortError')
    )
      throw failure
    throw new NetworkError(OFFLINE_MESSAGE)
  }
  // PyQxel's API never answers with a web page. A Wi-Fi sign-in page does, as a success or
  // 511; an error page in front of the server (a 502 or 503) means it is not answering. An
  // empty answer (204) is PyQxel's own, even labeled text/html: Google's front end gives
  // that type to a response that states none, as older servers' 204s did not.
  const empty = response.status === 204 || response.status === 205
  if (!empty && (response.headers.get('Content-Type') ?? '').includes('text/html')) {
    if (response.ok || response.status === 511) throw new NetworkError(CAPTIVE_MESSAGE)
    throw new ApiError(
      response.status,
      `PyQxel’s server is not answering right now (error ${response.status}). Try again in a moment.`,
    )
  }
  if (!response.ok) {
    if (response.status === 401 && options.key === undefined) onUnauthorized?.()
    const retry = Number(response.headers.get('Retry-After'))
    const limited = (response.headers.get(HELD_BACK_HEADER) ?? '')
      .split(',')
      .filter((name): name is ProviderName => name in PROVIDER_HEADERS)
    const note = heldBackNote(feature, held, limited)
    const message = await errorMessage(response)
    throw new ApiError(
      response.status,
      note ? `${message} ${note}` : message,
      Number.isFinite(retry) && retry > 0 ? retry : null,
    )
  }
  return response
}

export async function api<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const response = await send(path, options)
  if (response.status === 204 || response.status === 205) return undefined as T
  return (await response.json()) as T
}
