import {
  Activity,
  BarChart3,
  Building2,
  ClipboardCheck,
  LayoutDashboard,
  Lightbulb,
  LogOut,
  Menu,
  RotateCcw,
  X,
} from 'lucide-react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useEffect, useRef, useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router'
import type { DemoRole } from '../session/demo'
import { useSession, type Role } from '../session/context'
import { Button } from './ui'

const NAV: { to: string; label: string; Icon: typeof Activity; role: Role }[] = [
  { to: '/', label: 'Overview', Icon: LayoutDashboard, role: 'viewer' },
  { to: '/organizations', label: 'Organizations', Icon: Building2, role: 'viewer' },
  { to: '/benchmarking', label: 'Benchmarking', Icon: BarChart3, role: 'viewer' },
  { to: '/recommendations', label: 'Recommendations', Icon: Lightbulb, role: 'viewer' },
  { to: '/review', label: 'Evidence review', Icon: ClipboardCheck, role: 'reviewer' },
  { to: '/operations', label: 'Research operations', Icon: Activity, role: 'reviewer' },
]
const ROLE_NAME: Record<Role, string> = {
  viewer: 'Viewer',
  reviewer: 'Reviewer',
  admin: 'Administrator',
}

function Navigation({ onNavigate }: { onNavigate?: () => void }) {
  const { can } = useSession()
  return (
    <nav aria-label="Main" className="space-y-1">
      {NAV.filter((item) => can(item.role)).map(({ to, label, Icon }) => (
        <NavLink
          key={to}
          to={to}
          end={to === '/'}
          onClick={onNavigate}
          className={({ isActive }) =>
            `flex min-h-11 items-center gap-3 rounded-lg px-3 text-[15px] font-medium outline-white transition-colors ${isActive ? 'bg-white/15 text-white' : 'text-white/80 hover:bg-white/10 hover:text-white'}`
          }
        >
          <Icon size={19} aria-hidden />
          {label}
        </NavLink>
      ))}
    </nav>
  )
}

function DemoControls() {
  const { api, me, meta, switchRole } = useSession()
  const cache = useQueryClient()
  const reset = useMutation({
    mutationFn: () => api.post('/demo/reset'),
    onSuccess: () => cache.invalidateQueries(),
  })
  if (!switchRole) return null
  return (
    <div className="flex flex-wrap items-center gap-3">
      <label className="flex items-center gap-2 text-sm">
        <span className="text-muted sr-only sm:not-sr-only">Explore as</span>
        <select
          value={me.role}
          onChange={(event) => switchRole(event.target.value as DemoRole)}
          className="border-line-strong h-9 rounded-lg border bg-white px-2 font-medium"
        >
          <option value="viewer">Viewer (read only)</option>
          <option value="reviewer">Reviewer</option>
        </select>
      </label>
      {meta.reviews_enabled && me.role === 'reviewer' && (
        <Button kind="quiet" onClick={() => reset.mutate()} disabled={reset.isPending}>
          <RotateCcw size={15} aria-hidden />
          <span className="sr-only sm:not-sr-only">Reset demo</span>
        </Button>
      )}
      <span role="status" className="text-muted text-sm empty:hidden">
        {reset.isSuccess && 'Demo data restored.'}
        {reset.isError && reset.error.message}
      </span>
    </div>
  )
}

function Account() {
  const { me, signOut } = useSession()
  if (!signOut) return null
  return (
    <div className="flex items-center gap-3 text-sm">
      <span className="min-w-0 text-right">
        <span className="block max-w-52 truncate font-medium">{me.email}</span>
        <span className="text-muted block">{ROLE_NAME[me.role]}</span>
      </span>
      <Button kind="quiet" onClick={() => void signOut()}>
        <LogOut size={16} aria-hidden /> Sign out
      </Button>
    </div>
  )
}

function Brand() {
  return (
    <p className="flex items-center gap-3 px-3 font-semibold text-white">
      <img src="/icon.svg" alt="" className="size-8 rounded-lg ring-1 ring-white/25" />
      <span className="leading-tight">
        Strategic Intelligence
        <span className="block text-xs font-normal text-white/75">
          {__APP__.mode === 'demo' ? 'Public demo' : 'Internal'}
        </span>
      </span>
    </p>
  )
}

/** New page: start at the top and tell screen readers where they are. */
function usePageFocus() {
  const { pathname } = useLocation()
  const first = useRef(true)
  useEffect(() => {
    if (first.current) {
      first.current = false
      return
    }
    window.scrollTo(0, 0)
    const target = document.querySelector<HTMLElement>('main h1') ?? document.querySelector('main')
    target?.focus({ preventScroll: true })
  }, [pathname])
}

export function Layout() {
  const { meta } = useSession()
  const menu = useRef<HTMLDialogElement>(null)
  const [open, setOpen] = useState(false)
  usePageFocus()
  useEffect(() => {
    if (open) menu.current?.showModal()
    else menu.current?.close()
  }, [open])
  return (
    <div className="lg:grid lg:min-h-dvh lg:grid-cols-[256px_minmax(0,1fr)]">
      <a
        href="#content"
        className="bg-accent sr-only z-50 rounded-lg px-4 py-2 text-white focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
      >
        Skip to content
      </a>
      <aside className="bg-nav hidden lg:block">
        <div className="sticky top-0 flex max-h-dvh flex-col gap-8 overflow-y-auto px-3 py-6">
          <Brand />
          <Navigation />
        </div>
      </aside>
      <dialog
        ref={menu}
        aria-label="Menu"
        onClose={() => setOpen(false)}
        className="bg-nav m-0 h-dvh max-h-none w-72 max-w-[85vw] space-y-8 px-3 py-5 backdrop:bg-black/40 lg:hidden"
      >
        <div className="flex items-center justify-between">
          <Brand />
          <button
            type="button"
            aria-label="Close menu"
            onClick={() => setOpen(false)}
            className="rounded-lg p-2.5 text-white outline-white"
          >
            <X size={20} aria-hidden />
          </button>
        </div>
        <Navigation onNavigate={() => setOpen(false)} />
      </dialog>
      <div className="min-w-0">
        <header>
        {meta.demo_notice && (
          <p className="border-b border-[#ecd9a8] bg-warn-soft px-4 py-2 text-center text-sm sm:px-8">
            <strong>Demo.</strong> {meta.demo_notice.replace('Demonstration only. ', '')}
          </p>
        )}
        <div className="border-line flex min-h-16 flex-wrap items-center justify-between gap-3 border-b bg-white px-4 py-3 sm:px-8">
          <Button className="lg:hidden" onClick={() => setOpen(true)}>
            <Menu size={18} aria-hidden /> Menu
          </Button>
          <div className="ml-auto">
            <DemoControls />
            <Account />
          </div>
        </div>
        </header>
        <main id="content" tabIndex={-1} className="outline-none mx-auto max-w-[1280px] px-4 py-7 sm:px-8">
          <Outlet />
        </main>
      </div>
    </div>
  )
}
