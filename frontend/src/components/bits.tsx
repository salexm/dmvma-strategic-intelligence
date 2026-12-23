/** Small pieces that explain research terms the same way on every page. */
import {
  CircleCheck,
  CircleDashed,
  CircleSlash,
  FileSearch,
  Hourglass,
  UserSearch,
} from 'lucide-react'
import { Fragment, type ReactNode } from 'react'
import { Link } from 'react-router'
import type { Schemas } from '../api/client'
import { formatDate, plural } from '../lib/format'
import {
  CELL,
  DELIVERY,
  LEVEL,
  RESEARCH,
  TIER,
  type CellState,
  type Level,
  type ResearchStatus,
  type Tier,
  entries,
} from '../lib/labels'
import { Badge, SourceLink, type Tone } from './ui'

const RESEARCH_LOOK: Record<ResearchStatus, { tone: Tone; Icon: typeof CircleCheck }> = {
  reviewed: { tone: 'good', Icon: CircleCheck },
  awaiting_review: { tone: 'warn', Icon: Hourglass },
  pages_collected: { tone: 'accent', Icon: FileSearch },
  manual_research: { tone: 'neutral', Icon: UserSearch },
  not_researched: { tone: 'neutral', Icon: CircleDashed },
}

export function ResearchBadge({ status }: { status: ResearchStatus }) {
  const { tone, Icon } = RESEARCH_LOOK[status]
  return (
    <Badge tone={tone} title={RESEARCH[status].meaning} icon={<Icon size={14} aria-hidden />}>
      {RESEARCH[status].label}
    </Badge>
  )
}

