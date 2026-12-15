import { useState } from 'react'
import { useAuth } from '../auth'

export default function Login() {
  const { login } = useAuth()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)

  async function submit(e) {
    e.preventDefault()
    setErr('')
    setBusy(true)
    try { await login(email, password) } catch (x) { setErr(x.message) } finally { setBusy(false) }
  }

  return (
    <div className="login">
      <form onSubmit={submit}>
        <div className="brand"><img src="/hs-logo.png" alt="High Spirit" /><small>Luggage operations</small></div>
        <label>Email<input type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required autoFocus /></label>
        <label>Password<input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
        {err && <p className="err" role="alert">{err}</p>}
        <button type="submit" disabled={busy}>{busy ? 'Signing in…' : 'Sign in'}</button>
        <small style={{ textAlign: 'center' }}>Ask your admin if you need an account.</small>
      </form>
    </div>
  )
}
