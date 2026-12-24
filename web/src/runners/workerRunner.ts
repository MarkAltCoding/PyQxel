// Runs custom strategies in a Web Worker, one at a time. The worker is created on the
// first run (or `warm()`), so its runtime is only downloaded when someone uses it. A run
// that takes too long, or is canceled, terminates the worker; the next run starts a
// fresh one, since a stuck interpreter cannot be interrupted any other way.
import type { CodeLanguage, OHLCVBar } from '../api/types'
import {
  barColumns,
  type BarColumns,
  type RunError,
  type RunOptions,
  type RunResult,
  RUNTIME_NAMES,
  type StrategyRunner,
  type UniverseColumns,
  type UniverseRunResult,
} from './types'

export type WorkerRequest =
  | { type: 'warm' }
  /** `bars` is one symbol's, or several symbols' as `UniverseColumns`. */
  | { type: 'run'; id: number; code: string; bars: BarColumns | UniverseColumns }

type Failure = { ok: false; error: RunError; output: string }

/** What a run on one symbol's bars comes to. */
export type PositionsOutcome = { ok: true; positions: number[]; output: string } | Failure

/** What a run across several symbols comes to: one row of weights per date. */
export type WeightsOutcome = { ok: true; weights: number[][]; output: string } | Failure

export type WorkerOutcome = PositionsOutcome | WeightsOutcome

export type WorkerResponse =
  /** The runtime is loaded and the user's code is starting; the run timeout starts now. */
  { type: 'started'; id: number } | { type: 'result'; id: number; outcome: WorkerOutcome }

export interface RunnerTimeouts {
  /** How long the user's code may run. */
  runMs: number
  /** How long the runtime may take to download and start, which is slow on phones. */
  loadMs: number
}

export const DEFAULT_TIMEOUTS: RunnerTimeouts = { runMs: 30_000, loadMs: 180_000 }

/** Most characters of printed output, or of a traceback, taken from a worker. */
const MAX_TEXT = 100_000
const ERROR_KINDS: RunError['kind'][] = [
  'syntax',
  'compile',
  'runtime',
  'result',
  'timeout',
  'cancelled',
  'load',
]

const isNumbers = (value: unknown): value is number[] =>
  Array.isArray(value) && value.every((item) => Number.isFinite(item))
const text = (value: unknown): string => (typeof value === 'string' ? value.slice(0, MAX_TEXT) : '')

/** What a worker answered, rebuilt from the parts that are what they should be. The user's
 * code runs in the worker and can send any message itself, so nothing in one is taken on
 * trust: the page draws these numbers and shows this text. */
function checked(outcome: unknown): WorkerOutcome {
  const given = (outcome ?? {}) as Record<string, unknown>
  const output = text(given.output)
  if (given.ok === true && isNumbers(given.positions)) {
    return { ok: true, positions: given.positions, output }
  }
  if (given.ok === true && Array.isArray(given.weights) && given.weights.every(isNumbers)) {
    return { ok: true, weights: given.weights, output }
  }
  if (given.ok === false && typeof given.error === 'object' && given.error !== null) {
    const error = given.error as Record<string, unknown>
    return {
      ok: false,
      error: {
        kind: ERROR_KINDS.find((kind) => kind === error.kind) ?? 'runtime',
        message: text(error.message),
        line: Number.isInteger(error.line) ? (error.line as number) : null,
        traceback: text(error.traceback),
      },
      output,
    }
  }
  return failure('result', 'The runner did not return a finite number for each bar.')
}

const failure = (kind: RunError['kind'], message: string): Failure => ({
  ok: false,
  error: { kind, message, line: null, traceback: '' },
  output: '',
})

export class WorkerRunner implements StrategyRunner {
  readonly language: CodeLanguage
  private readonly create: () => Worker
  private readonly timeouts: RunnerTimeouts
  private worker: Worker | null = null
  private queue: Promise<unknown> = Promise.resolve()
  private nextId = 0

  constructor(language: CodeLanguage, create: () => Worker, timeouts = DEFAULT_TIMEOUTS) {
    this.language = language
    this.create = create
    this.timeouts = timeouts
  }

