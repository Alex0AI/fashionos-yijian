import { ArrowUp, ArrowUpRight, Bookmark, Camera, Check, ImagePlus, Mic, Plus, Square, Volume2, X } from 'lucide-react'
import { useEffect, useRef, useState, type FormEvent } from 'react'
import { api, isActive, messageOf, type Capture, type Category, type Garment, type Stage, type Status, type Turn, type TurnInput } from './api'
import { useBoard, type Connectivity } from './board'
import { Looks, SaveLook } from './Looks'
import { GarmentEditor, Wardrobe } from './Wardrobe'
import { categories, GarmentImage, ItemStrip, Modal, Notice } from './ui'

const stages: Record<Stage, string> = {
  recording: '正在录音', transcribing: '正在识别语音', capturing: '正在拍摄衣物',
  recognizing: '正在看这件衣服', recommending: '正在搭配', speaking: '正在播报',
  done: '回答已完成', cancelled: '已取消这次提问', error: '这次提问没有完成',
}

const devices: Record<keyof Status['board'], string> = {
  camera: '衣物相机', microphone: '设备麦克风', speaker: '设备扬声器', vision: '衣物识别',
  asr: '语音识别', tts: '中文语音合成', dialogue: '中文对话', wake: '语音唤醒',
}

const navigation = [
  { page: 'home', label: '问衣见', href: '#home' },
  { page: 'wardrobe', label: '衣橱', href: '#wardrobe' },
  { page: 'looks', label: '已保存', href: '#looks' },
] as const

type Page = typeof navigation[number]['page']

function getPage(): Page {
  const view = location.hash.slice(1) || location.pathname.split('/').filter(Boolean).at(-1)
  return view === 'wardrobe' || view === 'looks' ? view : 'home'
}

function BoardPreview({ onState }: { onState: (status: string) => void }) {
  const [frame, setFrame] = useState<string | null>(null)
  const [visible, setVisible] = useState(() => !document.hidden)

  useEffect(() => {
    const change = () => setVisible(!document.hidden)
    document.addEventListener('visibilitychange', change)
    return () => document.removeEventListener('visibilitychange', change)
  }, [])

  useEffect(() => {
    if (!visible) {
      onState('搭配参考 · 相机预览已暂停')
      return
    }
    const abort = new AbortController()
    let nextTimer = 0
    let currentUrl: string | null = null
    onState('搭配参考 · 正在连接相机…')

    async function refresh() {
      try {
        const response = await fetch(`/api/camera/preview?t=${Date.now()}`, { signal: abort.signal, cache: 'no-store' })
        if (!response.ok || !response.headers.get('content-type')?.startsWith('image/')) throw new Error()
        const data = await response.blob()
        if (abort.signal.aborted) return
        const nextUrl = URL.createObjectURL(data)
        if (currentUrl) URL.revokeObjectURL(currentUrl)
        currentUrl = nextUrl
        onState('相机预览')
        setFrame(nextUrl)
      } catch {
        if (!abort.signal.aborted) onState(currentUrl ? '预览刷新中断' : '搭配参考 · 暂时无法读取相机画面')
      } finally {
        if (!abort.signal.aborted) nextTimer = window.setTimeout(() => void refresh(), 1300)
      }
    }

    void refresh()
    return () => {
      abort.abort()
      window.clearTimeout(nextTimer)
      if (currentUrl) URL.revokeObjectURL(currentUrl)
      setFrame(null)
    }
  }, [onState, visible])

  return frame ? <img className="captured-image" src={frame} alt="衣物相机画面" /> : <Cover />
}

function Cover() {
  const [fallback, setFallback] = useState(false)
  return <picture className="camera-cover">
    {!fallback && <source media="(max-width: 690px)" srcSet="/assets/atelier-full-mobile.webp" />}
    <img src={fallback ? '/assets/atelier-cover.webp' : '/assets/atelier-full.webp'} alt="" fetchPriority="high" onError={() => setFallback(true)} />
  </picture>
}

