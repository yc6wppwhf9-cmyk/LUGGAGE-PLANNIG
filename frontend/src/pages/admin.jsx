import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, download } from '../api'
import { useAuth } from '../auth'
import { ROLE_LABEL } from '../nav'
import { Chips, Empty, Fg, Head, Kpis, Loading, Panel, Pill, Search, ago, contains, day, fmt, money, pct, useData, useUi, when } from '../ui'

const ROLES = Object.keys(ROLE_LABEL)

// ------------------------------------------------------------------ dashboard

export function Dashboard() {
  const state = useData('/dashboard')
  const go = useNavigate()
  return (
    <Loading state={state}>{(d) => (
      <>
        <Head title="Dashboard" text="Where the month stands across both plants, and what needs someone's attention." />
        <Kpis items={[
          { label: 'Planned packs', value: fmt(d.kpis.plan), hi: true },
          { label: 'Produced', value: fmt(d.kpis.produced), meter: pct(d.kpis.produced, d.kpis.plan), sub: `${pct(d.kpis.produced, d.kpis.plan)}% of plan` },
          { label: 'Dispatched', value: fmt(d.kpis.dispatched), meter: d.kpis.complete_pct, sub: `${d.kpis.complete_pct}% complete` },
          { label: 'Open stock value', value: money(d.kpis.open_value) },
          { label: 'DMS orders', value: fmt(d.kpis.dms_orders), sub: 'packs ordered' },
        ]} />
        <div className="cols">
          <Panel title="Plants">
            <div className="bars">
              {d.plants.map((p) => (
                <div className="bar" key={p.plant}>
                  <div className="lab"><b>{p.plant}</b><span>{fmt(p.dispatched)} dispatched · {fmt(p.produced)} produced · {fmt(p.in_production)} in production · plan {fmt(p.plan)}</span></div>
                  <div className="track">
                    <i style={{ width: `${pct(p.dispatched, p.plan)}%`, background: 'var(--ok)' }} />
                    <i style={{ width: `${pct(p.produced - p.dispatched, p.plan)}%`, background: 'var(--brand)' }} />
                    <i style={{ width: `${pct(p.in_production + p.packed, p.plan)}%`, background: 'var(--warn)' }} />
                  </div>
                </div>
              ))}
            </div>
            <div className="legend"><span><i style={{ background: 'var(--ok)' }} />Dispatched</span><span><i style={{ background: 'var(--brand)' }} />Produced, not dispatched</span><span><i style={{ background: 'var(--warn)' }} />In production</span></div>
          </Panel>
          <Panel title={`Needs attention · ${d.alerts.length}`}>
            {d.alerts.length ? (
              <div className="alerts">{d.alerts.map((a, i) => (
                <div className="alert" key={i}>
                  <span className="dot" style={{ background: a.level === 'bad' ? 'var(--bad)' : 'var(--warn)' }} />
                  <div style={{ flex: 1 }}><b>{a.title}</b><small>{a.detail}</small></div>
                  <button className="alt" onClick={() => go(a.go)}>Open</button>
                </div>
              ))}</div>
            ) : <Empty>All clear.</Empty>}
          </Panel>
        </div>
        <Panel title="Recent activity" acts={<button className="alt" onClick={() => go('/admin/activity')}>All activity</button>}>
          <ActivityRows rows={d.activity} />
        </Panel>
      </>
    )}</Loading>
  )
}

function ActivityRows({ rows }) {
  if (!rows.length) return <Empty>Nothing recorded yet.</Empty>
  return (
    <div className="scroll"><table>
      <tbody>{rows.map((a) => (
        <tr key={a.id}><td style={{ width: 150 }}>{when(a.at)}</td><td style={{ width: 170 }}><b>{a.who}</b><small>{a.team}</small></td><td style={{ whiteSpace: 'normal' }}>{a.msg}</td></tr>
      ))}</tbody>
    </table></div>
  )
}

export function Activity() {
  const [team, setTeam] = useState('All')
  const state = useData(`/activity?team=${team}`)
  const [q, setQ] = useState('')
  return (
    <>
      <Head title="Activity" text="Every change, who made it and when." />
      <Panel title="Log" acts={<><Chips value={team} options={['All', 'Planning', 'Warehouse', 'Production', 'Sales', 'Admin', 'Distributor portal']} onChange={setTeam} /><Search value={q} onChange={setQ} /></>}>
        <Loading state={state}>{(d) => <ActivityRows rows={d.rows.filter((a) => contains(q, a.msg, a.who))} />}</Loading>
      </Panel>
    </>
  )
}

