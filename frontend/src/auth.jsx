import { createContext, useContext, useEffect, useState } from 'react'
import { api, token, whenSignedOut } from './api'

const Ctx = createContext(null)

export function AuthProvider({ children }) {
  const [user, setUser] = useState(undefined) // undefined = checking, null = signed out

  useEffect(() => {
    whenSignedOut(() => setUser(null))
    if (!token.get()) { setUser(null); return }
    api.get('/auth/me').then(setUser).catch(() => setUser(null))
  }, [])

  const value = {
    user,
    can: (action) => !!user && (user.role === 'admin' || user.can.includes(action)),
    async login(email, password) {
      const r = await api.post('/auth/login', { email, password })
      token.set(r.token)
      setUser(r.user)
      return r.user
    },
    logout() { token.clear(); setUser(null) },
  }
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>
}

export const useAuth = () => useContext(Ctx)
