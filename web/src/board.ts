import { useCallback, useEffect, useRef, useState } from 'react'
import { api, isActive, type BoardEvent, type Status, type Turn } from './api'

export type Connectivity = 'checking' | 'ready' | 'offline'

export function useBoard() {
  const [status, setStatus] = useState<Status | null>(null)
  const [connectivity, setConnectivity] = useState<Connectivity>('checking')
  const [turn, setTurn] = useState<Turn | null>(null)
  const [recent, setRecent] = useState<Turn[]>([])
  const latest = useRef<Turn | null>(null)
  const receivedTurn = useRef(0)

  const adopt = useCallback((next: Turn) => {
    const previous = latest.current
    if (previous && previous.id !== next.id && previous.stage === 'done' && previous.recommendation?.summary) {
      setRecent((turns) => [previous, ...turns.filter((entry) => entry.id !== previous.id)].slice(0, 3))
    }
    latest.current = next
    receivedTurn.current += 1
    setTurn(next)
  }, [])

  useEffect(() => {
    const abort = new AbortController()
    const events = new EventSource('/api/events')
    let connected = false
    let timer = 0

    events.onopen = () => { connected = true }
    events.onerror = () => { connected = false }
    events.onmessage = (event) => {
      try {
        const update = JSON.parse(event.data) as BoardEvent
        const next = update.type === 'state' ? update.active_turn || update.latest_turn : update.turn
        if (next?.id) adopt(next)
      } catch {
        // An interrupted event is recovered through the status endpoint.
      }
    }

    async function poll() {
      try {
        const next = await api.status(abort.signal)
        if (abort.signal.aborted) return
        setStatus(next)
        setConnectivity('ready')
        const current = latest.current
        const id = next.active_turn_id || (isActive(current) ? current?.id : null)
        if (id && (!connected || id !== current?.id || !next.active_turn_id)) {
          const sequence = receivedTurn.current
          const updated = await api.turn(id).catch(() => null)
          if (!abort.signal.aborted && updated && sequence === receivedTurn.current) adopt(updated)
        }
      } catch {
        if (!abort.signal.aborted) {
          setStatus(null)
          setConnectivity('offline')
        }
      } finally {
        if (!abort.signal.aborted) timer = window.setTimeout(() => void poll(), connected ? 2000 : 2200)
      }
    }

    void poll()
    return () => {
      abort.abort()
      window.clearTimeout(timer)
      events.close()
    }
  }, [adopt])

  return { status, connectivity, turn, recent, latest, adopt }
}
