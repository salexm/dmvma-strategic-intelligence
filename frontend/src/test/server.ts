import { vi } from 'vitest'
import type { Schemas } from '../api/client'

/** A pretend API. Everything in it is invented. */
export interface Call {
  method: string
  path: string
  query: URLSearchParams
  body: unknown
  token: string | null
}
type Answer = object | ((call: Call) => object | Promise<object>)
export class Status {
  constructor(
    readonly status: number,
    readonly body: unknown = null,
  ) {}
}
export const problem = (status: number, code: string, message: string, details: string[] = []) =>
  new Status(status, { error: { code, message, details }, request_id: null })

export const META: Schemas['Meta'] = {
  mode: 'demo',
  demo_notice: 'Demonstration only. All invented.',
  demo_reset_minutes: 30,
  reviews_enabled: true,
}
export const page = <T>(items: T[], total = items.length) => ({
  items,
  total,
  page: 1,
  page_size: 20,
})

export function serve(answers: Record<string, Answer>): Call[] {
  const calls: Call[] = []
  const known: Record<string, Answer> = {
    'GET /meta': META,
    'POST /demo/session': (call: Call) => ({
      access_token: `token-${(call.body as { role: string }).role}`,
    }),
    'GET /me': (call: Call) => ({
      user_id: 'u1',
      email: 'demo@example.org',
      role: call.token?.replace('token-', '') ?? 'viewer',
    }),
    ...answers,
  }
  vi.stubGlobal('fetch', async (input: string, init: RequestInit = {}) => {
    const url = new URL(input)
    const call: Call = {
      method: init.method ?? 'GET',
      path: url.pathname.replace('/api/v1', ''),
      query: url.searchParams,
      body: init.body ? JSON.parse(String(init.body)) : undefined,
      token: new Headers(init.headers).get('Authorization')?.replace('Bearer ', '') ?? null,
    }
    calls.push(call)
    const answer = known[`${call.method} ${call.path}`]
    if (!answer) throw new Error(`No answer for ${call.method} ${call.path}`)
    const result: unknown = typeof answer === 'function' ? await answer(call) : answer
    if (result instanceof Status) {
      return result.status === 204
        ? new Response(null, { status: 204 })
        : new Response(JSON.stringify(result.body), { status: result.status })
    }
    return new Response(JSON.stringify(result), { status: 200 })
  })
  return calls
}

export const organization = (
  change: Partial<Schemas['OrganizationSummary']> = {},
): Schemas['OrganizationSummary'] => ({
  id: 1,
  name: 'Paper Lantern Club',
  org_type: null,
  location: null,
  geo_scope: 'unknown',
  website: null,
  operating_status: 'unknown',
  tier: null,
  rank: null,
  relevance_score: null,
  relevance_coverage: null,
  research_status: 'not_researched',
  shortlisted: false,
  pages_collected: 0,
  findings_collected: 0,
  findings_approved: 0,
  last_seen: null,
  ...change,
})

export const finding = (change: Partial<Schemas['ReviewFinding']> = {}): Schemas['ReviewFinding'] => ({
  id: 12,
  org_id: 1,
  org_name: 'Paper Lantern Club',
  claim: 'Lanterns are lent for one week.',
  excerpt: 'We lend lanterns for one week.',
  category: 'program',
  area: 'partnerships',
  delivery_status: 'implemented',
  ai_status: 'supported',
  review_status: 'pending',
  review_priority: 'P1',
  evidence_state: 'current',
  priority_reasons: [],
  source_url: 'https://lanterns.example.org/',
  approval_blocker: null,
  assessments: [],
  cited_by: [],
  content_hash: 'a'.repeat(64),
  dates: [],
  duplicate_kind: null,
  evidence: [],
  excluded_reason: null,
  flags: [],
  history: [],
  inferred: false,
  metrics: [],
  related: [],
  review_note: null,
  reviewed_at: null,
  reviewed_by: null,
  uncertainty: null,
  used_in_benchmark: false,
  ...change,
})

export const METHOD = {
  area_minimum_facts: 4,
  area_minimum_organizations: 2,
  qualification_tags: [
    { tag: 'Q-OFFER', caveat: 'Describes an offer only.', takes_refs: false },
    { tag: 'Q-SAME', caveat: 'Repeats another finding.', takes_refs: true },
  ],
}
