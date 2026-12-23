import { ApiClient, type Schemas, type TokenSource } from '../api/client'

export type DemoRole = Schemas['DemoSessionRequest']['role']
const ROLE_KEY = 'demo-role'

/** Everyone starts as a read-only viewer. The token lives in memory only. */
export class DemoSession implements TokenSource {
  private current: Promise<string> | null = null

  get role(): DemoRole {
    return sessionStorage.getItem(ROLE_KEY) === 'reviewer' ? 'reviewer' : 'viewer'
  }

  switchTo(role: DemoRole): void {
    sessionStorage.setItem(ROLE_KEY, role)
    this.current = null
  }

  token(): Promise<string> {
    this.current ??= new ApiClient()
      .post<Schemas['DemoSession']>('/demo/session', { role: this.role })
      .then((session) => session.access_token)
      .catch((error: unknown) => {
        this.current = null
        throw error
      })
    return this.current
  }

  renew(): Promise<boolean> {
    this.current = null
    return Promise.resolve(true)
  }
}
