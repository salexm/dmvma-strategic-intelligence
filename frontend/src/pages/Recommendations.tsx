import { Link } from 'react-router'
import type { Schemas } from '../api/client'
import { useRecommendations, useRoadmap } from '../api/queries'
import { LevelMark } from '../components/bits'
import { FilterBar, SelectFilter, Tabs, useFilters } from '../components/filters'
import { Badge, Card, Empty, Loaded, Notice, PageHeader, ReviewBadge } from '../components/ui'
import { plural } from '../lib/format'
import { ACTION, AREAS, entries, LEVEL, REVIEW, type Level } from '../lib/labels'
import { useSession } from '../session/context'

type Summary = Schemas['RecommendationSummary']
const LEVELS = ['high', 'medium', 'low'] as const
const LEVEL_OPTIONS = LEVELS.map((level) => [level, LEVEL[level]] as const)

export function RecommendationsPage() {
  const { can } = useSession()
  const filters = useFilters()
  const reviewer = can('reviewer')
  const view = filters.oneOf('view', ['list', 'plan']) || 'list'
  const drafts = reviewer && filters.get('show') === 'all'
  return (
    <>
      <PageHeader
        title="Recommendations"
        intro="Advice based on approved evidence. Approval means “good advice”; whether to carry it out is a separate leadership decision."
      />
      <div className="mb-5 flex flex-wrap items-center gap-3">
        <Tabs
          label="View"
          value={view}
          options={[
            ['list', 'List'],
            ['plan', '90-day plan'],
          ]}
          onChange={(v) => filters.set({ view: v === 'list' ? '' : v })}
        />
        {reviewer && (
          <Tabs
            label="Which recommendations"
            value={drafts ? 'all' : 'published'}
            options={[
              ['published', 'Published'],
              ['all', 'Including drafts'],
            ]}
            onChange={(v) => filters.set({ show: v === 'all' ? 'all' : '', status: '', evidence: '' })}
          />
        )}
      </div>
      {drafts && (
        <div className="mb-5">
          <Notice tone="warn" title="You are looking at work in progress">
            Drafts are visible to reviewers only. Please do not share them as advice.
          </Notice>
        </div>
      )}
      {view === 'plan' ? <Plan drafts={drafts} /> : <List drafts={drafts} />}
    </>
  )
}

function List({ drafts }: { drafts: boolean }) {
  const filters = useFilters()
  const priority = filters.oneOf('priority', LEVELS)
  const confidence = filters.oneOf('confidence', LEVELS)
  const area = filters.oneOf('topic', Object.keys(AREAS) as (keyof typeof AREAS)[])
  const status = drafts ? filters.oneOf('status', ['pending', 'approved', 'rejected']) : ''
  const evidence = drafts ? filters.oneOf('evidence', ['current', 'stale']) : ''
  const recommendations = useRecommendations({
    published: drafts ? null : true,
    priority,
    confidence,
    area,
    review_status: status,
    evidence_state: evidence,
  })
  const active = Boolean(priority || confidence || area || status || evidence)
  return (
    <>
      <FilterBar
        active={active}
        onClear={() =>
          filters.set({ priority: '', confidence: '', topic: '', status: '', evidence: '' })
        }
      >
        <SelectFilter
          label="Topic"
          value={area}
          options={entries(AREAS)}
          onChange={(v) => filters.set({ topic: v })}
        />
        <SelectFilter
          label="Priority"
          value={priority}
          options={LEVEL_OPTIONS}
          onChange={(v) => filters.set({ priority: v })}
        />
        <SelectFilter
          label="Confidence"
          value={confidence}
          options={LEVEL_OPTIONS}
          onChange={(v) => filters.set({ confidence: v })}
        />
        {drafts && (
          <>
            <SelectFilter
              label="Review"
              value={status}
              options={entries(REVIEW)}
              onChange={(v) => filters.set({ status: v })}
            />
            <SelectFilter
              label="Evidence"
              value={evidence}
              options={[
                ['current', 'Up to date'],
                ['stale', 'Out of date'],
              ]}
              onChange={(v) => filters.set({ evidence: v })}
            />
          </>
        )}
      </FilterBar>
      <Loaded query={recommendations} what="Loading recommendations">
        {(items) =>
          items.length ? (
            <div className="space-y-6">
              {items.length > 1 && <EffortGrid items={items} />}
              <p className="text-muted text-sm" role="status">
                {plural(items.length, 'recommendation')}
              </p>
              <ul className="grid gap-4 xl:grid-cols-2">
                {items.map((r) => (
                  <li key={r.id}>
                    <Summary r={r} drafts={drafts} />
                  </li>
                ))}
              </ul>
            </div>
          ) : (
            <Card>
              {active ? (
                <Empty title="No recommendation matches">Clear a filter to see more.</Empty>
              ) : (
                <Empty title="Nothing has been published yet">
                  Recommendations appear here once a reviewer has approved them and their evidence is
                  up to date.
                </Empty>
              )}
            </Card>
          )
        }
      </Loaded>
    </>
  )
}

