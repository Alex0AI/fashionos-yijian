export type Device = { ready: boolean; message: string }

export type Status = {
  board: Record<'camera' | 'vision' | 'asr' | 'tts' | 'microphone' | 'speaker', Device> & {
    dialogue?: Device
    wake: Device & { listening?: boolean }
  }
  active_turn_id: string | null
}

export type Category = 'outerwear' | 'top' | 'bottom' | 'dress' | 'shoes' | 'accessory' | 'other'
export type GarmentStatus = 'available' | 'laundry' | 'archived'

export type Attributes = {
  category: string
  color: string
  pattern: string
  traits: string[]
  needs_retake: boolean
}

export type GarmentFields = {
  name: string
  category: Category
  color: string
  pattern: string
  material?: string
  season?: string
  status: GarmentStatus
  image_id?: string
  tags: string[]
}

export type Garment = GarmentFields & { id: string; image_url: string | null; created_at: string }
export type Stage = 'recording' | 'transcribing' | 'capturing' | 'recognizing' | 'recommending' | 'speaking' | 'done' | 'cancelled' | 'error'
export type Recommendation = {
  kind?: 'chat' | 'style'
  summary: string
  occasion: string
  items: Garment[]
  missing: string[]
  can_save: boolean
}

export type Turn = {
  id: string
  source: 'board' | 'text' | 'wake' | 'followup'
  stage: Stage
  transcript: string
  image_url: string | null
  image_id?: string | null
  attributes: Attributes | null
  candidate_matches?: Garment[]
  recommendation: Recommendation | null
  error: { code: string; message: string } | null
  audio_url: string | null
  warnings: string[]
}

export type Look = {
  id: string
  turn_id?: string
  title: string
  planned_date: string | null
  items: Garment[]
  summary: string
  created_at: string
}

export type Capture = { image_id: string; image_url: string }

export type TurnInput = {
  source: 'board' | 'text'
  text?: string
  use_camera?: boolean
  garment_id?: string
  image_id?: string
  context_turn_id?: string
}

export type BoardEvent =
  | { type: 'turn'; turn: Turn }
  | { type: 'state'; active_turn: Turn | null; latest_turn: Turn | null }

export class RequestError extends Error {
  constructor(message: string, readonly status: number, readonly code?: string) {
    super(message)
    this.name = 'RequestError'
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`/api${path}`, { cache: 'no-store', ...init })
  if (!response.ok) {
    const body = await response.json().catch(() => null)
    const detail = body?.detail
    const message = typeof detail === 'string' ? detail : detail?.message
    throw new RequestError(message || `请求失败（${response.status}）`, response.status, detail?.code)
  }
  return response.status === 204 ? (undefined as T) : response.json()
}

function json<T>(path: string, method: 'POST' | 'PATCH', value: unknown): Promise<T> {
  return request<T>(path, {
    method,
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(value),
  })
}

export const api = {
  status: (signal: AbortSignal) => request<Status>('/status', { signal }),
  turn: (id: string) => request<Turn>(`/turns/${encodeURIComponent(id)}`),
  startTurn: (input: TurnInput) => json<Turn>('/turns', 'POST', input),
  turnAction: (id: string, action: 'finish' | 'cancel' | 'replay') => request<Turn>(`/turns/${encodeURIComponent(id)}/${action}`, { method: 'POST' }),
  garments: () => request<{ items: Garment[] }>('/garments'),
  createGarment: (data: GarmentFields) => json<Garment>('/garments', 'POST', data),
  editGarment: (id: string, data: GarmentFields) => json<Garment>(`/garments/${encodeURIComponent(id)}`, 'PATCH', data),
  capture: () => request<Capture>('/captures', { method: 'POST' }),
  upload: (file: File) => {
    const body = new FormData()
    body.append('file', file)
    return request<Capture>('/images', { method: 'POST', body })
  },
  analyze: (imageId: string) => request<{ attributes: Attributes }>(`/images/${encodeURIComponent(imageId)}/analyze`, { method: 'POST' }),
  looks: () => request<{ items: Look[] }>('/looks'),
  saveLook: (data: { turn_id: string; title?: string; planned_date?: string }) => json<Look>('/looks', 'POST', data),
  deleteLook: (id: string) => request<void>(`/looks/${encodeURIComponent(id)}`, { method: 'DELETE' }),
}

export function messageOf(error: unknown) {
  if (error instanceof RequestError) return error.message
  return '暂时无法连接衣见服务，请稍后重试。'
}

export function isActive(turn: Turn | null) {
  return Boolean(turn && !['done', 'cancelled', 'error'].includes(turn.stage))
}
