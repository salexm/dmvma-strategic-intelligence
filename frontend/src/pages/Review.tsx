import { ArrowLeft, ArrowRight, Flag } from 'lucide-react'
import { useState } from 'react'
import { Link, useLocation, useNavigate, useParams } from 'react-router'
import type { Schemas } from '../api/client'
import { useReviewFinding, useReviewQueue } from '../api/queries'
import { FindingDecisionForm, History } from '../components/decision'
import { FilterBar, SearchFilter, SelectFilter, useFilters } from '../components/filters'
import {
  Badge,
  Button,
  Card,
  Empty,
  Facts,
  Loaded,
  Notice,
  PageHeader,
  Pagination,
  ReviewBadge,
  SourceLink,
} from '../components/ui'
import { formatDate } from '../lib/format'
import {
  AI_CHECK,
  AREAS,
  entries,
  humanize,
  REVIEW,
  REVIEW_PRIORITY,
  type AiStatus,
} from '../lib/labels'

type Item = Schemas['ReviewQueueItem']
type Finding = Schemas['ReviewFinding']
type Result = Schemas['FindingDecisionResult']
const PAGE_SIZE = 15

export function ReviewPage() {
  const { id } = useParams()
  const filters = useFilters()
  const [result, setResult] = useState<Result | null>(null)
  const q = filters.get('q').slice(0, 100)
  const status = filters.oneOf('status', ['pending', 'approved', 'rejected'])
  const ai = filters.oneOf('ai', Object.keys(AI_CHECK) as AiStatus[])
  const area = filters.oneOf('topic', Object.keys(AREAS) as (keyof typeof AREAS)[])
  const priority = filters.oneOf('urgency', ['P1', 'P2', 'P3'])
  const queue = useReviewQueue({
    q,
    review_status: status,
    ai_status: ai,
    area,
    review_priority: priority,
    page: filters.page,
    page_size: PAGE_SIZE,
  })
  const next = queue.data?.items.find((i) => i.review_status === 'pending' && String(i.id) !== id)
  return (
    <>
      <PageHeader
        title="Evidence review"
        intro="Compare each finding with its source, then approve or reject it. Only approved findings are used anywhere else."
      />
      <div className={id ? 'hidden xl:block' : ''}>
        <FilterBar
          active={Boolean(q || status || ai || area || priority)}
          onClear={() => filters.set({ q: '', status: '', ai: '', topic: '', urgency: '' })}
        >
          <SearchFilter label="Search findings" value={q} onChange={(v) => filters.set({ q: v }, true)} />
          <SelectFilter
            label="Review"
            value={status}
            options={entries(REVIEW)}
            onChange={(v) => filters.set({ status: v })}
          />
          <SelectFilter
            label="Urgency"
            value={priority}
            options={entries(REVIEW_PRIORITY)}
            onChange={(v) => filters.set({ urgency: v })}
          />
          <SelectFilter
            label="Topic"
            value={area}
            options={entries(AREAS)}
            onChange={(v) => filters.set({ topic: v })}
          />
          <SelectFilter
            label="Automated check"
            value={ai}
            options={entries(AI_CHECK).map(([k, v]) => [k, humanize(v.replace('AI check: ', ''))] as const)}
            onChange={(v) => filters.set({ ai: v })}
          />
        </FilterBar>
      </div>
      <div className="grid items-start gap-6 xl:grid-cols-[400px_minmax(0,1fr)]">
        <Card className={id ? 'hidden xl:block' : ''}>
          <Loaded query={queue} what="Loading findings">
            {(page) => (
              <>
                {page.items.length ? (
                  <ul className="-mx-3 space-y-1">
                    {page.items.map((item) => (
                      <QueueRow key={item.id} item={item} selected={String(item.id) === id} />
                    ))}
                  </ul>
                ) : (
                  <Empty title="No finding matches">Clear a filter to see more.</Empty>
                )}
                <Pagination
                  page={filters.page}
                  pageSize={PAGE_SIZE}
                  total={page.total}
                  noun="finding"
                  onPage={(n) => filters.set({ page: String(n) })}
                />
              </>
            )}
          </Loaded>
        </Card>
        <div className="min-w-0">
          {id ? (
            <Detail
              key={id}
              id={id}
              next={next}
              result={result?.finding.id === Number(id) ? result : null}
              onDone={setResult}
            />
          ) : (
            <Card className="hidden xl:block">
              <Empty title="Choose a finding">
                The list starts with the ones that need a person most.
              </Empty>
            </Card>
          )}
        </div>
      </div>
    </>
  )
}

