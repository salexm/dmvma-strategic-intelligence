import {
  AlertTriangle,
  Check,
  ChevronLeft,
  ChevronRight,
  Clock,
  ExternalLink,
  Info,
  X,
} from 'lucide-react'
import { useEffect, type ButtonHTMLAttributes, type ReactNode } from 'react'
import { ApiError } from '../api/client'
import { hostName, plural, webLink } from '../lib/format'
import { REVIEW, type ReviewStatus } from '../lib/labels'

const BUTTON = {
  primary: 'bg-accent text-white hover:bg-accent-strong border-transparent',
  secondary: 'bg-white border-line-strong hover:bg-accent-soft',
  danger: 'bg-white text-bad border-bad hover:bg-bad-soft',
  quiet: 'border-transparent text-accent hover:bg-accent-soft',
}

export function Button({
  kind = 'secondary',
  className = '',
  type = 'button',
  ...rest
}: ButtonHTMLAttributes<HTMLButtonElement> & { kind?: keyof typeof BUTTON }) {
  return (
    <button
      type={type}
      className={`inline-flex min-h-10 items-center gap-2 rounded-lg border px-4 py-2 text-sm font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-55 ${BUTTON[kind]} ${className}`}
      {...rest}
    />
  )
}

export function PageHeader({
  title,
  intro,
  actions,
}: {
  title: string
  intro?: ReactNode
  actions?: ReactNode
}) {
  useEffect(() => {
    document.title = `${title} · ${__APP__.title}`
  }, [title])
  return (
    <header className="mb-6 flex flex-wrap items-end justify-between gap-4">
      <div className="max-w-3xl">
        <h1 tabIndex={-1} className="text-2xl font-semibold tracking-tight outline-none sm:text-[28px]">
          {title}
        </h1>
        {intro && <p className="text-muted mt-1.5">{intro}</p>}
      </div>
      {actions}
    </header>
  )
}

export function Card({
  title,
  intro,
  actions,
  children,
  className = '',
}: {
  title?: string
  intro?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
}) {
  return (
    <section className={`border-line rounded-xl border bg-white p-5 sm:p-6 ${className}`}>
      {title && (
        <div className="mb-4 flex flex-wrap items-start justify-between gap-3">
          <div className="max-w-2xl">
            <h2 className="text-[17px] font-semibold">{title}</h2>
            {intro && <p className="text-muted mt-0.5 text-sm">{intro}</p>}
          </div>
          {actions}
        </div>
      )}
      {children}
    </section>
  )
}

const TONES = {
  neutral: 'bg-idle text-ink',
  accent: 'bg-accent-soft text-accent-strong',
  good: 'bg-good-soft text-good',
  warn: 'bg-warn-soft text-warn',
  bad: 'bg-bad-soft text-bad',
}
export type Tone = keyof typeof TONES

export function Badge({
  tone = 'neutral',
  icon,
  title,
  children,
}: {
  tone?: Tone
  icon?: ReactNode
  title?: string
  children: ReactNode
}) {
  return (
    <span
      title={title}
      className={`inline-flex items-center gap-1.5 rounded-md px-2 py-0.5 text-[13px] font-medium ${TONES[tone]}`}
    >
      {icon}
      {children}
    </span>
  )
}

const REVIEW_LOOK: Record<ReviewStatus, { tone: Tone; Icon: typeof Check }> = {
  pending: { tone: 'warn', Icon: Clock },
  approved: { tone: 'good', Icon: Check },
  rejected: { tone: 'bad', Icon: X },
}

export function ReviewBadge({ status }: { status: ReviewStatus }) {
  const { tone, Icon } = REVIEW_LOOK[status]
  return (
    <Badge tone={tone} icon={<Icon size={13} aria-hidden />}>
      {REVIEW[status]}
    </Badge>
  )
}

export function Notice({
  tone = 'accent',
  title,
  children,
  role,
}: {
  tone?: 'accent' | 'warn' | 'bad' | 'good'
  title?: string
  children?: ReactNode
  role?: 'alert' | 'status'
}) {
  const Icon = tone === 'accent' ? Info : tone === 'good' ? Check : AlertTriangle
  return (
    <div role={role} className={`flex gap-3 rounded-xl p-4 text-sm ${TONES[tone]}`}>
      <Icon size={18} className="mt-0.5 shrink-0" aria-hidden />
      <div className="text-ink min-w-0">
        {title && <p className="font-semibold">{title}</p>}
        {children}
      </div>
    </div>
  )
}

