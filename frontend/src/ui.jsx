import { createContext, useCallback, useContext, useEffect, useRef, useState } from 'react'
import { api } from './api'

// ------------------------------------------------------------------ formatting

const nf = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 2 })
/** Finished goods are barcoded, stored and dispatched here; Cosmus is a job worker and sends its packs back. */
export const HOME = 'B15'
export const fmt = (n) => (n === null || n === undefined || n === '' ? '—' : nf.format(Number(n)))
export const money = (n) => (n === null || n === undefined ? '—' : '₹' + new Intl.NumberFormat('en-IN', { maximumFractionDigits: 0 }).format(n))
export const pct = (a, b) => (b ? Math.min(100, Math.round((a / b) * 100)) : 0)

export function when(v) {
  if (!v) return '—'
  const d = new Date(v)
  if (isNaN(d)) return String(v)
  return d.toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })
}

export function day(v) {
  if (!v) return '—'
  const d = new Date(v.length === 10 ? v + 'T00:00:00' : v)
  return isNaN(d) ? v : d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short' })
}

export function ago(v) {
  if (!v) return ''
  const s = (Date.now() - new Date(v).getTime()) / 1000
  if (s < 60) return 'just now'
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`
  return `${Math.floor(s / 86400)} d ago`
}

export function left(v) {
  if (!v) return ''
  const s = (new Date(v).getTime() - Date.now()) / 1000
  if (s <= 0) return 'expired'
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60)
  return h ? `${h} h ${m} min left` : `${m} min left`
}

export const today = (plus = 0) => {
  const d = new Date(Date.now() + plus * 86400000)
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`
}

// ------------------------------------------------------------------ live data

const Live = createContext({ v: 0, bump: () => {} })

/** Polls /api/sync; when anyone changes anything the counter moves and every screen reloads. */
export function LiveProvider({ children }) {
  const [v, setV] = useState(0)
  const [state, setState] = useState({ ok: true, at: null })
  const last = useRef(null)
  const bump = useCallback(() => setV((x) => x + 1), [])
  useEffect(() => {
    let stop = false
    async function tick() {
      try {
        const s = await api.get('/sync')
        if (stop) return
        if (last.current !== null && s.v !== last.current) bump()
        last.current = s.v
        setState({ ok: true, at: s.at })
      } catch {
        if (!stop) setState((x) => ({ ...x, ok: false }))
      }
    }
    tick()
    const id = setInterval(() => { if (document.visibilityState === 'visible') tick() }, 8000)
    return () => { stop = true; clearInterval(id) }
  }, [bump])
  return <Live.Provider value={{ v, bump, ...state }}>{children}</Live.Provider>
}

export const useLive = () => useContext(Live)

export function useData(path) {
  const { v } = useLive()
  const [state, setState] = useState({ data: null, error: null, loading: true })
  const [n, setN] = useState(0)
  useEffect(() => {
    let off = false
    setState((s) => ({ ...s, loading: true }))
    api.get(path).then(
      (data) => !off && setState({ data, error: null, loading: false }),
      (e) => !off && setState((s) => ({ data: s.data, error: e.message, loading: false })),
    )
    return () => { off = true }
  }, [path, v, n])
  return { ...state, reload: () => setN((x) => x + 1) }
}

// ------------------------------------------------------------------ toast + dialogs

const Ui = createContext(null)

export function UiProvider({ children }) {
  const [toast, setToast] = useState(null)
  const [dialog, setDialog] = useState(null)
  const timer = useRef()
  const { bump } = useLive()

  const say = useCallback((msg, bad = false) => {
    clearTimeout(timer.current)
    setToast({ msg, bad })
    timer.current = setTimeout(() => setToast(null), bad ? 9000 : 4000)
  }, [])

  /** ask({title, text, fields:[{name,label,type,value,min,max,step,options,hint}], ok, danger, send}) -> values or null.
   *  With send(values) the dialog calls the server itself and resolves to the server's answer. If the server
   *  refuses, the dialog stays open with the reason and everything typed. */
  const ask = useCallback((opts) => new Promise((resolve) => setDialog({ ...opts, resolve })), [])

  /** run(promiseFactory): shows the server's message, refreshes every screen, surfaces errors */
  const run = useCallback(async (fn) => {
    try {
      const r = await fn()
      if (r?.message) say(r.message)
      bump()
      return r
    } catch (e) {
      say(e.message, true)
      return null
    }
  }, [say, bump])

  return (
    <Ui.Provider value={{ say, ask, run }}>
      {children}
      {dialog && <Dialog {...dialog} done={(r) => { if (r?.message) say(r.message); bump() }} close={(v) => { dialog.resolve(v); setDialog(null) }} />}
      {toast && <div className={'toast' + (toast.bad ? ' bad' : '')} role="status" onClick={() => setToast(null)}>{toast.msg}</div>}
    </Ui.Provider>
  )
}

