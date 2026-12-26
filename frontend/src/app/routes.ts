import { useCallback, useEffect, useState } from 'react'
import { validRequestId } from '../api/traces'

export interface Observation {
  view: 'overview' | 'logs' | 'content'
  id?: string
  trace?: string
  day?: string
  cursor?: string
  hours?: number
}

const pages = {
  home: ['/', '首页'],
  playground: ['/console/playground', '运行调试'],
  overview: ['/console/traces', '运行概览'],
  logs: ['/console/logs', '请求日志'],
  content: ['/console/content-traces', '内容追踪'],
} as const
type Page = 'home' | 'playground' | 'missing' | Observation
const traceId = /^[a-f0-9]{32}$/

export function readPage(url: URL): Page {
  const path = url.pathname.replace(/\/$/, '') || '/'
  if (path === pages.home[0]) return 'home'
  if (path === '/home' || path === '/home/index.html' || path === pages.playground[0]) return 'playground'
  const params = url.searchParams
  const request = params.get('correlation_id')
  const id = request && validRequestId(request, '') ? request : undefined
  const key = params.get('trace_id')
  const selected = key && traceId.test(key) ? key : undefined
  if (path === pages.logs[0]) {
    const day = params.get('date') ?? ''
    const cursor = params.get('cursor') ?? ''
    return { view: 'logs', id, trace: selected, day: /^\d{4}-\d\d-\d\d$/.test(day) ? day : undefined,
      cursor: /^\d{1,9}-\d{1,10}$/.test(cursor) ? cursor : undefined }
  }
  if (path === pages.content[0]) return { view: 'content', id, trace: selected }
  const base = pages.overview[0]
  const trace = path.startsWith(base + '/') ? path.slice(base.length + 1) : ''
  if (path !== base && !traceId.test(trace)) return 'missing'
  const hours = Number(params.get('hours'))
  return { view: 'overview', trace: trace || undefined, id, hours: [1, 24].includes(hours) ? hours : undefined }
}

// 历史记录仅保留公开定位字段，令牌、草稿、输入输出均不写入 URL 或 history.state。
export function pagePath(page: Exclude<Page, 'missing'>) {
  if (typeof page === 'string') return pages[page][0]
  const query = new URLSearchParams()
  const { view, trace, id, day, hours, cursor } = page
  let path: string = pages[view][0]
  if (view === 'logs') {
    if (day) query.set('date', day)
    if (cursor) query.set('cursor', cursor)
  }
  if (id && validRequestId(id, '') && (!trace || view === 'logs')) query.set('correlation_id', id)
  if (view === 'overview') {
    if (trace && traceId.test(trace)) path += '/' + trace
    if (hours) query.set('hours', String(hours))
  }
  if (view !== 'overview' && trace && traceId.test(trace)) query.set('trace_id', trace)
  return path + (query.size ? '?' + query : '')
}

export function usePage() {
  const [page, setPage] = useState(() => readPage(new URL(window.location.href)))
  const [observation, setObservation] = useState(typeof page === 'object' ? page : undefined)

  useEffect(() => {
    function restore() {
      const next = readPage(new URL(window.location.href))
      setPage(next)
      if (typeof next === 'object') setObservation(next)
    }
    window.addEventListener('popstate', restore)
    return () => window.removeEventListener('popstate', restore)
  }, [])

  useEffect(() => {
    document.title = (page === 'missing' ? '页面不存在' : pages[typeof page === 'string' ? page : page.view][1]) + ' · 中航 Agent'
    if (page !== 'missing') history.replaceState(null, '', pagePath(page))
  }, [page])

  const go = useCallback((next: Exclude<Page, 'missing'>) => {
    const path = pagePath(next)
    if (path !== window.location.pathname + window.location.search) history.pushState(null, '', path)
    setPage(next)
    if (typeof next === 'object') setObservation(next)
  }, [])
  return { page, observation, go }
}