export function Loading({ what = 'Loading' }: { what?: string }) {
  return (
    <div role="status" className="space-y-3" aria-label={`${what}…`}>
      {[88, 64, 76].map((width) => (
        <div
          key={width}
          className="bg-line h-5 animate-pulse rounded"
          style={{ width: `${width}%` }}
        />
      ))}
    </div>
  )
}

export function Failure({ error, retry }: { error: unknown; retry?: () => void }) {
  const known = error instanceof ApiError ? error : null
  const [title, text] =
    known?.status === 0
      ? ['No connection to the server', 'Check that it is running, then try again.']
      : known?.status === 404
        ? ['Not found', 'It does not exist, or it is not available to you.']
        : known?.status === 403
          ? ['Not available to you', known.message]
          : known?.status === 429
            ? ['Too many requests', 'Wait a minute, then try again.']
            : ['This could not be loaded', 'Something went wrong on the server.']
  return (
    <Notice tone="warn" title={title} role="alert">
      <p>{text}</p>
      {retry && known?.status !== 404 && known?.status !== 403 && (
        <Button className="mt-3" onClick={retry}>
          Try again
        </Button>
      )}
    </Notice>
  )
}

export function Empty({ title, children }: { title: string; children?: ReactNode }) {
  return (
    <div className="px-4 py-10 text-center">
      <p className="font-semibold">{title}</p>
      {children && <div className="text-muted mx-auto mt-1 max-w-md text-sm">{children}</div>}
    </div>
  )
}

interface Loadable<T> {
  data: T | undefined
  error: unknown
  isPlaceholderData?: boolean
  refetch: () => unknown
}

/** The one place that decides between loading, failed and loaded. */
export function Loaded<T>({
  query,
  what,
  children,
}: {
  query: Loadable<T>
  what?: string
  children: (data: T) => ReactNode
}) {
  if (query.data === undefined) {
    return query.error ? (
      <Failure error={query.error} retry={() => void query.refetch()} />
    ) : (
      <Loading what={what} />
    )
  }
  return (
    <div
      aria-busy={query.isPlaceholderData || undefined}
      className={query.isPlaceholderData ? 'opacity-60 transition-opacity' : undefined}
    >
      {children(query.data)}
    </div>
  )
}

export function SourceLink({ url, children }: { url: string | null; children?: ReactNode }) {
  const href = webLink(url)
  if (!href) return <span className="text-muted">No link available</span>
  return (
    <a
      href={href}
      target="_blank"
      rel="noopener noreferrer nofollow"
      className="text-accent inline-flex min-h-6 max-w-full items-center gap-1 underline underline-offset-2"
    >
      <span className="truncate">{children ?? hostName(href)}</span>
      <ExternalLink size={13} className="shrink-0" aria-label="(opens in a new tab)" />
    </a>
  )
}

export function Pagination({
  page,
  pageSize,
  total,
  noun,
  onPage,
}: {
  page: number
  pageSize: number
  total: number
  noun: string
  onPage: (page: number) => void
}) {
  const last = Math.max(1, Math.ceil(total / pageSize))
  const from = Math.min((page - 1) * pageSize + 1, total)
  return (
    <nav aria-label="Pages" className="flex flex-wrap items-center justify-between gap-3 pt-4">
      <p className="text-muted text-sm" role="status">
        {total > pageSize ? `${from}–${Math.min(page * pageSize, total)} of ` : ''}
        {plural(total, noun)}
      </p>
      {last > 1 && (
        <div className="flex items-center gap-2">
          <Button disabled={page <= 1} onClick={() => onPage(page - 1)}>
            <ChevronLeft size={16} aria-hidden /> Previous
          </Button>
          <span className="text-muted px-1 text-sm">
            Page {page} of {last}
          </span>
          <Button disabled={page >= last} onClick={() => onPage(page + 1)}>
            Next <ChevronRight size={16} aria-hidden />
          </Button>
        </div>
      )}
    </nav>
  )
}

/** A table that is wider than a phone. Focusable, so the keyboard can scroll it too. */
export function TableScroll({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div role="region" aria-label={label} tabIndex={0} className="overflow-x-auto">
      {children}
    </div>
  )
}

export function Facts({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="grid gap-x-8 gap-y-4 sm:grid-cols-2">
      {items.map(([name, value]) => (
        <div key={name}>
          <dt className="text-muted text-sm">{name}</dt>
          <dd className="mt-0.5">{value}</dd>
        </div>
      ))}
    </dl>
  )
}

export function BulletList({ items, empty }: { items: string[]; empty?: string }) {
  if (!items.length) return <p className="text-muted text-sm">{empty ?? 'None recorded.'}</p>
  return (
    <ul className="marker:text-line-strong list-disc space-y-1.5 pl-5">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  )
}