function QueueRow({ item, selected }: { item: Item; selected: boolean }) {
  const { search } = useLocation()
  return (
    <li>
      <Link
        to={{ pathname: `/review/${item.id}`, search }}
        aria-current={selected || undefined}
        className={`block rounded-lg border px-3 py-3 ${selected ? 'border-accent bg-accent-soft' : 'hover:bg-canvas border-transparent'}`}
      >
        <span className="line-clamp-2 font-medium">{item.claim}</span>
        <span className="text-muted mt-0.5 block text-sm">{item.org_name}</span>
        <span className="mt-2 flex flex-wrap items-center gap-2">
          <ReviewBadge status={item.review_status} />
          {item.review_status === 'pending' && item.review_priority === 'P1' && (
            <Badge tone="bad" icon={<Flag size={13} aria-hidden />}>
              {REVIEW_PRIORITY.P1}
            </Badge>
          )}
        </span>
      </Link>
    </li>
  )
}

function Detail({
  id,
  next,
  result,
  onDone,
}: {
  id: string
  next: Item | undefined
  result: Result | null
  onDone: (result: Result) => void
}) {
  const finding = useReviewFinding(id)
  const { search } = useLocation()
  const navigate = useNavigate()
  return (
    <>
      <Link
        to={{ pathname: '/review', search }}
        className="text-accent mb-4 inline-flex min-h-8 items-center gap-1.5 text-sm font-medium xl:hidden"
      >
        <ArrowLeft size={16} aria-hidden /> All findings
      </Link>
      {result && (
        <div className="mb-6">
          <Notice tone="good" title="Decision saved" role="status">
            <Consequences result={result} />
            {next && (
              <Button
                className="mt-3"
                onClick={() => void navigate({ pathname: `/review/${next.id}`, search })}
              >
                Next finding <ArrowRight size={16} aria-hidden />
              </Button>
            )}
          </Notice>
        </div>
      )}
      <Loaded query={finding} what="Loading the finding">
        {(f) => <FindingDetail f={f} onDone={onDone} />}
      </Loaded>
    </>
  )
}

function Consequences({ result }: { result: Result }) {
  const hidden = result.affected_recommendations.filter((r) => r.review_status === 'approved')
  if (!hidden.length) return null
  return (
    <p>
      Because of missing evidence, viewers cannot see:{' '}
      {hidden.map((r, index) => (
        <span key={r.recommendation_id}>
          {index > 0 && ', '}
          <Link to={`/recommendations/${r.recommendation_id}`} className="text-accent underline">
            {r.title}
          </Link>
        </span>
      ))}
    </p>
  )
}

