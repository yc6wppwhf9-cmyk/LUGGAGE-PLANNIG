import { useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { api, templateUrl } from '../api'
import { useAuth } from '../auth'
import {
  Chips, Empty, Fg, Head, Kpis, Loading, Meter, Panel, Pill, Search, Upload, contains, copy, fmt, money, pct, useData, useUi, when,
} from '../ui'

// ------------------------------------------------------------------ monthly inputs

const INPUTS = [
  { key: 'bom', kind: 'bom', tpl: 'bom', title: 'Bill of materials', can: 'upload_plan',
    text: 'FG INV · ITEM_NAME · RM INV · DEPARTMENT · COMPONENT NAME · COMPONENT_QUANTITY. Every sheet is read; BASIC, BARCODE and MAKING rows are skipped.' },
  { key: 'stock_B15', plant: 'B15', kind: 'stock-B15', tpl: 'stock', title: 'B15 stock', can: 'upload_stock',
    text: 'Component Code · Component · Unit · Available. Before the month starts this is opening stock; after, it is a stock count.' },
  { key: 'stock_Cosmus', plant: 'Cosmus', kind: 'stock-Cosmus', tpl: 'stock', title: 'Cosmus stock', can: 'upload_stock',
    text: 'Same format as B15. Only components the plan uses are tracked.' },
  { key: 'plan', kind: 'plan', tpl: 'plan', title: 'Production plan', can: 'upload_plan',
    text: 'Plant · FG INV · Planned packs, optional Channel · PO · Rate. Lines without a PO go to the DMS open pool.' },
]

export function Inputs() {
  const state = useData('/overview')
  const go = useNavigate()
  const { can } = useAuth()
  const { run, ask } = useUi()
  const [busy, setBusy] = useState('')

  async function send(inp, file) {
    setBusy(inp.key)
    await run(() => api.upload(`/uploads/${inp.kind}`, file))
    setBusy('')
  }

  return (
    <Loading state={state}>{(d) => {
      const L = d.live
      return (
        <>
          <Head title="Monthly inputs" text="Load the BOM, both plants' stock and the plan. Every figure in the app is worked out live from these and from what the teams record." />
          <Kpis items={[
            { label: 'Planned packs', value: fmt(L.planned), sub: `${L.lines} FG lines`, hi: true },
            { label: 'Produced', value: fmt(L.produced), sub: `${fmt(L.in_process)} in process` },
            { label: 'Dispatched', value: fmt(L.dispatched), sub: `${L.complete_pct}% of plan`, meter: L.complete_pct },
            { label: 'Balance to dispatch', value: fmt(L.balance) },
            { label: 'Can start now', value: fmt(L.can_start), sub: `of ${fmt(L.to_start)} still to start` },
            { label: 'Blocked by material', value: fmt(L.blocked), sub: L.blocked ? 'see FG-wise shortage' : 'nothing blocked' },
          ]} />
          <Panel title="Files for this month" acts={d.started ? <Pill tone="warn">Month in progress</Pill> : <Pill>Not started</Pill>}
            note={d.started
              ? 'The plan is with Production, so the BOM and plan are locked. Stock files now count as stock checks. At month end an admin closes the month in Admin → Settings.'
              : `Load in this order: BOM → stock → plan, then send the plan to Production from the Production plan page. Loading a new BOM clears the plan.${d.carried_from ? ` Stock and work carried over from ${d.carried_from} stay.` : ''}`}>
            <div className="imports">
              {INPUTS.map((inp) => {
                const info = d.inputs[inp.key]
                const locked = d.started && (inp.key === 'bom' || inp.key === 'plan')
                return (
                  <div className="inp" key={inp.key}>
                    <div>
                      <h3 style={{ fontSize: 16, marginBottom: 6 }}>{inp.title}</h3>
                      <p>{inp.text}</p>
                    </div>
                    {info ? <small>✓ {info.file} · {fmt(info.rows)} rows · {when(info.at)} by {info.by}</small> : <small>Not loaded yet</small>}
                    <div className="acts">
                      {can(inp.can, inp.plant) && (
                        <Upload label={busy === inp.key ? 'Reading…' : info ? 'Replace' : 'Upload'} disabled={locked || !!busy}
                          onFile={(f) => send(inp, f)} />
                      )}
                      <a href={templateUrl(inp.tpl)}><button className="alt" type="button">Template</button></a>
                    </div>
                  </div>
                )
              })}
            </div>
          </Panel>
          {can('send_plan') && d.inputs.plan && !d.plan_sent_at && (
            <Panel title="Plan not sent yet"><Empty>Production cannot start batches until the plan is sent. Check it on <button className="link" onClick={() => go('/planning/plan')}>Production plan</button> and press Send.</Empty></Panel>
          )}
          {d.coverage_at_import && (
            <Panel title="When the plan was loaded">
              <div className="bars">
                <div className="bar">
                  <div className="lab"><b>Opening stock covered</b><span>{fmt(d.coverage_at_import.buildable)} of {fmt(d.coverage_at_import.planned)} packs · {pct(d.coverage_at_import.buildable, d.coverage_at_import.planned)}%</span></div>
                  <div className="track"><i style={{ width: `${pct(d.coverage_at_import.buildable, d.coverage_at_import.planned)}%`, background: 'var(--brand)' }} /></div>
                </div>
                <div className="bar">
                  <div className="lab"><b>Dispatched so far</b><span>{fmt(L.dispatched)} of {fmt(L.planned)} packs · {L.complete_pct}%</span></div>
                  <div className="track"><i style={{ width: `${L.complete_pct}%`, background: 'var(--ok)' }} /></div>
                </div>
              </div>
            </Panel>
          )}
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ production plan

export function Plan() {
  const state = useData('/plan')
  const { can } = useAuth()
  const { run, ask } = useUi()
  const [q, setQ] = useState('')
  const [plant, setPlant] = useState('All')

  async function editDraft(x) {
    await ask({
      send: (v) => api.post(`/plan/${x.id}/draft`, v),
      title: `Monthly plan · ${x.sku}`, text: `${x.name}. Already started: ${fmt(x.started)} packs${x.po ? ` · PO quantity ${fmt(x.ordered)}` : ''}.`,
      fields: [{ name: 'qty', label: 'Planned packs', type: 'number', value: x.draft, min: Math.max(1, x.started), max: x.po ? x.ordered : 100000, step: 1 }],
    })
  }

  async function editRate(x) {
    await ask({
      send: (v) => api.post(`/plan/${x.id}/rate`, v),
      title: `Rate · ${x.sku}`, text: x.po ? `${x.name}. Applies to ${x.po}.` : `${x.name}. Applies to every open-pool line of this FG: it is the price on the DMS.`,
      fields: [{ name: 'rate', label: 'Rate (₹ per pack)', type: 'number', value: x.rate || '', min: 0.01 }],
    })
  }

  return (
    <Loading state={state}>{(d) => {
      const rows = d.items.filter((x) => (plant === 'All' || x.plant === plant) && contains(q, x.sku, x.name, x.po, x.channel))
      const changed = d.items.filter((x) => x.draft !== x.plan)
      const fresh = d.items.some((x) => !x.carried)
      const unsent = fresh && !d.plan_sent_at
      const over = [...new Map(d.items.filter((x) => x.po_balance?.over).map((x) => [`${x.po} ${x.sku}`, x])).values()]
      const overText = over.length ? ` Check first: ${over.slice(0, 5).map((x) => `${x.po} ${x.sku} is ${fmt(x.po_balance.over)} packs above what is left on the PO`).join('; ')}${over.length > 5 ? ` and ${over.length - 5} more` : ''}.` : ''
      const tot = (k) => rows.reduce((a, x) => a + (k === 'dispatched' || !x.carried ? x[k] : 0), 0)  // carried lines are last month's stock
      return (
        <>
          <Head title="Production plan" text="Each FG line in priority order, with live progress from start to dispatch.">
            {can('send_plan') && (
              <button disabled={!unsent && !changed.length} onClick={async () => {
                const text = unsent
                  ? 'Production can start batches once the plan is sent. The BOM and plan files then lock until the month is closed.'
                  : `${changed.length} line${changed.length > 1 ? 's' : ''} changed. Production will work to the new quantities.`
                if (await ask({ title: unsent ? 'Send the plan to Production?' : 'Send the revised plan?', text: text + overText, ok: over.length ? 'Send anyway' : 'Send to production' }))
                  run(() => api.post('/plan/send'))
              }}>{unsent ? 'Send plan to production' : changed.length ? `Send ${changed.length} change${changed.length > 1 ? 's' : ''} to production` : 'Plan is up to date'}</button>
            )}
          </Head>
          <Kpis items={[
            { label: 'Planned', value: fmt(tot('plan')), hi: true },
            { label: 'Started', value: fmt(tot('started')) },
            { label: 'Produced', value: fmt(tot('produced')) },
            { label: 'Dispatched', value: fmt(tot('dispatched')), meter: pct(tot('dispatched'), tot('plan')), sub: `${pct(tot('dispatched'), tot('plan'))}% complete` },
          ]} />
          {over.length > 0 && (
            <Panel title={`Check PO quantity · ${over.length}`} note="Earlier months already sent or made part of these POs. Click the plan figure to lower it. If the customer raised the PO, send the plan as it is.">
              <div className="scroll"><table>
                <thead><tr><th>PO</th><th>FG INV</th><th className="n">PO quantity</th><th className="n">Sent before</th><th className="n">Carried over</th><th className="n">Left</th><th className="n">Plan is over by</th></tr></thead>
                <tbody>{over.map((x) => { const b = x.po_balance; return (
                  <tr key={x.id}><td>{x.po}</td><td><Fg sku={x.sku} name={x.name} /></td><td className="n">{fmt(b.total)}</td><td className="n">{fmt(b.sent)}</td>
                    <td className="n">{fmt(b.carried)}</td><td className="n">{fmt(b.left)}</td><td className="n" style={{ color: 'var(--bad)', fontWeight: 600 }}>{fmt(b.over)}</td></tr>
                ) })}</tbody>
              </table></div>
            </Panel>
          )}
          <Panel title={`${rows.length} FG lines`} acts={<><Chips value={plant} options={['All', 'B15', 'Cosmus']} onChange={setPlant} /><Search value={q} onChange={setQ} placeholder="FG, name or PO" /></>}
            note={d.plan_sent_at ? `Plan last sent ${when(d.plan_sent_at)}.` : fresh ? 'Not sent to Production yet.' : null}>
            {rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>#</th><th>Plant</th><th>FG INV</th><th>Channel · PO</th><th className="n">Rate</th><th className="n">Plan</th>
                  <th className="n">Started</th><th className="n">Produced</th><th className="n">Dispatched</th><th>Progress</th></tr></thead>
                <tbody>{rows.map((x) => (
                  <tr key={x.id}>
                    <td>{x.priority}</td><td>{x.plant}</td><td><Fg sku={x.sku} name={x.name} /></td>
                    <td>{x.channel || '—'}<small>{x.po || 'Open pool (DMS)'}</small>{x.po_balance && <small style={x.po_balance.over ? { color: 'var(--bad)' } : undefined} title={`${fmt(x.po_balance.sent)} sent in earlier months, ${fmt(x.po_balance.carried)} carried over`}>{fmt(x.po_balance.left)} left of {fmt(x.po_balance.total)}</small>}</td>
                    <td className="n">{can('send_plan') ? <button className="link" onClick={() => editRate(x)} title="Change the rate">{x.rate ? money(x.rate) : 'Set rate'}</button> : money(x.rate)}</td>
                    <td className="n">
                      {can('send_plan') && !x.carried ? <button className="link" onClick={() => editDraft(x)} title="Change the plan">{fmt(x.draft)}</button> : fmt(x.plan)}
                      {x.draft !== x.plan && <small>was {fmt(x.plan)}</small>}
                    </td>
                    <td className="n">{fmt(x.started)}</td><td className="n">{fmt(x.produced)}</td><td className="n">{fmt(x.dispatched)}</td>
                    <td><Meter value={pct(x.dispatched, x.plan)} /></td>
                  </tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>{d.items.length ? 'Nothing matches.' : 'No plan loaded yet. Upload it in Monthly inputs.'}</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ FG-wise shortage

export function Shortage() {
  const [transit, setTransit] = useState(false)
  const state = useData(`/fg-shortage?transit=${transit}`)
  const { say } = useUi()
  const [show, setShow] = useState('Short')
  const [q, setQ] = useState('')

  return (
    <Loading state={state}>{(d) => {
      const rows = d.rows.filter((r) => (show === 'All' ? r.to_start > 0 : show === 'Short' ? r.blocked > 0 : r.to_start > 0 && r.blocked === 0)
        && contains(q, r.sku, r.name, r.po, ...r.short.map((c) => c.name)))
      const text = ['Plant\tFG INV\tItem\tTo start\tCan start\tBlocked\tComponent\tCode\tNeed\tHave\tShort\tUnit']
        .concat(rows.flatMap((r) => r.short.map((c) => [r.plant, r.sku, r.name, r.to_start, r.can_start, r.blocked, c.name, c.code, c.need, c.have, c.short, c.unit].join('\t'))))
        .join('\n')
      return (
        <>
          <Head title="FG-wise shortage" text="Lines are filled in priority order from plant stock: what each FG can start now and which components block the rest.">
            <label className="tools"><input type="checkbox" checked={transit} onChange={(e) => setTransit(e.target.checked)} /> Count material in transit</label>
          </Head>
          <Kpis items={[
            { label: 'FGs short', value: fmt(d.kpis.fgs_short), sub: `of ${fmt(d.kpis.fgs_open)} still to start`, hi: true },
            { label: 'Packs blocked', value: fmt(d.kpis.blocked) },
            { label: 'Packs that can start', value: fmt(d.kpis.can_start) },
            { label: 'Components short', value: fmt(d.kpis.components_short) },
          ]} />
          <Panel title={`${rows.length} FG lines`} acts={<>
            <Chips value={show} options={['Short', 'Ready', 'All']} onChange={setShow} />
            <Search value={q} onChange={setQ} placeholder="FG or component" />
            <button className="alt" disabled={!rows.some((r) => r.short.length)} onClick={() => copy(text, say)}>Copy list</button>
          </>}>
            {rows.length ? rows.map((r) => (
              <details className="fg" key={r.id}>
                <summary>
                  <div className="fgc"><b>{r.sku} · {r.plant}</b><small>{r.name}{r.po ? ` · ${r.po}` : ''}</small></div>
                  <div className="nums">
                    <span><b>{fmt(r.to_start)}</b>to start</span>
                    <span><b style={{ color: 'var(--ok)' }}>{fmt(r.can_start)}</b>can start</span>
                    <span><b style={{ color: r.blocked ? 'var(--bad)' : undefined }}>{fmt(r.blocked)}</b>blocked</span>
                  </div>
                </summary>
                {r.short.length ? (
                  <div className="scroll"><table>
                    <thead><tr><th>Component</th><th className="n">Per pack</th><th className="n">Need</th><th className="n">Have</th><th className="n">Short</th><th className="n">Allows</th></tr></thead>
                    <tbody>{r.short.map((c) => (
                      <tr key={c.key}><td><b>{c.name}</b><small>{c.code}</small></td><td className="n">{fmt(c.per)}</td>
                        <td className="n">{fmt(c.need)} {c.unit}</td><td className="n">{fmt(c.have)}</td>
                        <td className="n" style={{ color: 'var(--bad)', fontWeight: 600 }}>{fmt(c.short)}</td><td className="n">{fmt(c.allows)} packs</td></tr>
                    ))}</tbody>
                  </table></div>
                ) : <Empty>Material is covered for every pack still to start.</Empty>}
              </details>
            )) : <Empty>{show === 'Short' ? 'No FG is short of material.' : 'Nothing to show.'}</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ material plan

const STATUSES = ['All', 'Short', 'Requested', 'Awaiting transit', 'Covered', 'Not needed']

export function Materials() {
  const [draft, setDraft] = useState(false)
  const state = useData(`/materials?draft=${draft}`)
  const reqs = useData('/requests')
  const { can } = useAuth()
  const { run, ask, say } = useUi()
  const go = useNavigate()
  const [status, setStatus] = useState('Short')
  const [plant, setPlant] = useState('All')
  const [q, setQ] = useState('')

  async function request(m) {
    await ask({
      send: (v) => api.post('/requests', { plant: m.plant, key: m.key, qty: v.qty }),
      title: `Request ${m.name}`, text: `${m.plant} · needs ${fmt(m.need)} ${m.unit}, has ${fmt(m.on_hand)}, ${fmt(m.in_transit)} in transit, ${fmt(m.requested)} already requested.`,
      fields: [{ name: 'qty', label: `Quantity${m.unit ? ` (${m.unit})` : ''}`, type: 'number', value: m.short || '', min: 0.001 }],
      ok: 'Send to warehouse',
    })
  }

  async function requestAll(list) {
    await ask({
      send: () => api.post('/requests/short', { draft, items: list.map((m) => ({ plant: m.plant, key: m.key })) }),
      title: `Request ${list.length} component${list.length > 1 ? 's' : ''}?`,
      text: `Sends the warehouse one request per component for the full short quantity: ${list.slice(0, 5).map((m) => `${m.name} ${fmt(m.short)} ${m.unit} (${m.plant})`).join(', ')}${list.length > 5 ? ` and ${list.length - 5} more` : ''}.`,
      ok: 'Send to warehouse',
    })
  }

  const open = (reqs.data?.rows || []).filter((r) => r.status === 'Requested')

  return (
    <Loading state={state}>{(d) => {
      const counts = Object.fromEntries(STATUSES.map((s) => [s, d.rows.filter((r) => (s === 'All' || r.status === s) && (plant === 'All' || r.plant === plant)).length]))
      const rows = d.rows.filter((r) => (status === 'All' || r.status === status) && (plant === 'All' || r.plant === plant) && contains(q, r.name, r.code))
      const short = rows.filter((r) => r.short > 0)
      const text = ['Plant\tCode\tComponent\tUnit\tNeed\tOn hand\tIn transit\tRequested\tShort\tStatus']
        .concat(rows.map((r) => [r.plant, r.code, r.name, r.unit, r.need, r.on_hand, r.in_transit, r.requested, r.short, r.status].join('\t'))).join('\n')
      return (
        <>
          <Head title="Material plan" text="What the rest of the plan needs at each plant against stock, transit and open requests. Requested quantities count, so nothing is asked for twice.">
            <label className="tools"><input type="checkbox" checked={draft} onChange={(e) => setDraft(e.target.checked)} /> Use the draft plan</label>
          </Head>
          <Kpis items={[
            { label: 'Short', value: fmt(counts.Short), sub: 'components to request', hi: true },
            { label: 'Requested', value: fmt(counts.Requested), sub: 'waiting for warehouse' },
            { label: 'Awaiting transit', value: fmt(counts['Awaiting transit']) },
            { label: 'Covered', value: fmt(counts.Covered) },
          ]} />
          <Panel title="Components" acts={<>
            <Chips value={plant} options={['All', 'B15', 'Cosmus']} onChange={setPlant} />
            <Search value={q} onChange={setQ} placeholder="Component or code" />
            {can('request_material') && short.length > 1 && <button onClick={() => requestAll(short)}>Request all {fmt(short.length)}</button>}
            <button className="alt" disabled={!rows.length} onClick={() => copy(text, say)}>Copy</button>
          </>}>
            <div style={{ padding: '12px 20px 0' }}>
              <Chips value={status} options={STATUSES.map((s) => ({ value: s, label: `${s} · ${counts[s]}` }))} onChange={setStatus} />
            </div>
            {rows.length ? (
              <div className="scroll" style={{ marginTop: 12 }}><table>
                <thead><tr><th>Plant</th><th>Component</th><th className="n">Need</th><th className="n">On hand</th><th className="n">In transit</th>
                  <th className="n">Requested</th><th className="n">Short</th><th>Status</th><th /></tr></thead>
                <tbody>{rows.slice(0, 500).map((m) => (
                  <tr key={m.plant + m.key}>
                    <td>{m.plant}</td><td><b>{m.name}</b><small>{m.code || '—'}{m.unit ? ` · ${m.unit}` : ''}</small></td>
                    <td className="n">{fmt(m.need)}</td><td className="n">{fmt(m.on_hand)}</td><td className="n">{fmt(m.in_transit)}</td>
                    <td className="n">{fmt(m.requested)}{m.requests.length > 0 && <small>{m.requests.join(', ')}</small>}</td>
                    <td className="n" style={m.short ? { color: 'var(--bad)', fontWeight: 600 } : undefined}>{fmt(m.short)}</td>
                    <td><Pill>{m.status}</Pill></td>
                    <td><div className="row-acts">{can('request_material') && m.short > 0 && <button onClick={() => request(m)}>Request {fmt(m.short)}</button>}</div></td>
                  </tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>{d.rows.length ? `No components are ${status === 'All' ? 'here' : status.toLowerCase()}.` : 'Load the BOM, stock and plan first.'}</Empty>}
            {rows.length > 500 && <p className="note">Showing the first 500 of {rows.length}. Search to narrow down.</p>}
          </Panel>
          <Panel title={`Open requests · ${open.length}`} acts={<button className="alt" onClick={() => go('/warehouse/inward')}>All requests</button>}>
            {open.length ? (
              <div className="scroll"><table>
                <thead><tr><th>No.</th><th>Plant</th><th>Component</th><th className="n">Qty</th><th>Raised</th><th /></tr></thead>
                <tbody>{open.map((r) => (
                  <tr key={r.no}><td>{r.no}</td><td>{r.plant}</td><td>{r.name}</td><td className="n">{fmt(r.qty)} {r.unit}</td>
                    <td>{when(r.raised_at)}<small>{r.raised_by}</small></td>
                    <td><div className="row-acts">{can('request_material') && <button className="ghost" onClick={async () => {
                      if (await ask({ title: `Cancel ${r.no}?`, text: `${fmt(r.qty)} ${r.unit} ${r.name} for ${r.plant}.`, ok: 'Cancel request', danger: true }))
                        run(() => api.post(`/requests/${r.no}/cancel`))
                    }}>Cancel</button>}</div></td></tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>No requests waiting for the warehouse.</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

