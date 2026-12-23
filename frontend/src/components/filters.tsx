import { Search, X } from 'lucide-react'
import { useEffect, useId, useRef, useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router'
import { Button } from './ui'

/** Filters live in the address, so a view can be bookmarked, shared and undone with "Back". */
export function useFilters() {
  const [params, setParams] = useSearchParams()
  return {
    get: (key: string) => params.get(key) ?? '',
    /** Only accepts known values: anyone can type anything into an address. */
    oneOf: <T extends string>(key: string, allowed: readonly T[]): T | '' => {
      const value = params.get(key) as T | null
      return value !== null && allowed.includes(value) ? value : ''
    },
    page: Math.min(10_000, Math.max(1, Number.parseInt(params.get('page') ?? '1', 10) || 1)),
    set: (changes: Record<string, string>, replace = false) =>
      setParams(
        (current) => {
          const next = new URLSearchParams(current)
          if (!('page' in changes)) next.delete('page') // a new filter starts at page 1
          for (const [key, value] of Object.entries(changes)) {
            if (value) next.set(key, value)
            else next.delete(key)
          }
          return next
        },
        { replace, preventScrollReset: true },
      ),
  }
}

const CONTROL =
  'border-line-strong h-10 w-full rounded-lg border bg-white px-3 text-sm font-normal'

export function FilterBar({
  children,
  active,
  onClear,
}: {
  children: ReactNode
  active: boolean
  onClear: () => void
}) {
  return (
    <div
      role="group"
      aria-label="Filters"
      className="mb-5 grid grid-cols-2 items-end gap-3 lg:flex lg:flex-wrap"
    >
      {children}
      {active && (
        <Button kind="quiet" onClick={onClear}>
          <X size={16} aria-hidden /> Clear filters
        </Button>
      )}
    </div>
  )
}

export function SelectFilter<T extends string>({
  label,
  value,
  options,
  all = 'All',
  onChange,
}: {
  label: string
  value: T | ''
  options: readonly (readonly [T, string])[]
  all?: string | null
  onChange: (value: T | '') => void
}) {
  const id = useId()
  return (
    <div className="text-sm font-medium lg:w-43">
      <label htmlFor={id}>{label}</label>
      <select
        id={id}
        value={value}
        onChange={(event) => onChange(event.target.value as T | '')}
        className={`mt-1 ${CONTROL}`}
      >
        {all !== null && <option value="">{all}</option>}
        {options.map(([key, text]) => (
          <option key={key} value={key}>
            {text}
          </option>
        ))}
      </select>
    </div>
  )
}

export function SearchFilter({
  label,
  value,
  onChange,
}: {
  label: string
  value: string
  onChange: (value: string) => void
}) {
  const [text, setText] = useState(value)
  const [seen, setSeen] = useState(value)
  if (value !== seen) {
    // The address changed (Back, Clear): follow it.
    setSeen(value)
    setText(value)
  }
  const send = useRef(onChange)
  useEffect(() => {
    send.current = onChange
  })
  useEffect(() => {
    if (text.trim() === value) return
    const timer = setTimeout(() => send.current(text.trim()), 300)
    return () => clearTimeout(timer)
  }, [text, value])
  return (
    <label className="col-span-2 block text-sm font-medium lg:w-56">
      {label}
      <span className="relative mt-1 block">
        <Search
          size={16}
          aria-hidden
          className="text-muted pointer-events-none absolute top-3 left-3"
        />
        <input
          type="search"
          value={text}
          maxLength={100}
          onChange={(event) => setText(event.target.value)}
          className={`pl-9 ${CONTROL}`}
        />
      </span>
    </label>
  )
}

export function Tabs<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: T
  options: readonly (readonly [T, string])[]
  onChange: (value: T) => void
}) {
  return (
    <div
      role="group"
      aria-label={label}
      className="bg-line/70 inline-flex max-w-full flex-wrap gap-1 rounded-xl p-1"
    >
      {options.map(([key, text]) => (
        <button
          key={key}
          type="button"
          aria-pressed={key === value}
          onClick={() => onChange(key)}
          className={`min-h-9 rounded-lg px-4 text-sm font-medium ${key === value ? 'text-ink bg-white shadow-sm' : 'text-muted hover:text-ink'}`}
        >
          {text}
        </button>
      ))}
    </div>
  )
}
