import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useState, type FormEvent, type ReactNode } from 'react'
import { ApiError, type Schemas } from '../api/client'
import { useMethodology } from '../api/queries'
import { formatDateTime } from '../lib/format'
import { entries, REJECT_REASON, type ReviewStatus } from '../lib/labels'
import { useSession } from '../session/context'
import { Badge, Button, Notice, ReviewBadge } from './ui'

type FindingBody = Schemas['FindingDecision']
type RecommendationBody = Schemas['RecommendationDecision']
type Choice = 'approve' | 'reject'

/** Sends one decision, then refreshes everything: a decision can change every page. */
function useDecision<Body, Result>(path: string, onDone?: (result: Result) => void) {
  const { api } = useSession()
  const cache = useQueryClient()
  return useMutation<Result, Error, Body>({
    mutationFn: (body) => api.post<Result>(path, body),
    onSuccess: async (result) => {
      onDone?.(result)
      await cache.invalidateQueries()
    },
  })
}

function Problem({ error }: { error: Error }) {
  const cache = useQueryClient()
  const conflict = error instanceof ApiError && error.status === 409
  return (
    <Notice tone="warn" title="Your decision was not saved" role="alert">
      <p>{error.message}</p>
      {error instanceof ApiError && error.details.map((d) => <p key={d}>{d}</p>)}
      {conflict && (
        <Button className="mt-2" onClick={() => void cache.invalidateQueries()}>
          Show the current version
        </Button>
      )}
    </Notice>
  )
}

const FIELD = 'border-line-strong mt-1 w-full rounded-lg border bg-white px-3 py-2 font-normal'

function Shell({
  choice,
  setChoice,
  blocked,
  error,
  busy,
  onSubmit,
  children,
}: {
  choice: Choice | null
  setChoice: (choice: Choice) => void
  blocked: string | null
  error: Error | null
  busy: boolean
  onSubmit: (form: FormData) => void
  children: ReactNode
}) {
  const { me, meta } = useSession()
  if (!meta.reviews_enabled) {
    return (
      <Notice title="This demo is read-only">
        <p>Here a reviewer would approve or reject. Decisions are switched off in this demo.</p>
      </Notice>
    )
  }
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    onSubmit(new FormData(event.currentTarget))
  }
  return (
    <form onSubmit={submit} className="space-y-4">
      <fieldset className="grid gap-3 sm:grid-cols-2">
        <legend className="sr-only">Your decision</legend>
        {(['approve', 'reject'] as const).map((value) => (
          <label
            key={value}
            className={`flex min-h-11 items-center gap-2.5 rounded-lg border px-4 font-medium ${choice === value ? 'border-accent bg-accent-soft' : 'border-line-strong'} ${value === 'approve' && blocked ? 'opacity-55' : 'cursor-pointer'}`}
          >
            <input
              type="radio"
              name="decision"
              value={value}
              checked={choice === value}
              disabled={value === 'approve' && blocked !== null}
              onChange={() => setChoice(value)}
              className="accent-accent size-4"
            />
            {value === 'approve' ? 'Approve' : 'Reject'}
          </label>
        ))}
      </fieldset>
      {blocked && <p className="text-warn text-sm">Approval is not possible: {blocked}</p>}
      {choice && children}
      {error && <Problem error={error} />}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        <Button type="submit" kind="primary" disabled={!choice || busy}>
          {busy
            ? 'Saving…'
            : choice === 'reject'
              ? 'Save rejection'
              : choice === 'approve'
                ? 'Save approval'
                : 'Choose a decision'}
        </Button>
        <span className="text-muted text-sm">Recorded under {me.email}</span>
      </div>
    </form>
  )
}

/** Free text is off in the public demo: visitors would see what others wrote. */
function Comment({ hint }: { hint?: string }) {
  if (useSession().meta.mode === 'demo') return null
  return (
    <label className="block text-sm font-medium">
      Comment (optional)
      <textarea name="comment" rows={2} maxLength={1000} className={FIELD} />
      {hint && <span className="text-muted font-normal">{hint}</span>}
    </label>
  )
}

const comment = (form: FormData) => String(form.get('comment') ?? '').trim() || null

