import { describe, expect, it } from 'vitest'
import { CLAUDE_ADVICE } from './claudeAdvice'

const sources: Record<string, string> = import.meta.glob('../**/*.{ts,tsx}', {
  query: '?raw',
  import: 'default',
  eager: true,
})

describe('the model advice', () => {
  it('names no version, and is written nowhere but here', () => {
    expect(Object.values(CLAUDE_ADVICE).join(' ')).not.toMatch(/\d/)
    const stray = Object.entries(sources).filter(([file, text]) => {
      if (/\.test\.|schema\.d|claudeAdvice|modelName/.test(file)) return false
      // Comments may name the versions something was measured on.
      const code = text.replace(/\/\*[\s\S]*?\*\/|\/\/.*$/gm, '')
      return /(Opus|Sonnet|Haiku) \d|(Opus|Sonnet) at \w+ effort/.test(code)
    })
    expect(Object.keys(sources).length).toBeGreaterThan(100)
    expect(stray.map(([file]) => file)).toEqual([])
  })
})
