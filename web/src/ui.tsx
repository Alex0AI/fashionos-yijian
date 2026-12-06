import { AlertCircle, Image as ImageIcon, X } from 'lucide-react'
import { useEffect, useRef, type ReactNode } from 'react'
import type { Category, Garment } from './api'

export const categories: Record<Category, string> = {
  outerwear: '外套',
  top: '上装',
  bottom: '下装',
  dress: '连衣裙',
  shoes: '鞋履',
  accessory: '配饰',
  other: '其他',
}

export const garmentStatuses = { available: '可穿', laundry: '待洗', archived: '已归档' }

export function Notice({ children, warning = false }: { children: ReactNode; warning?: boolean }) {
  return <div className={`notice${warning ? ' notice-warning' : ''}`} role={warning ? 'alert' : 'status'}>
    {warning && <AlertCircle size={16} aria-hidden="true" />}
    <div>{children}</div>
  </div>
}

export function EmptyState({ title, description, action, illustration }: { title: string; description?: string; action?: ReactNode; illustration?: string }) {
  return <div className={`empty-page${illustration ? ' empty-illustrated' : ''}`}>
    {illustration && <img src={illustration} alt="" className="empty-photo" />}
    <div className="empty-copy">
      <h2>{title}</h2>
      {description && <p>{description}</p>}
      {action}
    </div>
  </div>
}

export function Modal({ title, onClose, children, narrow = false }: {
  title: string; onClose: () => void; children: ReactNode; narrow?: boolean
}) {
  const ref = useRef<HTMLDialogElement>(null)

  useEffect(() => {
    const dialog = ref.current
    dialog?.showModal()
    return () => dialog?.close()
  }, [])

  return <dialog ref={ref} className={`modal${narrow ? ' modal-narrow' : ''}`} aria-labelledby="modal-title"
    onCancel={(event) => { event.preventDefault(); onClose() }}>
    <div className="modal-header">
      <h2 id="modal-title">{title}</h2>
      <button type="button" className="icon-button" aria-label="关闭" onClick={onClose}><X size={20} /></button>
    </div>
    {children}
  </dialog>
}

export function GarmentImage({ item, className = '' }: { item: Garment; className?: string }) {
  return <div className={`garment-image ${className}`}>
    {item.image_url ? <img src={item.image_url} alt={item.name} loading="lazy" /> : <ImageIcon size={24} strokeWidth={1.4} aria-hidden="true" />}
  </div>
}

export function ItemStrip({ items }: { items: Garment[] }) {
  return <ul className="item-strip">
    {items.map((item) => <li key={item.id}>
      <GarmentImage item={item} />
      <span title={item.name}>{item.name}</span>
    </li>)}
  </ul>
}

export function localDate(date: Date) {
  const year = date.getFullYear()
  const month = String(date.getMonth() + 1).padStart(2, '0')
  const day = String(date.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

export function dateLabel(date: string) {
  const [year, month, day] = date.slice(0, 10).split('-').map(Number)
  return `${year}年${month}月${day}日`
}
