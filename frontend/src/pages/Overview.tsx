import { ArrowRight } from 'lucide-react'
import { Link } from 'react-router'
import { useMethodology, useOverview } from '../api/queries'
import { LevelMark } from '../components/bits'
import { ResearchProgress, Tile, TopicChart } from '../components/charts'
import { Badge, BulletList, Card, Empty, Loaded, Notice, PageHeader } from '../components/ui'
import { formatDate, plural } from '../lib/format'
import { ACTION } from '../lib/labels'

export function OverviewPage() {
  const overview = useOverview()
  const method = useMethodology()
  return (
    <>
      <PageHeader
        title="Overview"
        intro="What we know about comparable organizations, and what that suggests for us."
      />
      <Loaded query={overview} what="Loading the overview">
        {({ organizations, evidence, recommendations: recs, ...data }) => (
          <div className="space-y-6">
            <Attention evidence={evidence} recommendations={recs} />
            <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
              <Tile
                label="Published recommendations"
                value={String(recs.published)}
                note={recs.published ? 'Approved, with current evidence' : 'None approved yet'}
                to="/recommendations"
              />
              <Tile
                label="Approved findings"
                value={String(evidence.approved)}
                note={`of ${evidence.collected} collected`}
                to="/benchmarking"
              />
              <Tile
                label="Researched and reviewed"
                value={String(
                  organizations.by_research_status.find((c) => c.value === 'reviewed')?.count ?? 0,
                )}
                note={`of ${organizations.total} organizations on our list`}
                to="/organizations?research=reviewed"
              />
              <Tile
                label="Shortlisted organizations"
                value={String(organizations.shortlisted)}
                note="Chosen for a closer look"
                to="/organizations?shortlisted=true"
              />
            </div>
            <div className="grid gap-6 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
              <Card
                title="Top priorities"
                intro="Published advice in priority order. Leadership decides what to carry out."
              >
                {data.priorities.length ? (
                  <ol className="divide-line divide-y">
                    {data.priorities.map((r) => (
                      <li key={r.id}>
                        <Link
                          to={`/recommendations/${r.id}`}
                          className="group -mx-3 block rounded-lg px-3 py-4 hover:bg-accent-soft"
                        >
                          <span className="flex items-start justify-between gap-3">
                            <span className="font-semibold group-hover:underline">{r.title}</span>
                            <ArrowRight size={18} className="text-accent mt-1 shrink-0" aria-hidden />
                          </span>
                          <span className="text-muted mt-1 block">{r.summary}</span>
                          <span className="mt-2.5 flex flex-wrap items-center gap-x-5 gap-y-2">
                            <Badge tone="accent" title={ACTION[r.action].meaning}>
                              {ACTION[r.action].label}
                            </Badge>
                            <LevelMark name="Priority" level={r.priority} />
                            <LevelMark name="Effort" level={r.effort} />
                          </span>
                        </Link>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <Empty title="Nothing has been published yet">
                    Recommendations appear here once a reviewer has approved them.
                  </Empty>
                )}
              </Card>
              <Card
                title="How far our research has come"
                intro="All organizations on our list. Select a row to see them."
              >
                <ResearchProgress counts={organizations.by_research_status} />
              </Card>
            </div>
            <div className="grid gap-6 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
              <Card
                title="Topics we can compare"
                intro="Organizations with approved evidence, per topic."
                actions={
                  <Link to="/benchmarking" className="text-accent text-sm underline">
                    Open benchmarking
                  </Link>
                }
              >
                <TopicChart
                  areas={data.areas}
                  minimum={method.data?.area_minimum_organizations}
                />
              </Card>
              <Card title="Limits to keep in mind">
                <BulletList items={data.limitations} />
                <p className="text-muted mt-4 text-sm">
                  Newest web page read: {formatDate(data.latest_page_seen)}
                </p>
              </Card>
            </div>
          </div>
        )}
      </Loaded>
    </>
  )
}

function Attention({
  evidence,
  recommendations: r,
}: {
  evidence: { awaiting_review: number }
  recommendations: { awaiting_review: number | null; approved_but_stale: number | null }
}) {
  if (r.awaiting_review === null) return null // viewers: the server does not send draft counts
  if (!evidence.awaiting_review && !r.awaiting_review && !r.approved_but_stale) return null
  return (
    <Notice title="Waiting for a reviewer">
      <ul className="mt-1 flex flex-wrap gap-x-6 gap-y-1">
        <li>
          <Link to="/review?status=pending" className="text-accent underline">
            {plural(evidence.awaiting_review, 'finding')}
          </Link>
        </li>
        <li>
          <Link to="/recommendations?show=all&status=pending" className="text-accent underline">
            {plural(r.awaiting_review, 'draft recommendation')}
          </Link>
        </li>
        {!!r.approved_but_stale && (
          <li>
            <Link to="/recommendations?show=all&evidence=stale" className="text-accent underline">
              {plural(r.approved_but_stale, 'approved recommendation')} with outdated evidence
            </Link>
          </li>
        )}
      </ul>
    </Notice>
  )
}
