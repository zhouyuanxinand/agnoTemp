import { useEffect, useState } from 'react'
import { getCatalog, getHealth, Unauthorized } from '../api/client'
import type { Health, RunCapabilities } from '../api/protocol'
import type { Entry } from '../features/catalog'

export type ConnectionState =
  | { state: 'checking'; token?: string; health?: Health }
  | { state: 'offline'; error: string }
  | { state: 'locked'; health: Health; error?: string }
  | { state: 'ready'; health: Health; entries: Entry[]; token: string; capabilities: RunCapabilities; loaded: boolean }

export function useHealth(playground: boolean) {
  const [connection, setConnection] = useState<ConnectionState>({ state: 'checking' })

  useEffect(() => {
    // 从独立观测页首次进入调试时保持已有连接，避免卸载已解锁的查看页。
    if (connection.state !== 'checking' &&
      !(connection.state === 'ready' && playground && connection.health.workbenchEnabled && !connection.loaded)) return
    const attempt = connection
    const controller = new AbortController()
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(8000)])
    async function connect() {
      let health: Health | undefined
      try {
        health = attempt.health ?? await getHealth(signal)
        if (controller.signal.aborted) return
        const token = health.auth_required ? attempt.token ?? '' : ''
        if (health.auth_required && !token) {
          setConnection({ state: 'locked', health })
          return
        }
        const loaded = Boolean(playground && health.workbenchEnabled)
        const { items, capabilities } = await getCatalog(signal, token, loaded ? 'GET' : 'HEAD')
        let entries: Entry[] = []
        if (loaded) {
          const [{ resolveCatalog }, { agents }] = await Promise.all([import('../features/catalog'), import('../features/agents')])
          entries = resolveCatalog(items, agents)
        }
        if (!controller.signal.aborted) setConnection({ state: 'ready', health, entries, token, capabilities, loaded })
      } catch (error) {
        if (controller.signal.aborted) return
        if (health && error instanceof Unauthorized) {
          setConnection({ state: 'locked', health, error: error.message })
          return
        }
        setConnection({
          state: 'offline',
          error: health ? '入口清单无法加载，请检查服务版本、注册配置和代理。'
            : '无法连接 Agent 服务，请检查后端端口和 Vite 代理后重新连接。',
        })
      }
    }
    void connect()
    return () => controller.abort()
  }, [connection, playground])

  function connect(token = '') {
    const health = connection.state === 'locked' && connection.health.auth_required
      ? connection.health : undefined
    setConnection({ state: 'checking', token, health })
  }

  function lock(error: string) {
    if (connection.state === 'ready') {
      setConnection({ state: 'locked', health: connection.health, error })
    }
  }

  return { connection, connect, lock }
}
