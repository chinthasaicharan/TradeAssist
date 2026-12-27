import {
  createContext, useCallback, useContext, useEffect, useState, type ReactNode,
} from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { getMe, loginAuth, logoutAuth, registerAuth } from './api'
import type { AuthUser } from './types'

interface AuthCtx {
  user: AuthUser | null
  /** True while the httpOnly session cookie is being checked via /auth/me */
  initialLoading: boolean
  login: (login: string, password: string) => Promise<void>
  register: (email: string, username: string, password: string) => Promise<void>
  logout: () => Promise<void>
}

const Ctx = createContext<AuthCtx | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const qc = useQueryClient()
  const [user, setUser] = useState<AuthUser | null>(null)
  const [initialLoading, setInitialLoading] = useState(true)

  // Hydrate the session from the httpOnly cookie on first load. If there is
  // no valid cookie, /auth/me answers 401 and we render as logged out.
  useEffect(() => {
    let cancelled = false
    getMe()
      .then(u => { if (!cancelled) setUser(u) })
      .catch(() => { if (!cancelled) setUser(null) })
      .finally(() => { if (!cancelled) setInitialLoading(false) })
    return () => { cancelled = true }
  }, [])

  // Any 401 on a protected endpoint → token rejected → drop the session and
  // purge cached per-user data so the next account never sees stale rows.
  useEffect(() => {
    const onUnauthorized = () => { setUser(null); qc.clear() }
    window.addEventListener('ta-unauthorized', onUnauthorized)
    return () => window.removeEventListener('ta-unauthorized', onUnauthorized)
  }, [qc])

  const login = useCallback(async (l: string, password: string) => {
    const res = await loginAuth(l, password)
    qc.clear()   // drop anything cached for a previous account
    setUser(res.user)
  }, [qc])

  const register = useCallback(async (email: string, username: string, password: string) => {
    const res = await registerAuth(email, username, password)
    qc.clear()
    setUser(res.user)
  }, [qc])

  const logout = useCallback(async () => {
    setUser(null)
    qc.clear()   // per-user queries (trades/strategies/FnO) must not leak across accounts
    try {
      await logoutAuth()   // backend expires the httpOnly cookie
    } catch {
      // Network failure — the local UI still logs out; cookie expires on its own
    }
  }, [qc])

  return (
    <Ctx.Provider value={{ user, initialLoading, login, register, logout }}>
      {children}
    </Ctx.Provider>
  )
}

export function useAuth(): AuthCtx {
  const ctx = useContext(Ctx)
  if (!ctx) throw new Error('useAuth must be used within <AuthProvider>')
  return ctx
}
