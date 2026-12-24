import { useState } from 'react'
import { api } from '../api'
import { useAuth } from '../auth'
import { Chips, Empty, Fg, HOME, Head, Kpis, Loading, Panel, Pill, Search, contains, day, fmt, today, useData, useUi } from '../ui'

// ------------------------------------------------------------------ batch actions

function useLotActions() {
  const { run, ask } = useUi()
  async function cancel(l) {
    await ask({
      send: (v) => api.post(`/lots/${l.no}/cancel`, { qty: v.qty, scrap: v.mode === 'scrap' }),
      title: `Cancel or scrap · ${l.no}`,
      text: `${l.name} · ${fmt(l.qty)} packs at ${l.stage_name}. Cancel if the packs were never made: their material goes back to plant stock. Scrap if they were spoiled or lost: the material is lost. Either way the packs go back to "still to start" on the plan.`,
      fields: [
        { name: 'mode', label: 'What happened', value: 'cancel', options: [{ value: 'cancel', label: 'Cancel · material back to stock' }, { value: 'scrap', label: 'Scrap · material lost' }] },
        { name: 'qty', label: 'Packs', type: 'number', value: l.qty, min: 1, max: l.qty, step: 1 },
      ], ok: 'Confirm', danger: true,
    })
  }
  async function part(l, next) {
    await ask({
      send: (v) => api.post(`/lots/${l.no}/move`, v),
      title: `Move part of ${l.no}`,
      text: `${l.name} · ${fmt(l.qty)} packs at ${l.stage_name}. The packs you move become a new batch in ${next}; the rest stay in ${l.no}.`,
      fields: [{ name: 'qty', label: `Packs going to ${next}`, type: 'number', min: 1, max: l.qty - 1, step: 1 }], ok: 'Move',
    })
  }
  return { part, back: (l) => run(() => api.post(`/lots/${l.no}/back`)), cancel }
}

// ------------------------------------------------------------------ start batches

