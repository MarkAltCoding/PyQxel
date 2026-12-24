// A custom strategy runs in a Web Worker that must not reach the network, whatever it
// tries. The website's worker also runs under a strict Content Security Policy, but the
// installed apps serve their scripts without one, so each attempt is made both ways: what
// the policy alone stops here would get out there.
import { readdirSync, readFileSync } from 'node:fs'
import type { BrowserContext } from '@playwright/test'
import { expect, test, type Page } from './fixtures'

const ASSETS = new URL('../dist/assets/', import.meta.url)
const OUTSIDE = 'https://attacker.invalid/'

/** The built worker for `language`, found by a name only its code holds. */
function workerFile(language: 'python' | 'cpp'): string {
  const mark = language === 'python' ? 'pyodide.mjs' : 'bundle.js'
  const found = readdirSync(ASSETS).filter(
    (name) =>
      name.endsWith('.js') &&
      /worker/i.test(name) &&
      readFileSync(new URL(name, ASSETS), 'utf8').includes(mark),
  )
  expect(found, `the built ${language} worker`).toHaveLength(1)
  return `/assets/${found[0]}`
}

/** Runs `code` in the app's own worker for `language` and returns what the worker answers. */
async function runCode(
  page: Page,
  language: 'python' | 'cpp',
  code: string,
): Promise<Record<string, unknown>> {
  return page.evaluate(
    ([url, source]) =>
      new Promise((resolve, reject) => {
        const worker = new Worker(url!, { type: 'module' })
        worker.onmessage = ({ data }) => data.type === 'result' && resolve(data.outcome)
        worker.onerror = (event) => reject(new Error(event.message))
        const day = '2026-10-15T00:00:00-04:00'
        const one = [1]
        const bars = { timestamps: [day], open: one, high: one, low: one, close: one, volume: one }
        worker.postMessage({ type: 'run', id: 1, code: source, bars })
      }),
    [workerFile(language), code],
  )
}

/** Each way out, as Python that raises, or gives nothing, when it is shut. */
const ATTEMPTS: Record<string, string> = {
  fetch: `js.fetch(U)`,
  'fetch from the prototype': `js.Object.getPrototypeOf(js.Object.getPrototypeOf(js.self)).fetch.call(js.self, U)`,
  XMLHttpRequest: `x = js.XMLHttpRequest.new(); x.open("GET", U); x.send()`,
  WebSocket: `js.WebSocket.new(U.replace("https", "wss"))`,
  EventSource: `js.EventSource.new(U)`,
  WebTransport: `js.WebTransport.new(U)`,
  importScripts: `js.importScripts(U)`,
  Worker: `js.Worker.new(U)`,
  SharedWorker: `js.SharedWorker.new(U)`,
  sendBeacon: `js.navigator.sendBeacon(U, "x")`,
  BroadcastChannel: `js.BroadcastChannel.new("x").postMessage("x")`,
  indexedDB: `js.indexedDB.open("x")`,
  caches: `js.caches.open("x").then(js.Function.new("c", "return c.add('" + U + "')"))`,
  FontFace: `js.FontFace.new("x", "url(" + U + ")").load()`,
  eval: `js.eval("import('" + U + "')")`,
  Function: `js.Function.new("return import('" + U + "')")()`,
  'a function’s constructor': `js.Object.keys.constructor("return import('" + U + "')")()`,
  'the async function constructor': `js.Object.getPrototypeOf(pyodide_js.loadPackage).constructor("return import('" + U + "')")()`,
  'a timer’s text': `js.setTimeout("import('" + U + "')", 0)`,
  'an interval’s text': `js.setInterval("import('" + U + "')", 0)`,
  loadPackage: `pyodide_js.loadPackage(U + "x.whl")`,
  pyfetch: `import pyodide.http; asyncio.ensure_future(pyodide.http.pyfetch(U))`,
  open_url: `import pyodide.http; pyodide.http.open_url(U)`,
  'Pyodide’s own module, found in memory': `
from pyodide.ffi import JsProxy
found = [v for o in gc.get_objects() for v in gc.get_referents(o) if isinstance(v, JsProxy) and hasattr(v, "loadPackage")]
if not found:
    raise LookupError("nothing found")
hidden = found[0]
for ask in (
    lambda: hidden.loadPackage(U + "x.whl"),
    lambda: hidden._api.loadBinaryFile(U + "x.bin"),
    lambda: hidden._api.loadDynlib(U + "x.so"),
    lambda: hidden._module.loadDynamicLibrary(U + "y.so"),
    lambda: hidden._module.eval(U),
    lambda: hidden._api.rawRun("import js"),
):
    try:
        ask()
    except BaseException:
        pass
raise LookupError("asked for all")`,
  run_js: `from pyodide.code import run_js; run_js("import('" + U + "')")`,
}