export function FindingDecisionForm({
  finding,
  onDone,
}: {
  finding: Schemas['ReviewFinding']
  onDone: (result: Schemas['FindingDecisionResult']) => void
}) {
  const [choice, setChoice] = useState<Choice | null>(null)
  const [tags, setTags] = useState<string[]>([])
  const [invalid, setInvalid] = useState<Error | null>(null)
  const method = useMethodology()
  const decision = useDecision<FindingBody, Schemas['FindingDecisionResult']>(
    `/review/findings/${finding.id}/decision`,
    onDone,
  )

  function submit(form: FormData) {
    if (!choice) return
    const qualifications = tags.map((tag) => ({
      tag,
      refs: (String(form.get(`refs-${tag}`) ?? '').match(/\d+/g) ?? []).map(Number),
    }))
    const missing = method.data?.qualification_tags.find(
      (t) => t.takes_refs && qualifications.some((q) => q.tag === t.tag && !q.refs.length),
    )
    if (choice === 'approve' && missing) {
      setInvalid(new Error(`Add the finding numbers for: “${missing.caveat}”`))
      return
    }
    setInvalid(null)
    decision.mutate({
      decision: choice,
      content_hash: finding.content_hash,
      expected_status: finding.review_status,
      comment: comment(form),
      ...(choice === 'approve'
        ? { qualifications }
        : { reason: form.get('reason') as FindingBody['reason'] }),
    })
  }

  return (
    <Shell
      choice={choice}
      setChoice={setChoice}
      blocked={finding.approval_blocker}
      error={invalid ?? decision.error}
      busy={decision.isPending}
      onSubmit={submit}
    >
      {choice === 'approve' ? (
        <>
          <fieldset>
            <legend className="text-sm font-medium">
              Limits readers must know{' '}
              <span className="text-muted font-normal">(shown wherever the finding is used)</span>
            </legend>
            <div className="mt-2 space-y-2">
              {method.data?.qualification_tags.map((t) => (
                <div key={t.tag} className="text-sm">
                  <label className="flex items-start gap-2.5">
                    <input
                      type="checkbox"
                      checked={tags.includes(t.tag)}
                      onChange={(event) =>
                        setTags(
                          event.target.checked
                            ? [...tags, t.tag]
                            : tags.filter((tag) => tag !== t.tag),
                        )
                      }
                      className="accent-accent mt-1 size-4 shrink-0"
                    />
                    {t.caveat}
                  </label>
                  {t.takes_refs && tags.includes(t.tag) && (
                    <label className="mt-1 ml-6.5 block">
                      Numbers of the other findings, for example 12, 15
                      <input
                        name={`refs-${t.tag}`}
                        inputMode="numeric"
                        defaultValue={finding.related.map((r) => r.finding_id).join(', ')}
                        className={FIELD}
                      />
                    </label>
                  )}
                </div>
              ))}
            </div>
          </fieldset>
          <Comment hint="A comment on an approval needs at least one limit it explains." />
        </>
      ) : (
        <>
          <label className="block text-sm font-medium">
            Reason
            <select name="reason" required defaultValue="" className={FIELD}>
              <option value="" disabled>
                Choose a reason
              </option>
              {entries(REJECT_REASON).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <Comment />
        </>
      )}
    </Shell>
  )
}

export function RecommendationDecisionForm({
  recommendation: r,
}: {
  recommendation: Schemas['RecommendationDetail']
}) {
  const [choice, setChoice] = useState<Choice | null>(null)
  const decision = useDecision<RecommendationBody, Schemas['RecommendationDecisionResult']>(
    `/review/recommendations/${r.id}/decision`,
  )
  if (r.content_hash === null) return null
  const hash = r.content_hash
  return (
    <div className="space-y-4">
      <p className="text-muted text-sm">{r.decision_notice}</p>
      {decision.isSuccess && (
        <Notice tone="good" title="Decision saved" role="status">
          {decision.data.recommendation.published
            ? 'Every viewer can see this recommendation now.'
            : 'Viewers do not see this recommendation.'}
        </Notice>
      )}
      <Shell
        choice={choice}
        setChoice={setChoice}
        blocked={r.stale_reasons?.length ? 'some of its evidence is out of date' : null}
        error={decision.error}
        busy={decision.isPending}
        onSubmit={(form) => {
          if (!choice) return
          decision.mutate({
            decision: choice,
            content_hash: hash,
            expected_status: r.review_status,
            comment: comment(form),
          })
        }}
      >
        <Comment />
      </Shell>
    </div>
  )
}

export function History({ events }: { events: Schemas['ReviewEvent'][] }) {
  if (!events.length) return <p className="text-muted text-sm">Nobody has decided yet.</p>
  return (
    <ol className="space-y-4">
      {events.map((e) => (
        <li key={`${e.at}-${e.decision}`} className="text-sm">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
            <ReviewBadge status={e.decision as ReviewStatus} />
            <span className="break-all">{e.reviewer}</span>
            {e.via === 'csv' && <Badge>Imported</Badge>}
          </div>
          <p className="text-muted mt-1">{formatDateTime(e.at)}</p>
          {e.note && <p className="mt-1">{e.note.replace(/\[Q-[^\]]*\]\s*/g, '')}</p>}
        </li>
      ))}
    </ol>
  )
}
