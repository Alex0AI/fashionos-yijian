import { ArrowUpRight, CalendarDays, Trash2 } from 'lucide-react'
import { useEffect, useState, type FormEvent } from 'react'
import { api, messageOf, type Look, type Turn } from './api'
import { dateLabel, EmptyState, ItemStrip, localDate, Modal, Notice } from './ui'

export function SaveLook({ turn, onSaved, onClose }: { turn: Turn; onSaved: (look: Look) => void; onClose: () => void }) {
  const [title, setTitle] = useState(turn.recommendation?.occasion.slice(0, 60) || '')
  const [date, setDate] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      onSaved(await api.saveLook({ turn_id: turn.id, title: title.trim() || undefined, planned_date: date || undefined }))
    } catch (reason) {
      setError(messageOf(reason))
    } finally {
      setBusy(false)
    }
  }

  return <Modal title="保存搭配" narrow onClose={() => { if (!busy) onClose() }}>
    <form className="simple-form" onSubmit={save}>
      <label className="field">名称<input maxLength={60} value={title} onChange={(e) => setTitle(e.target.value)} placeholder="例如 明天见客户" disabled={busy} /></label>
      <label className="field">计划日期（选填）<input type="date" value={date} onChange={(e) => setDate(e.target.value)} disabled={busy} /></label>
      <button type="button" className="inline-link date-quick" disabled={busy} onClick={() => {
        const tomorrow = new Date()
        tomorrow.setDate(tomorrow.getDate() + 1)
        setDate(localDate(tomorrow))
      }}><CalendarDays size={16} /> 设为明天</button>
      {error && <Notice warning>{error}</Notice>}
      <div className="modal-footer">
        <button type="button" className="button button-secondary" onClick={onClose} disabled={busy}>取消</button>
        <button className="button button-primary" disabled={busy}>{busy ? '正在保存…' : '保存搭配'}</button>
      </div>
    </form>
  </Modal>
}

export function Looks({ onAsk, onRemoved }: { onAsk: () => void; onRemoved: (look: Look) => void }) {
  const [looks, setLooks] = useState<Look[] | null>(null)
  const [error, setError] = useState('')
  const [removeError, setRemoveError] = useState('')
  const [retry, setRetry] = useState(0)
  const [pending, setPending] = useState<Look | null>(null)
  const [removing, setRemoving] = useState(false)

  useEffect(() => {
    let current = true
    void api.looks().then((data) => { if (current) setLooks(data.items) })
      .catch((reason) => { if (current) setError(messageOf(reason)) })
    return () => { current = false }
  }, [retry])

  async function remove(look: Look) {
    setRemoving(true)
    setRemoveError('')
    try {
      await api.deleteLook(look.id)
      setLooks((current) => current?.filter((entry) => entry.id !== look.id) ?? [])
      onRemoved(look)
      setPending(null)
    } catch (reason) {
      setRemoveError(messageOf(reason))
    } finally {
      setRemoving(false)
    }
  }

  return <section className="collection-page" aria-labelledby="looks-heading">
    <header className="page-heading"><div><h1 id="looks-heading">已保存的搭配</h1>{looks && <p>{looks.length} 套搭配</p>}</div></header>
    {error && <Notice warning>{error} <button className="inline-link" onClick={() => { setError(''); setRetry((value) => value + 1) }}>重试</button></Notice>}
    {!error && !looks && <p className="loading-copy" role="status">正在读取搭配…</p>}
    {looks?.length === 0 && <EmptyState title="还没有保存的搭配"
      action={<button type="button" className="inline-link" onClick={onAsk}>去问衣见 <ArrowUpRight size={16} aria-hidden="true" /></button>} />}
    {looks && looks.length > 0 && <ul className="looks-grid">
      {looks.map((look) => <li className="look-card" key={look.id}>
        <div className="look-header">
          <div><h2>{look.title}</h2>{look.planned_date && <span className="date-label"><CalendarDays size={15} /> {dateLabel(look.planned_date)}</span>}</div>
          <button type="button" className="icon-button remove-look" aria-label={`删除搭配 ${look.title}`} onClick={() => { setRemoveError(''); setPending(look) }}><Trash2 size={18} /></button>
        </div>
        <div className="look-content">
          {look.items.length > 0 && <ItemStrip items={look.items} />}
          {look.summary && <p>{look.summary}</p>}
        </div>
      </li>)}
    </ul>}
    {pending && <Modal title="删除这套搭配？" narrow onClose={() => { if (!removing) setPending(null) }}>
      <div className="simple-form">
        <p className="dialog-copy">将从已保存搭配中移除「{pending.title}」。</p>
        {removeError && <Notice warning>{removeError}</Notice>}
        <div className="modal-footer">
          <button type="button" className="button button-secondary" onClick={() => setPending(null)} disabled={removing}>保留搭配</button>
          <button type="button" className="button button-danger" disabled={removing} onClick={() => void remove(pending)}>{removing ? '正在删除…' : '删除搭配'}</button>
        </div>
      </div>
    </Modal>}
  </section>
}
