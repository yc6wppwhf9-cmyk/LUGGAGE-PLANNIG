import { useState } from 'react'
import { api, templateUrl } from '../api'
import { useAuth } from '../auth'
import { Chips, Empty, Fg, HOME, Head, Kpis, Loading, Panel, Pill, Search, Upload, contains, fmt, useData, useUi, when } from '../ui'

// ------------------------------------------------------------------ plant stock

export function Stock() {
  const state = useData('/materials')
  const { can, user } = useAuth()
  const { run, ask } = useUi()
  const [plant, setPlant] = useState(user.plant === 'Cosmus' ? 'Cosmus' : 'B15')
  const [q, setQ] = useState('')
  const [busy, setBusy] = useState(false)

  async function receipt(m) {
    const v = await ask({
      title: `Unplanned receipt · ${m.name}`, text: `${m.plant} has ${fmt(m.on_hand)} ${m.unit}. Use this for material that arrived without a request.`,
      fields: [{ name: 'qty', label: `Quantity received${m.unit ? ` (${m.unit})` : ''}`, type: 'number', min: 0.001 }], ok: 'Add to stock',
    })
    if (v) run(() => api.post('/materials/receipt', { plant: m.plant, key: m.key, qty: v.qty }))
  }

  return (
    <Loading state={state}>{(d) => {
      const all = d.rows.filter((r) => r.plant === plant)
      const rows = all.filter((r) => contains(q, r.name, r.code))
      return (
        <>
          <Head title={`${plant} stock`} text="Components on hand at each plant. Starting a batch uses stock; requests received and receipts add to it.">
            <Chips value={plant} options={['B15', 'Cosmus']} onChange={setPlant} />
          </Head>
          <Kpis items={[
            { label: 'Components tracked', value: fmt(all.length), hi: true },
            { label: 'Short for the plan', value: fmt(all.filter((r) => r.status === 'Short').length) },
            { label: 'In transit', value: fmt(all.filter((r) => r.in_transit > 0).length), sub: 'components on the way' },
            { label: 'Out of stock', value: fmt(all.filter((r) => r.on_hand <= 0 && r.need > 0).length), sub: 'needed but zero on hand' },
          ]} />
          <Panel title="Components" acts={<>
            <Search value={q} onChange={setQ} placeholder="Component or code" />
            {can('upload_stock', plant) && <Upload label={busy ? 'Reading…' : `Upload ${plant} stock count`} disabled={busy}
              onFile={async (f) => { setBusy(true); await run(() => api.upload(`/uploads/stock-${plant}`, f)); setBusy(false) }} />}
            <a href={templateUrl('stock')}><button type="button" className="alt">Template</button></a>
          </>} note="A stock count sets on-hand for each component in the file. Components not in the file keep their figure.">
            {rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>Component</th><th>Unit</th><th className="n">On hand</th><th className="n">In transit</th><th className="n">Plan still needs</th><th>Status</th><th /></tr></thead>
                <tbody>{rows.slice(0, 500).map((m) => (
                  <tr key={m.key}><td><b>{m.name}</b><small>{m.code || '—'}</small></td><td>{m.unit || '—'}</td>
                    <td className="n" style={m.on_hand < 0 ? { color: 'var(--bad)' } : undefined}>{fmt(m.on_hand)}</td>
                    <td className="n">{fmt(m.in_transit)}</td><td className="n">{fmt(m.need)}</td><td><Pill>{m.status}</Pill></td>
                    <td><div className="row-acts">{can('move_material', m.plant) && <button className="alt" onClick={() => receipt(m)}>Receipt</button>}</div></td></tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>{all.length ? 'Nothing matches.' : `No stock loaded for ${plant} yet.`}</Empty>}
            {rows.length > 500 && <p className="note">Showing the first 500 of {rows.length}. Search to narrow down.</p>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ material inward

function Returns() {
  const state = useData('/lots')
  const { can } = useAuth()
  const { run, ask } = useUi()
  const rows = (state.data?.rows || []).filter((l) => l.to_return > 0)
  if (!rows.length) return null

  async function receive(l) {
    const v = await ask({
      title: `Receive ${l.no} from ${l.plant}`, text: `${l.name} · ${fmt(l.to_return)} packs still at ${l.plant}. Enter only what reached ${HOME}; the rest stays listed.`,
      fields: [{ name: 'qty', label: 'Packs received', type: 'number', value: l.to_return, min: 1, max: l.to_return, step: 1 }], ok: 'Receive',
    })
    if (v) run(() => api.post(`/lots/${l.no}/return`, v))
  }

  return (
    <Panel title="Finished packs coming back" note={`Packs go on sale only after they are received at ${HOME} and barcoded.`}>
      <div className="scroll"><table>
        <thead><tr><th>Batch</th><th>From</th><th>FG INV</th><th>Goes to</th><th className="n">Still there</th><th className="n">Received, not barcoded</th><th /></tr></thead>
        <tbody>{rows.map((l) => (
          <tr key={l.no}><td>{l.no}</td><td>{l.plant}</td><td><Fg sku={l.sku} name={l.name} /></td><td>{l.owner}</td>
            <td className="n"><b>{fmt(l.to_return)}</b></td><td className="n">{fmt(l.ready)}</td>
            <td><div className="row-acts">{can('move_material', HOME) && <button onClick={() => receive(l)}>Receive</button>}</div></td></tr>
        ))}</tbody>
      </table></div>
    </Panel>
  )
}

export function Inward() {
  const state = useData('/requests')
  const { can } = useAuth()
  const { run, ask } = useUi()
  const [show, setShow] = useState('Open')
  const [q, setQ] = useState('')

  async function receive(r) {
    const v = await ask({
      title: `Receive ${r.no}`, text: `${fmt(r.qty)} ${r.unit} ${r.name} sent to ${r.plant}. Enter what passed inspection; the rest is written off.`,
      fields: [{ name: 'qty', label: `Accepted${r.unit ? ` (${r.unit})` : ''}`, type: 'number', value: r.qty, min: 0, max: r.qty }], ok: 'Receive',
    })
    if (v) run(() => api.post(`/requests/${r.no}/receive`, v))
  }

  return (
    <Loading state={state}>{(d) => {
      const by = (s) => d.rows.filter((r) => r.status === s)
      const rows = d.rows.filter((r) => (show === 'Open' ? ['Requested', 'In transit'].includes(r.status) : r.status === show || show === 'All')
        && contains(q, r.no, r.name, r.plant))
      return (
        <>
          <Head title="Material inward" text="Material for each plant, and finished packs coming back from Cosmus." />
          <Kpis items={[
            { label: 'To ship', value: fmt(by('Requested').length), hi: true },
            { label: 'In transit', value: fmt(by('In transit').length) },
            { label: 'Received', value: fmt(by('Received').length) },
            { label: 'Cancelled', value: fmt(by('Cancelled').length) },
          ]} />
          <Returns />
          <Panel title="Material requests" note="Ship requests from the central store, then receive them at the plant." acts={<><Chips value={show} options={['Open', 'Received', 'Cancelled', 'All']} onChange={setShow} /><Search value={q} onChange={setQ} /></>}>
            {rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>No.</th><th>Plant</th><th>Component</th><th className="n">Qty</th><th>Raised</th><th>Status</th><th /></tr></thead>
                <tbody>{rows.map((r) => (
                  <tr key={r.no}>
                    <td>{r.no}</td><td>{r.plant}</td><td>{r.name}</td>
                    <td className="n">{fmt(r.qty)} {r.unit}{r.status === 'Received' && r.received !== r.qty && <small>{fmt(r.received)} accepted</small>}</td>
                    <td>{when(r.raised_at)}<small>{r.raised_by}</small></td>
                    <td><Pill>{r.status}</Pill>{r.status === 'Received' && <small>{when(r.received_at)}</small>}{r.status === 'In transit' && <small>since {when(r.shipped_at)}</small>}</td>
                    <td><div className="row-acts">
                      {can('move_material', r.plant) && r.status === 'Requested' && <button onClick={() => run(() => api.post(`/requests/${r.no}/ship`))}>Ship</button>}
                      {can('move_material', r.plant) && r.status === 'In transit' && <button onClick={() => receive(r)}>Receive</button>}
                    </div></td>
                  </tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>{show === 'Open' ? 'No requests waiting.' : 'Nothing here.'}</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ finished goods

export function Finished() {
  const state = useData('/finished-goods')
  const [q, setQ] = useState('')
  return (
    <Loading state={state}>{(d) => {
      const rows = d.items.filter((x) => (x.open || x.held || x.reserved || x.to_ship || x.packed || x.dispatched) && contains(q, x.sku, x.name, x.po))
      return (
        <>
          <Head title="Finished goods" text="Barcoded packs by owner: open on the DMS, held for a customer, reserved for a PO or packed for a DMS order." />
          <Kpis items={[
            { label: 'Open on the DMS', value: fmt(d.kpis.open), hi: true },
            { label: 'Held / booked', value: fmt(d.kpis.held) },
            { label: 'Reserved for POs', value: fmt(d.kpis.reserved) },
            { label: 'Packed for DMS orders', value: fmt(d.kpis.to_ship) },
            { label: 'Awaiting barcode', value: fmt(d.kpis.packed) },
            { label: 'Still at Cosmus', value: fmt(d.kpis.returning), sub: 'packed, not received back' },
          ]} />
          <Panel title="By FG" acts={<Search value={q} onChange={setQ} />}>
            {rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>Made at</th><th>FG INV</th><th>Owner</th><th className="n">Open</th><th className="n">Held</th><th className="n">Reserved</th>
                  <th className="n">DMS orders</th><th className="n">Awaiting barcode</th><th className="n">Still at Cosmus</th><th className="n">Dispatched</th></tr></thead>
                <tbody>{rows.map((x) => (
                  <tr key={x.id}><td>{x.plant}</td><td><Fg sku={x.sku} name={x.name} /></td><td>{x.po ? `${x.channel} · ${x.po}` : 'Open pool'}</td>
                    <td className="n">{fmt(x.open)}</td><td className="n">{fmt(x.held)}</td><td className="n">{fmt(x.reserved)}</td>
                    <td className="n">{fmt(x.to_ship)}</td><td className="n">{fmt(x.packed - x.returning)}</td><td className="n">{fmt(x.returning)}</td><td className="n">{fmt(x.dispatched)}</td></tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>No finished goods yet.</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ dispatch

export function Dispatch() {
  const fg = useData('/finished-goods')
  const bk = useData('/bookings')
  const od = useData('/orders')
  const { can } = useAuth()
  const { run, ask } = useUi()

  async function qty(title, text, max, path) {
    const v = await ask({ title, text, fields: [{ name: 'qty', label: 'Packs to dispatch', type: 'number', value: max, min: 1, max, step: 1 }], ok: 'Dispatch' })
    if (v) run(() => api.post(path, v))
  }

  const pos = (fg.data?.items || []).filter((x) => x.po && x.reserved > 0)
  const books = (bk.data?.rows || []).filter((b) => b.state === 'Active' && b.allocated > 0)
  const orders = (od.data?.rows || []).filter((o) => o.status === 'Processing')
  const ready = (x) => x.type === 'Booking'

  return (
    <>
      <Head title="Dispatch" text="Everything packed and waiting to leave: customer POs, customer bookings and distributor orders from the DMS." />
      <Kpis items={[
        { label: 'PO packs ready', value: fmt(pos.reduce((a, x) => a + x.reserved, 0)), hi: true },
        { label: 'Booked packs ready', value: fmt(books.filter(ready).reduce((a, b) => a + b.allocated, 0)) },
        { label: 'DMS orders to ship', value: fmt(orders.length), sub: `${fmt(orders.reduce((a, o) => a + o.qty, 0))} packs` },
      ]} />
      <Panel title="Distributor orders (DMS)">
        {orders.length ? (
          <div className="scroll"><table>
            <thead><tr><th>Order</th><th>Distributor</th><th>FG INV</th><th className="n">Packs</th><th>Placed</th><th /></tr></thead>
            <tbody>{orders.map((o) => (
              <tr key={o.no}><td>{o.no}</td><td>{o.distributor}</td><td><Fg sku={o.sku} name={o.name} /></td><td className="n">{fmt(o.qty)}</td><td>{when(o.placed_at)}</td>
                <td><div className="row-acts">{can('dispatch', HOME) && <button onClick={async () => {
                  if (await ask({ title: `Dispatch ${o.no}?`, text: `${fmt(o.qty)} packs of ${o.name} to ${o.distributor}.`, ok: 'Dispatch' }))
                    run(() => api.post(`/orders/${o.no}/ship`))
                }}>Dispatch</button>}</div></td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>No distributor orders waiting.</Empty>}
      </Panel>
      <Panel title="Customer POs">
        {pos.length ? (
          <div className="scroll"><table>
            <thead><tr><th>PO</th><th>FG INV</th><th className="n">Ready</th><th className="n">Dispatched</th><th className="n">Plan</th><th /></tr></thead>
            <tbody>{pos.map((x) => (
              <tr key={x.id}><td>{x.po}<small>{x.channel}</small></td><td><Fg sku={x.sku} name={x.name} /></td><td className="n">{fmt(x.reserved)}</td>
                <td className="n">{fmt(x.dispatched)}</td><td className="n">{fmt(x.plan)}</td>
                <td><div className="row-acts">{can('dispatch', HOME) && <button onClick={() => qty(`Dispatch against ${x.po}`, `${x.name} · ${fmt(x.reserved)} packs ready.`, x.reserved, `/plan/${x.id}/dispatch`)}>Dispatch</button>}</div></td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>No PO stock waiting.</Empty>}
      </Panel>
      <Panel title="Customer bookings" note="Holds must be confirmed as bookings by Sales before they can be dispatched.">
        {books.length ? (
          <div className="scroll"><table>
            <thead><tr><th>Booking</th><th>Customer</th><th>FG INV</th><th className="n">Ready</th><th className="n">Sent</th><th className="n">Booked</th><th>Type</th><th /></tr></thead>
            <tbody>{books.map((b) => (
              <tr key={b.no}><td>{b.no}</td><td>{b.customer}</td><td><Fg sku={b.sku} name={b.name} /></td><td className="n">{fmt(b.allocated)}</td>
                <td className="n">{fmt(b.sent)}</td><td className="n">{fmt(b.qty)}</td><td><Pill>{b.type}</Pill></td>
                <td><div className="row-acts">{can('dispatch', HOME) && ready(b) && <button onClick={() => qty(`Dispatch ${b.no}`, `${b.name} for ${b.customer}.`, b.allocated, `/bookings/${b.no}/dispatch`)}>Dispatch</button>}</div></td></tr>
            ))}</tbody>
          </table></div>
        ) : <Empty>No booked stock waiting.</Empty>}
      </Panel>
    </>
  )
}
