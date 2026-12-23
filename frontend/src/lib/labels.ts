/** Every word a reader sees for a stored value. One place, plain language. */
import type { Schemas } from '../api/client'

export type Organization = Schemas['OrganizationSummary']
export type ResearchStatus = Organization['research_status']
export type Tier = NonNullable<Organization['tier']>
export type TierFilter = Tier | 'unclassified'
export type GeoScope = Organization['geo_scope']
export type Area = Schemas['CapabilityCell']['area']
export type CellState = Schemas['CapabilityCell']['state']
export type Level = Schemas['RecommendationSummary']['priority']
export type ReviewStatus = Schemas['RecommendationSummary']['review_status']
export type AiStatus = Schemas['ReviewQueueItem']['ai_status']

interface Meaning {
  label: string
  meaning: string
}

/** How far OUR research has come. Says nothing about the organization itself. */
export const RESEARCH: Record<ResearchStatus, Meaning> = {
  reviewed: {
    label: 'Reviewed evidence',
    meaning: 'A person has approved at least one finding. Other topics can still be unknown.',
  },
  awaiting_review: {
    label: 'Not enough evidence yet',
    meaning: 'Findings were collected, but nobody has approved any. They are not used.',
  },
  pages_collected: {
    label: 'Website read, no findings',
    meaning: 'We read some of its web pages, but have not recorded any findings from them.',
  },
  manual_research: {
    label: 'Needs research by hand',
    meaning: 'Its website cannot be read automatically, so a person has to look.',
  },
  not_researched: {
    label: 'Not researched',
    meaning: 'We have not looked at it yet. Nothing can be concluded, good or bad.',
  },
}

/** How well an organization fits as a comparison. Says nothing about its quality. */
export const TIER: Record<TierFilter, Meaning> = {
  core_peer: { label: 'Close peer', meaning: 'Similar mission, audience and way of working.' },
  strategic_benchmark: {
    label: 'Role model',
    meaning: 'Different in size or place, but worth learning from.',
  },
  capability_analog: {
    label: 'Similar in one area',
    meaning: 'Comparable for a specific activity only.',
  },
  potential_partner: {
    label: 'Possible partner',
    meaning: 'More useful as a partner than as a comparison.',
  },
  commercial_platform: {
    label: 'Commercial platform',
    meaning: 'A business serving a similar audience.',
  },
  low_relevance: {
    label: 'Low relevance',
    meaning: 'We rated it, and it is a weak comparison for us. That is not a judgement of quality.',
  },
  unclassified: { label: 'Not rated', meaning: 'Too little is known to rate how relevant it is.' },
}

export const GEO: Record<GeoScope, string> = {
  dmv: 'DC, Maryland, Virginia',
  us_regional: 'Regional (US)',
  national: 'National',
  international: 'International',
  unknown: 'Not known',
}

export const CELL: Record<CellState, Meaning> = {
  observed: { label: 'Current', meaning: 'Approved evidence describes it as happening now.' },
  described: { label: 'Mentioned', meaning: 'Mentioned, but it is unclear whether it happens today.' },
  historical: { label: 'Past only', meaning: 'Only past activity is described.' },
  unknown: { label: 'Not known', meaning: 'No approved evidence. A gap in our research, not in their work.' },
}

export const LEVEL: Record<Level, string> = { high: 'High', medium: 'Medium', low: 'Low' }
export const STRENGTH: Record<Schemas['RecommendationSummary']['evidence_strength'], string> = {
  strong: 'Strong',
  moderate: 'Moderate',
  limited: 'Limited',
}

export const ACTION: Record<Schemas['RecommendationSummary']['action'], Meaning> = {
  adopt: { label: 'Adopt', meaning: 'Make it part of regular work' },
  pilot: { label: 'Pilot', meaning: 'Try it on a small scale first' },
  partner: { label: 'Partner', meaning: 'Do it together with someone else' },
  monitor: { label: 'Monitor', meaning: 'Keep watching, do not start yet' },
  avoid: { label: 'Avoid', meaning: 'Better not to do this' },
}

export const REVIEW: Record<ReviewStatus, string> = {
  pending: 'Waiting for review',
  approved: 'Approved',
  rejected: 'Rejected',
}

/** Deliberately not "verified": an automated check is not a human one. */
export const AI_CHECK: Record<AiStatus, string> = {
  supported: 'AI check: supported',
  partial: 'AI check: partly supported',
  unsupported: 'AI check: not supported',
  contradicted: 'AI check: contradicted',
  needs_review: 'AI check: unclear',
}

export const DELIVERY: Record<Schemas['PublishedFinding']['delivery'], string> = {
  implemented: 'Happening now',
  historical: 'In the past',
  under_development: 'In development',
  planned: 'Planned',
  unknown: 'Unclear whether it happens today',
}

export const AREAS: Record<Area, string> = {
  artist_access_development: 'Artist development',
  funding_resilience: 'Funding diversification',
  local_promotion_events: 'Live events and paid opportunities',
  wellness_accessibility: 'Wellness and referrals',
  digital_utility_trust: 'Digital tools',
  marketing_outreach: 'Marketing and outreach',
  partnerships: 'Partnerships',
  volunteer_sustainability: 'Volunteer sustainability',
}

export const REVIEW_PRIORITY: Record<Schemas['ReviewQueueItem']['review_priority'], string> = {
  P1: 'Look first',
  P2: 'Look next',
  P3: 'Routine',
}

export const REJECT_REASON: Record<
  NonNullable<Schemas['FindingDecision']['reason']>,
  string
> = {
  not_supported_by_source: 'The source does not say this',
  outdated: 'Outdated',
  duplicate: 'Duplicate of another finding',
  wrong_area: 'Filed under the wrong topic',
  misleading: 'Misleading',
  out_of_scope: 'Not relevant for us',
  other: 'Other',
}

export const RUN_KIND: Record<string, string> = {
  research: 'Website reading',
  extraction: 'Finding extraction',
  verification: 'AI check',
  shortlist_validation: 'Shortlist check',
  embedding: 'Text comparison',
  recommendation: 'Recommendations',
  // Single tasks within a run
  map: 'Looking for pages',
  scrape: 'Reading pages',
  embed: 'Text comparison',
  extract: 'Finding extraction',
  assess: 'AI check',
}
export const RUN_STATUS: Record<string, string> = {
  succeeded: 'Finished',
  partial: 'Finished with gaps',
  failed: 'Failed',
  running: 'Running',
  pending: 'Not started',
  stopped_budget: 'Stopped at budget limit',
}

/** For values this version does not know yet: readable instead of blank. */
export function humanize(value: string): string {
  const text = value.replaceAll('_', ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

export function entries<K extends string, V>(record: Record<K, V>): [K, V][] {
  return Object.entries(record) as [K, V][]
}
