import { ReloadOutlined } from '@ant-design/icons'
import { Alert, App, Button, Input, Segmented, Spin, Tag, Typography } from 'antd'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Unauthorized } from '../api/client'
import type { Health } from '../api/protocol'
import {
  getTrace, getTraceUsage, listTraces, lookupTrace, traceOutcomeNames, traceStatusNames, traceTypeName, TraceError,
  validRequestId,
} from '../api/traces'
import type { TraceDetail, TraceNode, TracePage, TraceSummary, TraceUsage } from '../api/traces'
import type { Observation } from '../app/routes'
import { Diagnostics } from './Diagnostics'
import { formatDuration } from './duration'

interface Props {
  hidden: boolean
  overview?: boolean
  logs?: boolean
  requiresKey: boolean
  // 当前环境决定环境文件的名称，用于说明如何开启追踪。
  profile: Health['profile']
  location: Observation
  go: (next: Observation) => void
  serviceToken: string
}

type Range = '30m' | '1h' | '6h' | '1d' | '7d' | 'all'
type StatusFilter = 'ALL' | 'OK' | 'ERROR'

const ranges: { value: Range; label: string }[] = [
  { value: '30m', label: '30 分钟' }, { value: '1h', label: '1 小时' }, { value: '6h', label: '6 小时' },
  { value: '1d', label: '1 天' }, { value: '7d', label: '7 天' }, { value: 'all', label: '全部' },
]
const statuses: { value: StatusFilter; label: string }[] = [
  { value: 'ALL', label: '全部状态' }, { value: 'OK', label: '成功' }, { value: 'ERROR', label: '出错' },
]
const rangeMs: Record<Range, number> = {
  '30m': 30 * 60e3, '1h': 36e5, '6h': 6 * 36e5, '1d': 864e5, '7d': 7 * 864e5, all: 0,
}
const rangeValues = ranges.map(({ value }) => value)
const statusValues = statuses.map(({ value }) => value)
const clock = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' })
const when = (value: string) => clock.format(new Date(value))
const has = (value: number | null | undefined): value is number => value !== undefined && value !== null
const isTraceError = (error: unknown): error is TraceError => error instanceof TraceError
const notFound = '没有找到该请求的追踪。追踪按批写入，请稍后重试'

// 分段控件返回的是字符串，只接受页面声明的选项。
function pick<T extends string>(value: string, allowed: readonly T[]): T {
  const found = allowed.find((item) => item === value)
  if (!found) throw new Error('未知的追踪筛选选项')
  return found
}

const readableLimit = 100_000

// 只展开对象或数组。长编号、布尔值等字符串必须保留原始类型。
function readable(text: string | undefined) {
  if (text === undefined) return '（无）'
  if (text.length > readableLimit) return text
  const unwrap = (value: unknown, depth: number): unknown => {
    if (typeof value === 'string' && depth > 0 && /^\s*(?:\{|\[)/.test(value)) {
      try {
        return unwrap(JSON.parse(value), depth - 1)
      } catch {
        return value
      }
    }
    if (Array.isArray(value)) return value.map((item) => unwrap(item, depth))
    if (value !== null && typeof value === 'object')
      return Object.fromEntries(Object.entries(value).map(([key, item]) => [key, unwrap(item, depth)]))
    return value
  }
  try {
    const expanded = unwrap(text, 3)
    return typeof expanded === 'string' ? expanded : JSON.stringify(expanded, null, 2)
  } catch {
    return text
  }
}

function flatten(roots: TraceNode[]) {
  const rows: { node: TraceNode; depth: number }[] = []
  const visit = (node: TraceNode, depth: number) => {
    rows.push({ node, depth })
    node.spans?.forEach((child) => visit(child, depth + 1))
  }
  roots.forEach((root) => visit(root, 0))
  return rows
}

// 调用树的层级固定展开，用带缩进的列表代替树形控件，避免为此引入体积较大的组件。
function TreeList({ rows, selected, onSelect }: {
  rows: { node: TraceNode; depth: number }[]
  selected?: string
  onSelect: (id: string) => void
}) {
  return (
    <ul className="trace-tree" role="tree" aria-label="调用树">
      {rows.map(({ node, depth }) => (
        <li key={node.id} role="treeitem" aria-level={depth + 1} aria-selected={selected === node.id}
          tabIndex={0}
          onClick={() => onSelect(node.id)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' || event.key === ' ') {
              event.preventDefault()
              onSelect(node.id)
            }
          }}>
          <span className="trace-node-title" style={{ paddingLeft: depth * 14 }}>
            <Tag>{traceTypeName(node)}</Tag>
            <span className="trace-node-name">{node.name}</span>
            <small>{formatDuration(node.duration)}</small>
            {node.status === 'ERROR' && <Tag color="error">出错</Tag>}
          </span>
        </li>
      ))}
    </ul>
  )
}