export function Start() {
  const state = useData('/overview')
  const { can, user } = useAuth()
  const { run, ask } = useUi()
  const [plant, setPlant] = useState(user.plant === 'B15' || user.plant === 'Cosmus' ? user.plant : 'All')
  const [show, setShow] = useState('To start')
  const [q, setQ] = useState('')

  async function start(x) {
    const max = Math.min(x.to_start, x.can_make)
    await ask({
      send: (v) => api.post(`/plan/${x.id}/start`, v),
      title: `Start a batch · ${x.sku}`, text: `${x.name} at ${x.plant}. ${fmt(x.to_start)} packs still to start; material allows ${fmt(x.can_make)}. Starting uses the components from plant stock.`,
      fields: [
        { name: 'qty', label: 'Packs', type: 'number', value: max, min: 1, max, step: 1 },
        { name: 'eta', label: 'Target packing date', type: 'date', value: today(7), min: today() },
      ], ok: 'Start batch',
    })
  }

  return (
    <Loading state={state}>{(d) => {
      const all = d.items.filter((x) => plant === 'All' || x.plant === plant)
      const rows = all.filter((x) => (show === 'All' || x.to_start > 0) && contains(q, x.sku, x.name, x.po))
      const sum = (k) => all.reduce((a, x) => a + x[k], 0)
      const canNow = all.reduce((a, x) => a + Math.min(x.to_start, x.can_make), 0)
      const sent = !!d.plan_sent_at
      return (
        <>
          <Head title="Start batches" text="Start work in plan order. Each line can start only as many packs as the plant's stock allows.">
            <Chips value={plant} options={['All', 'B15', 'Cosmus']} onChange={setPlant} />
          </Head>
          <Kpis items={[
            { label: 'Still to start', value: fmt(sum('to_start')), hi: true },
            { label: 'Material allows now', value: fmt(canNow), sub: 'each line on its own' },
            { label: 'In process', value: fmt(sum('in_process') - sum('packed')) },
            { label: 'Packed', value: fmt(sum('packed')), sub: 'not yet barcoded' },
            { label: 'Produced', value: fmt(sum('produced')) },
          ]} />
          {!sent && all.some((x) => !x.carried) && (
            <Panel title="Waiting for Planning"><Empty>Planning has loaded this month's plan but not sent it yet. You can start batches once it is sent.</Empty></Panel>
          )}
          <Panel title="Plan lines" acts={<><Chips value={show} options={['To start', 'All']} onChange={setShow} /><Search value={q} onChange={setQ} /></>}
            note="'Material allows' looks at one line at a time. Lines share components, so FG-wise shortage shows what is left after higher-priority lines.">
            {rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>#</th><th>Plant</th><th>FG INV</th><th>Goes to</th><th className="n">Plan</th><th className="n">To start</th>
                  <th className="n">Material allows</th><th>Limited by</th><th className="n">In process</th><th className="n">Produced</th><th /></tr></thead>
                <tbody>{rows.map((x) => (
                  <tr key={x.id}>
                    <td>{x.priority}</td><td>{x.plant}</td><td><Fg sku={x.sku} name={x.name} /></td><td>{x.po || 'DMS open pool'}</td>
                    <td className="n">{fmt(x.plan)}</td><td className="n">{fmt(x.to_start)}</td>
                    <td className="n" style={{ color: x.to_start && x.can_make < x.to_start ? 'var(--bad)' : undefined, fontWeight: 600 }}>{fmt(x.can_make)}</td>
                    <td style={{ whiteSpace: 'normal', maxWidth: 240 }}><small>{x.to_start ? x.limited_by.slice(0, 2).join(', ') + (x.limited_by.length > 2 ? ` +${x.limited_by.length - 2}` : '') : '—'}</small></td>
                    <td className="n">{fmt(x.in_process)}</td><td className="n">{fmt(x.produced)}</td>
                    <td><div className="row-acts">{can('produce', x.plant) && sent && x.to_start > 0 && (
                      <button disabled={!x.can_make} onClick={() => start(x)} title={x.can_make ? '' : 'Not enough material'}>Start</button>
                    )}</div></td>
                  </tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>{all.length ? 'Every line has started.' : 'No plan loaded yet.'}</Empty>}
          </Panel>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ work in progress

export function Wip() {
  const state = useData('/lots')
  const { can } = useAuth()
  const { run } = useUi()
  const undo = useLotActions()
  const [plant, setPlant] = useState('All')
  const now = today()
  return (
    <Loading state={state}>{(d) => {
      const rows = d.rows.filter((l) => plant === 'All' || l.plant === plant)
      const lanes = d.stages.slice(0, 3)
      const late = rows.filter((l) => l.stage < 3 && l.eta < now)
      return (
        <>
          <Head title="Work in progress" text="Move each batch on as it finishes a stage, or only the packs that are ready. Packed B15 batches go to Barcode & release; Cosmus batches are received back at B15 first.">
            <Chips value={plant} options={['All', 'B15', 'Cosmus']} onChange={setPlant} />
          </Head>
          <Kpis items={[
            ...lanes.map((s, i) => ({ label: s, value: fmt(rows.filter((l) => l.stage === i).reduce((a, l) => a + l.qty, 0)), sub: `${rows.filter((l) => l.stage === i).length} batches`, hi: i === 0 })),
            { label: 'Overdue', value: fmt(late.length), sub: 'past target date' },
          ]} />
          <section className="panel">
            <div className="board">
              {lanes.map((s, i) => {
                const ls = rows.filter((l) => l.stage === i)
                return (
                  <div className="lane" key={s}>
                    <h3>{s} <Pill>{ls.length}</Pill></h3>
                    {ls.map((l) => (
                      <div className="ticket" key={l.no}>
                        <div className="row"><b>{l.no}</b>{l.eta < now ? <Pill tone="bad">Due {day(l.eta)}</Pill> : <span>Due {day(l.eta)}</span>}</div>
                        <div><b>{l.sku}</b><small>{l.name}</small></div>
                        <div className="row"><span>{fmt(l.qty)} packs · {l.plant}</span><span>{l.goes_to}</span></div>
                        {can('produce', l.plant) && <>
                          <button className="alt" onClick={() => run(() => api.post(`/lots/${l.no}/move`))}>Move {l.qty > 1 ? 'all ' : ''}to {d.stages[i + 1]}</button>
                          {l.qty > 1 && <button className="ghost" onClick={() => undo.part(l, d.stages[i + 1])}>Move part of it</button>}
                          <div className="row">
                            {i > 0 ? <button className="link" onClick={() => undo.back(l)}>Back to {d.stages[i - 1]}</button> : <span />}
                            <button className="link" onClick={() => undo.cancel(l)}>Cancel / scrap</button>
                          </div>
                        </>}
                      </div>
                    ))}
                    {!ls.length && <small style={{ padding: '4px' }}>Nothing here.</small>}
                  </div>
                )
              })}
            </div>
          </section>
        </>
      )
    }}</Loading>
  )
}

// ------------------------------------------------------------------ barcode and release

export function Release() {
  const state = useData('/lots')
  const items = useData('/overview')
  const { can } = useAuth()
  const { run, ask } = useUi()
  const undo = useLotActions()

  async function unbarcode(x) {
    const free = x.po ? x.reserved : x.open
    await ask({
      send: (v) => api.post(`/plan/${x.id}/unbarcode`, v),
      title: `Undo barcode · ${x.sku}`,
      text: `${x.name}. ${fmt(free)} released packs are free to take back. Packs that are held, ordered or dispatched stay released. The packs go back to Packed as a new batch.`,
      fields: [{ name: 'qty', label: 'Packs', type: 'number', value: free, min: 1, max: free, step: 1 }], ok: 'Undo barcode',
    })
  }
  return (
    <Loading state={state}>{(d) => {
      const rows = d.rows.filter((l) => l.stage === 3)
      const ready = rows.reduce((a, l) => a + l.ready, 0)
      return (
        <>
          <Head title="Barcode & release" text="Barcoded packs become finished goods. PO lines are reserved for their customer; open-pool packs fill waiting DMS bookings first, then go on sale on the DMS." />
          <Kpis items={[{ label: 'Packed batches', value: fmt(rows.length), hi: true }, { label: 'Packs to barcode', value: fmt(ready) },
            { label: 'Still at Cosmus', value: fmt(rows.reduce((a, l) => a + l.to_return, 0)), sub: 'the warehouse receives them in Material inward' }]} />
          <Panel title="Packed, waiting for barcode">
            {rows.length ? (
              <div className="scroll"><table>
                <thead><tr><th>Batch</th><th>Made at</th><th>FG INV</th><th className="n">Ready to barcode</th><th>Goes to</th><th /></tr></thead>
                <tbody>{rows.map((l) => (
                  <tr key={l.no}><td>{l.no}</td><td>{l.plant}</td><td><Fg sku={l.sku} name={l.name} /></td><td className="n">{fmt(l.ready)}{l.to_return > 0 && <small>{fmt(l.to_return)} still at {l.plant}</small>}</td><td>{l.owner}</td>
                    <td><div className="row-acts">{can('produce', HOME) && l.ready > 0 && <button onClick={async () => {
                      await ask({ send: (v) => api.post(`/lots/${l.no}/barcode`, v), title: `Barcode ${l.no}`, text: `${l.name} · ${fmt(l.ready)} packs ready. Release part of it if only some are barcoded.`,
                        fields: [{ name: 'qty', label: 'Packs barcoded', type: 'number', value: l.ready, min: 1, max: l.ready, step: 1 }], ok: 'Release' })
                    }}>Barcode</button>}
                    {can('produce', HOME) && !l.received && <button className="ghost" onClick={() => undo.back(l)}>Back to {d.stages[2]}</button>}
                    {can('produce', HOME) && <button className="ghost" onClick={() => undo.cancel(l)}>Cancel / scrap</button>}</div></td></tr>
                ))}</tbody>
              </table></div>
            ) : <Empty>No packed batches waiting.</Empty>}
          </Panel>
          {can('produce', HOME) && items.data && (() => {
            const rel = items.data.items.filter((x) => (x.po ? x.reserved : x.open) > 0)
            return (
              <Panel title="Released packs" note="Barcoded by mistake? Take free packs back to Packed. Packs already held, ordered or dispatched cannot be taken back.">
                {rel.length ? (
                  <div className="scroll"><table>
                    <thead><tr><th>Made at</th><th>FG INV</th><th>Goes to</th><th className="n">Free to take back</th><th /></tr></thead>
                    <tbody>{rel.map((x) => (
                      <tr key={x.id}><td>{x.plant}</td><td><Fg sku={x.sku} name={x.name} /></td><td>{x.po || 'DMS open pool'}</td>
                        <td className="n">{fmt(x.po ? x.reserved : x.open)}</td>
                        <td><div className="row-acts"><button className="ghost" onClick={() => unbarcode(x)}>Undo barcode</button></div></td></tr>
                    ))}</tbody>
                  </table></div>
                ) : <Empty>No free released packs.</Empty>}
              </Panel>
            )
          })()}
        </>
      )
    }}</Loading>
  )
}
