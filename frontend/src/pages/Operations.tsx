import { Link } from 'react-router'
import type { Schemas } from '../api/client'
import { useFreshness, useRuns, useUsage } from '../api/queries'
import { RunsChart, Tile } from '../components/charts'
import { Tabs, useFilters } from '../components/filters'
import { Badge, BulletList, Card, Empty, Loaded, PageHeader, Pagination, TableScroll } from '../components/ui'
import { formatDate, formatDateTime, formatNumber, formatPercent, formatUsd, plural } from '../lib/format'
import { humanize, RUN_KIND, RUN_STATUS } from '../lib/labels'

const PAGE_SIZE = 10

export function OperationsPage() {
  const usage = useUsage()
  return (
    <>
      <PageHeader
        title="Research operations"
        intro="What the research has cost and how recent it is. This page only shows records: it cannot start research or spend money."
      />
      <div className="space-y-6">
        <Loaded query={usage} what="Loading usage">
          {({ total, cache_hit_rate, lines, notes }) => (
            <div className="space-y-6">
              <div className="grid grid-cols-2 gap-3 sm:gap-4 xl:grid-cols-4">
                <Tile
                  label="AI cost so far"
                  value={formatUsd(total.openai_estimated_usd)}
                  note="Estimated from list prices"
                />
                <Tile
                  label="Website-reading credits"
                  value={formatNumber(total.firecrawl_credits)}
                  note="Used at Firecrawl"
                />
                <Tile
                  label="Requests sent"
                  value={formatNumber(total.requests)}
                  note={total.failed ? `${formatNumber(total.failed)} failed` : 'None failed'}
                />
                <Tile
                  label="Answered from storage"
                  value={formatPercent(cache_hit_rate)}
                  note="Free: we already had the answer"
                />
              </div>
              <Runs />
              <UsageTable lines={lines} notes={notes} />
            </div>
          )}
        </Loaded>
        <FreshnessTable />
      </div>
    </>
  )
}