function CameraPanel({ status, turn, uploadedPhoto, previewOpen, previewTurnId, onPreview, onAdd }: {
  status: Status | null
  turn: Turn | null
  uploadedPhoto: Capture | null
  previewOpen: boolean
  previewTurnId: string | null
  onPreview: (open: boolean) => void
  onAdd: () => void
}) {
  const [previewStatus, setPreviewStatus] = useState('搭配参考 · 正在连接相机…')
  const camera = status?.board.camera
  const still = uploadedPhoto?.image_url || (turn?.image_url && turn.id !== previewTurnId ? turn.image_url : null)
  const attributes = still && !uploadedPhoto ? turn?.attributes : null
  const tags = attributes ? [...new Set([categories[attributes.category as Category] || attributes.category,
    attributes.color, attributes.pattern, ...attributes.traits].filter(Boolean))] : []
  const live = previewOpen && !still && camera?.ready
  const cameraNote = previewOpen && !still && !camera?.ready ? (camera ? '相机暂不可用' : '等待相机连接') : ''
  const caption = uploadedPhoto ? '已上传照片' : still ? '本次取景' : live ? previewStatus : '搭配参考'

  return <section className="camera-panel" aria-label="衣物取景">
    <figure className="camera-figure">
      <div className="camera-frame" id="camera-frame">
        {still ? <img className="captured-image" src={still} alt={uploadedPhoto ? '已上传的衣物照片' : '本次提问取景'} /> :
          live ? <BoardPreview onState={setPreviewStatus} /> : <Cover />}
      </div>
      <figcaption className="camera-footer">
        <div className="camera-tools">
          {!uploadedPhoto && <button type="button" className="button glass-button preview-action" aria-pressed={Boolean(!still && previewOpen)}
            aria-controls="camera-frame" onClick={() => onPreview(Boolean(still || !previewOpen))}>
            {!still && previewOpen ? <X size={15} aria-hidden="true" /> : <Camera size={16} strokeWidth={1.55} aria-hidden="true" />}
            {!still && previewOpen ? '关闭取景' : '打开取景'}
          </button>}
          <button className="button glass-button" type="button" onClick={onAdd}><Plus size={16} strokeWidth={1.65} aria-hidden="true" /> 录入单品</button>
        </div>
        <div className="camera-caption">
          <span className="camera-caption-label" role="status">{cameraNote ? `${caption} · ${cameraNote}` : caption}</span>
          {tags.length > 0 && <span className="visual-attributes">{tags.join(' · ')}</span>}
          {attributes?.needs_retake && <Notice warning>请把衣物放到画面中央，再重新提问。</Notice>}
        </div>
      </figcaption>
    </figure>
  </section>
}

function Answer({ turn, saved, onSave, onReplay, onMatch, speakerReady, acting }: {
  turn: Turn
  saved: boolean
  onSave: () => void
  onReplay: () => void
  onMatch: (garment: Garment) => void
  speakerReady: boolean
  acting: boolean
}) {
  const recommendation = turn.recommendation
  return <div className="answer-content">
    {turn.transcript && <p className="question-line">{turn.transcript}</p>}
    {recommendation && <div className="answer-detail">
      {recommendation.occasion && <h2 className="occasion">{recommendation.occasion}</h2>}
      <p className="recommendation-copy">{recommendation.summary}</p>
      {recommendation.items.length > 0 && <ItemStrip items={recommendation.items} />}
      {recommendation.items.length > 0 && recommendation.missing.length > 0 && <p className="missing-copy">待补充 {recommendation.missing.join('、')}</p>}
    </div>}
    {isActive(turn) && <p className="turn-progress" role="status">{stages[turn.stage]}…</p>}
    {turn.stage === 'cancelled' && <Notice>已取消这次提问。</Notice>}
    {turn.error && <Notice warning>{turn.error.message}</Notice>}
    {turn.warnings.map((warning, index) => <Notice key={`${warning}-${index}`}>{warning}</Notice>)}
    {turn.stage === 'done' && Boolean(turn.candidate_matches?.length) && <div className="candidate-block">
      <h3>是衣橱里的哪一件？</h3>
      <ul>{turn.candidate_matches?.map((item) => <li key={item.id}>
        <button type="button" aria-label={`确认单品 ${item.name}`} onClick={() => onMatch(item)}>
          <GarmentImage item={item} /><span>{item.name}</span>
        </button>
      </li>)}</ul>
    </div>}
    {turn.audio_url && <audio controls preload="none" src={turn.audio_url} aria-label="播放衣见回答" />}
    {(recommendation?.can_save || (turn.audio_url && speakerReady)) && <div className="answer-actions">
      {recommendation?.can_save && <button type="button" className="button button-secondary" disabled={saved || turn.stage !== 'done'}
        onClick={onSave}>{saved ? <Check size={16} /> : <Bookmark size={16} />} {saved ? '已保存' : '保存搭配'}</button>}
      {turn.audio_url && speakerReady && <button type="button" className="button button-quiet" disabled={acting || isActive(turn)} onClick={onReplay}><Volume2 size={17} /> 设备再播一次</button>}
    </div>}
  </div>
}

