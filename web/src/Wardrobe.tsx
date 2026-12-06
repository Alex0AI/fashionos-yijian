import { ArrowUpRight, Camera, ImagePlus, Plus, Search, Upload } from 'lucide-react'
import { useEffect, useState, type FormEvent } from 'react'
import { api, messageOf, type Attributes, type Capture, type Category, type Garment, type GarmentFields, type GarmentStatus, type Status } from './api'
import { categories, EmptyState, GarmentImage, garmentStatuses, Modal, Notice } from './ui'

type EditorFields = {
  name: string
  category: Category
  color: string
  pattern: string
  material: string
  season: string
  status: GarmentStatus
  tags: string
}

function editorFields(item?: Garment): EditorFields {
  return {
    name: item?.name || '',
    category: item?.category || 'other',
    color: item?.color || '',
    pattern: item?.pattern || '',
    material: item?.material || '',
    season: item?.season || '',
    status: item?.status || 'available',
    tags: item?.tags.join('、') || '',
  }
}

function suggestedCategory(value: string): Category | null {
  const normalized = value.trim().toLowerCase()
  const exact = Object.keys(categories).find((key) => key === normalized)
  if (exact) return exact as Category
  if (/外套|夹克|风衣|大衣|西装(?!裤)|羽绒/.test(normalized)) return 'outerwear'
  if (/衬衫|上装|上衣|t恤|针织|背心|卫衣/.test(normalized)) return 'top'
  if (/连衣裙|长裙(?!半身)|裙装|礼服/.test(normalized)) return 'dress'
  if (/裤|下装|半身裙|短裙/.test(normalized)) return 'bottom'
  if (/鞋|靴/.test(normalized)) return 'shoes'
  if (/帽|包|配饰|领带|围巾|腰带/.test(normalized)) return 'accessory'
  return null
}