// ------------------------------------------------------------------ team

export function Team() {
  const state = useData('/users')
  const { user: me } = useAuth()
  const { run, ask } = useUi()

  async function edit(u) {
    const v = await ask({
      title: u ? `Edit ${u.name}` : 'Add a person',
      fields: [
        { name: 'name', label: 'Name', value: u?.name || '', required: true },
        { name: 'email', label: 'Email', type: 'email', value: u?.email || '', required: true },
        { name: 'role', label: 'Role', options: ROLES.map((r) => ({ value: r, label: ROLE_LABEL[r] })), value: u?.role || 'viewer' },
        { name: 'plant', label: 'Plant', options: ['Both', 'B15', 'Cosmus'], value: u?.plant || 'Both', hint: 'Warehouse and Production can change only this plant. Other roles work across both.' },
        { name: 'password', label: u ? 'New password (leave blank to keep)' : 'Password', type: 'password', autoComplete: 'new-password', required: !u, hint: 'At least 8 characters.' },
        { name: 'active', label: 'Can sign in', type: 'checkbox', value: u ? u.active : true },
      ], ok: u ? 'Save' : 'Add',
    })
    if (!v) return
    const body = { ...v, password: v.password || null }
    run(() => (u ? api.put(`/users/${u.id}`, body) : api.post('/users', body)))
  }

  return (
    <Loading state={state}>{(rows) => (
      <>
        <Head title="Team" text="Who can sign in and what each role can do."><button onClick={() => edit(null)}>Add a person</button></Head>
        <Panel title={`${rows.length} people`} note="Planning loads files and requests material · Warehouse moves material and dispatches · Production starts and releases batches · Sales holds and books · Viewer can only look.">
          <div className="scroll"><table>
            <thead><tr><th>Name</th><th>Role</th><th>Plant</th><th>Last seen</th><th>Status</th><th /></tr></thead>
            <tbody>{rows.map((u) => (
              <tr key={u.id}><td><b>{u.name}</b><small>{u.email}</small></td><td>{ROLE_LABEL[u.role]}</td><td>{u.plant}</td>
                <td>{u.last_seen ? ago(u.last_seen) : 'Never'}</td><td><Pill tone={u.active ? 'ok' : ''}>{u.active ? 'Active' : 'Switched off'}</Pill></td>
                <td><div className="row-acts"><button className="alt" onClick={() => edit(u)}>{u.id === me.id ? 'Edit (you)' : 'Edit'}</button></div></td></tr>
            ))}</tbody>
          </table></div>
        </Panel>
      </>
    )}</Loading>
  )
}

// ------------------------------------------------------------------ DMS link