  warm(): void {
    this.ensure().postMessage({ type: 'warm' } satisfies WorkerRequest)
  }

  run(code: string, bars: OHLCVBar[], options: RunOptions = {}): Promise<RunResult> {
    const columns = barColumns(bars)
    return this.enqueue(code, columns, options, (outcome): RunResult => {
      if (!('positions' in outcome)) {
        return failure('result', 'The runner returned weights for a single symbol.')
      }
      if (outcome.positions.length !== columns.timestamps.length) {
        return failure(
          'result',
          `The runner returned ${outcome.positions.length} positions for ` +
            `${columns.timestamps.length} bars.`,
        )
      }
      return { ...outcome, timestamps: columns.timestamps }
    })
  }

  runUniverse(
    code: string,
    universe: UniverseColumns,
    options: RunOptions = {},
  ): Promise<UniverseRunResult> {
    return this.enqueue(code, universe, options, (outcome): UniverseRunResult => {
      const size = universe.symbols.length
      if (
        !('weights' in outcome) ||
        outcome.weights.length !== universe.dates.length ||
        outcome.weights.some((row) => row.length !== size)
      ) {
        return failure(
          'result',
          `The runner did not return ${size} weights for each of ${universe.dates.length} bars.`,
        )
      }
      return { ...outcome, dates: universe.dates }
    })
  }

  private enqueue<T>(
    code: string,
    bars: BarColumns | UniverseColumns,
    options: RunOptions,
    accept: (outcome: Exclude<WorkerOutcome, Failure>) => T,
  ): Promise<T | Failure> {
    const job = this.queue.then(() => this.execute(code, bars, options, accept))
    this.queue = job
    return job
  }

  dispose(): void {
    this.worker?.terminate()
    this.worker = null
  }

  private ensure(): Worker {
    this.worker ??= this.create()
    return this.worker
  }

  private execute<T>(
    code: string,
    bars: BarColumns | UniverseColumns,
    options: RunOptions,
    accept: (outcome: Exclude<WorkerOutcome, Failure>) => T,
  ): Promise<T | Failure> {
    const { signal, onStart } = options
    if (signal?.aborted) return Promise.resolve(failure('cancelled', 'The run was canceled.'))
    const worker = this.ensure()
    const id = ++this.nextId
    const seconds = (ms: number) => Math.round(ms / 1000)

    return new Promise<T | Failure>((resolve) => {
      const finish = (result: T | Failure) => {
        clearTimeout(timer)
        worker.removeEventListener('message', onMessage)
        worker.removeEventListener('error', onError)
        signal?.removeEventListener('abort', onAbort)
        resolve(result)
      }
      const stop = (kind: RunError['kind'], message: string) => {
        if (this.worker === worker) this.dispose()
        else worker.terminate()
        finish(failure(kind, message))
      }
      const onMessage = (event: MessageEvent<WorkerResponse>) => {
        const message = event.data
        if (message.id !== id) return
        if (message.type === 'started') {
          clearTimeout(timer)
          onStart?.()
          timer = setTimeout(
            () =>
              stop(
                'timeout',
                `The strategy ran for more than ${seconds(this.timeouts.runMs)} seconds, so it ` +
                  'was stopped. Look for a loop that never ends, or vectorize a slow one.',
              ),
            this.timeouts.runMs,
          )
          return
        }
        const outcome = checked(message.outcome)
        finish(outcome.ok ? accept(outcome) : outcome)
      }
      const onError = (event: ErrorEvent) =>
        stop('load', event.message || `${RUNTIME_NAMES[this.language]} failed to start.`)
      const onAbort = () => stop('cancelled', 'The run was canceled.')

      let timer = setTimeout(
        () =>
          stop(
            'load',
            `${RUNTIME_NAMES[this.language]} did not load within ` +
              `${seconds(this.timeouts.loadMs)} seconds. Check the connection and try again.`,
          ),
        this.timeouts.loadMs,
      )
      worker.addEventListener('message', onMessage)
      worker.addEventListener('error', onError)
      signal?.addEventListener('abort', onAbort)
      worker.postMessage({ type: 'run', id, code, bars } satisfies WorkerRequest)
    })
  }
}