export function GarmentEditor({ item, status, initialPhoto, initialAttributes, onSaved, onClose }: {
  item?: Garment
  status: Status | null
  initialPhoto?: Capture
  initialAttributes?: Attributes
  onSaved: (garment: Garment) => void
  onClose: () => void
}) {
  const [fields, setFields] = useState<EditorFields>(() => {
    const defaults = editorFields(item)
    return initialAttributes && !initialAttributes.needs_retake ? fieldsWithAttributes(defaults, initialAttributes) : defaults
  })
  const [photo, setPhoto] = useState<Capture | null>(initialPhoto || null)
  const [busy, setBusy] = useState('')
  const [error, setError] = useState('')
  const [suggestion, setSuggestion] = useState(initialAttributes?.needs_retake ? '衣物画面不够清晰。可以重拍，或手动填写。' : '')
  const photoUrl = photo?.image_url || item?.image_url

  async function fillFromImage(imageId: string) {
    setBusy('正在识别衣物…')
    const { attributes } = await api.analyze(imageId)
    applyAttributes(attributes)
  }

  function applyAttributes(attributes: Attributes) {
    if (attributes.needs_retake) {
      setSuggestion('衣物画面不够清晰。可以重拍，或手动填写。')
      return
    }
    setFields((current) => fieldsWithAttributes(current, attributes))
    setSuggestion('已填入识别结果，请核对后保存。')
  }

  async function setImage(operation: () => Promise<Capture>) {
    setError('')
    setSuggestion('')
    setBusy('正在保存照片…')
    try {
      const capture = await operation()
      setPhoto(capture)
      if (status?.board.vision.ready && !item) await fillFromImage(capture.image_id)
    } catch (reason) {
      setError(messageOf(reason))
    } finally {
      setBusy('')
    }
  }

  async function analyzeImage() {
    if (!photo) return
    setError('')
    setSuggestion('')
    try {
      await fillFromImage(photo.image_id)
    } catch (reason) {
      setError(messageOf(reason))
    } finally {
      setBusy('')
    }
  }

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!fields.name.trim() || !fields.color.trim() || !photoUrl) return
    const tags = [...new Set(fields.tags.split(/[,，、\n]/).map((tag) => tag.trim()).filter(Boolean))]
    if (tags.length > 12 || tags.some((tag) => tag.length > 60)) {
      setError('最多添加 12 个标签，每个标签最多 60 个字符。')
      return
    }
    setBusy('正在保存单品…')
    setError('')
    try {
      const data: GarmentFields = {
        ...fields,
        name: fields.name.trim(),
        color: fields.color.trim(),
        pattern: fields.pattern.trim() || '未知',
        material: fields.material.trim(),
        season: fields.season.trim(),
        ...(photo ? { image_id: photo.image_id } : {}),
        tags,
      }
      onSaved(item ? await api.editGarment(item.id, data) : await api.createGarment(data))
    } catch (reason) {
      setError(messageOf(reason))
    } finally {
      setBusy('')
    }
  }

  function update<K extends keyof EditorFields>(key: K, value: EditorFields[K]) {
    setFields((current) => ({ ...current, [key]: value }))
  }

  return <Modal title={item ? '编辑单品' : '录入单品'} onClose={() => { if (!busy) onClose() }}>
    <form onSubmit={save} className="editor-form">
      <div className="editor-layout">
        <div className="editor-media">
          <div className="editor-photo">
            {photoUrl ? <img src={photoUrl} alt="单品照片" /> : <><ImagePlus size={28} strokeWidth={1.45} aria-hidden="true" /><span>添加一张单品照片</span></>}
          </div>
          <div className="editor-photo-actions">
            <button type="button" className="button button-secondary" disabled={Boolean(busy) || !status?.board.camera.ready}
              onClick={() => void setImage(api.capture)}><Camera size={16} /> 用设备拍照</button>
            <label className={`button button-secondary upload-button${busy ? ' disabled' : ''}`}>
              <Upload size={16} /> 上传照片
              <input type="file" accept="image/*" aria-label="上传单品照片" disabled={Boolean(busy)} onChange={(event) => {
                const file = event.target.files?.[0]
                event.target.value = ''
                if (file) void setImage(() => api.upload(file))
              }} />
            </label>
            {photo && status?.board.vision.ready && <button type="button" className="button button-quiet"
              disabled={Boolean(busy)} onClick={() => void analyzeImage()}>识别属性</button>}
          </div>
        </div>
        <fieldset className="editor-fields" disabled={Boolean(busy)}>
          <label className="field field-wide">名称<input value={fields.name} onChange={(e) => update('name', e.target.value)} required maxLength={60} placeholder="例如 深灰西装" /></label>
          <label className="field">品类<select value={fields.category} onChange={(e) => update('category', e.target.value as Category)}>
            {Object.entries(categories).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select></label>
          <label className="field">状态<select value={fields.status} onChange={(e) => update('status', e.target.value as GarmentStatus)}>
            {Object.entries(garmentStatuses).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select></label>
          <label className="field">颜色<input required value={fields.color} onChange={(e) => update('color', e.target.value)} maxLength={60} placeholder="深灰" /></label>
          <label className="field">图案<input value={fields.pattern} onChange={(e) => update('pattern', e.target.value)} maxLength={40} placeholder="纯色" /></label>
          <label className="field">材质<input value={fields.material} onChange={(e) => update('material', e.target.value)} maxLength={40} placeholder="选填" /></label>
          <label className="field">季节<input value={fields.season} onChange={(e) => update('season', e.target.value)} maxLength={40} placeholder="选填" /></label>
          <label className="field field-wide">标签<input value={fields.tags} onChange={(e) => update('tags', e.target.value)} maxLength={160} placeholder="通勤、正式" /></label>
        </fieldset>
      </div>
      {busy && <Notice>{busy}</Notice>}
      {suggestion && <Notice>{suggestion}</Notice>}
      {error && <Notice warning>{error}</Notice>}
      <div className="modal-footer">
        <button type="button" className="button button-secondary" disabled={Boolean(busy)} onClick={onClose}>取消</button>
        <button className="button button-primary" disabled={Boolean(busy) || !fields.name.trim() || !fields.color.trim() || !photoUrl}>保存单品</button>
      </div>
    </form>
  </Modal>
}

function fieldsWithAttributes(current: EditorFields, attributes: Attributes): EditorFields {
  const category = suggestedCategory(attributes.category)
  const label = category && Object.hasOwn(categories, attributes.category) ? categories[category] : attributes.category
  return {
    ...current,
    name: current.name || [attributes.color, label].filter(Boolean).join('').slice(0, 60),
    category: category || current.category,
    color: attributes.color.slice(0, 60) || current.color,
    pattern: attributes.pattern.slice(0, 60) || current.pattern,
    tags: current.tags || attributes.traits.slice(0, 12).map((trait) => trait.slice(0, 60)).join('、'),
  }
}

export function Wardrobe({ status, onAsk, onChange }: {
  status: Status | null
  onAsk: (garment: Garment) => void
  onChange: (garment: Garment) => void
}) {
  const [items, setItems] = useState<Garment[] | null>(null)
  const [loadError, setLoadError] = useState('')
  const [retry, setRetry] = useState(0)
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState<Category | 'all'>('all')
  const [editor, setEditor] = useState<Garment | 'new' | null>(null)

  useEffect(() => {
    let current = true
    void api.garments().then((data) => { if (current) setItems(data.items) })
      .catch((reason) => { if (current) setLoadError(messageOf(reason)) })
    return () => { current = false }
  }, [retry])

  function saved(garment: Garment) {
    setItems((current) => {
      const previous = current || []
      return previous.some((item) => item.id === garment.id)
        ? previous.map((item) => item.id === garment.id ? garment : item)
        : [garment, ...previous]
    })
    setEditor(null)
    onChange(garment)
  }

  const keyword = query.trim().toLocaleLowerCase()
  const matching = items?.filter((item) => {
    const searchable = [item.name, categories[item.category], item.color, item.material, ...item.tags].filter(Boolean).join(' ').toLocaleLowerCase()
    return (category === 'all' || item.category === category) && searchable.includes(keyword)
  }) || []

  return <section aria-labelledby="wardrobe-heading" className="collection-page">
    <header className="page-heading">
      <div><h1 id="wardrobe-heading">我的衣橱</h1>{items && <p>{items.length} 件单品</p>}</div>
      {items?.length !== 0 && <button type="button" className="button button-primary" onClick={() => setEditor('new')}><Plus size={17} aria-hidden="true" /> 录入单品</button>}
    </header>
    {Boolean(items?.length) && <div className="collection-toolbar">
      <label className="search-box"><Search aria-hidden="true" size={17} /><input aria-label="搜索衣橱" type="search" value={query}
        onChange={(event) => setQuery(event.target.value)} placeholder="搜索单品、颜色或标签" /></label>
      <div className="filters" aria-label="按品类筛选">
        <button type="button" className="filter" aria-pressed={category === 'all'} onClick={() => setCategory('all')}>全部</button>
        {Object.entries(categories).map(([key, label]) => <button key={key} type="button" className="filter"
          aria-pressed={category === key} onClick={() => setCategory(key as Category)}>{label}</button>)}
      </div>
    </div>}
    {loadError && <Notice warning>{loadError} <button className="inline-link" onClick={() => { setLoadError(''); setRetry((value) => value + 1) }}>重试</button></Notice>}
    {!loadError && !items && <p className="loading-copy" role="status">正在读取衣橱…</p>}
    {items && items.length === 0 && <EmptyState title="从第一件衣服开始" illustration="/assets/atelier-empty.webp" description="拍照或上传一件衣物，放进你的衣橱。"
      action={<button type="button" className="button button-primary" onClick={() => setEditor('new')}><Plus size={18} /> 录入单品</button>} />}
    {items && items.length > 0 && matching.length === 0 && <EmptyState title="没有找到符合条件的单品" description="试试其他关键词或品类。" />}
    {matching.length > 0 && <ul className="garment-grid">
      {matching.map((item) => <li className="garment-card" key={item.id}>
        <button className="garment-open" type="button" onClick={() => setEditor(item)} aria-label={`编辑${item.name}`}>
          <GarmentImage item={item} />
          <div className="garment-description"><strong>{item.name}</strong><span>{[categories[item.category], item.color].filter(Boolean).join(' · ')}</span></div>
        </button>
        <div className="garment-footer">
          <span>{garmentStatuses[item.status]}</span>
          {item.status === 'available' && <button type="button" className="inline-link" onClick={() => onAsk(item)}>问这件 <ArrowUpRight size={14} aria-hidden="true" /></button>}
        </div>
      </li>)}
    </ul>}
    {editor && <GarmentEditor item={editor === 'new' ? undefined : editor} status={status} onSaved={saved} onClose={() => setEditor(null)} />}
  </section>
}