const examplePrompt = '这件衣服适合明天见客户吗？'

function Brand() {
  return <a href="#home" className="brand" aria-label="AIROBOT · 衣见首页">
    <svg className="brand-mark" viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" strokeWidth="1.15" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d="M12 12V9.5a2 2 0 1 0-2-2M12 12 3.5 17a.9.9 0 0 0 .45 1.7h16.1a.9.9 0 0 0 .45-1.7L12 12Z" />
    </svg>
    <span className="brand-name">AIROBOT · 衣见</span>
  </a>
}

export function App() {
  const { status, connectivity, turn, recent, latest, adopt } = useBoard()
  const [page, setPage] = useState<Page>(getPage)
  const [devicesOpen, setDevicesOpen] = useState(false)
  const [editorOpen, setEditorOpen] = useState(false)
  const [text, setText] = useState('')
  const [garment, setGarment] = useState<Garment | null>(null)
  const [uploadedPhoto, setUploadedPhoto] = useState<Capture | null>(null)
  const [uploading, setUploading] = useState(false)
  const [cameraPreference, setCameraPreference] = useState(true)
  const [previewOpen, setPreviewOpen] = useState(false)
  const [previewTurnId, setPreviewTurnId] = useState<string | null>(null)
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [saving, setSaving] = useState<Turn | null>(null)
  const [savedTurns, setSavedTurns] = useState<string[]>([])
  const question = useRef<HTMLTextAreaElement>(null)
  const actionPending = useRef(false)

  useEffect(() => {
    const change = () => {
      setPage(getPage())
      window.scrollTo(0, 0)
    }
    window.addEventListener('hashchange', change)
    return () => window.removeEventListener('hashchange', change)
  }, [])

  const active = isActive(turn)
  const useCamera = Boolean(cameraPreference && status?.board.camera.ready && !garment && !uploadedPhoto)
  const micReady = Boolean(status?.board.microphone.ready && status.board.asr.ready)

  async function start(source: TurnInput['source']) {
    if (actionPending.current || uploading || isActive(latest.current) || (source === 'text' && !text.trim())) return
    actionPending.current = true
    setPending(true)
    setError('')
    setNotice('')
    const before = latest.current
    const continueChat = before?.recommendation?.kind === 'chat' && !garment
    const followUp = source === 'text' && !uploadedPhoto && before?.stage === 'done'
      && (continueChat || /^(那|如果|换|还有|改成|改穿)|换(条|件|双|个)|别的|另外/.test(text.trim()))
      && !/这件|这一件|眼前|手上|镜头/.test(text)
    const request: TurnInput = {
      source,
      ...(source === 'text' ? { text: text.trim() } : {}),
      use_camera: useCamera && !followUp,
      ...(garment ? { garment_id: garment.id } : {}),
      ...(uploadedPhoto ? { image_id: uploadedPhoto.image_id } : {}),
      ...(followUp && before ? { context_turn_id: before.id } : {}),
    }
    try {
      const updated = await api.startTurn(request)
      if (latest.current === before || !latest.current) adopt(updated)
      if (source === 'text') setText('')
      setUploadedPhoto(null)
      setPreviewTurnId(null)
    } catch (reason) {
      setError(messageOf(reason))
    } finally {
      actionPending.current = false
      setPending(false)
    }
  }

  async function act(action: 'finish' | 'cancel' | 'replay') {
    const before = latest.current
    if (!before || actionPending.current) return
    actionPending.current = true
    setPending(true)
    setError('')
    try {
      const updated = await api.turnAction(before.id, action)
      if (latest.current === before) adopt(updated)
    } catch (reason) {
      setError(messageOf(reason))
    } finally {
      actionPending.current = false
      setPending(false)
    }
  }

  function selectGarment(item: Garment) {
    setUploadedPhoto(null)
    setGarment(item)
    setText('这件衣服适合怎么搭？')
    setNotice('')
    location.hash = 'home'
    window.setTimeout(() => question.current?.focus(), 80)
  }

  function confirmMatch(item: Garment, origin: Turn) {
    setUploadedPhoto(null)
    setGarment(item)
    setText(origin.transcript || '这件衣服适合怎么搭？')
    question.current?.focus()
  }

  function updateGarment(item: Garment) {
    setGarment((selected) => selected?.id === item.id ? (item.status === 'available' ? item : null) : selected)
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    void start('text')
  }

  async function attachPhoto(file: File) {
    setUploading(true)
    setError('')
    setNotice('')
    try {
      setUploadedPhoto(await api.upload(file))
      setGarment(null)
      question.current?.focus()
    } catch (reason) {
      setError(messageOf(reason))
    } finally {
      setUploading(false)
    }
  }

  const replyPhoto = turn?.image_id && turn.image_url && turn.id !== previewTurnId
    ? { image_id: turn.image_id, image_url: turn.image_url }
    : undefined
  const mediaMode = Boolean(uploadedPhoto || (turn?.image_url && turn.id !== previewTurnId) || (previewOpen && status?.board.camera.ready))
  const earlierReplies = recent.filter((entry) => entry.id !== turn?.id)

  return <>
    <a className="skip-link" href="#main-content" onClick={(event) => { event.preventDefault(); document.querySelector<HTMLElement>('main')?.focus() }}>跳到主要内容</a>
    <header className={`site-header${page === 'home' ? ` stage-header${mediaMode ? ' stage-media' : ''}` : ''}`}>
      <div className="header-inner">
        <Brand />
        <nav className="site-nav" aria-label="主要功能">
          {navigation.map(({ page: key, label, href }) => <a key={key} href={href} aria-current={page === key ? 'page' : undefined}>{label}</a>)}
        </nav>
        <button type="button" className={`device-pill ${connectivity}`} onClick={() => setDevicesOpen(true)} aria-haspopup="dialog">
          <span className="device-dot" aria-hidden="true" /><span>{connectionLabel(connectivity)}</span>
        </button>
      </div>
    </header>
    <main id="main-content" className={`main-shell${page === 'home' ? ' home-shell' : ''}`} tabIndex={-1}>
      {page === 'home' && <div className={`interaction${mediaMode ? ' interaction-media' : ''}${turn ? ' interaction-answer' : ''}`}>
          <section className="conversation-panel" aria-labelledby="conversation-heading">
            <h1 id="conversation-heading">问衣见</h1>
            <form className="composer" onSubmit={submit}>
              {garment && <div className="selected-garment">{garment.name}
                <button className="icon-button" type="button" aria-label="取消指定单品" disabled={active || pending} onClick={() => setGarment(null)}><X size={15} /></button>
              </div>}
              {uploadedPhoto && <div className="selected-garment"><ImagePlus size={16} aria-hidden="true" />已附上照片
                <button className="icon-button" type="button" aria-label="移除照片" disabled={active || pending || uploading} onClick={() => setUploadedPhoto(null)}><X size={15} /></button>
              </div>}
              {turn?.stage === 'recording' ? <div className="recording-actions">
                <button type="button" className="button button-primary" disabled={pending} onClick={() => void act('finish')}><Square size={15} /> 说完了</button>
                <button type="button" className="button button-secondary" disabled={pending} onClick={() => void act('cancel')}>取消录音</button>
              </div> : <>
                <div className="text-entry">
                  <textarea id="question" ref={question} rows={2} value={text} maxLength={500} aria-label="穿搭问题"
                    placeholder="想聊什么？" disabled={active || pending} onChange={(event) => setText(event.target.value)}
                    onKeyDown={(event) => { if (event.key === 'Enter' && (event.ctrlKey || event.metaKey)) { event.preventDefault(); void start('text') } }} />
                  <button type="submit" className="send-button" disabled={active || pending || uploading || !text.trim() || connectivity === 'offline'} aria-label="发送问题" title="发送问题"><ArrowUp size={19} strokeWidth={1.65} aria-hidden="true" /></button>
                </div>
                <div className="voice-actions">
                  <button type="button" className="button button-primary" title={micReady ? undefined : '设备录音暂不可用'} disabled={!micReady || active || pending || uploading} onClick={() => void start('board')}><Mic size={17} strokeWidth={1.65} aria-hidden="true" /> 开始说话</button>
                  {!active && <label className={`button button-quiet upload-button${pending || uploading || connectivity !== 'ready' ? ' disabled' : ''}`}>
                    {uploading ? '上传中…' : '上传照片'}
                    <input type="file" accept="image/*" aria-label="上传提问照片" disabled={pending || uploading || connectivity !== 'ready'} onChange={(event) => {
                      const file = event.target.files?.[0]
                      event.target.value = ''
                      if (file) void attachPhoto(file)
                    }} />
                  </label>}
                  {active ? <button type="button" className="button button-quiet" disabled={pending} onClick={() => void act('cancel')}>取消提问</button>
                    : status?.board.camera.ready && !garment && !uploadedPhoto && <label className="camera-toggle">
                      <input type="checkbox" checked={cameraPreference} onChange={(event) => setCameraPreference(event.target.checked)} /> 提问时取景
                    </label>}
                </div>
                {status?.board.wake.listening && !active && <small className="camera-toggle" role="status">在听，请继续说</small>}
              </>}
            </form>
            <div className={`conversation-body${turn || notice || error ? ' conversation-result' : ''}`}>
              {error && <Notice warning>{error}</Notice>}
              {notice && <Notice>{notice}</Notice>}
              {turn ? <Answer turn={turn} saved={savedTurns.includes(turn.id)} onSave={() => setSaving(turn)} onMatch={(item) => confirmMatch(item, turn)}
                onReplay={() => void act('replay')} acting={pending} speakerReady={Boolean(status?.board.speaker.ready)} /> :
                <button className="sample-question" type="button" onClick={() => { setText(examplePrompt); question.current?.focus() }}>
                  {examplePrompt}<ArrowUpRight size={16} aria-hidden="true" />
                </button>}
              {earlierReplies.length > 0 && <details className="recent-dialogue">
                <summary>最近对话</summary>
                <ol>{earlierReplies.map((entry) => <li key={entry.id}>
                  {entry.transcript && <p className="question-line">{entry.transcript}</p>}
                  <p>{entry.recommendation?.summary}</p>
                </li>)}</ol>
              </details>}
            </div>
          </section>
          <CameraPanel status={status} turn={turn} uploadedPhoto={uploadedPhoto} previewOpen={previewOpen} previewTurnId={previewTurnId}
            onPreview={(open) => {
              setPreviewOpen(open)
              setPreviewTurnId(open ? turn?.id || null : null)
              if (open) setCameraPreference(true)
            }} onAdd={() => setEditorOpen(true)} />
        </div>}
      {page === 'wardrobe' && <Wardrobe status={status} onAsk={selectGarment} onChange={updateGarment} />}
      {page === 'looks' && <Looks onAsk={() => { location.hash = 'home' }}
        onRemoved={(look) => setSavedTurns((current) => current.filter((id) => id !== look.turn_id))} />}
    </main>
    {devicesOpen && <Modal title="本地设备" onClose={() => setDevicesOpen(false)} narrow>
      <div className="device-dialog">
        <p className="dialog-copy">{connectionLabel(connectivity)}</p>
        {status && <ul className="device-list">{Object.entries(devices).map(([key, label]) => {
          const device = status.board[key as keyof Status['board']]
          if (!device) return null
          return <li key={key}><div><strong>{label}</strong>{device.message && <small>{device.message}</small>}</div>
            <span className={device.ready ? 'ready-label' : 'unavailable-label'}>{device.ready ? '就绪' : '未就绪'}</span></li>
        })}</ul>}
        {!status && <p className="dialog-copy">正在尝试连接衣见设备服务。</p>}
      </div>
    </Modal>}
    {editorOpen && <GarmentEditor status={status} onClose={() => setEditorOpen(false)}
      initialPhoto={uploadedPhoto || replyPhoto}
      initialAttributes={!uploadedPhoto && replyPhoto ? turn?.attributes || undefined : undefined}
      onSaved={(item) => {
      setEditorOpen(false)
      setNotice(`已将「${item.name}」录入衣橱。`)
    }} />}
    {saving && <SaveLook turn={saving} onClose={() => setSaving(null)} onSaved={() => {
      setSavedTurns((current) => [...current, saving.id])
      setSaving(null)
      setNotice('搭配已保存。')
    }} />}
  </>
}

function connectionLabel(connectivity: Connectivity) {
  if (connectivity === 'ready') return '服务在线'
  if (connectivity === 'offline') return '服务离线'
  return '正在连接'
}