function Summary({ r, drafts }: { r: Summary; drafts: boolean }) {
  return (
    <article className="border-line hover:border-accent relative flex h-full flex-col rounded-xl border bg-white p-5 transition-colors">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <Badge tone="accent" title={ACTION[r.action].meaning}>
          {ACTION[r.action].label}
        </Badge>
        <span className="text-muted text-sm">{r.area_label}</span>
        {drafts && <ReviewBadge status={r.review_status} />}
        {drafts && r.evidence_state === 'stale' && <Badge tone="warn">Evidence out of date</Badge>}
      </div>
      <h2 className="text-lg leading-snug font-semibold">
        <Link to={`/recommendations/${r.id}`} className="after:absolute after:inset-0">
          {r.title}
        </Link>
      </h2>
      <p className="text-muted mt-1.5 grow">{r.summary}</p>
      <div className="mt-4 flex flex-wrap gap-x-5 gap-y-1.5">
        <LevelMark name="Priority" level={r.priority} />
        <LevelMark name="Effort" level={r.effort} />
        <LevelMark name="Confidence" level={r.confidence} />
      </div>
      <p className="text-muted mt-3 text-sm">
        {r.organizations.length
          ? `Seen at ${r.organizations.join(', ')}`
          : 'No usable evidence at the moment'}
      </p>
    </article>
  )
}

/** Where to start: priority against effort. A grid, because both are only three rough levels. */
function EffortGrid({ items }: { items: Summary[] }) {
  const at = (priority: Level, effort: Level) =>
    items.filter((r) => r.priority === priority && r.effort === effort)
  const efforts = ['low', 'medium', 'high'] as const
  return (
    <Card
      title="Where to start"
      intro="Top left is the easiest win: high priority for little effort."
      className="hidden md:block"
    >
      <table className="w-full table-fixed border-separate border-spacing-1 text-sm">
        <caption className="sr-only">Recommendations by priority and effort</caption>
        <thead>
          <tr>
            <td className="w-24" />
            {efforts.map((e) => (
              <th key={e} scope="col" className="text-muted pb-1 text-left font-medium">
                {LEVEL[e]} effort
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {LEVELS.map((p) => (
            <tr key={p}>
              <th scope="row" className="text-muted pr-2 text-left align-top font-medium">
                {LEVEL[p]} priority
              </th>
              {efforts.map((e) => (
                <td
                  key={e}
                  className={`h-14 rounded-lg p-2 align-top ${p === 'high' && e === 'low' ? 'bg-accent-soft' : 'bg-canvas'}`}
                >
                  <ul className="space-y-1">
                    {at(p, e).map((r) => (
                      <li key={r.id}>
                        <Link
                          to={`/recommendations/${r.id}`}
                          className="text-accent-strong font-medium hover:underline"
                        >
                          {r.title}
                        </Link>
                      </li>
                    ))}
                  </ul>
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  )
}

const PHASES = [
  ['30', 'First 30 days'],
  ['60', 'Days 31–60'],
  ['90', 'Days 61–90'],
] as const

function Plan({ drafts }: { drafts: boolean }) {
  const roadmap = useRoadmap(drafts ? 'draft' : 'published')
  return (
    <Loaded query={roadmap} what="Loading the plan">
      {(plan) => (
        <div className="space-y-6">
          <Notice>{plan.notice}</Notice>
          <Card title="Could start first" intro="Limited on purpose, so the team is not overloaded.">
            {plan.active.length ? (
              <ol className="space-y-5">
                {plan.active.map((r) => (
                  <li key={r.recommendation_id}>
                    <PlanTitle r={r} drafts={drafts} />
                    <div className="mt-2 grid gap-2 md:grid-cols-3">
                      {PHASES.map(([phase, name]) => (
                        <div key={phase} className="bg-accent-soft rounded-lg p-3 text-sm">
                          <p className="text-accent-strong mb-1 font-medium">{name}</p>
                          {r.steps
                            .filter((s) => s.phase === phase)
                            .map((s) => (
                              <p key={s.text}>{s.text}</p>
                            ))}
                        </div>
                      ))}
                    </div>
                  </li>
                ))}
              </ol>
            ) : (
              <Empty title="Nothing to plan yet">The plan uses published recommendations.</Empty>
            )}
          </Card>
          {plan.next_up.length > 0 && (
            <Card title="After that" intro="Ready, but better once something above is finished.">
              <PlanList items={plan.next_up} drafts={drafts} />
            </Card>
          )}
          {plan.waiting.length > 0 && (
            <Card title="Keep an eye on" intro="No action now.">
              <PlanList items={plan.waiting} drafts={drafts} />
            </Card>
          )}
        </div>
      )}
    </Loaded>
  )
}

type Entry = Schemas['RoadmapEntry']

function PlanTitle({ r, drafts }: { r: Entry; drafts: boolean }) {
  return (
    <p className="flex flex-wrap items-center gap-x-3 gap-y-1">
      <Link to={`/recommendations/${r.recommendation_id}`} className="font-semibold hover:underline">
        {r.title}
      </Link>
      <span className="text-muted text-sm">
        {r.area_label} · {LEVEL[r.priority]} priority
      </span>
      {drafts && <ReviewBadge status={r.review_status} />}
    </p>
  )
}

function PlanList({ items, drafts }: { items: Entry[]; drafts: boolean }) {
  return (
    <ul className="space-y-3">
      {items.map((r) => (
        <li key={r.recommendation_id}>
          <PlanTitle r={r} drafts={drafts} />
        </li>
      ))}
    </ul>
  )
}
