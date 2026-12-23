import { ArrowLeft } from 'lucide-react'
import { Link, useParams } from 'react-router'
import type { Schemas } from '../api/client'
import { useOrganization } from '../api/queries'
import {
  Caveats,
  cellLook,
  evidenceSummary,
  FindingCard,
  Relevance,
  ResearchBadge,
} from '../components/bits'
import { RatingBar } from '../components/charts'
import { Badge, Card, Empty, Facts, Loaded, Notice, PageHeader, SourceLink } from '../components/ui'
import { formatDate, formatPercent, plural, UNKNOWN } from '../lib/format'
import { AREAS, CELL, GEO, humanize, RESEARCH, TIER } from '../lib/labels'

const FETCH: Record<string, string> = {
  ok: 'Read',
  empty: 'No readable text',
  not_found: 'Page no longer exists',
}

export function OrganizationPage() {
  const { id = '' } = useParams()
  const organization = useOrganization(id)
  return (
    <>
      <Link
        to="/organizations"
        className="text-accent mb-4 inline-flex min-h-8 items-center gap-1.5 text-sm font-medium"
      >
        <ArrowLeft size={16} aria-hidden /> All organizations
      </Link>
      {organization.error && !organization.data && <PageHeader title="Organization" />}
      <Loaded query={organization} what="Loading the organization">
        {(o) => <Profile o={o} />}
      </Loaded>
    </>
  )
}

function Profile({ o }: { o: Schemas['OrganizationProfile'] }) {
  return (
    <>
      <PageHeader
        title={o.name}
        intro={[o.org_type, o.location ?? GEO[o.geo_scope]].filter(Boolean).join(' · ')}
        actions={o.website ? <SourceLink url={o.website} /> : undefined}
      />
      <div className="mb-6 grid gap-4 md:grid-cols-2">
        <Card title="Our research">
          <ResearchBadge status={o.research_status} />
          <p className="mt-2">{RESEARCH[o.research_status].meaning}</p>
          <p className="text-muted mt-2 text-sm">
            {evidenceSummary(o)} · {plural(o.pages_collected, 'page')} read
            {o.last_seen && ` · last on ${formatDate(o.last_seen)}`}
          </p>
        </Card>
        <Card title="Relevance for us">
          <Relevance tier={o.tier} rank={o.rank} />
          <p className="mt-2">{TIER[o.tier ?? 'unclassified'].meaning}</p>
          <p className="text-muted mt-2 text-sm">
            This is about fit as a comparison. It does not depend on how much we have researched.
          </p>
        </Card>
      </div>
      {o.notes.length > 0 && (
        <div className="mb-6">
          <Notice>
            {o.notes.map((note) => (
              <p key={note}>{note}</p>
            ))}
          </Notice>
        </div>
      )}
      <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="min-w-0 space-y-6">
          <Card title="What approved evidence shows">
            {o.capabilities.length ? (
              <Capabilities cells={o.capabilities} />
            ) : (
              <Empty title="Nothing to show yet">
                There are no findings for this organization, so no topic can be described.
              </Empty>
            )}
          </Card>
          <Card title="Approved findings" intro="In the organization’s own words, with the source.">
            {o.findings.length ? (
              o.findings.map((f) => <FindingCard key={f.id} finding={f} />)
            ) : (
              <Empty title="No approved findings">
                {o.findings_collected
                  ? 'Findings were collected, but a reviewer has not approved any.'
                  : 'No findings have been collected.'}
              </Empty>
            )}
          </Card>
        </div>
        <div className="min-w-0 space-y-6">
          <Card title="Profile">
            <Facts
              items={[
                ['Also known as', o.aliases.join(', ') || 'No other names'],
                ['Where it works', GEO[o.geo_scope]],
                [
                  'Still operating?',
                  o.operating_status === 'active'
                    ? 'Yes'
                    : o.operating_status === 'historical'
                      ? 'No longer'
                      : UNKNOWN,
                ],
                ['Audience', o.audience ?? UNKNOWN],
              ]}
            />
            <dl className="mt-4 space-y-4">
              {(
                [
                  ['Mission', o.mission],
                  ['Programs', o.programs],
                ] as const
              ).map(([name, value]) => (
                <div key={name}>
                  <dt className="text-muted text-sm">{name}</dt>
                  <dd className="mt-0.5 break-words whitespace-pre-line">{value ?? UNKNOWN}</dd>
                </div>
              ))}
            </dl>
          </Card>
          <Card
            title="Why this relevance rating"
            intro={
              o.relevance_coverage === null
                ? undefined
                : `Based on ${formatPercent(o.relevance_coverage)} of the information we look at.`
            }
          >
            {o.tier_reason && <p className="mb-4">{o.tier_reason}</p>}
            {o.criteria.length ? (
              <ul className="space-y-3">
                {o.criteria.map((c) => (
                  <li key={c.criterion}>
                    <RatingBar label={humanize(c.criterion)} value={c.score} />
                    {c.evidence.length > 0 && (
                      <p className="text-muted mt-0.5 text-sm">{c.evidence.join('; ')}</p>
                    )}
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-muted">It has not been rated.</p>
            )}
          </Card>
          <Card title="Web pages we looked at">
            {o.pages.length ? (
              <ul className="divide-line divide-y">
                {o.pages.map((p, index) => (
                  <li key={p.url ?? index} className="py-2.5 text-sm first:pt-0 last:pb-0">
                    <SourceLink url={p.url}>{p.url && new URL(p.url).pathname}</SourceLink>
                    <span className="text-muted block">
                      {p.excluded_reason
                        ? `Not used: ${humanize(p.excluded_reason).toLowerCase()}`
                        : (FETCH[p.status ?? ''] ?? 'Could not be read')}
                      {p.last_seen && ` · ${formatDate(p.last_seen)}`}
                    </span>
                  </li>
                ))}
              </ul>
            ) : (
              <p className="text-muted">None yet.</p>
            )}
          </Card>
        </div>
      </div>
    </>
  )
}

function Capabilities({ cells }: { cells: Schemas['CapabilityCell'][] }) {
  return (
    <ul className="divide-line divide-y">
      {cells.map((c) => (
        <li key={c.area} className="py-3.5 first:pt-0 last:pb-0">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-medium">{AREAS[c.area]}</span>
            <span
              className={`rounded-md px-2 py-0.5 text-[13px] font-medium ${cellLook(c.state, c.maturity === 'multiple_practices')}`}
            >
              {CELL[c.state].label}
            </span>
          </div>
          {c.practices.length > 0 && (
            <p className="mt-1.5 flex flex-wrap gap-1.5">
              {c.practices.map((p) => (
                <Badge key={p.practice}>{p.label}</Badge>
              ))}
            </p>
          )}
          <p className="text-muted mt-1 text-sm">
            {c.state === 'unknown' && c.unreviewed_findings > 0
              ? `${plural(c.unreviewed_findings, 'finding')} waiting for review.`
              : c.rationale}
          </p>
          <Caveats items={c.caveats} />
        </li>
      ))}
    </ul>
  )
}
