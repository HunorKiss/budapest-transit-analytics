import { describe, expect, it } from 'vitest'
import { render, screen } from '@testing-library/react'
import { DelayValue } from './DelayValue'

describe('DelayValue', () => {
  it('keeps missing delay distinct from zero', () => {
    const { rerender } = render(<DelayValue seconds={null} />)
    expect(screen.getByLabelText('Delay unavailable').textContent).toBe('—')
    rerender(<DelayValue seconds={0} />)
    expect(
      screen.getByLabelText('0.0 minutes observed delay').textContent,
    ).toBe('0.0 min')
  })
})
