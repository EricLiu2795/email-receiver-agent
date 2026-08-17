import { useCallback, useEffect, useMemo, useState } from 'react'
import type { ActionView } from './domain/actionView'
import type { ActionStatus } from './domain/actionView'
import type { ActionDataSource } from './domain/ActionDataSource'
import { mockActionDataSource } from './data/MockActionDataSource'
import { apiActionDataSource } from './data/ApiActionDataSource'
import { effectiveStatus, type StatusOverrides } from './lib/status'
import { Board } from './components/Board'
import { ActionDetail } from './components/ActionDetail'

interface Props {
  /** Injectable boundary — defaults to VITE_ACTION_SOURCE ('api' | 'mock'). */
  dataSource?: ActionDataSource
}

type View = { name: 'board' } | { name: 'detail'; actionId: string }

const ALL_STATUSES: ActionStatus[] = ['needs_user_action', 'waiting_for_other_party', 'completed', 'cancelled']

function resolveDefaultSource(): ActionDataSource {
  const mode = (import.meta.env.VITE_ACTION_SOURCE as string | undefined) ?? 'api'
  return mode === 'mock' ? mockActionDataSource : apiActionDataSource
}

export function App({ dataSource = resolveDefaultSource() }: Props) {
  const [actions, setActions] = useState<ActionView[]>([])
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [refreshing, setRefreshing] = useState(false)
  const [overrides, setOverrides] = useState<StatusOverrides>({})
  const [view, setView] = useState<View>({ name: 'board' })

  const persistedStatuses = dataSource.persistedStatuses ?? ALL_STATUSES
  const isApiMode = dataSource.completeAction !== undefined

  const load = useCallback(async (isRefresh = false) => {
    if (isRefresh) {
      setRefreshing(true)
    } else {
      setLoading(true)
    }
    try {
      const result = await dataSource.listActiveActions()
      setActions(result)
      setError(null)
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err))
    } finally {
      setLoading(false)
      setRefreshing(false)
    }
  }, [dataSource])

  useEffect(() => {
    void load()
  }, [load])

  /** Effective actions after local human corrections (mock mode only). */
  const effectiveActions = useMemo(
    () => actions.map((action) => ({ ...action, status: effectiveStatus(action, overrides) })),
    [actions, overrides],
  )

  /** Completion circle. API mode: persist Done (one-way). Mock mode: toggle. */
  const complete = useCallback(async (id: string) => {
    if (dataSource.completeAction !== undefined) {
      await dataSource.completeAction(id)
      await load(true) // refresh persisted backend state
      return
    }
    setOverrides((prev) => {
      const action = actions.find((item) => item.id === id)
      const current = prev[id] ?? action?.status
      return { ...prev, [id]: current === 'completed' ? 'needs_user_action' : 'completed' }
    })
  }, [dataSource, load, actions])

  /** Status control. Persistable statuses route through the backend boundary;
   *  anything else is a local-only override (defensive; the control disables
   *  non-persistable options in API mode). */
  const changeStatus = useCallback(async (id: string, status: ActionStatus) => {
    if (status === 'completed' && dataSource.completeAction !== undefined) {
      await dataSource.completeAction(id)
      await load(true)
      return
    }
    if (status === 'cancelled' && dataSource.cancelAction !== undefined) {
      await dataSource.cancelAction(id)
      await load(true)
      return
    }
    setOverrides((prev) => ({ ...prev, [id]: status }))
  }, [dataSource, load])

  const openDetail = useCallback((actionId: string) => setView({ name: 'detail', actionId }), [])
  const backToBoard = useCallback(() => setView({ name: 'board' }), [])

  if (loading) {
    return <p className="status-line">Loading…</p>
  }

  if (error !== null) {
    return (
      <div className="status-line status-error">
        <p>Failed to load Actions: {error}</p>
        <button type="button" className="retry-button" onClick={() => void load()}>
          Retry
        </button>
      </div>
    )
  }

  if (view.name === 'board') {
    return (
      <Board
        actions={effectiveActions}
        onOpenAction={openDetail}
        onComplete={(id) => void complete(id)}
        onStatusChange={(id, status) => void changeStatus(id, status)}
        onRefresh={() => void load(true)}
        refreshing={refreshing}
        persistedStatuses={persistedStatuses}
        canUncomplete={!isApiMode}
        sourceLabel={isApiMode ? 'live API' : 'mock data'}
      />
    )
  }

  const action = effectiveActions.find((a) => a.id === view.actionId)
  if (action === undefined) {
    return (
      <Board
        actions={effectiveActions}
        onOpenAction={openDetail}
        onComplete={(id) => void complete(id)}
        onStatusChange={(id, status) => void changeStatus(id, status)}
        onRefresh={() => void load(true)}
        refreshing={refreshing}
        persistedStatuses={persistedStatuses}
        canUncomplete={!isApiMode}
        sourceLabel={isApiMode ? 'live API' : 'mock data'}
      />
    )
  }
  return (
    <ActionDetail
      action={action}
      backLabel="All Actions"
      correctedLocally={overrides[view.actionId] !== undefined}
      onBack={backToBoard}
      onStatusChange={(status) => void changeStatus(view.actionId, status)}
      persistedStatuses={persistedStatuses}
    />
  )
}