function Usage({ usage }: { usage?: TraceUsage }) {
  const tokens = (value: number | null | undefined) => has(value) ? value : '—'
  const items = [
    ['输入 Token', tokens(usage?.input_tokens)],
    ['输出 Token', tokens(usage?.output_tokens)],
    ['缓存读取', tokens(usage?.cache_read_tokens)],
    ['推理 Token', tokens(usage?.reasoning_tokens)],
    ['模型调用', has(usage?.model_calls) ? (usage.metered_calls ?? '—') + ' / ' + usage.model_calls + ' 轮有用量' : '—'],
    ['工具调用', has(usage?.tool_calls) ? usage?.tool_calls + ' 次' + (usage?.tool_errors ? '，失败 ' + usage.tool_errors : '') : '—'],
    ['工具超限拒绝', has(usage?.tool_limit_rejections) ? usage.tool_limit_rejections + ' 次' : '—'],
    ...(has(usage?.workflow_steps) ? [['工作流步骤', usage.workflow_steps + ' 步，失败 ' + tokens(usage.step_errors)]] : []),
    ['首 Token', formatDuration(usage?.ttft_ms)],
    ['总耗时', formatDuration(usage?.duration_ms)],
  ] as const
  return (
    <dl className="trace-usage">
      {items.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
    </dl>
  )
}

export function TracesPanel(props: Props) {
  if (props.requiresKey || props.overview || props.logs) return <TraceAccess {...props} />
  const { profile } = props
  return (
    <main className="frame workspace" hidden={props.hidden} aria-label="追踪查看">
      <Alert showIcon type="info" title="服务未开放追踪查看"
        description={`可先用请求 ID 查询服务端日志。在 backend/app/config/${profile}.env 设置独立的 AGENT_TRACE_API_KEY，按需开启 AGENT_LOG_VIEWER_ENABLED=true 或 AGENT_TRACE_OVERVIEW_ENABLED=true。`
          + `运行概览需要 AGENT_TRACE_ENABLED=true 和大于 0 的采样率。内容级追踪会保存输入和输出，需另设 AGENT_CONTENT_TRACE_ENABLED=true。重启服务并刷新入口。没有该文件时，先从同目录的 ${profile}.env.example 复制一份。`} />
    </main>
  )
}

function TraceAccess(props: Props) {
  const [token, setToken] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [error, setError] = useState<string>()
  const { overview, logs, requiresKey: content, location, go } = props
  const [linked, setLinked] = useState<{ from: Observation; target: Observation }>()
  const target = linked?.from === location ? linked.target : location
  const lock = useCallback((reason?: string) => {
    setToken(null)
    setLinked(undefined)
    setDraft('')
    setError(reason)
  }, [])

  const options: { value: Observation['view']; label: string }[] = []
  if (overview) options.push({ value: 'overview', label: '运行概览' })
  if (logs) options.push({ value: 'logs', label: '请求日志' })
  if (content) options.push({ value: 'content', label: '内容追踪' })
  const available = options.some((option) => option.value === location.view)
  if (token !== null) return (
    <main className="frame workspace traces" hidden={props.hidden} aria-label="追踪查看">
      <div className="intro">
        <div>
          <h1>日志与观测</h1>
          <p>{location.view === 'content' ? '查看每次运行的调用过程、模型与工具的输入输出，以及 Token 和工具调用统计。'
            : location.view === 'logs' ? '按 UTC 日期查看应用写入的原始 JSON 日志，最新记录在前。'
            : '查看已采样的运行，按请求 ID 定位每次调用。'}</p>
        </div>
        <Button onClick={() => lock()}>锁定追踪</Button>
      </div>
      {(options.length > 1 || !available) && <Segmented<Observation['view']> className="diagnostic-tabs" aria-label="查看范围"
        value={location.view} options={options} onChange={(view) => go({ ...target, view, cursor: undefined })} />}
      {!available ? <Alert type="info" showIcon title="当前查看范围未开放" />
        : location.view === 'content'
          ? <TraceBrowser token={token} location={location} go={go} lock={lock} serviceToken={props.serviceToken} link={setLinked} />
          : <Diagnostics token={token} lock={lock} location={location} go={go}
              serviceToken={props.serviceToken} overview={overview} logs={logs} content={content} link={setLinked} />}
    </main>
  )
  return (
    <main className="frame workspace" hidden={props.hidden} aria-label="追踪查看">
      <form className="setup access" onSubmit={(event) => {
        event.preventDefault()
        if (!draft.trim()) return
        setToken(draft.trim())
        setDraft('')
        setError(undefined)
      }}>
        <h1>查看运行追踪</h1>
        <p>{content ? '追踪可能包含输入和输出。' : '当前仅开放脱敏诊断。'}使用独立的查看令牌，令牌只保留在本页内存中。</p>
        <label htmlFor="trace-key">追踪查看令牌</label>
        <Input.Password id="trace-key" autoComplete="off" placeholder="输入 AGENT_TRACE_API_KEY"
          value={draft} onChange={(event) => setDraft(event.target.value)} />
        {error && <Alert showIcon type="error" title={error} />}
        <Button type="primary" htmlType="submit" disabled={!draft.trim()}>打开追踪</Button>
      </form>
    </main>
  )
}

function TraceBrowser({ token, location, go, lock, serviceToken, link }: Pick<Props, 'location' | 'go' | 'serviceToken'> & {
  token: string
  link: (value: { from: Observation; target: Observation }) => void
  lock: (reason?: string) => void
}) {
  const { message } = App.useApp()
  const [range, setRange] = useState<Range>('1d')
  const [status, setStatus] = useState<StatusFilter>('ALL')
  const [page, setPage] = useState(1)
  const limit = 10
  const [revision, setRevision] = useState(0)
  const [list, setList] = useState<{ page?: TracePage; error?: string }>({})
  // 按请求 ID 查找失败时据此判断列表是否已说明原因，避免同一故障提示两次。
  const listError = useRef<string | undefined>(undefined)
  listError.current = list.error
  const [loading, setLoading] = useState(true)
  const [search, setSearch] = useState('')
  const [found, setFound] = useState<{ from: Observation; trace: string }>()
  const selected = location.trace ?? (found?.from === location ? found.trace : undefined)
  const [detail, setDetail] = useState<{ trace?: TraceDetail; usage?: TraceUsage; usageError?: string; error?: string }>({})
  const [nodeId, setNodeId] = useState<string>()

  function explain(error: unknown) {
    // 校验失败或网络异常不回显原文，只提示核对服务版本和代理。
    return isTraceError(error) ? error.message : '追踪数据不符合约定，请检查服务版本和代理配置'
  }

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    const start = range === 'all' ? undefined : new Date(Date.now() - rangeMs[range]).toISOString()
    listTraces({ page, limit, status: status === 'ALL' ? undefined : status, start }, token, controller.signal)
      .then((result) => { if (!controller.signal.aborted) setList({ page: result }) })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        if (error instanceof Unauthorized) lock(error.message)
        else setList({ error: explain(error) })
      })
      .finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
    // 预设范围换算为相对当前的时间，只在筛选条件变化时重新查询。
  }, [page, limit, status, range, revision, token, lock])

  useEffect(() => {
    setDetail({})
    setNodeId(undefined)
    if (!selected) return
    const controller = new AbortController()
    getTrace(selected, token, controller.signal)
      .then(async (trace) => {
        if (controller.signal.aborted) return
        if (trace.trace_id !== selected) throw new TraceError('返回的追踪标识不符', 'invalid')
        try {
          const usage = await getTraceUsage(selected, token, controller.signal)
          if (controller.signal.aborted) return
          if (usage && usage.trace_id !== selected) throw new TraceError('返回的用量标识不符', 'invalid')
          setDetail({ trace, usage })
          link({ from: location, target: { view: 'content', trace: selected, id: usage?.correlation_id ?? location.id,
            day: new Date(trace.end_time).toISOString().slice(0, 10) } })
        } catch (error) {
          if (controller.signal.aborted) return
          if (error instanceof Unauthorized) lock(error.message)
          else setDetail({ trace, usageError: explain(error) })
        }
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return
        if (error instanceof Unauthorized) lock(error.message)
        else setDetail({ error: error instanceof TraceError && error.kind === 'missing'
          ? '该调用未采集内容或记录已清理，可返回元数据查看时间轴。' : explain(error) })
      })
    return () => controller.abort()
  }, [selected, token, lock, location, link, revision])

  // 运行诊断、手动查找和点击列表共用一次选择。迟到的查找不能覆盖用户的新选择。
  const pending = useRef<AbortController | null>(null)
  const openLookup = useCallback((id: string, fromLink = false) => {
    pending.current?.abort()
    if (!id) return
    if (!validRequestId(id, token) || id === serviceToken) {
      void message.warning('请填写有效的请求 ID')
      return
    }
    pending.current = new AbortController()
    const { signal } = pending.current
    lookupTrace(id, token, signal)
      .then((found) => {
        if (signal.aborted) return
        if (!found) void message.info(notFound)
        else if (fromLink) setFound({ from: location, trace: found.trace_id })
        else go({ view: 'content', id, trace: found.trace_id })
      })
      .catch((error: unknown) => {
        if (signal.aborted) return
        if (error instanceof Unauthorized) lock(error.message)
        else if (isTraceError(error) && (error.kind === 'disabled' || listError.current)) {
          // 未启用时列表必然失败，由横幅说明如何开启。列表已有故障提示时不重复弹出。
          if (error.kind === 'disabled') setList({ error: explain(error) })
        } else void message.error(explain(error))
      })
  }, [token, lock, message, serviceToken, location, go])

  useEffect(() => {
    if (!location.trace && location.id) openLookup(location.id, true)
    return () => pending.current?.abort()
  }, [location, openLookup])

  const rows = useMemo(() => detail.trace && flatten(detail.trace.tree), [detail.trace])
  const node = rows?.find(({ node }) => node.id === nodeId)?.node
  const trace = detail.trace
  const identifiers = [
    ['追踪 ID', trace?.trace_id, trace?.trace_id.slice(0, 12)],
    ['请求 ID', detail.usage?.correlation_id],
    ['运行 ID', trace?.run_id ?? detail.usage?.run_id],
    ['构建版本', detail.usage?.revision],
    ['配置版本', detail.usage?.config_revision],
  ] as const

  return (
    <>
      <div className="trace-toolbar">
        <label htmlFor="trace-range">时间范围</label>
        <Segmented id="trace-range" className="trace-range" value={range} options={ranges}
          onChange={(value) => { setRange(pick(value, rangeValues)); setPage(1) }} />
        <label htmlFor="trace-status">状态</label>
        <Segmented id="trace-status" value={status} options={statuses}
          onChange={(value) => { setStatus(pick(value, statusValues)); setPage(1) }} />
        <Input.Search className="trace-search" aria-label="按请求 ID 查找追踪" placeholder="输入请求 ID，打开对应的追踪"
          value={search} allowClear enterButton="查找" onChange={(event) => setSearch(event.target.value)}
          onSearch={value => openLookup(value.trim())} />
        <Button icon={<ReloadOutlined aria-hidden="true" />} aria-label="刷新追踪" title="刷新"
          onClick={() => setRevision((value) => value + 1)} />
      </div>
      {list.error ? (
        <Alert showIcon type="error" title={list.error}
          description={list.error === '服务未开放追踪查看' ? '追踪接口与入口清单不一致，请检查部署和代理配置' : undefined} />
      ) : (
        <div className="trace-grid">
          <section className="panel trace-list" aria-label="追踪列表">
            <h2>追踪列表</h2>
            {loading ? <div className="trace-loading"><Spin size="small" /> 正在加载追踪</div>
              : !list.page?.data.length ? <p className="muted trace-empty">所选范围内没有追踪记录</p>
              : <>
                <table className="trace-table">
                  <thead><tr><th>入口运行</th><th>状态</th><th>耗时</th><th>开始时间</th><th>环节</th></tr></thead>
                  <tbody>{list.page.data.map((item: TraceSummary) => (
                    <tr key={item.trace_id} aria-selected={selected === item.trace_id} onClick={() => {
                      pending.current?.abort()
                      go({ view: 'content', trace: item.trace_id })
                    }}>
                      <td><button type="button">{item.name}</button></td>
                      <td><Tag color={item.status === 'ERROR' ? 'error' : 'success'}>{traceStatusNames[item.status]}</Tag></td>
                      <td>{formatDuration(item.duration)}</td>
                      <td>{when(item.start_time)}</td>
                      <td>{item.total_spans}{item.error_count ? <span className="trace-errors"> · 出错 {item.error_count}</span> : null}</td>
                    </tr>
                  ))}</tbody>
                </table>
                <div className="trace-pager">
                  <span className="muted">共 {list.page.meta.total_count} 条 · 第 {page} / {list.page.meta.total_pages} 页</span>
                  <Button size="small" aria-label="上一页" disabled={page <= 1} onClick={() => setPage(page - 1)}>上一页</Button>
                  <Button size="small" aria-label="下一页" disabled={page >= list.page.meta.total_pages}
                    onClick={() => setPage(page + 1)}>下一页</Button>
                </div>
              </>}
          </section>
          <section className="panel trace-detail" aria-label="追踪详情">
            {!selected ? <p className="muted trace-placeholder">选择一条追踪，查看调用过程和用量</p>
              : detail.error ? <Alert showIcon type="error" title={detail.error} />
              : !trace ? <div className="trace-loading"><Spin size="small" /> 正在加载追踪详情</div>
              : <>
                <header className="trace-head">
                  <div className="trace-title">
                    <h2>{trace.name}</h2>
                    <Tag color={trace.status === 'ERROR' ? 'error' : 'success'}>{traceStatusNames[trace.status]}</Tag>
                    <span>调用链 {formatDuration(trace.duration)}</span>
                    <span>{when(trace.start_time)}</span>
                  </div>
                  <Usage usage={detail.usage} />
                  {detail.usageError
                    ? <Alert showIcon type="warning" title="用量查询失败" description={detail.usageError} />
                    : !detail.usage && <p className="muted">这条追踪没有并入用量记录，只展示调用过程。</p>}
                  {trace.status === 'OK' && trace.error_count > 0 && (
                    <p className="muted" role="status">运行成功，{trace.error_count} 个环节出错。可在调用树中查看详情。</p>
                  )}
                  {detail.usage?.outcome && detail.usage.outcome !== 'success' && (
                    <p className="trace-outcome" role="status">
                      运行结果：{traceOutcomeNames[detail.usage.outcome]}
                      {detail.usage.error_code && <> · <code>{detail.usage.error_code}</code></>}
                      {detail.usage.error_type && `（${detail.usage.error_type}）`}
                    </p>
                  )}
                  <p className="trace-ids">
                    {identifiers.map(([label, value, display]) => value && (
                      <span key={label}>{label} <Typography.Text className="trace" copyable={{ text: value }}>{display ?? value}</Typography.Text></span>
                    ))}
                  </p>
                </header>
                <details className="trace-io">
                  <summary>本次运行的输入与输出</summary>
                  <h3>输入</h3><pre>{readable(trace.input)}</pre>
                  <h3>输出</h3><pre>{readable(trace.output)}</pre>
                </details>
                <p className="trace-count">共 {trace.total_spans} 个环节，点击查看输入与输出</p>
                <div className="trace-body">
                  <div className="trace-structure">
                    {rows && <TreeList rows={rows} selected={nodeId} onSelect={setNodeId} />}
                  </div>
                  <aside className="trace-node" aria-label="环节详情">
                    {!node ? <p className="muted">选择一个环节，查看它的输入、输出和错误。</p> : (
                      <>
                        <div className="trace-title">
                          <Tag>{traceTypeName(node)}</Tag>
                          <h3>{node.name}</h3>
                          <Tag color={node.status === 'ERROR' ? 'error' : 'success'}>{traceStatusNames[node.status]}</Tag>
                        </div>
                        <p className="muted">{formatDuration(node.duration)} · {when(node.start_time)} 至 {when(node.end_time)}</p>
                        <h4>输入</h4>
                        <pre>{readable(node.input)}</pre>
                        <h4>{node.error ? '错误' : '输出'}</h4>
                        <pre>{readable(node.error ?? node.output)}</pre>
                      </>
                    )}
                  </aside>
                </div>
              </>}
          </section>
        </div>
      )}
    </>
  )
}
