import type { ReactNode } from 'react'
import { useState } from 'react'
import { Link } from 'react-router'
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
  Legend,
  ReferenceLine,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from 'recharts'
import type { Schemas } from '../api/client'
import { formatDate, formatNumber } from '../lib/format'
import { RESEARCH, RUN_KIND, entries, humanize, type ResearchStatus } from '../lib/labels'
import { Button, TableScroll } from './ui'

const INK = { text: '#586373', grid: '#e7e9ed', axis: '#c2c7cf' }
const TICK = { fill: INK.text, fontSize: 13 }

/** Every chart can be read as a table: for screen readers, printing and exact values. */
export function ChartWithTable({
  chart,
  columns,
  rows,
  caption,
}: {
  chart: ReactNode
  caption: string
  columns: string[]
  rows: (string | number)[][]
}) {
  const [table, setTable] = useState(false)
  return (
    <figure>
      {table ? (
        <TableScroll label={caption}>
          <table className="w-full text-sm">
            <caption className="sr-only">{caption}</caption>
            <thead>
              <tr className="border-line text-muted border-b text-left">
                {columns.map((c) => (
                  <th key={c} scope="col" className="py-2 pr-4 font-medium">
                    {c}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => (
                <tr key={row.join('|')} className="border-line border-b last:border-0">
                  {row.map((value, i) => (
                    <td key={columns[i]} className="py-2 pr-4 tabular-nums">
                      {value}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </TableScroll>
      ) : (
        <div role="img" aria-label={`${caption}. Use “Show as table” for the values.`}>
          {chart}
        </div>
      )}
      <Button kind="quiet" className="mt-2 -ml-4" onClick={() => setTable(!table)}>
        {table ? 'Show as chart' : 'Show as table'}
      </Button>
    </figure>
  )
}

function Tip({ title, lines }: { title: string; lines: [string, string][] }) {
  return (
    <div className="border-line max-w-72 rounded-lg border bg-white px-3 py-2 text-sm shadow-lg">
      <p className="text-muted">{title}</p>
      {lines.map(([value, name]) => (
        <p key={name}>
          <strong>{value}</strong> {name}
        </p>
      ))}
    </div>
  )
}

export function TopicChart({
  areas,
  minimum,
}: {
  areas: Schemas['AreaSummary'][]
  minimum: number | undefined
}) {
  const data = [...areas].sort((a, b) => b.peers_with_evidence - a.peers_with_evidence)
  const step = Math.ceil(Math.max((minimum ?? 1) + 1, ...data.map((a) => a.peers_with_evidence)) / 5)
  const ticks = [0, 1, 2, 3, 4, 5].map((n) => n * step)
  return (
    <ChartWithTable
      caption="Organizations with approved evidence, per topic"
      columns={['Topic', 'Organizations', 'Distinct findings', 'Enough to compare?']}
      rows={data.map((a) => [
        a.label,
        a.peers_with_evidence,
        a.evidence_units,
        a.sufficient ? 'Yes' : 'Not yet',
      ])}
      chart={
        <>
          <ul className="mb-2 flex flex-wrap gap-x-5 gap-y-1 text-sm" aria-hidden>
            <li className="flex items-center gap-2">
              <span className="bg-level-3 size-3 rounded-sm" /> Enough to compare
            </li>
            <li className="flex items-center gap-2">
              <span className="size-3 rounded-sm bg-[#a7adb7]" /> Too little known
            </li>
          </ul>
          <ResponsiveContainer width="100%" height={data.length * 38 + 48}>
            <BarChart data={data} layout="vertical" margin={{ top: 18, right: 28, bottom: 4, left: 0 }}>
              <CartesianGrid horizontal={false} stroke={INK.grid} />
              <XAxis
                type="number"
                ticks={ticks}
                tick={TICK}
                tickLine={false}
                axisLine={false}
                domain={[0, 5 * step]}
              />
              <YAxis
                type="category"
                dataKey="label"
                width={172}
                tick={TICK}
                tickLine={false}
                axisLine={{ stroke: INK.axis }}
              />
              <Tooltip
                cursor={{ fill: '#17202c', fillOpacity: 0.05 }}
                content={({ active, payload }) => {
                  const a = payload[0]?.payload as Schemas['AreaSummary'] | undefined
                  return active && a ? (
                    <Tip
                      title={a.label}
                      lines={[
                        [String(a.peers_with_evidence), 'organizations with approved evidence'],
                        [String(a.evidence_units), 'distinct findings'],
                      ]}
                    />
                  ) : null
                }}
              />
              <Bar dataKey="peers_with_evidence" barSize={18} radius={[0, 4, 4, 0]} isAnimationActive={false}>
                {data.map((a) => (
                  <Cell key={a.area} fill={a.sufficient ? '#2370cd' : '#a7adb7'} />
                ))}
                <LabelList dataKey="peers_with_evidence" position="right" fill="#17202c" fontSize={13} />
              </Bar>
              {minimum !== undefined && (
                <ReferenceLine
                  x={minimum}
                  stroke={INK.text}
                  strokeWidth={1.5}
                  strokeDasharray="6 4"
                  label={{ value: `Minimum: ${minimum}`, position: 'top', fill: INK.text, fontSize: 12 }}
                />
              )}
            </BarChart>
          </ResponsiveContainer>
        </>
      }
    />
  )
}

const RESEARCH_FILL: Record<ResearchStatus, string> = {
  reviewed: 'bg-level-4',
  awaiting_review: 'bg-level-3',
  pages_collected: 'bg-level-1',
  manual_research: 'bg-[#868e9a]',
  not_researched: 'bg-[#cdd2d9]',
}

export function ResearchProgress({ counts }: { counts: Schemas['Count'][] }) {
  const count = new Map(counts.map((c) => [c.value, c.count]))
  const total = counts.reduce((sum, c) => sum + c.count, 0)
  const rows = entries(RESEARCH).map(([key, text]) => ({ key, ...text, n: count.get(key) ?? 0 }))
  return (
    <>
      <div aria-hidden className="mb-4 flex h-2.5 gap-0.5 overflow-hidden rounded-full">
        {rows
          .filter((r) => r.n)
          .map((r) => (
            <span
              key={r.key}
              className={RESEARCH_FILL[r.key]}
              style={{ flexGrow: r.n, minWidth: 4 }}
              title={`${r.label}: ${r.n}`}
            />
          ))}
      </div>
      <ul className="divide-line divide-y">
        {rows.map((r) => (
          <li key={r.key}>
            <Link
              to={`/organizations?research=${r.key}`}
              title={r.meaning}
              className="hover:bg-accent-soft -mx-2 flex min-h-11 items-center gap-3 rounded-lg px-2"
            >
              <span aria-hidden className={`size-3 shrink-0 rounded-sm ${RESEARCH_FILL[r.key]}`} />
              <span className="grow">{r.label}</span>
              <span className="font-semibold tabular-nums">{r.n}</span>
              <span className="text-muted w-11 text-right text-sm tabular-nums">
                {total ? Math.round((r.n / total) * 100) : 0}%
              </span>
            </Link>
          </li>
        ))}
      </ul>
    </>
  )
}

export function RunsChart({ runs }: { runs: Schemas['ResearchRun'][] }) {
  const data = [...runs]
    .sort((a, b) => a.started_at.localeCompare(b.started_at))
    .map((r) => ({
      name: `${formatDate(r.started_at).replace(/, \d{4}$/, '')} · #${r.id}`,
      kind: RUN_KIND[r.kind] ?? humanize(r.kind),
      sent: r.usage.requests,
      cached: r.usage.cache_hits,
    }))
  return (
    <ChartWithTable
      caption="Requests per research run"
      columns={['Run', 'Type', 'Sent to a provider', 'Answered from storage']}
      rows={data.map((d) => [d.name, d.kind, d.sent, d.cached])}
      chart={
        <ResponsiveContainer width="100%" height={280}>
          <BarChart data={data} margin={{ top: 8, right: 8, bottom: 0, left: 0 }}>
            <CartesianGrid vertical={false} stroke={INK.grid} />
            <XAxis dataKey="name" tick={TICK} tickLine={false} axisLine={{ stroke: INK.axis }} />
            <YAxis width={44} allowDecimals={false} tick={TICK} tickLine={false} axisLine={false} />
            <Tooltip
              cursor={{ fill: '#17202c', fillOpacity: 0.05 }}
              content={({ active, payload }) => {
                const d = payload[0]?.payload as (typeof data)[number] | undefined
                return active && d ? (
                  <Tip
                    title={`${d.name}, ${d.kind}`}
                    lines={[
                      [formatNumber(d.sent), 'sent to a provider (may cost money)'],
                      [formatNumber(d.cached), 'answered from storage (free)'],
                    ]}
                  />
                ) : null
              }}
            />
            <Legend
              verticalAlign="top"
              align="left"
              height={34}
              iconType="square"
              iconSize={12}
              formatter={(text: string) => <span className="text-ink text-sm">{text}</span>}
            />
            <Bar dataKey="sent" name="Sent to a provider" stackId="r" fill="#257de0" stroke="#fff" strokeWidth={2} maxBarSize={24} isAnimationActive={false} />
            <Bar dataKey="cached" name="Answered from storage" stackId="r" fill="#f47230" stroke="#fff" strokeWidth={2} maxBarSize={24} radius={[4, 4, 0, 0]} isAnimationActive={false} />
          </BarChart>
        </ResponsiveContainer>
      }
    />
  )
}

export function Tile({
  label,
  value,
  note,
  to,
}: {
  label: string
  value: string
  note: string
  to?: string
}) {
  const body = (
    <>
      <span className="text-muted block text-sm">{label}</span>
      <span className="mt-1 block text-3xl font-semibold tracking-tight">{value}</span>
      <span className="text-muted mt-1 block text-sm">{note}</span>
    </>
  )
  const look = 'border-line block rounded-xl border bg-white p-4 sm:p-5'
  return to ? (
    <Link to={to} className={`${look} hover:border-accent transition-colors`}>
      {body}
    </Link>
  ) : (
    <div className={look}>{body}</div>
  )
}

/** 0–3 rating. `null` is written out: an empty bar would look like the lowest score. */
export function RatingBar({ label, value }: { label: string; value: number | null }) {
  return (
    <div className="flex items-center justify-between gap-4">
      <span>{label}</span>
      {value === null ? (
        <span className="text-muted text-sm">Not known</span>
      ) : (
        <span className="flex items-center gap-2 text-sm">
          <span aria-hidden className="flex gap-0.5">
            {[1, 2, 3].map((n) => (
              <span
                key={n}
                className={`h-2.5 w-6 rounded-sm ${n <= Math.round(value) ? 'bg-level-3' : 'bg-line'}`}
              />
            ))}
          </span>
          <span className="w-12 text-right tabular-nums">{formatNumber(value)} of 3</span>
        </span>
      )}
    </div>
  )
}

