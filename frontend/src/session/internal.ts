import { GoTrueClient } from '@supabase/auth-js'
import type { TokenSource } from '../api/client'

/** Local Supabase sign-in. Kept for this browser tab only: closing it signs out. */
export class InternalSession implements TokenSource {
  private readonly auth = new GoTrueClient({
    url: __APP__.auth,
    storage: window.sessionStorage,
    storageKey: 'internal-session',
    detectSessionInUrl: false,
  })

  async token(): Promise<string | null> {
    const { data } = await this.auth.getSession() // refreshes an expired token by itself
    return data.session?.access_token ?? null
  }

  async renew(): Promise<boolean> {
    const { error } = await this.auth.refreshSession()
    return !error
  }

  /** Returns a message for the person, or null when signed in. */
  async signIn(email: string, password: string): Promise<string | null> {
    const { error } = await this.auth.signInWithPassword({ email, password })
    if (!error) return null
    return error.status === 400
      ? 'The email address or password is not right.'
      : error.status === 429
        ? 'Too many attempts. Wait a minute and try again.'
        : 'The sign-in service cannot be reached. Check that it is running.'
  }

  async signOut(): Promise<void> {
    await this.auth.signOut({ scope: 'local' })
  }
}
