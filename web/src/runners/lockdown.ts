// Takes a strategy worker off the network once its runtime has loaded, so the user's
// code cannot send data anywhere or fetch more code. On the website the worker's
// Content-Security-Policy (app/web.py) shuts the same doors again; the installed apps serve
// their scripts without one, so nothing here may rely on it.

/** Globals that reach the network, other pages, or storage kept after the run, or that load
 * code. */
const REMOVED = [
  'fetch',
  'fetchLater',
  'XMLHttpRequest',
  'WebSocket',
  'WebSocketStream',
  'EventSource',
  'WebTransport',
  'importScripts',
  'Worker',
  'SharedWorker',
  'BroadcastChannel',
  'FontFace',
  'fonts',
  'Notification',
  'PushManager',
  'caches',
  'CacheStorage',
  'Cache',
  'indexedDB',
  'IDBFactory',
  'cookieStore',
]

/** What a worker's `navigator` offers that does the same. */
const REMOVED_FROM_NAVIGATOR = ['sendBeacon', 'serviceWorker', 'storage']

/** Removes `name` from `scope` and every prototype it inherits it from, then keeps it from
 * being put back. */
function remove(scope: object, name: string, replacement?: unknown): void {
  for (let target: object | null = scope; target; target = Object.getPrototypeOf(target)) {
    if (Object.prototype.hasOwnProperty.call(target, name)) Reflect.deleteProperty(target, name)
  }
  Object.defineProperty(scope, name, {
    value: replacement,
    writable: false,
    configurable: false,
  })
}

/** Shuts every way to run text as JavaScript, since that text could `import()` a module from
 * anywhere, which no global stands for and so nothing can remove: `eval`, the constructor of
 * each kind of function (reached from any function, not only by name), and timers given text
 * in place of a function. */
function cutTextAsCode(scope: object): void {
  const refuse = () => {
    throw new TypeError('Strategies cannot run text as JavaScript.')
  }
  remove(scope, 'eval')
  const kinds = [function () {}, async function () {}, function* () {}, async function* () {}].map(
    (example) => Object.getPrototypeOf(example) as object,
  )
  for (const prototype of kinds) {
    // `x instanceof Function` keeps working, since it looks only at the prototype.
    const constructor = function () {
      refuse()
    }
    Object.defineProperty(constructor, 'prototype', { value: prototype, writable: false })
    Object.defineProperty(prototype, 'constructor', {
      value: constructor,
      writable: false,
      configurable: false,
    })
  }
  if ('Function' in scope) remove(scope, 'Function', kinds[0]!.constructor)
  for (const name of ['setTimeout', 'setInterval']) {
    const timer = Reflect.get(scope, name) as ((...args: unknown[]) => unknown) | undefined
    if (typeof timer !== 'function') continue
    remove(scope, name, (action: unknown, ...rest: unknown[]) =>
      typeof action === 'function' ? timer.call(scope, action, ...rest) : refuse(),
    )
  }
}

/** Removes every way out of a worker, from its scope and the prototypes it inherits them
 * from. It changes the kinds of functions themselves, so it is for a worker's own scope and
 * cannot be undone. */
export function cutNetwork(scope: object = globalThis): void {
  for (const name of REMOVED) remove(scope, name)
  const navigator = Reflect.get(scope, 'navigator') as object | undefined
  if (navigator) for (const name of REMOVED_FROM_NAVIGATOR) remove(navigator, name)
  cutTextAsCode(scope)
}