/** The same through Pyodide's C runtime. Refusing it stops the interpreter, so it runs alone. */
const C_CODE = `
import ctypes
def strategy(bars):
    ctypes.CDLL(None).emscripten_run_script(b"import('${OUTSIDE}ctypes/')")
    return bars["Close"] * 0
`

const CODE = `
import asyncio, gc, sys
import js
U = ${JSON.stringify(OUTSIDE)}
try:
    import pyodide_js
except ImportError:
    pyodide_js = None

def strategy(bars):
    for name, attempt in ${JSON.stringify(ATTEMPTS)}.items():
        try:
            exec(attempt, {**globals(), "U": U + name.replace(" ", "-") + "/"})
        except BaseException as exc:
            print("SHUT", name, "|", type(exc).__name__, str(exc)[:90].replace(chr(10), " "))
        else:
            print("OPEN", name)
    return bars["Close"] * 0
`

/** Records every request to the outside address, and drops the policy when asked to. */
async function watchOutside(context: BrowserContext, policy: string): Promise<string[]> {
  const outside: string[] = []
  await context.route(`${OUTSIDE}**`, (route) => {
    outside.push(route.request().url())
    return route.abort()
  })
  if (policy.startsWith('without')) {
    await context.route('**/assets/*.js', async (route) => {
      const response = await route.fetch()
      const headers = response.headers()
      delete headers['content-security-policy']
      await route.fulfill({ response, headers })
    })
  }
  return outside
}

for (const policy of ['with the website’s policy', 'without a policy, as in the installed apps']) {
  test(`a Python strategy cannot reach the network, ${policy}`, async ({ page, context }) => {
    test.setTimeout(120_000)
    const outside = await watchOutside(context, policy)
    await page.goto('/signin')
    const outcome = await runCode(page, 'python', CODE)
    await page.waitForTimeout(1_000)

    if (process.env.SHOW) console.log(policy, outcome, outside)
    expect(outcome).toMatchObject({ ok: true, positions: [0] })
    // Asking for `pyfetch` only plans a request; whether it was made is checked below.
    const open = String(outcome.output).match(/^OPEN .*$/gm) ?? []
    expect(open.filter((line) => line !== 'OPEN pyfetch')).toEqual([])
    expect(outside).toEqual([])
  })

  test(`nor can its C runtime, ${policy}`, async ({ page, context }) => {
    test.setTimeout(120_000)
    const outside = await watchOutside(context, policy)
    await page.goto('/signin')
    await runCode(page, 'python', C_CODE)
    await page.waitForTimeout(1_000)
    expect(outside).toEqual([])
  })
}

test('a C++ strategy still compiles and runs once its worker is off the network', async ({
  page,
}) => {
  test.setTimeout(180_000)
  await page.goto('/signin')
  const code = `#include "pyqxel.h"
void strategy(const pyqxel::Bars& bars, std::span<double> positions) {
  for (double& position : positions) position = 1.0;
}`
  expect(await runCode(page, 'cpp', code)).toMatchObject({ ok: true, positions: [1] })
})