function Runs() {
  const filters = useFilters()
  const show = filters.oneOf('runs', ['real', 'planned']) || 'real'
  const runs = useRuns({ dry_run: show === 'planned', page: filters.page, page_size: PAGE_SIZE })
  return (
    <Card
      title="Research runs"
      actions={
        <Tabs
          label="Which runs"
          value={show}
          options={[
            ['real', 'Carried out'],
            ['planned', 'Planned only'],
          ]}
          onChange={(v) => filters.set({ runs: v === 'real' ? '' : v })}
        />
      }
    >
      <Loaded query={runs} what="Loading runs">
        {(page) =>
          page.items.length ? (
            <>
              {show === 'real' && page.items.some((r) => r.usage.requests + r.usage.cache_hits > 0) && (
                <RunsChart runs={page.items} />
              )}
              <TableScroll label="Research runs">
                <table className="w-full min-w-[640px]">
                  <thead>
                    <tr className="border-line text-muted border-b text-left text-sm">
                      {['Run', 'Started', 'Result', 'Credits', 'AI cost'].map((h) => (
                        <th key={h} scope="col" className="pr-4 pb-2.5 font-medium">
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {page.items.map((r) => (
                      <tr key={r.id} className="border-line border-b last:border-0">
                        <td className="py-3 pr-4 font-medium">
                          {RUN_KIND[r.kind] ?? humanize(r.kind)}{' '}
                          <span className="text-muted font-normal">#{r.id}</span>
                        </td>
                        <td className="py-3 pr-4 text-sm">{formatDateTime(r.started_at)}</td>
                        <td className="py-3 pr-4">
                          <RunStatus status={r.status} />
                        </td>
                        <td className="py-3 pr-4 tabular-nums">
                          {formatNumber(r.usage.firecrawl_credits)}
                        </td>
                        <td className="py-3 tabular-nums">{formatUsd(r.usage.openai_estimated_usd)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableScroll>
              <Pagination
                page={filters.page}
                pageSize={PAGE_SIZE}
                total={page.total}
                noun="run"
                onPage={(n) => filters.set({ page: String(n) })}
              />
            </>
          ) : (
            <Empty title="No runs of this kind" />
          )
        }
      </Loaded>
    </Card>
  )
}

function RunStatus({ status }: { status: string }) {
  const tone =
    status === 'succeeded' ? 'good' : status === 'failed' ? 'bad' : status === 'running' ? 'accent' : 'warn'
  return <Badge tone={tone}>{RUN_STATUS[status] ?? humanize(status)}</Badge>
}

function UsageTable({ lines, notes }: { lines: Schemas['UsageLine'][]; notes: string[] }) {
  return (
    <Card title="Where the budget went">
      {lines.length ? (
        <TableScroll label="Budget">
          <table className="w-full min-w-[560px]">
            <thead>
              <tr className="border-line text-muted border-b text-left text-sm">
                {['Service', 'Task', 'Requests', 'Credits', 'AI cost'].map((h) => (
                  <th key={h} scope="col" className="pr-4 pb-2.5 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {lines.map((l) => (
                <tr
                  key={`${l.provider}-${l.operation}-${l.model}`}
                  className="border-line border-b last:border-0"
                >
                  <td className="py-3 pr-4 font-medium">
                    {l.provider === 'openai' ? 'OpenAI' : 'Firecrawl'}
                    {l.model && <span className="text-muted block text-sm font-normal">{l.model}</span>}
                  </td>
                  <td className="py-3 pr-4">{RUN_KIND[l.operation] ?? humanize(l.operation)}</td>
                  <td className="py-3 pr-4 tabular-nums">{formatNumber(l.usage.requests)}</td>
                  <td className="py-3 pr-4 tabular-nums">
                    {l.provider === 'openai' ? '–' : formatNumber(l.usage.firecrawl_credits)}
                  </td>
                  <td className="py-3 tabular-nums">
                    {l.provider === 'openai' ? formatUsd(l.usage.openai_estimated_usd) : '–'}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableScroll>
      ) : (
        <Empty title="Nothing has been spent yet" />
      )}
      <BulletList items={notes} />
    </Card>
  )
}

function FreshnessTable() {
  const freshness = useFreshness()
  return (
    <Card title="How recent our information is">
      <Loaded query={freshness} what="Loading dates">
        {(data) => {
          const old = data.organizations.filter((o) => !o.fresh).length
          return data.organizations.length ? (
            <>
              <p className="mb-4">
                {old
                  ? `${plural(old, 'organization')} ${old === 1 ? 'has' : 'have'} pages read more than ${formatNumber(data.fresh_days)} days ago.`
                  : `Every page was read within the last ${formatNumber(data.fresh_days)} days.`}
                {data.stale_findings > 0 &&
                  ` ${plural(data.stale_findings, 'finding')} no longer ${data.stale_findings === 1 ? 'matches' : 'match'} the current page.`}
              </p>
              <TableScroll label="Age of our information">
                <table className="w-full min-w-[560px]">
                  <thead>
                    <tr className="border-line text-muted border-b text-left text-sm">
                      {['Organization', 'Pages', 'Oldest', 'Newest', 'Status'].map((h) => (
                        <th key={h} scope="col" className="pr-4 pb-2.5 font-medium">
                          {h}
                        </th>
                      ))}
                    </tr>
                  </thead>
                  <tbody>
                    {data.organizations.map((o) => (
                      <tr key={o.org_id} className="border-line border-b last:border-0">
                        <td className="py-2.5 pr-4 font-medium">
                          <Link to={`/organizations/${o.org_id}`} className="hover:underline">
                            {o.org_name}
                          </Link>
                        </td>
                        <td className="py-2.5 pr-4 tabular-nums">{o.pages}</td>
                        <td className="py-2.5 pr-4 text-sm">{formatDate(o.oldest_seen)}</td>
                        <td className="py-2.5 pr-4 text-sm">{formatDate(o.latest_seen)}</td>
                        <td className="py-2.5">
                          <Badge tone={o.fresh ? 'good' : 'warn'}>
                            {o.fresh ? 'Recent' : 'Due for a refresh'}
                          </Badge>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </TableScroll>
            </>
          ) : (
            <Empty title="No web pages have been read yet" />
          )
        }}
      </Loaded>
    </Card>
  )
}
