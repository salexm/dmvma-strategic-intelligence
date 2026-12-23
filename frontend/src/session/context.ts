import { createContext, useContext } from 'react'
import type { ApiClient, Schemas } from '../api/client'
import type { DemoRole } from './demo'

export type Role = Schemas['Me']['role']
const RANK: Record<Role, number> = { viewer: 1, reviewer: 2, admin: 3 }

export interface SessionValue {
  api: ApiClient
  me: Schemas['Me']
  meta: Schemas['Meta']
  /** Demo only. */
  switchRole: ((role: DemoRole) => void) | null
  /** Internal only. */
  signOut: (() => Promise<void>) | null
}

export const SessionContext = createContext<SessionValue | null>(null)

export function useSession(): SessionValue & { can: (role: Role) => boolean } {
  const session = useContext(SessionContext)
  if (!session) throw new Error('useSession needs a signed-in user')
  // Decides what to show. The server decides what is allowed, on every request.
  return { ...session, can: (role) => RANK[session.me.role] >= RANK[role] }
}
