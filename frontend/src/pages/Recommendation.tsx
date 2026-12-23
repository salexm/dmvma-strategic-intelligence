import { ArrowLeft } from 'lucide-react'
import { Link, useParams } from 'react-router'
import type { Schemas } from '../api/client'
import { useRecommendation } from '../api/queries'
import { Caveats, CitedText, LevelMark, withSourceNumbers } from '../components/bits'
import { RatingBar } from '../components/charts'
import { History, RecommendationDecisionForm } from '../components/decision'
import {
  Badge,
  BulletList,
  Card,
  Loaded,
  Notice,
  PageHeader,
  ReviewBadge,
  SourceLink,
} from '../components/ui'
import { formatDate, formatNumber, formatPercent } from '../lib/format'
import { ACTION, LEVEL, STRENGTH } from '../lib/labels'

const NEED: Record<Schemas['Need']['kind'], string> = {
  constraint: 'Limit we work with',
  hypothesis: 'Direction we want to test',
  capability: 'What we have or plan',
}

export function RecommendationPage() {
  const { id = '' } = useParams()
  const recommendation = useRecommendation(id)
  return (
    <>
      <Link
        to="/recommendations"
        className="text-accent mb-4 inline-flex min-h-8 items-center gap-1.5 text-sm font-medium"
      >
        <ArrowLeft size={16} aria-hidden /> All recommendations
      </Link>
      {recommendation.error && !recommendation.data && <PageHeader title="Recommendation" />}
      <Loaded query={recommendation} what="Loading the recommendation">
        {(r) => <Detail key={r.id} r={r} />}
      </Loaded>
    </>
  )
}

function Detail({ r }: { r: Schemas['RecommendationDetail'] }) {
  const order = r.citations.map((c) => c.finding_id)
  const why = r.priority_explanation
  return (
    <>
      <PageHeader title={r.title} intro={<CitedText text={r.summary} order={order} />} />
      <div className="mb-6 flex flex-wrap items-center gap-x-5 gap-y-2">
        <Badge tone="accent">
          {ACTION[r.action].label}: {ACTION[r.action].meaning.toLowerCase()}
        </Badge>
        <span className="text-muted text-sm">{r.area_label}</span>
        <LevelMark name="Priority" level={r.priority} />
        <LevelMark name="Effort" level={r.effort} />
        <LevelMark name="Confidence" level={r.confidence} />
        {!r.published && <ReviewBadge status={r.review_status} />}
      </div>
      {!!r.stale_reasons?.length && (
        <div className="mb-6">
          <Notice tone="warn" title="Its evidence is out of date, so viewers cannot see it">
            <BulletList items={r.stale_reasons} />
          </Notice>
        </div>
      )}
      <div className="grid items-start gap-6 xl:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="min-w-0 space-y-6">
          <Card title="Why this matters for us">
            <p>
              <CitedText text={r.relevance} order={order} />
            </p>
            <ul className="mt-4 space-y-3">
              {r.needs.map((n) => (
                <li key={n.text} className="border-line border-l-2 pl-3">
                  <span className="text-muted block text-sm">{NEED[n.kind]}</span>
                  {n.text}
                </li>
              ))}
            </ul>
            <h3 className="mt-5 font-semibold">What we already do</h3>
            <p className="mt-1">
              <CitedText text={r.overlap} order={order} />
            </p>
          </Card>
          <Card title="First steps" intro={r.timeline}>
            <ol className="space-y-4">
              {r.steps.map((s) => (
                <li key={s.text} className="flex gap-4">
                  <span className="bg-accent-soft text-accent-strong h-fit shrink-0 rounded-lg px-2.5 py-1 text-sm font-semibold">
                    Day {s.phase}
                  </span>
                  <span className="pt-0.5">{s.text}</span>
                </li>
              ))}
            </ol>
          </Card>
          <Card title="Sources" intro="What comparable organizations say, in approved findings.">
            {r.citations.length ? (
              <ol className="space-y-5">
                {r.citations.map((c, index) => (
                  <li
                    key={c.finding_id}
                    id={`source-${c.finding_id}`}
                    className="target:bg-accent-soft -mx-2 flex scroll-mt-6 gap-3 rounded-lg px-2 py-1"
                  >
                    <span className="text-accent-strong bg-accent-soft h-fit rounded px-2 py-0.5 text-sm font-semibold">
                      {index + 1}
                    </span>
                    <div className="min-w-0">
                      <p>{c.statement}</p>
                      <p className="text-muted mt-1 flex flex-wrap items-center gap-x-3 text-sm">
                        <Link
                          to={`/organizations/${c.org_id}`}
                          className="text-accent inline-flex min-h-6 items-center underline"
                        >
                          {c.org_name}
                        </Link>
                        <span>Seen {formatDate(c.seen_on)}</span>
                        <SourceLink url={c.source_url} />
                      </p>
                      <Caveats items={c.caveats} />
                    </div>
                  </li>
                ))}
              </ol>
            ) : (
              <p className="text-muted">None of its sources can be used at the moment.</p>
            )}
          </Card>
          <div className="grid gap-6 md:grid-cols-2">
            <Card title="What it could bring" intro="Ideas to test, not promises.">
              <BulletList items={r.possible_benefits} />
            </Card>
            <Card title="Risks">
              <BulletList items={r.risks} />
            </Card>
            <Card title="How we would know it works">
              <BulletList items={r.kpis} />
            </Card>
            <Card title="What it needs">
              <p className="mb-3">{r.resources}</p>
              <BulletList items={r.dependencies} />
            </Card>
          </div>
        </div>
        <div className="min-w-0 space-y-6">
          {r.content_hash !== null && (
            <Card title="Your review">
              <RecommendationDecisionForm
                key={`${r.content_hash}-${r.review_status}`}
                recommendation={r}
              />
            </Card>
          )}
          <Card
            title="Why this priority"
            intro={`${LEVEL[r.priority]}: ${formatNumber(why.score)} out of 3. A structured judgement, not a prediction.`}
          >
            <ul className="space-y-3.5">
              {why.ratings.map((x) => (
                <li key={x.criterion}>
                  <RatingBar label={x.label} value={x.rating} />
                  <p className="text-muted mt-0.5 text-sm">
                    Counts for {formatPercent(x.weight)}. {x.reason}
                  </p>
                </li>
              ))}
            </ul>
            {why.held_down_by.length > 0 && (
              <div className="mt-4">
                <p className="text-sm font-medium">Held back because:</p>
                <BulletList items={why.held_down_by} />
              </div>
            )}
            {!why.stable && (
              <p className="text-muted mt-4 text-sm">
                With slightly different weights it could also be{' '}
                {why.other_levels.map((l) => LEVEL[l].toLowerCase()).join(' or ')}.
              </p>
            )}
          </Card>
          <Card title="How sure are we?">
            <p>
              {LEVEL[r.confidence]} confidence. {STRENGTH[r.evidence_strength]} evidence.
            </p>
            <p className="text-muted mt-1 text-sm">{r.confidence_reason}</p>
            <h3 className="mt-4 mb-1.5 text-sm font-semibold">Limits of the evidence</h3>
            <BulletList items={r.limitations.map((text) => withSourceNumbers(text, order))} />
          </Card>
          {r.history ? (
            <Card title="Review history">
              <History events={r.history} />
            </Card>
          ) : (
            <p className="text-muted text-sm">{r.decision_notice}</p>
          )}
        </div>
      </div>
    </>
  )
}