function FindingDetail({ f, onDone }: { f: Finding; onDone: (result: Result) => void }) {
  return (
    <div className="space-y-6">
      <Card>
        <p className="text-muted mb-1 text-sm">
          Finding {f.id} ·{' '}
          <Link to={`/organizations/${f.org_id}`} className="text-accent underline">
            {f.org_name}
          </Link>
        </p>
        <h2 className="text-lg leading-snug font-semibold">{f.claim}</h2>
        <div className="mt-3 flex flex-wrap gap-2">
          <ReviewBadge status={f.review_status} />
          <Badge tone={f.ai_status === 'supported' ? 'accent' : 'warn'}>{AI_CHECK[f.ai_status]}</Badge>
          {f.evidence_state === 'stale' && <Badge tone="warn">Page has changed since</Badge>}
        </div>
        {f.review_status === 'pending' && f.priority_reasons.length > 0 && (
          <div className="mt-4 text-sm">
            <p className="font-medium">Why it needs a look</p>
            <ul className="text-muted list-disc pl-5">
              {f.priority_reasons.map((reason) => (
                <li key={reason}>{humanize(reason)}</li>
              ))}
            </ul>
          </div>
        )}
      </Card>
      <Card title="What the source says" intro="The highlighted text is the exact passage.">
        <ul className="space-y-6">
          {f.evidence.map((e) => (
            <li key={e.id}>
              <blockquote className="border-line border-l-2 pl-4 break-words whitespace-pre-line">
                <span className="text-muted">{e.context_before && `…${e.context_before}`}</span>
                <mark className="text-ink bg-[#ffe9a8]">{e.excerpt}</mark>
                <span className="text-muted">{e.context_after && `${e.context_after}…`}</span>
              </blockquote>
              <p className="text-muted mt-2 flex flex-wrap items-center gap-x-3 text-sm">
                <SourceLink url={e.source_url}>{e.page_title}</SourceLink>
                <span>Seen {formatDate(e.seen_on)}</span>
              </p>
              {!e.passed_text_check && (
                <p className="text-warn mt-1 text-sm">
                  This passage was not found in the stored page.
                </p>
              )}
            </li>
          ))}
        </ul>
      </Card>
      {f.related.length > 0 && <Related f={f} />}
      {f.cited_by.length > 0 && (
        <Card title="Used by" intro="Rejecting this finding makes these out of date.">
          <ul className="space-y-2">
            {f.cited_by.map((r) => (
              <li key={r.recommendation_id}>
                <Link
                  to={`/recommendations/${r.recommendation_id}`}
                  className="text-accent underline"
                >
                  {r.title}
                </Link>
              </li>
            ))}
          </ul>
        </Card>
      )}
      <Card title="Your decision">
        <FindingDecisionForm
          key={`${f.content_hash}-${f.review_status}-${f.history.length}`}
          finding={f}
          onDone={onDone}
        />
      </Card>
      {f.assessments.length > 0 && (
        <Card
          title="Automated check"
          intro="Another AI model compared the finding with the passage. It helps you, it does not decide."
        >
          {f.assessments.map((a) => (
            <div key={`${a.evidence_id}-${a.model}`} className="mb-3 last:mb-0">
              <p>{a.rationale}</p>
              <p className="text-muted mt-1 text-sm">
                {humanize(a.verdict)}
                {a.overstates && ' · says more than the source'}
                {a.status_mismatch && ' · timing does not match'}
                {a.area_fits === false && ' · topic may be wrong'}
              </p>
            </div>
          ))}
        </Card>
      )}
      <Card title="Details">
        <Facts
          items={[
            ['Topic', AREAS[f.area]],
            ['Status in the source', humanize(f.delivery_status)],
            ['Numbers', f.metrics.map((m) => m.value).join(', ') || 'None'],
            ['Dates', f.dates.join(', ') || 'None'],
            ['Used in benchmarking', f.used_in_benchmark ? 'Yes' : 'No'],
            ...(f.excluded_reason
              ? [['Why not used', humanize(f.excluded_reason)] as [string, string]]
              : []),
          ]}
        />
        {f.uncertainty && <p className="mt-4">{f.uncertainty}</p>}
      </Card>
      <Card title="Review history">
        <History events={f.history} />
      </Card>
    </div>
  )
}

const RELATION: Record<Schemas['RelatedFinding']['kind'], string> = {
  equivalent: 'Says the same as',
  possible_duplicate: 'Possibly the same as',
  metric_conflict: 'Different numbers from',
}

function Related({ f }: { f: Finding }) {
  const { search } = useLocation()
  return (
    <Card title="Related findings">
      <ul className="space-y-2">
        {f.related.map((r) => (
          <li key={`${r.kind}-${r.finding_id}`}>
            {RELATION[r.kind]}{' '}
            <Link
              to={{ pathname: `/review/${r.finding_id}`, search }}
              className="text-accent underline"
            >
              finding {r.finding_id}
            </Link>
          </li>
        ))}
      </ul>
    </Card>
  )
}
