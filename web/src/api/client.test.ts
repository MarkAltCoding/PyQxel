import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  api,
  ApiError,
  buildUrl,
  CAPTIVE_MESSAGE,
  configureClient,
  NetworkError,
  OFFLINE_MESSAGE,
} from './client'

const json = (status: number, body: unknown, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  })

afterEach(() => {
  vi.restoreAllMocks()
  configureClient(null)
})

describe('api client', () => {
  it('sends the API key and JSON body', async () => {
    const fetch = vi.spyOn(globalThis, 'fetch').mockResolvedValue(json(200, { ok: true }))
    configureClient('pq_secret')

    await api('/api/v1/screener', { method: 'POST', body: { limit: 5 } })

    const [url, init] = fetch.mock.calls[0]!
    expect(url).toBe('/api/v1/screener')
    expect((init!.headers as Record<string, string>).Authorization).toBe('Bearer pq_secret')
    expect(init?.body).toBe('{"limit":5}')
  })

  it('turns FastAPI errors into ApiError with the detail and Retry-After', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      json(429, { detail: 'Hourly AI limit reached.' }, { 'Retry-After': '3600' }),
    )

    const error = await api('/api/v1/x').catch((caught: unknown) => caught)

    expect(error).toBeInstanceOf(ApiError)
    expect(error).toMatchObject({
      status: 429,
      message: 'Hourly AI limit reached.',
      retryAfter: 3600,
    })
  })

  it('summarizes validation errors without the body prefix', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      json(422, { detail: [{ loc: ['body', 'holdings', 0, 'shares'], msg: 'must be > 0' }] }),
    )

    await expect(api('/api/v1/x')).rejects.toThrow('holdings.0.shares: must be > 0')
  })

  it('signs out when the server rejects the key', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(json(401, { detail: 'Invalid API key.' }))
    const signOut = vi.fn()
    configureClient('pq_revoked', signOut)

    await expect(api('/api/v1/me')).rejects.toThrow('Invalid API key.')
    expect(signOut).toHaveBeenCalledOnce()
  })

  it('leaves out empty query parameters', () => {
    expect(buildUrl('/a', { q: 'msft', sector: '', limit: 8, x: null })).toBe('/a?q=msft&limit=8')
  })

  it('says the connection dropped when the request never reached PyQxel', async () => {
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new TypeError('Failed to fetch'))

    await expect(api('/api/v1/screener')).rejects.toEqual(new NetworkError(OFFLINE_MESSAGE))
  })

  it('lets a canceled request stay canceled', async () => {
    const controller = new AbortController()
    controller.abort()
    vi.spyOn(globalThis, 'fetch').mockRejectedValue(new DOMException('Aborted', 'AbortError'))

    await expect(api('/api/v1/screener', { signal: controller.signal })).rejects.toHaveProperty(
      'name',
      'AbortError',
    )
  })

  it('names a Wi-Fi sign-in page that answers in PyQxel’s place', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('<html>Hotel Wi-Fi</html>', {
        status: 200,
        headers: { 'Content-Type': 'text/html' },
      }),
    )

    await expect(api('/api/v1/screener')).rejects.toEqual(new NetworkError(CAPTIVE_MESSAGE))
  })

  it('takes an empty answer labeled as a web page for PyQxel’s own success', async () => {
    // Google's front end labels a 204 that states no type text/html.
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response(null, { status: 204, headers: { 'Content-Type': 'text/html' } }),
    )

    await expect(api('/api/v1/me/api-keys/1', { method: 'DELETE' })).resolves.toBeUndefined()
  })

  it('says the server is not answering when an error page stands in front of it', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(
      new Response('<html>502</html>', { status: 502, headers: { 'Content-Type': 'text/html' } }),
    )

    const failure = await api('/api/v1/screener').catch((error: unknown) => error)
    expect(failure).toBeInstanceOf(ApiError)
    expect((failure as ApiError).message).toMatch(/not answering right now \(error 502\)/)
  })
})