export const useUi = () => useContext(Ui)

function Dialog({ title, text, fields = [], ok = 'Save', danger, check, send, done, close }) {
  const [vals, setVals] = useState(() => Object.fromEntries(fields.map((f) => [f.name, f.value ?? (f.type === 'checkbox' ? false : '')])))
  const [err, setErr] = useState('')
  const [busy, setBusy] = useState(false)
  const first = useRef()
  useEffect(() => { first.current?.focus(); first.current?.select?.() }, [])
  useEffect(() => {
    const k = (e) => e.key === 'Escape' && !busy && close(null)
    window.addEventListener('keydown', k)
    return () => window.removeEventListener('keydown', k)
  }, [busy, close])

  async function submit(e) {
    e.preventDefault()
    for (const f of fields) {
      if (f.type === 'number') {
        const n = Number(vals[f.name])
        if (vals[f.name] === '' || isNaN(n)) return setErr(`Enter ${f.label.toLowerCase()}.`)
        if (f.min !== undefined && n < f.min) return setErr(`${f.label} must be at least ${fmt(f.min)}.`)
        if (f.max !== undefined && n > f.max) return setErr(`${f.label} can be at most ${fmt(f.max)}.`)
      } else if (f.required && !String(vals[f.name]).trim()) {
        return setErr(`Enter ${f.label.toLowerCase()}.`)
      }
    }
    const out = Object.fromEntries(fields.map((f) => [f.name, f.type === 'number' ? Number(vals[f.name]) : vals[f.name]]))
    if (check) {
      setBusy(true)
      const problem = await check(out)
      setBusy(false)
      if (problem) return setErr(problem)
    }
    if (!send) return close(out)
    setErr('')
    setBusy(true)
    try {
      const r = await send(out)
      done(r)
      close(r || out)
    } catch (x) {
      setErr(x.message)
      setBusy(false)
    }
  }

  return (
    <div className="overlay" onMouseDown={(e) => e.target === e.currentTarget && !busy && close(null)}>
      <form className="modal" onSubmit={submit} role="dialog" aria-modal="true" aria-label={title}>
        <h2>{title}</h2>
        {text && <p>{text}</p>}
        {fields.map((f, i) => (
          <label key={f.name} className={f.type === 'checkbox' ? 'check' : ''}>
            {f.type === 'checkbox' ? (
              <><input type="checkbox" checked={!!vals[f.name]} onChange={(e) => setVals({ ...vals, [f.name]: e.target.checked })} />{f.label}</>
            ) : (
              <>
                {f.label}
                {f.options ? (
                  <select ref={i === 0 ? first : undefined} value={vals[f.name]} onChange={(e) => setVals({ ...vals, [f.name]: e.target.value })}>
                    {f.options.map((o) => (typeof o === 'string' ? <option key={o}>{o}</option> : <option key={o.value} value={o.value}>{o.label}</option>))}
                  </select>
                ) : (
                  <input ref={i === 0 ? first : undefined} type={f.type || 'text'} value={vals[f.name]} min={f.min} max={f.max}
                    step={f.step ?? (f.type === 'number' ? 'any' : undefined)} autoComplete={f.autoComplete || 'off'}
                    placeholder={f.placeholder} onChange={(e) => setVals({ ...vals, [f.name]: e.target.value })} />
                )}
                {f.hint && <small>{f.hint}</small>}
              </>
            )}
          </label>
        ))}
        {err && <p className="err" role="alert">{err}</p>}
        <div className="foot">
          <button type="button" className="ghost" onClick={() => close(null)} disabled={busy}>Cancel</button>
          <button type="submit" disabled={busy} style={danger ? { background: 'var(--bad)', color: '#fff' } : undefined}>{ok}</button>
        </div>
      </form>
    </div>
  )
}

