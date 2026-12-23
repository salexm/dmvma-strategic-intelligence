import { Star } from 'lucide-react'
import { Link } from 'react-router'
import { useOrganizations } from '../api/queries'
import { evidenceSummary, Relevance, ResearchBadge, StatusGuide } from '../components/bits'
import { FilterBar, SearchFilter, SelectFilter, useFilters } from '../components/filters'
import { Card, Empty, Loaded, PageHeader, Pagination } from '../components/ui'
import { formatDate } from '../lib/format'
import { entries, GEO, RESEARCH, TIER, type Organization } from '../lib/labels'

const PAGE_SIZE = 20
const SORT = [
  ['rank', 'Most relevant first'],
  ['name', 'Name'],
  ['findings', 'Most findings first'],
] as const
const keys = <K extends string>(record: Record<K, unknown>) => Object.keys(record) as K[]

export function OrganizationsPage() {
  const filters = useFilters()
  const q = filters.get('q').slice(0, 100)
  const tier = filters.oneOf('relevance', keys(TIER))
  const research = filters.oneOf('research', keys(RESEARCH))
  const geo = filters.oneOf('area', keys(GEO))
  const shortlisted = filters.get('shortlisted') === 'true'
  const sort = filters.oneOf('sort', ['rank', 'name', 'findings']) || 'rank'
  const organizations = useOrganizations({
    q,
    tier,
    research_status: research,
    geo_scope: geo,
    shortlisted: shortlisted || null,
    sort,
    page: filters.page,
    page_size: PAGE_SIZE,
  })
  return (
    <>
      <PageHeader
        title="Organizations"
        intro="Everyone on our list. Relevance says how good a comparison an organization is for us, not how good the organization is."
      />
      <StatusGuide />
      <FilterBar
        active={Boolean(q || tier || research || geo || shortlisted)}
        onClear={() => filters.set({ q: '', relevance: '', research: '', area: '', shortlisted: '' })}
      >
        <SearchFilter label="Search by name" value={q} onChange={(v) => filters.set({ q: v }, true)} />
        <SelectFilter
          label="Research"
          value={research}
          options={entries(RESEARCH).map(([k, v]) => [k, v.label] as const)}
          onChange={(v) => filters.set({ research: v })}
        />
        <SelectFilter
          label="Relevance"
          value={tier}
          options={entries(TIER).map(([k, v]) => [k, v.label] as const)}
          onChange={(v) => filters.set({ relevance: v })}
        />
        <SelectFilter
          label="Where it works"
          value={geo}
          options={entries(GEO)}
          onChange={(v) => filters.set({ area: v })}
        />
        <SelectFilter
          label="Sort by"
          value={sort}
          all={null}
          options={SORT}
          onChange={(v) => filters.set({ sort: v === 'rank' ? '' : v })}
        />
        <label className="flex min-h-10 items-center gap-2 text-sm font-medium">
          <input
            type="checkbox"
            checked={shortlisted}
            onChange={(event) => filters.set({ shortlisted: event.target.checked ? 'true' : '' })}
            className="accent-accent size-4.5"
          />
          Shortlist only
        </label>
      </FilterBar>
      <Card>
        <Loaded query={organizations} what="Loading organizations">
          {(page) => (
            <>
              {page.items.length ? (
                <Results items={page.items} />
              ) : (
                <Empty title="No organization matches">
                  Try a different name, or clear a filter.
                </Empty>
              )}
              <Pagination
                page={filters.page}
                pageSize={PAGE_SIZE}
                total={page.total}
                noun="organization"
                onPage={(n) => filters.set({ page: String(n) })}
              />
            </>
          )}
        </Loaded>
      </Card>
    </>
  )
}

function Name({ o }: { o: Organization }) {
  return (
    <>
      <Link to={`/organizations/${o.id}`} className="font-semibold hover:underline">
        {o.name}
      </Link>
      {o.shortlisted && (
        <Star
          size={14}
          className="text-accent mb-0.5 ml-1.5 inline fill-current"
          aria-label="On the shortlist"
        />
      )}
      <span className="text-muted block text-sm">
        {[o.org_type, o.location ?? GEO[o.geo_scope]].filter(Boolean).join(' · ')}
      </span>
    </>
  )
}

function Results({ items }: { items: Organization[] }) {
  return (
    <>
      <table className="hidden w-full lg:table">
        <thead>
          <tr className="border-line text-muted border-b text-left text-sm">
            {['Organization', 'Relevance for us', 'Our research', 'Evidence', 'Last read'].map((h) => (
              <th key={h} scope="col" className="pr-4 pb-2.5 font-medium">
                {h}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {items.map((o) => (
            <tr key={o.id} className="border-line border-b align-top">
              <td className="py-3 pr-4">
                <Name o={o} />
              </td>
              <td className="py-3 pr-4">
                <Relevance tier={o.tier} rank={o.rank} />
              </td>
              <td className="py-3 pr-4">
                <ResearchBadge status={o.research_status} />
              </td>
              <td className="py-3 pr-4 text-sm">{evidenceSummary(o)}</td>
              <td className="text-muted py-3 text-sm">
                {o.last_seen ? formatDate(o.last_seen) : 'Never'}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <ul className="divide-line divide-y lg:hidden">
        {items.map((o) => (
          <li key={o.id} className="py-4 first:pt-0">
            <Name o={o} />
            <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1.5">
              <ResearchBadge status={o.research_status} />
              <Relevance tier={o.tier} rank={o.rank} />
              <span className="text-muted text-sm">{evidenceSummary(o)}</span>
            </div>
          </li>
        ))}
      </ul>
    </>
  )
}
