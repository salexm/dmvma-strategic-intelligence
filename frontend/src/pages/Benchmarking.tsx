import { Link } from 'react-router'
import type { Schemas } from '../api/client'
import { useBenchmark, useFindings, useMethodology, useOverview } from '../api/queries'
import { Caveats, CellLegend, cellLook, FindingCard } from '../components/bits'
import { TopicChart } from '../components/charts'
import { Drawer } from '../components/Drawer'
import { Tabs, useFilters } from '../components/filters'
import { Badge, BulletList, Card, Empty, Facts, Loaded, PageHeader, TableScroll } from '../components/ui'
import { plural } from '../lib/format'
import { CELL, humanize } from '../lib/labels'

type Benchmark = Schemas['Benchmark']
type CellData = Schemas['CapabilityCell']
const VIEWS = [
  ['matrix', 'By organization'],
  ['practices', 'By practice'],
  ['topics', 'What we can compare'],
] as const

export function BenchmarkingPage() {
  const filters = useFilters()
  const view = filters.oneOf('view', ['matrix', 'practices', 'topics']) || 'matrix'
  const benchmark = useBenchmark()
  const method = useMethodology()
  return (
    <>
      <PageHeader
        title="Benchmarking"
        intro="What comparable organizations say they do, topic by topic. It shows activity, not quality, and nobody is ranked."
      />
      <div className="mb-5">
        <Tabs
          label="View"
          value={view}
          options={VIEWS}
          onChange={(v) => filters.set({ view: v === 'matrix' ? '' : v, cell: '' })}
        />
      </div>
      <Loaded query={benchmark} what="Loading the comparison">
        {(data) =>
          !data.cells.length ? (
            <Card>
              <Empty title="Nothing to compare yet">
                The comparison starts once findings have been approved.
              </Empty>
            </Card>
          ) : (
            <div className="space-y-6">
              {view === 'matrix' && <Matrix data={data} />}
              {view === 'practices' && <Practices data={data} />}
              {view === 'topics' && (
                <Card
                  title="Topics we can compare"
                  intro={
                    method.data &&
                    `A topic counts as comparable with at least ${method.data.area_minimum_facts} distinct findings from ${method.data.area_minimum_organizations} organizations.`
                  }
                >
                  <TopicChart
                    areas={data.areas}
                    minimum={method.data?.area_minimum_organizations}
                  />
                </Card>
              )}
              <Card title="How to read this">
                <BulletList items={data.notes} />
              </Card>
            </div>
          )
        }
      </Loaded>
    </>
  )
}

