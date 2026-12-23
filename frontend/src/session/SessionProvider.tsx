import { useQueryClient } from '@tanstack/react-query'
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'
import { ApiClient, ApiError, type Schemas, type TokenSource } from '../api/client'
import { Button } from '../components/ui'
import { SignIn } from '../pages/SignIn'
import { SessionContext } from './context'
import { DemoSession, type DemoRole } from './demo'
import type { InternalSession } from './internal'

type State =
  | { step: 'loading' }
  | { step: 'signedOut' }
  | { step: 'failed'; title: string; text: string }
  | { step: 'ready'; me: Schemas['Me']; meta: Schemas['Meta'] }

async function load(source: TokenSource): Promise<State> {
  try {
    const meta = await new ApiClient().get<Schemas['Meta']>('/meta')
    if (meta.mode !== __APP__.mode) {
      return {
        step: 'failed',
        title: 'Wrong server',
        text: `This ${__APP__.mode} page is connected to an API in ${meta.mode} mode, so it will not load any data.`,
      }
    }
    if (!(await source.token())) return { step: 'signedOut' }
    return { step: 'ready', meta, me: await new ApiClient(source).get<Schemas['Me']>('/me') }
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return { step: 'signedOut' }
    if (error instanceof ApiError && error.code === 'no_access') {
      return {
        step: 'failed',
        title: 'No access yet',
        text: 'You are signed in, but nobody has given this account a role. Ask an administrator.',
      }
    }
    return {
      step: 'failed',
      title: 'The dashboard cannot load',
      text:
        error instanceof ApiError && error.status
          ? error.message
          : 'The server cannot be reached. Check that it is running, then try again.',
    }
  }
}

export function SessionProvider({
  source,
  children,
}: {
  source: DemoSession | InternalSession
  children: ReactNode
}) {
  const cache = useQueryClient()
  const [state, setState] = useState<State>({ step: 'loading' })
  const api = useMemo(() => new ApiClient(source), [source])
  const reload = useCallback(async () => {
    cache.clear() // one person's data must never be shown to the next
    setState(await load(source))
  }, [cache, source])

  useEffect(() => {
    let current = true
    void load(source).then((next) => {
      if (current) setState(next)
    })
    return () => {
      current = false
    }
  }, [source])

  const value = useMemo(() => {
    if (state.step !== 'ready') return null
    const demo = source instanceof DemoSession ? source : null
    return {
      api,
      me: state.me,
      meta: state.meta,
      switchRole: demo
        ? (role: DemoRole) => {
            demo.switchTo(role)
            void reload()
          }
        : null,
      signOut:
        source instanceof DemoSession
          ? null
          : async () => {
              await source.signOut()
              await reload()
            },
    }
  }, [api, reload, source, state])

  if (value) return <SessionContext value={value}>{children}</SessionContext>
  if (state.step === 'signedOut' && !(source instanceof DemoSession)) {
    return <SignIn session={source} onDone={reload} />
  }
  return (
    <main className="grid min-h-dvh place-items-center p-6">
      {state.step === 'failed' ? (
        <div className="max-w-md text-center" role="alert">
          <h1 className="text-xl font-semibold">{state.title}</h1>
          <p className="text-muted mt-2 mb-5">{state.text}</p>
          <div className="flex justify-center gap-3">
            <Button onClick={() => void reload()}>Try again</Button>
            {!(source instanceof DemoSession) && (
              <Button onClick={() => void source.signOut().then(reload)}>Sign out</Button>
            )}
          </div>
        </div>
      ) : (
        <p role="status" className="text-muted">
          Loading…
        </p>
      )}
    </main>
  )
}