export function Dms() {
  const state = useData('/dms-link')
  const { can } = useAuth()
  const { run } = useUi()
  const [q, setQ] = useState('')
  return (
    <Loading state={state}>{(d) => {
      const hidden = new Set(d.settings.hidden_skus)
      const toggle = (sku) => {
        const next = new Set(hidden)
        next.has(sku) ? next.delete(sku) : next.add(sku)
        run(() => api.put('/settings', { hidden_skus: [...next] }))
      }
      const rows = d.skus.filter((k) => contains(q, k.sku, k.name))
      return (
        <>
          <Head title="DMS link" text="What distributors see on the DMS for luggage: ready stock and free incoming from open-pool lines. The DMS reads it through /api/dms/stock." />
          <div className="dms">
            <Pill tone={d.settings.sync_on ? 'ok' : 'bad'}>{d.settings.sync_on ? 'Sync on' : 'Sync paused'}</Pill>
            <span>Version <b>{d.version}</b>{d.at && ` · last change ${ago(d.at)}`}</span>
            <span>Minimum order <b>{d.settings.min_order} packs</b></span>
            <span>Hold length <b>{d.settings.hold_hours} h</b></span>
          </div>
          <Kpis items={[
            { label: 'SKUs on sale', value: fmt(d.skus.filter((k) => !hidden.has(k.sku)).length), hi: true },
            { label: 'Ready stock', value: fmt(d.skus.reduce((a, k) => a + k.open, 0)) },
            { label: 'Free incoming', value: fmt(d.skus.reduce((a, k) => a + k.incoming, 0)) },
            { label: 'Packs ordered', value: fmt(d.skus.reduce((a, k) => a + k.orders, 0)) },
          ]} />
          <Panel title="SKUs" acts={<Search value={q} onChange={setQ} />}>
            {rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>FG INV</th><th className="n">Rate</th><th className="n">Ready</th><th className="n">Incoming</th><th>Next ready</th><th className="n">Ordered</th><th>On the DMS</th></tr></thead>
                <tbody>{rows.map((k) => (
                  <tr key={k.sku}><td><Fg sku={k.sku} name={k.name} /></td><td className="n">{money(k.rate)}</td><td className="n">{fmt(k.open)}</td>
                    <td className="n">{fmt(k.incoming)}</td><td>{day(k.next_ready)}</td><td className="n">{fmt(k.orders)}</td>
                    <td><button className={'switch' + (k.on_sale ? ' on' : '')} disabled={!can('admin')} aria-label={`Show ${k.sku} on the DMS`} aria-pressed={k.on_sale} onClick={() => toggle(k.sku)} /></td></tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>No open-pool SKUs yet.</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ settings

export function Settings() {
  const state = useData('/dms-link')
  const months = useData('/months')
  const { can } = useAuth()
  const { run, ask } = useUi()
  const admin = can('admin')
  return (
    <Loading state={state}>{(d) => {
      const s = d.settings
      const num = async (key, label, max, hint) => {
        const v = await ask({ title: label, text: hint, fields: [{ name: key, label, type: 'number', value: s[key], min: 1, max, step: 1 }] })
        if (v) run(() => api.put('/settings', v))
      }
      return (
        <>
          <Head title="Settings" text={admin ? 'Rules for the DMS link and the month.' : 'Only an admin can change these.'} />
          <Panel title="DMS link">
            <div className="set"><div className="line"><div><b>Sync with the DMS</b><p>When paused, distributors see no luggage stock and cannot order or book.</p></div>
              <button className={'switch' + (s.sync_on ? ' on' : '')} disabled={!admin} aria-pressed={s.sync_on} aria-label="Sync with the DMS"
                onClick={() => run(() => api.put('/settings', { sync_on: !s.sync_on }))} /></div></div>
            <div className="set"><div className="line"><div><b>Hold length · {s.hold_hours} hours</b><p>How long a hold keeps packs before they go back on sale.</p></div>
              {admin && <button className="alt" onClick={() => num('hold_hours', 'Hold length (hours)', 720)}>Change</button>}</div></div>
            <div className="set"><div className="line"><div><b>Minimum DMS order · {s.min_order} packs</b><p>The smallest order a distributor can place per SKU.</p></div>
              {admin && <button className="alt" onClick={() => num('min_order', 'Minimum order (packs)', 1000)}>Change</button>}</div></div>
          </Panel>
          {admin && (
            <Panel title="New month">
              <div className="set"><div className="line"><div><b>Close the month</b><p>Saves this month to Past months (downloadable as Excel), then starts a new month. Nothing in progress is lost: plant stock, material in transit, batches in production, unsold and reserved packs, holds, bookings and undispatched DMS orders carry over. The BOM stays loaded. Packs that were never started are not carried: put them in the new plan. Load and send the new plan afterwards.</p></div>
                <button style={{ background: 'var(--bad)', color: '#fff' }} onClick={async () => {
                  const v = await ask({ title: 'Close the month?', text: 'Planning will load and send a new plan for the next month. Type CLOSE to confirm.',
                    fields: [{ name: 'label', label: 'Name for this month', value: new Date().toLocaleDateString('en-IN', { month: 'short', year: 'numeric' }), required: true },
                      { name: 'word', label: 'Confirm', required: true }], ok: 'Close month', danger: true,
                    check: (x) => (x.word.trim().toUpperCase() === 'CLOSE' ? null : 'Type CLOSE to confirm.') })
                  if (v) run(() => api.post('/cycle/close', { label: v.label }))
                }}>Close month</button></div></div>
            </Panel>
          )}
          <Panel title="Past months">
            {months.data?.rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>Month</th><th>Closed</th><th className="n">Planned</th><th className="n">Produced</th><th className="n">Dispatched</th><th className="n">Scrapped</th><th /></tr></thead>
                <tbody>{months.data.rows.map((m) => (
                  <tr key={m.id}><td>{m.label}</td><td>{when(m.closed_at)}<small>{m.closed_by}</small></td>
                    <td className="n">{fmt(m.summary.planned)}</td><td className="n">{fmt(m.summary.produced)}</td>
                    <td className="n">{fmt(m.summary.dispatched)}</td><td className="n">{fmt(m.summary.scrapped)}</td>
                    <td><div className="row-acts"><button className="ghost" onClick={() => run(() => download(`/months/${m.id}/export`, `luggage-${m.label}.xlsx`))}>Download</button></div></td></tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>No month closed yet.</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}