// ------------------------------------------------------------------ building blocks

export function Head({ title, text, children }) {
  return (
    <div className="head">
      <div><h1>{title}</h1>{text && <p>{text}</p>}</div>
      {children && <div className="tools">{children}</div>}
    </div>
  )
}

export function Kpis({ items }) {
  return (
    <div className="kpis">
      {items.filter(Boolean).map((k) => (
        <div key={k.label} className={'kpi' + (k.hi ? ' hi' : '')}>
          <span>{k.label}</span>
          <strong>
            {k.value}
            {k.sub && <small>{k.sub}</small>}
            {k.meter !== undefined && <span className="meter"><i style={{ width: `${k.meter}%` }} /></span>}
          </strong>
        </div>
      ))}
    </div>
  )
}

export function Panel({ title, acts, children, note }) {
  return (
    <section className="panel">
      {(title || acts) && <div className="ph"><h2>{title}</h2>{acts && <div className="acts">{acts}</div>}</div>}
      {children}
      {note && <p className="note">{note}</p>}
    </section>
  )
}

const TONE = {
  Covered: 'ok', 'Not needed': '', 'Awaiting transit': 'warn', Requested: 'warn', Short: 'bad',
  'In transit': 'warn', Received: 'ok', Cancelled: '', Active: 'warn', Dispatched: 'ok', Processing: 'warn',
  Released: '', Expired: 'bad', '48h hold': 'warn', Booking: 'ok',
}
export function Pill({ children, tone }) {
  const t = tone ?? TONE[children] ?? ''
  return <span className={'pill' + (t ? ' ' + t : '')}>{children}</span>
}

export function Meter({ value, label }) {
  return (
    <div className="prog" title={label}>
      <span className="meter"><i style={{ width: `${Math.max(0, Math.min(100, value))}%` }} /></span>
      <span>{value}%</span>
    </div>
  )
}

export function Chips({ value, options, onChange }) {
  return (
    <div className="chips" role="group">
      {options.map((o) => {
        const v = typeof o === 'string' ? o : o.value
        const l = typeof o === 'string' ? o : o.label
        return <button key={v} type="button" className={value === v ? 'on' : ''} aria-pressed={value === v} onClick={() => onChange(v)}>{l}</button>
      })}
    </div>
  )
}

export function Search({ value, onChange, placeholder = 'Search' }) {
  return <input className="search" type="search" value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)} />
}

export function Empty({ children }) {
  return <div className="empty">{children}</div>
}

export function Fg({ sku, name }) {
  return <div className="fgc"><b>{sku}</b><small>{name}</small></div>
}

export function Loading({ state, children }) {
  if (state.data) return children(state.data)
  if (state.error) return <Panel><Empty>{state.error} <button className="link" onClick={state.reload}>Try again</button></Empty></Panel>
  return <div className="loading">Loading…</div>
}

export function Upload({ label, accept = '.xlsx,.xlsm,.csv,.tsv', onFile, disabled, className = '' }) {
  const ref = useRef()
  return (
    <span style={{ display: 'inline-grid' }}>
      <button type="button" className={className} disabled={disabled} onClick={() => ref.current.click()}>{label}</button>
      <input ref={ref} type="file" accept={accept} hidden disabled={disabled}
        onChange={(e) => { const f = e.target.files[0]; e.target.value = ''; if (f) onFile(f) }} />
    </span>
  )
}

export async function copy(text, say) {
  try {
    await navigator.clipboard.writeText(text)
    say('Copied. Paste it into Excel or an email.')
  } catch {
    say('Your browser blocked copying.', true)
  }
}

export const contains = (q, ...vals) => !q || vals.some((v) => String(v ?? '').toLowerCase().includes(q.trim().toLowerCase()))
