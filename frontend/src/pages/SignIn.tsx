import { useState, type FormEvent } from 'react'
import { Button } from '../components/ui'
import type { InternalSession } from '../session/internal'

export function SignIn({
  session,
  onDone,
}: {
  session: InternalSession
  onDone: () => Promise<void>
}) {
  const [message, setMessage] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = new FormData(event.currentTarget)
    setBusy(true)
    const problem = await session.signIn(String(form.get('email')), String(form.get('password')))
    if (problem) {
      setMessage(problem)
      setBusy(false)
    } else {
      await onDone()
    }
  }

  const field =
    'border-line-strong mt-1 mb-4 block w-full rounded-lg border bg-white px-3 py-2.5 font-normal'
  return (
    <main className="grid min-h-dvh place-items-center p-6">
      <form
        onSubmit={(event) => void submit(event)}
        className="border-line w-full max-w-sm rounded-2xl border bg-white p-8 shadow-sm"
      >
        <h1 className="text-xl font-semibold">Sign in</h1>
        <p className="text-muted mt-1 mb-6 text-sm">
          For authorized staff. Accounts are created by an administrator.
        </p>
        <label className="block text-sm font-medium">
          Email
          <input name="email" type="email" autoComplete="username" required className={field} />
        </label>
        <label className="block text-sm font-medium">
          Password
          <input
            name="password"
            type="password"
            autoComplete="current-password"
            required
            className={field}
          />
        </label>
        {message && (
          <p role="alert" className="text-bad mb-4 text-sm">
            {message}
          </p>
        )}
        <Button type="submit" kind="primary" disabled={busy} className="w-full justify-center">
          {busy ? 'Signing in…' : 'Sign in'}
        </Button>
      </form>
    </main>
  )
}
