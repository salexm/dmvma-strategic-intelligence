import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'
import { CitedText, Relevance, ResearchBadge, withSourceNumbers } from '../components/bits'
import { RatingBar } from '../components/charts'
import { SourceLink } from '../components/ui'
import { formatDate, formatNumber, formatPercent, formatUsd, webLink } from './format'
import { AI_CHECK, entries, RESEARCH, TIER } from './labels'

describe('unknown values', () => {
  it('are never shown as zero', () => {
    expect([formatNumber(null), formatPercent(null), formatDate(null)]).toEqual(
      Array(3).fill('Not known'),
    )
    expect(formatNumber(0)).toBe('0')
    render(<RatingBar label="Audience" value={null} />)
    expect(screen.getByText('Not known')).toBeInTheDocument()
    expect(screen.queryByText(/of 3/)).toBeNull()
  })

  it('small costs are not rounded away', () => {
    expect(formatUsd(0.0007)).toBe('under $0.01')
    expect(formatUsd(0)).toBe('$0.00')
  })
})

it('keeps a calendar day the same in every time zone', () => {
  expect(formatDate('2026-01-31')).toBe('Jan 31, 2026')
})

describe('three situations that must not be confused', () => {
  it('have different names and explanations', () => {
    const texts = [
      RESEARCH.not_researched,
      RESEARCH.awaiting_review,
      TIER.low_relevance,
      TIER.unclassified,
    ]
    expect(new Set(texts.map((t) => t.label)).size).toBe(4)
    expect(new Set(texts.map((t) => t.meaning)).size).toBe(4)
    const all = [...entries(RESEARCH), ...entries(TIER)].map(([, t]) => t.label)
    expect(new Set(all).size).toBe(all.length)
  })

  it('research is a badge with an icon, relevance is plain text', () => {
    const { container } = render(<ResearchBadge status="not_researched" />)
    expect(container.querySelector('svg')).not.toBeNull()
    render(<Relevance tier={null} rank={null} />)
    expect(screen.getByText('Not rated')).toBeInTheDocument()
    expect(screen.queryByText('Low relevance')).toBeNull()
  })
})

it('never calls an automated check "verified"', () => {
  for (const text of Object.values(AI_CHECK)) {
    expect(text).toMatch(/^AI check/)
    expect(text).not.toMatch(/verified/i)
  }
})

describe('links from stored text', () => {
  it.each(['javascript:alert(1)', 'data:text/html,x', 'file:///c:/x', 'not a link', '', null])(
    'refuses %s',
    (url) => {
      expect(webLink(url)).toBeNull()
      render(<SourceLink url={url} />)
      expect(screen.queryByRole('link')).toBeNull()
    },
  )

  it('opens web pages without passing anything on', () => {
    render(<SourceLink url="https://www.example.org/a" />)
    const link = screen.getByRole('link')
    expect(link).toHaveAttribute('rel', 'noopener noreferrer nofollow')
    expect(link).toHaveTextContent('example.org')
  })
})

describe('citations', () => {
  it('become numbered links to the source list; unusable ones disappear', () => {
    render(
      <MemoryRouter>
        <CitedText text="Seen twice [#40] and [#7], not [#99]. <b>x</b>" order={[7, 40]} />
      </MemoryRouter>,
    )
    expect(screen.getByRole('link', { name: 'Source 2' })).toHaveAttribute('href', '#source-40')
    expect(screen.getByRole('link', { name: 'Source 1' })).toHaveAttribute('href', '#source-7')
    expect(screen.queryByText(/99/)).toBeNull()
    expect(screen.getByText(/<b>x<\/b>/)).toBeInTheDocument() // markup stays text
  })

  it('stored limits name sources by their number on the page', () => {
    expect(withSourceNumbers('Offer only. (#7, #40)', [7, 40])).toBe('Offer only. (sources 1, 2)')
    expect(withSourceNumbers('Offer only. (#40, #99)', [7, 40])).toBe('Offer only. (source 2)')
    expect(withSourceNumbers('Offer only. (#99)', [7])).toBe('Offer only.')
    expect(withSourceNumbers('In 3 of 4 (75%)', [3])).toBe('In 3 of 4 (75%)')
  })
})
