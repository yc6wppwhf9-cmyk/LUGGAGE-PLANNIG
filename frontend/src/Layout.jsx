import { useLocation, useNavigate } from 'react-router-dom'
import { useAuth } from './auth'
import { ROLE_LABEL, SPACES } from './nav'
import { ago, useLive } from './ui'

export default function Layout({ children }) {
  const { user, logout } = useAuth()
  const { ok, at } = useLive()
  const loc = useLocation()
  const go = useNavigate()
  const [, spaceKey, pageKey] = loc.pathname.split('/')
  const space = SPACES.find((s) => s.key === spaceKey) || SPACES[0]
  const pages = space.pages.filter((p) => !p[2] || user.role === p[2])
  const initials = user.name.split(/\s+/).map((w) => w[0]).join('').slice(0, 2).toUpperCase()
  const title = (pages.find((p) => p[0] === pageKey) || [])[1] || ''

  return (
    <div className="app">
      <aside>
        <div className="brand">
          <img src="/hs-logo.png" alt="High Spirit" />
          <small>Luggage operations</small>
        </div>
        <div className="pick">
          <span className="group">Workspace</span>
          <span className="sel" style={{ '--c': space.color }}>
            <i />
            <select aria-label="Workspace" value={space.key}
              onChange={(e) => { const s = SPACES.find((x) => x.key === e.target.value); go(`/${s.key}/${s.pages[0][0]}`) }}>
              {SPACES.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
            </select>
          </span>
        </div>
        <nav aria-label={space.label}>
          {pages.map(([k, label]) => (
            <button key={k} className={k === pageKey ? 'on' : ''} aria-current={k === pageKey ? 'page' : undefined}
              onClick={() => go(`/${space.key}/${k}`)}>{label}</button>
          ))}
        </nav>
        <div className="who">
          <div className="av">{initials}</div>
          <div style={{ flex: 1 }}>
            <b>{user.name}</b>
            <small>{ROLE_LABEL[user.role]}{user.plant && user.plant !== 'Both' ? ` · ${user.plant}` : ''}</small>
          </div>
        </div>
      </aside>
      <main>
        <div className="top">
          <span>{space.label} · {title}</span>
          <div className="who-top">
            <span className={'sync' + (ok ? '' : ' off')} title={at ? `Last change ${ago(at)}` : ''}>
              {ok ? `Live${at ? ' · updated ' + ago(at) : ''}` : 'Reconnecting…'}
            </span>
            <button className="ghost" onClick={logout}>Sign out</button>
          </div>
        </div>
        <div className="wrap">{children}</div>
      </main>
    </div>
  )
}
