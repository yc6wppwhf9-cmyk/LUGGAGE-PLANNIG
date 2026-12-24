import { useState } from 'react'
import { api } from '../api'
import { useAuth } from '../auth'
import { Chips, Empty, Fg, Head, Kpis, Loading, Meter, Panel, Pill, Search, contains, day, fmt, left, money, pct, useData, useUi, when } from '../ui'

// ------------------------------------------------------------------ availability

export function Availability() {
  const state = useData('/plan')
  const lots = useData('/lots')
  const { can } = useAuth()
  const { run, ask } = useUi()
  const [q, setQ] = useState('')

  async function reserve(x) {
    const opts = []
    if (x.open > 0) opts.push({ value: 'SOH', label: `Ready stock · ${fmt(x.open)} packs` })
    if (x.free_incoming > 0) opts.push({ value: 'Incoming', label: `Arriving soon · ${fmt(x.free_incoming)} packs` })
    const v = await ask({
      title: `Hold or book · ${x.sku}`, text: x.name,
      fields: [
        { name: 'source', label: 'From', options: opts, value: opts[0].value },
        { name: 'type', label: 'Type', options: [{ value: '48h hold', label: 'Hold (expires automatically)' }, { value: 'Booking', label: 'Confirmed booking' }], value: '48h hold' },
        { name: 'customer', label: 'Customer', required: true },
        { name: 'qty', label: 'Packs', type: 'number', min: 1, step: 1 },
      ], ok: 'Reserve',
      check: (v) => {
        const max = v.source === 'SOH' ? x.open : x.free_incoming
        return v.qty > max ? `Only ${fmt(max)} packs are available from there.` : null
      },
    })
    if (v) run(() => api.post('/bookings', { ...v, item_id: Number(x.id) }))
  }

  const next = {}
  for (const l of lots.data?.rows || []) if (!next[l.item_id] || l.eta < next[l.item_id]) next[l.item_id] = l.eta

  return (
    <Loading state={state}>{(d) => {
      const pool = d.items.filter((x) => !x.po)
      const rows = pool.filter((x) => contains(q, x.sku, x.name))
      return (
        <>
          <Head title="Availability" text="Open-pool stock that Sales and DMS distributors can take: ready now or arriving from production." />
          <Kpis items={[
            { label: 'Ready stock', value: fmt(pool.reduce((a, x) => a + x.open, 0)), hi: true },
            { label: 'Arriving soon (free)', value: fmt(pool.reduce((a, x) => a + x.free_incoming, 0)) },
            { label: 'Held / booked', value: fmt(pool.reduce((a, x) => a + x.held, 0)) },
            { label: 'Ready stock value', value: money(pool.reduce((a, x) => a + x.open * (x.rate || 0), 0)) },
          ]} />
          <Panel title="Open-pool FGs" acts={<Search value={q} onChange={setQ} />}>
            {rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>Plant</th><th>FG INV</th><th className="n">Rate</th><th className="n">Ready</th><th className="n">Arriving</th><th>Next ready</th><th className="n">Held</th><th className="n">Dispatched</th><th /></tr></thead>
                <tbody>{rows.map((x) => (
                  <tr key={x.id}><td>{x.plant}</td><td><Fg sku={x.sku} name={x.name} /></td><td className="n">{money(x.rate)}</td>
                    <td className="n"><b>{fmt(x.open)}</b></td><td className="n">{fmt(x.free_incoming)}</td><td>{day(next[x.id])}</td>
                    <td className="n">{fmt(x.held)}</td><td className="n">{fmt(x.dispatched)}</td>
                    <td><div className="row-acts">{can('book') && <button disabled={!x.open && !x.free_incoming} onClick={() => reserve(x)}>Hold / book</button>}</div></td></tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>{pool.length ? 'Nothing matches.' : 'No open-pool lines in the plan.'}</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ holds and bookings

export function Bookings() {
  const state = useData('/bookings')
  const { can } = useAuth()
  const { run, ask } = useUi()
  const [show, setShow] = useState('Active')
  const [q, setQ] = useState('')
  return (
    <Loading state={state}>{(d) => {
      const rows = d.rows.filter((b) => (show === 'All' || b.state === show) && contains(q, b.no, b.customer, b.sku, b.name, b.distributor))
      const active = d.rows.filter((b) => b.state === 'Active')
      return (
        <>
          <Head title="Holds & bookings" text="Holds expire on their own and the packs go back on sale. Confirm a hold to make it a booking the warehouse can dispatch." />
          <Kpis items={[
            { label: 'Active holds', value: fmt(active.filter((b) => b.type === '48h hold').length), hi: true },
            { label: 'Active bookings', value: fmt(active.filter((b) => b.type === 'Booking').length) },
            { label: 'Packs allocated', value: fmt(active.reduce((a, b) => a + b.allocated, 0)) },
            { label: 'Waiting for production', value: fmt(active.reduce((a, b) => a + b.qty - b.allocated - b.sent, 0)) },
          ]} />
          <Panel title="Reservations" acts={<><Chips value={show} options={['Active', 'Dispatched', 'Released', 'Expired', 'Cancelled', 'All']} onChange={setShow} /><Search value={q} onChange={setQ} /></>}>
            {rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>No.</th><th>Customer</th><th>FG INV</th><th>From</th><th className="n">Packs</th><th>Allocated</th><th>Type</th><th>State</th><th /></tr></thead>
                <tbody>{rows.map((b) => (
                  <tr key={b.no}>
                    <td>{b.no}<small>{when(b.created_at)}</small></td><td>{b.customer}{b.distributor && <small>via DMS</small>}</td>
                    <td><Fg sku={b.sku} name={b.name} /></td><td>{b.source === 'SOH' ? 'Ready stock' : 'Arriving'}</td>
                    <td className="n">{fmt(b.qty)}{b.sent > 0 && <small>{fmt(b.sent)} sent</small>}</td>
                    <td><Meter value={pct(b.allocated + b.sent, b.qty)} /></td>
                    <td><Pill>{b.type}</Pill>{b.state === 'Active' && b.expires_at && <small>{left(b.expires_at)}</small>}</td>
                    <td><Pill>{b.state}</Pill></td>
                    <td><div className="row-acts">{can('book') && b.state === 'Active' && b.type === '48h hold' && <>
                      <button onClick={() => run(() => api.post(`/bookings/${b.no}/confirm`))}>Confirm</button>
                      <button className="ghost" onClick={async () => {
                        if (await ask({ title: `Release ${b.no}?`, text: `${fmt(b.qty)} packs for ${b.customer} go back on sale.`, ok: 'Release', danger: true }))
                          run(() => api.post(`/bookings/${b.no}/release`))
                      }}>Release</button>
                    </>}
                    {can('book') && b.state === 'Active' && b.type === 'Booking' && (
                      <button className="ghost" onClick={async () => {
                        if (await ask({ title: `Cancel ${b.no}?`, text: `${b.customer} gives up ${fmt(b.qty - b.sent)} packs${b.sent ? `; the ${fmt(b.sent)} already sent stay sent` : ''}. Allocated packs go to the next booking in line, then back on sale.`, ok: 'Cancel booking', danger: true }))
                          run(() => api.post(`/bookings/${b.no}/cancel`))
                      }}>Cancel booking</button>
                    )}</div></td>
                  </tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>Nothing here.</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ orders and POs

export function Orders() {
  const od = useData('/orders')
  const pl = useData('/plan')
  const [show, setShow] = useState('All')
  const orders = (od.data?.rows || []).filter((o) => show === 'All' || o.status === show)
  const pos = (pl.data?.items || []).filter((x) => x.po)
  return (
    <>
      <Head title="Orders & POs" text="Distributor orders placed on the DMS and customer PO lines in the plan." />
      <Panel title="Distributor orders (DMS)" acts={<Chips value={show} options={['All', 'Processing', 'Dispatched', 'Cancelled']} onChange={setShow} />}>
        {orders.length ? (
          <div className="scroll"><table>
            <thead><tr><th>Order</th><th>Distributor</th><th>FG INV</th><th className="n">Packs</th><th className="n">Amount</th><th>Placed</th><th>Status</th></tr></thead>
            <tbody>{orders.map((o) => (
              <tr key={o.no}><td>{o.no}</td><td>{o.distributor}</td><td><Fg sku={o.sku} name={o.name} /></td><td className="n">{fmt(o.qty)}</td>
                <td className="n">{money(o.amount)}</td><td>{when(o.placed_at)}</td><td><Pill>{o.status}</Pill>{o.dispatched_at && <small>{when(o.dispatched_at)}</small>}</td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>No distributor orders yet.</Empty>}
      </Panel>
      <Panel title="Customer POs">
        {pos.length ? (
          <div className="scroll"><table>
            <thead><tr><th>PO</th><th>FG INV</th><th className="n">Plan</th><th className="n">Produced</th><th className="n">Ready</th><th className="n">Dispatched</th><th>Progress</th></tr></thead>
            <tbody>{pos.map((x) => (
              <tr key={x.id}><td>{x.po}<small>{x.channel}</small></td><td><Fg sku={x.sku} name={x.name} /></td><td className="n">{fmt(x.plan)}</td>
                <td className="n">{fmt(x.produced)}</td><td className="n">{fmt(x.reserved)}</td><td className="n">{fmt(x.dispatched)}</td><td><Meter value={pct(x.dispatched, x.plan)} /></td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>No PO lines in the plan.</Empty>}
      </Panel>
    </>
  )
}