function Matrix({ data }: { data: Benchmark }) {
  const filters = useFilters()
  const organizations = [...new Map(data.cells.map((c) => [c.org_id, c.org_name]))]
  const cells = new Map(data.cells.map((c) => [`${c.org_id}-${c.area}`, c]))
  const open = cells.get(filters.get('cell'))
  return (
    <Card
      title="Organizations and topics"
      intro="Select a cell to see the evidence behind it."
      actions={<CellLegend />}
    >
      <div
        className="border-line overflow-x-auto rounded-lg border"
        tabIndex={0}
        role="region"
        aria-label="Comparison table, scrolls sideways"
      >
        <table className="w-full min-w-[1020px] border-separate border-spacing-0.5 text-sm">
          <thead>
            <tr>
              <th scope="col" className="sticky left-0 z-10 bg-white p-2 text-left font-medium">
                Organization
              </th>
              {data.areas.map((a) => (
                <th key={a.area} scope="col" className="w-[10%] p-2 text-left align-bottom font-medium">
                  {a.label}
                  {!a.sufficient && (
                    <span className="text-muted block text-xs font-normal">Too little known</span>
                  )}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {organizations.map(([id, name]) => (
              <tr key={id}>
                <th
                  scope="row"
                  className="sticky left-0 z-10 max-w-52 min-w-40 bg-white p-2 text-left font-medium"
                >
                  <Link to={`/organizations/${id}`} className="hover:underline">
                    {name}
                  </Link>
                </th>
                {data.areas.map((a) => {
                  const cell = cells.get(`${id}-${a.area}`)
                  if (!cell) return <td key={a.area} />
                  return (
                    <td key={a.area} className="p-0">
                      <button
                        type="button"
                        aria-label={`${name}, ${a.label}: ${describe(cell)}`}
                        onClick={() => filters.set({ cell: `${id}-${a.area}` })}
                        className={`h-14 w-full rounded-md px-2 text-left leading-tight transition-shadow hover:ring-2 hover:ring-black/40 ${cellLook(cell.state, cell.maturity === 'multiple_practices')}`}
                      >
                        <span className="font-medium">{CELL[cell.state].label}</span>
                        <span className="block text-xs">{detail(cell)}</span>
                      </button>
                    </td>
                  )
                })}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <Missing shown={organizations.length} />
      {open && (
        <Drawer
          key={filters.get('cell')}
          title={open.org_name}
          subtitle={data.areas.find((a) => a.area === open.area)?.label}
          onClose={() => filters.set({ cell: '' })}
        >
          <CellDetail cell={open} />
        </Drawer>
      )}
    </Card>
  )
}

function detail(c: CellData): string {
  if (c.state === 'unknown') return c.unreviewed_findings ? `${c.unreviewed_findings} to review` : ''
  return c.maturity === 'multiple_practices'
    ? plural(c.practices.length, 'practice')
    : plural(c.evidence_units, 'finding')
}
const describe = (c: CellData) => [CELL[c.state].label, detail(c)].filter(Boolean).join(', ')

/** Who is not in the table, and why: absence must not look like a bad result. */
function Missing({ shown }: { shown: number }) {
  const { data } = useOverview()
  if (!data) return null
  const count = (key: string) =>
    data.organizations.by_research_status.find((c) => c.value === key)?.count ?? 0
  const rest = data.organizations.total - shown
  if (rest <= 0) return null
  return (
    <p className="text-muted mt-4 text-sm">
      {plural(rest, 'organization')} {rest === 1 ? 'is' : 'are'} not shown because there are no
      findings to compare, not because of a low rating:{' '}
      <Link to="/organizations?research=not_researched" className="text-accent underline">
        {count('not_researched')} not researched
      </Link>
      ,{' '}
      <Link to="/organizations?research=pages_collected" className="text-accent underline">
        {count('pages_collected')} read without findings
      </Link>
      ,{' '}
      <Link to="/organizations?research=manual_research" className="text-accent underline">
        {count('manual_research')} needing research by hand
      </Link>
      .
    </p>
  )
}

function CellDetail({ cell }: { cell: CellData }) {
  const findings = useFindings(
    { org_id: cell.org_id, area: cell.area, page_size: 50 },
    cell.finding_ids.length > 0,
  )
  return (
    <div className="space-y-6">
      <div>
        <span
          className={`inline-block rounded-md px-2.5 py-1 font-medium ${cellLook(cell.state, cell.maturity === 'multiple_practices')}`}
        >
          {CELL[cell.state].label}
        </span>
        <p className="mt-2">{CELL[cell.state].meaning}</p>
        <p className="text-muted mt-1 text-sm">{cell.rationale}</p>
      </div>
      {cell.state !== 'unknown' && (
        <Facts
          items={[
            ['How sure can we be?', cell.confidence ? humanize(cell.confidence) : 'Not known'],
            ['Amount of evidence', `${plural(cell.evidence_units, 'distinct finding')}, ${plural(cell.source_pages, 'page')}`],
          ]}
        />
      )}
      {cell.practices.length > 0 && (
        <div>
          <h3 className="mb-2 font-semibold">Practices described</h3>
          <p className="flex flex-wrap gap-1.5">
            {cell.practices.map((p) => (
              <Badge key={p.practice}>
                {p.label}
                {p.delivery === 'historical' && ' (past)'}
                {p.delivery === 'unknown' && ' (unclear)'}
              </Badge>
            ))}
          </p>
        </div>
      )}
      <Caveats items={cell.caveats} />
      {cell.unreviewed_findings > 0 && (
        <p className="text-muted text-sm">
          {plural(cell.unreviewed_findings, 'more finding')} on this topic{' '}
          {cell.unreviewed_findings === 1 ? 'has' : 'have'} not been reviewed and{' '}
          {cell.unreviewed_findings === 1 ? 'is' : 'are'} not used.
        </p>
      )}
      {cell.finding_ids.length > 0 && (
        <div>
          <h3 className="mb-3 font-semibold">Evidence</h3>
          <Loaded query={findings} what="Loading evidence">
            {(page) => page.items.map((f) => <FindingCard key={f.id} finding={f} />)}
          </Loaded>
        </div>
      )}
      <Link to={`/organizations/${cell.org_id}`} className="text-accent inline-block underline">
        Open the organization
      </Link>
    </div>
  )
}

function Practices({ data }: { data: Benchmark }) {
  const names = new Map(data.areas.map((a) => [a.area, a.label]))
  const rows = [...data.practices].sort(
    (a, b) => b.current_peers.length - a.current_peers.length || a.label.localeCompare(b.label),
  )
  return (
    <Card
      title="Practices we found"
      intro="Only practices described in approved evidence. Others may exist that we have not seen."
    >
      {rows.length ? (
        <TableScroll label="Practices">
          <table className="w-full min-w-[720px]">
            <thead>
              <tr className="border-line text-muted border-b text-left text-sm">
                {['Practice', 'Topic', 'Happening now', 'In the past, or unclear'].map((h) => (
                  <th key={h} scope="col" className="pr-4 pb-2.5 font-medium">
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((p) => (
                <tr key={`${p.area}-${p.practice}`} className="border-line border-b align-top last:border-0">
                  <th scope="row" className="py-3 pr-4 text-left font-medium">
                    {p.label}
                  </th>
                  <td className="text-muted py-3 pr-4 text-sm">{names.get(p.area)}</td>
                  <td className="py-3 pr-4 text-sm">{p.current_peers.join(', ') || '–'}</td>
                  <td className="text-muted py-3 text-sm">{p.other_peers.join(', ') || '–'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </TableScroll>
      ) : (
        <Empty title="No practices recognized yet" />
      )}
    </Card>
  )
}