/** Plain text, not a badge: relevance is a fit rating and must not look like a research status. */
export function Relevance({ tier, rank }: { tier: Tier | null; rank: number | null }) {
  const { label, meaning } = TIER[tier ?? 'unclassified']
  return (
    <span title={meaning} className="inline-flex items-center gap-1.5">
      {tier === null && <CircleSlash size={14} className="text-muted" aria-hidden />}
      <span className={tier === null || tier === 'low_relevance' ? 'text-muted' : 'font-medium'}>
        {label}
      </span>
      {rank !== null && <span className="text-muted text-sm">#{rank}</span>}
    </span>
  )
}

export function StatusGuide() {
  return (
    <details className="border-line mb-5 rounded-xl border bg-white px-5 py-3.5">
      <summary className="font-medium">
        “Not researched”, “not enough evidence” and “low relevance” mean different things
      </summary>
      <div className="mt-4 grid gap-6 pb-2 text-sm md:grid-cols-2">
        <div>
          <h3 className="mb-2 font-semibold">Research: how far we have looked</h3>
          <dl className="space-y-2.5">
            {entries(RESEARCH).map(([status, { meaning }]) => (
              <div key={status}>
                <dt>
                  <ResearchBadge status={status} />
                </dt>
                <dd className="text-muted mt-0.5">{meaning}</dd>
              </div>
            ))}
          </dl>
        </div>
        <div>
          <h3 className="mb-2 font-semibold">Relevance: how good a comparison it is for us</h3>
          <dl className="space-y-2.5">
            {entries(TIER).map(([tier, { label, meaning }]) => (
              <div key={tier}>
                <dt className="font-medium">{label}</dt>
                <dd className="text-muted">{meaning}</dd>
              </div>
            ))}
          </dl>
        </div>
      </div>
    </details>
  )
}

const DOTS: Record<Level, number> = { low: 1, medium: 2, high: 3 }

/** Three dots and a word: readable at a glance and without color. */
export function LevelMark({ name, level }: { name: string; level: Level }) {
  return (
    <span className="inline-flex items-center gap-2 text-sm">
      <span className="text-muted">{name}</span>
      <span className="font-medium">{LEVEL[level]}</span>
      <span aria-hidden className="flex gap-0.5">
        {[1, 2, 3].map((n) => (
          <span
            key={n}
            className={`h-2 w-3 rounded-sm ${n <= DOTS[level] ? 'bg-level-3' : 'bg-line'}`}
          />
        ))}
      </span>
    </span>
  )
}

/** Background and text for each state. `several` only applies to current activity. */
export function cellLook(state: CellState, several = false): string {
  if (state === 'observed') return several ? 'bg-level-4 text-white' : 'bg-level-3 text-white'
  return {
    described: 'bg-level-2 text-[#0b0b0b]',
    historical: 'bg-level-1 text-[#0b0b0b]',
    unknown: 'bg-idle text-muted',
  }[state]
}

export function CellLegend() {
  const items: [string, string][] = [
    [cellLook('observed', true), 'Current, several practices'],
    [cellLook('observed'), 'Current, one practice'],
    [cellLook('described'), CELL.described.label],
    [cellLook('historical'), CELL.historical.label],
    [cellLook('unknown'), CELL.unknown.label],
  ]
  return (
    <ul className="flex flex-wrap gap-x-5 gap-y-2 text-sm" aria-label="Legend">
      {items.map(([look, text]) => (
        <li key={text} className="flex items-center gap-2">
          <span aria-hidden className={`size-4 rounded ${look}`} />
          {text}
        </li>
      ))}
    </ul>
  )
}

/** Turns "[#12]" in stored text into numbered links to the source list on the same page. */
export function CitedText({ text, order }: { text: string; order: number[] }) {
  return text.split(/(\[#\d+\])/).map((part, index): ReactNode => {
    const id = /^\[#(\d+)\]$/.exec(part)?.[1]
    if (!id) return <Fragment key={index}>{part}</Fragment>
    const position = order.indexOf(Number(id)) + 1
    if (!position) return null
    return (
      <a
        key={index}
        href={`#source-${id}`}
        aria-label={`Source ${position}`}
        className="text-accent mx-0.5 rounded bg-accent-soft px-1.5 py-0.5 text-xs font-semibold no-underline"
      >
        {position}
      </a>
    )
  })
}

/** Stored limits name findings by number, "(#12, #15)". Readers see numbered sources instead. */
export function withSourceNumbers(text: string, order: number[]): string {
  return text.replace(/\s*\((#\d+(?:, #\d+)*)\)/g, (_, ids: string) => {
    const numbers = (ids.match(/\d+/g) ?? [])
      .map((id) => order.indexOf(Number(id)) + 1)
      .filter(Boolean)
    if (!numbers.length) return ''
    return ` (${numbers.length === 1 ? 'source' : 'sources'} ${numbers.join(', ')})`
  })
}

export function FindingCard({
  finding: f,
  showOrganization = false,
}: {
  finding: Schemas['PublishedFinding']
  showOrganization?: boolean
}) {
  return (
    <article className="border-line border-b py-4 first:pt-0 last:border-0 last:pb-0">
      <p className="font-medium">{f.statement}</p>
      <blockquote className="border-line text-muted mt-1.5 border-l-2 pl-3 text-sm">
        “{f.excerpt}”
      </blockquote>
      <p className="text-muted mt-2 flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
        {showOrganization && (
          <Link
            to={`/organizations/${f.org_id}`}
            className="text-accent inline-flex min-h-6 items-center underline"
          >
            {f.org_name}
          </Link>
        )}
        <span>{DELIVERY[f.delivery]}</span>
        <span>Seen {formatDate(f.seen_on)}</span>
        <SourceLink url={f.source_url} />
      </p>
      {f.metrics.length > 0 && (
        <p className="mt-1.5 text-sm">
          {f.metrics.map((m) => `${m.value}${m.description ? ` (${m.description})` : ''}`).join(', ')}
        </p>
      )}
      <Caveats items={f.caveats} />
    </article>
  )
}

export function Caveats({ items }: { items: string[] }) {
  if (!items.length) return null
  return (
    <ul className="text-warn mt-1.5 space-y-0.5 text-sm">
      {items.map((text) => (
        <li key={text}>Keep in mind: {text}</li>
      ))}
    </ul>
  )
}

export const evidenceSummary = (o: { findings_approved: number; findings_collected: number }) =>
  o.findings_collected
    ? `${o.findings_approved} approved of ${plural(o.findings_collected, 'finding')}`
    : 'No findings'
