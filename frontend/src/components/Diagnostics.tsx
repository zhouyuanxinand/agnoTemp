import { Alert, App, Button, Checkbox, Input, Segmented, Select, Spin, Tag, Typography } from 'antd'
import { useEffect, useState } from 'react'
import { Unauthorized } from '../api/client'
import { getLogs, getOverview, getTimeline, TraceError, traceOutcomeNames, validRequestId } from '../api/traces'
import type { LogEntry, Overview, Timeline } from '../api/traces'
import { pagePath, type Observation } from '../app/routes'
import { formatDuration as ms } from './duration'

interface Props {
  token: string
  serviceToken: string
  lock: (reason?: string) => void
  location: Observation
  go: (location: Observation) => void
  link: (value: { from: Observation; target: Observation }) => void
  overview?: boolean
  logs?: boolean
  content: boolean
}

const clock = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' })
const when = (time: string) => clock.format(new Date(time))
const ratio = (ok: number, runs: number) => runs ? Math.round(ok / runs * 1000) / 10 + '%' : '—'
const utcDay = (time: string) => new Date(time).toISOString().slice(0, 10)
const finishDay = (root: Timeline[number]) => utcDay(root.end_time ?? root.start_time)
const stageName = (row: Overview['stages'][number] | Timeline[number]) =>
  row.model_id ? '模型 · ' + row.model_id : row.skill_name ? 'Skill · ' + row.skill_name : row.tool_name ? '工具 · ' + row.tool_name
    : row.step_name ? '步骤 · ' + row.step_name : row.name
const unavailable = '查询失败，请检查连接和服务版本'

async function load(location: Observation, token: string, signal: AbortSignal) {
  const { view, id, day, trace, cursor } = location
  const params = new URLSearchParams()
  if (view === 'logs') {
    if (day) params.set('date', day)
    if (id) params.set('correlation_id', id)
    if (trace) params.set('trace_id', trace)
    if (cursor) params.set('cursor', cursor)
    const data = await getLogs(params, token, signal)
    if ((day && data.date !== day) || data.items.some(row =>
      (trace && row.trace_id !== trace) || (id && row.correlation_id !== id))) {
      throw new TraceError('返回的日志与查询条件不符', 'invalid')
    }
    return { type: 'logs' as const, data }
  }
  if (trace) params.set('trace_id', trace)
  else if (id) params.set('correlation_id', id)
  const data = await getTimeline(params, token, signal)
  if (data.some(s => s.trace_id !== (trace ?? data[0]?.trace_id)) ||
    (!trace && data.some(s => !s.parent_span_id && s.correlation_id !== id))) throw new TraceError('返回的追踪标识不符', 'invalid')
  return { type: 'timeline' as const, data }
}

export function Diagnostics(props: Props) {
  const { location, token, serviceToken, lock, go, overview, link } = props
  const { message } = App.useApp()
  const [result, setResult] = useState<Awaited<ReturnType<typeof load>>>()
  const [error, setError] = useState<string>()
  const [report, setReport] = useState<Awaited<ReturnType<typeof getOverview>>>()
  const [reportError, setReportError] = useState<string>()
  const [revision, setRevision] = useState(0)
  const logView = location.view === 'logs'
  const detail = !logView && Boolean(location.id || location.trace)
  const hours = location.hours

  // 概览和最近调用共用一次查询。日志与时间轴仍可在概览不可用时独立打开。
  useEffect(() => {
    if (!overview) return
    const controller = new AbortController()
    const params = new URLSearchParams()
    if (hours) params.set('since', new Date(Date.now() - hours * 3600000).toISOString())
    setReport(undefined)
    setReportError(undefined)
    getOverview(params, token, controller.signal)
      .then(data => { if (!controller.signal.aborted) setReport(data) })
      .catch((cause: unknown) => {
        if (controller.signal.aborted) return
        if (cause instanceof Unauthorized) lock(cause.message)
        else setReportError(cause instanceof TraceError ? cause.message : unavailable)
      })
    return () => controller.abort()
  }, [overview, hours, token, lock, revision])

  useEffect(() => {
    setResult(undefined)
    setError(undefined)
    if (!detail && !logView) return
    if (location.id && (!validRequestId(location.id, token) || location.id === serviceToken)) {
      setError('请填写有效的请求 ID')
      return
    }
    const controller = new AbortController()
    load(location, token, controller.signal)
      .then(response => {
        if (controller.signal.aborted) return
        setResult(response)
        const root = response.type === 'timeline' && response.data.find(s => !s.parent_span_id)
        if (root) link({ from: location, target: { ...location, trace: root.trace_id, id: root.correlation_id,
          day: location.day ?? finishDay(root) } })
      })
      .catch((cause: unknown) => {
        if (controller.signal.aborted) return
        if (cause instanceof Unauthorized) lock(cause.message)
        else if (cause instanceof TraceError && cause.kind === 'missing')
          setError('该请求暂无追踪。未采样、未采集或尚未写入时，可先查请求日志。')
        else if (cause instanceof TraceError && cause.kind === 'unavailable' && logView)
          setError('应用日志暂时不可读，请检查服务端日志目录权限。')
        else setError(cause instanceof TraceError ? cause.message : unavailable)
      })
    return () => controller.abort()
  }, [token, serviceToken, location, lock, detail, logView, link])

  const data = report?.store === 'ready' ? report : undefined
  const sidebar = Boolean(data?.items.length)
  const root = result?.type === 'timeline' ? result.data.find(s => !s.parent_span_id) : undefined
  return (
    <>
      <form className="trace-toolbar" key={JSON.stringify(location)} onSubmit={(event) => {
        event.preventDefault()
        const fields = new FormData(event.currentTarget)
        const id = String(fields.get('id')).trim()
        if (id && (!validRequestId(id, token) || id === serviceToken)) {
          void message.warning('请填写有效的请求 ID')
          return
        }
        go({ view: location.view, hours, id: id || undefined,
          trace: logView && id === (location.id ?? '') ? location.trace : undefined,
          day: logView ? String(fields.get('date')) : undefined })
      }}>
        {logView ? <Input aria-label="日志日期 UTC" className="log-date" type="date" name="date" required
          defaultValue={location.day || new Date().toISOString().slice(0, 10)} />
          : detail ? <Button onClick={() => go({ view: 'overview', hours })}>返回概览</Button>
          : <Segmented aria-label="概览时段" value={hours ?? 0}
              options={[{ value: 1, label: '1 小时' }, { value: 24, label: '24 小时' }, { value: 0, label: '最近 100 次' }]}
              onChange={(value) => go({ view: 'overview', hours: value })} />}
        <Input aria-label="查询请求 ID" name="id" className="trace-search" allowClear
          defaultValue={location.id} placeholder="请求 ID" maxLength={64} autoComplete="off" />
        <Button type="primary" aria-label="查询" htmlType="submit">查询</Button>
        <Button onClick={() => { setRevision(v => v + 1); go({ ...location, cursor: undefined }) }}>刷新</Button>
      </form>
      <div className={sidebar ? 'diagnostic-layout' : undefined}>
        {sidebar && data && <RecentCalls data={data} go={go} location={location} selected={root?.trace_id} />}
        <div className="diagnostic-stack">
          {reportError && <Alert type="warning" showIcon title={'概览不可用 · ' + reportError} />}
          {error && <Alert type="warning" showIcon title={error} action={props.logs && detail && location.id
            ? <Button onClick={() => go({ ...location, view: 'logs' })}>查请求日志</Button> : undefined} />}
          {!detail && !logView ? data ? <Summary data={data} /> : report
            ? <Alert type="info" showIcon title="元数据追踪库尚未就绪，请在运行后刷新" />
            : !reportError && <Spin size="small" />
            : !error && !result && <Spin size="small" />}
          {detail && result?.type === 'timeline' && <Waterfall {...props} spans={result.data} />}
          {logView && result?.type === 'logs' && <LogRows {...props} data={result.data} />}
        </div>
      </div>
    </>
  )
}

function RecentCalls({ data, location, go, selected }: Pick<Props, 'location' | 'go'> & { data: Overview; selected?: string }) {
  const [status, setStatus] = useState('')
  const [kind, setKind] = useState('')
  const kinds = [...new Set(data.items.map(item => item.entry_kind).filter(value => value !== undefined))]
  const matches = data.items.filter(item => (!status || item.outcome === status) && (!kind || item.entry_kind === kind))
  return (
    <aside className="panel evidence recent" aria-label="最近调用">
      <h2>最近调用 <small>{matches.length} / {data.items.length}</small></h2>
      <div className="call-filters">
        <Select aria-label="筛选调用状态" value={status} onChange={setStatus}
          options={[{ label: '全部状态', value: '' }, ...Object.entries(traceOutcomeNames).map(([value, label]) => ({ value, label }))]} />
        <Select aria-label="筛选入口类型" value={kind} onChange={setKind}
          options={[{ label: '全部类型', value: '' }, ...kinds.map(value => ({ value, label: value.toUpperCase() }))]} />
      </div>
      {!matches.length && <span className="muted">当前列表中没有匹配项</span>}
      <div className="call-list">
        {matches.map(run => <button key={run.trace_id} className="run-line" type="button"
          aria-current={(selected ?? location.trace) === run.trace_id || undefined}
          onClick={() => go({
            view: location.view === 'logs' && run.correlation_id ? 'logs' : 'overview',
            id: run.correlation_id, trace: run.trace_id, day: utcDay(run.end_time), hours: location.hours,
          })}>
          <strong>{run.entry_id}</strong><span className={'outcome ' + run.outcome}>{run.outcome && traceOutcomeNames[run.outcome]}</span>
          <time>{when(run.end_time)}</time><span>{ms(run.duration_ms)}</span>
          <code>{run.correlation_id ?? run.trace_id}</code>
        </button>)}
      </div>
    </aside>
  )
}

function isProbe(row: LogEntry) {
  return row.event === 'http.request.completed' && (row.status ?? 500) < 400 &&
    !row.error_code && ['DEBUG', 'INFO'].includes(row.level) &&
    /^(?:\/(?:health|api\/health|api\/v1\/catalog|trace_session_stats)$|\/(?:api\/v1\/)?traces(?:\/|$))/.test(row.route ?? '')
}

const eventLabels: Record<string, string> = {
  'http.request.completed': 'HTTP 请求', 'http.request.failed': '请求失败', 'http.request.rejected': '请求拒绝',
  'http.request.cancelled': '请求取消', 'model.finished': '模型', 'tool.finished': '工具',
  'workflow.step.finished': '步骤', 'run.finished': '运行结果', 'auth.denied': '鉴权失败',
}

function LogRows({ data, location, go, overview }: Props & { data: Awaited<ReturnType<typeof getLogs>> }) {
  const { date, items, next } = data
  const [includeProbes, setIncludeProbes] = useState(false)
  const probes = location.id ? 0 : items.filter(isProbe).length
  // 同一请求 ID 可被多次使用。优先按追踪区分调用，未采样时按请求 ID 归组。
  const groups = new Map<string, LogEntry[]>()
  items.forEach((row, i) => {
    if (probes && !includeProbes && isProbe(row)) return
    const key = row.trace_id ? 'trace:' + row.trace_id : row.correlation_id ? 'request:' + row.correlation_id : 'line:' + i
    const group = groups.get(key)
    if (group) group.push(row)
    else groups.set(key, [row])
  })
  return (
    <section className="panel evidence" aria-label="原始日志">
      <div className="log-heading">
        <h2>{date} UTC · 本页 {items.length} 条</h2>
        {location.trace && <Tag>仅本次调用 · {location.trace.slice(0, 8)}</Tag>}
        {location.trace && <Button size="small" onClick={() => go({ view: 'logs', day: date, id: location.id })}>
          {location.id ? '同一请求 ID 的全部日志' : '查看当天全部日志'}
        </Button>}
        {probes > 0 && <Checkbox checked={includeProbes} onChange={event => setIncludeProbes(event.target.checked)}>
          显示成功的探活与诊断查询（{probes}）</Checkbox>}
      </div>
      {!items.length && <p className="muted">所选日期与请求 ID 下没有日志</p>}
      {items.length > 0 && !groups.size && <p className="muted">本页只有已折叠的查询，可展开或查看更早日志。</p>}
      {[...groups].map(([key, rows]) => {
        if (!rows[0]) return null
        const { correlation_id: id, trace_id: trace } = rows[0]
        return <article className="log-group" key={key}>
          <div className="log-heading">
            {id ? <Button size="small" type="link" title="查看同一请求的日志"
              onClick={() => go({ view: 'logs', id, day: date })}>{id}</Button> : <strong>服务事件</strong>}
            <span className="muted">{rows.length} 条</span>
            {overview && (id || trace) && <Button size="small" onClick={() => go({
              view: 'overview', id: id ?? undefined, trace: trace ?? undefined, day: date,
            })}>查看时间轴</Button>}
          </div>
          {rows.map((row, i) => {
            const target = row.route ? [row.method, row.route].join(' ') : row.dependency || row.model_id ||
              row.skill_name || row.tool_name || row.step_name || row.entry_id
            return <div key={i} className="log-record">
              <time>{row.timestamp.slice(11, 23)}</time>
              <div>
                <div className="log-heading">
                  <strong title={row.event}>{row.model_round && '第 ' + row.model_round + ' 轮 '}
                    {row.skill_name ? 'Skill' : eventLabels[row.event] ?? row.event}</strong>
                  {target && <code>{target}</code>}
                  <Tag color={row.level === 'ERROR' ? 'error' : row.level === 'WARNING' ? 'warning' : 'default'}>{row.level}</Tag>
                  {row.outcome && <span className={'outcome ' + row.outcome}>{traceOutcomeNames[row.outcome]}</span>}
                  {row.status != null && <span>HTTP {row.status}</span>}
                  {row.error_code && <code className="error">{row.error_code}</code>}
                </div>
                {(row.input_tokens != null || row.output_tokens != null) &&
                  <p className="muted">输入 {row.input_tokens ?? '—'} / 输出 {row.output_tokens ?? '—'} Token
                    {row.cache_read_tokens != null && ' · 缓存读取 ' + row.cache_read_tokens}
                    {row.reasoning_tokens != null && ' · 推理 ' + row.reasoning_tokens}</p>}
                <details><summary>原始 JSON · {row.file}</summary><pre>{row.line}</pre></details>
              </div>
              <strong>{ms(row.duration_ms)}</strong>
            </div>
          })}
        </article>
      })}
      {next && <Button onClick={() => go({ ...location, day: date, cursor: next })}>更早日志</Button>}
    </section>
  )
}

function Summary({ data }: { data: Overview }) {
  const { totals, runs } = data
  if (!runs) return <Alert showIcon type="info" title="所选时段没有已采样的运行，请检查采样设置或稍后刷新" />
  const metrics = [
    ['运行量', runs], ['成功率', ratio(totals.success, runs)], ['P50', ms(totals.p50_ms)], ['P95', ms(totals.p95_ms)],
    [`首 Token P95 · ${totals.ttft_samples} 次`, ms(totals.p95_ttft_ms)],
    ['输入 / 输出 Token', `${totals.input_tokens ?? '—'} / ${totals.output_tokens ?? '—'}`],
    ['缓存读取', totals.cache_read_tokens ?? '—'],
  ]
  const peak = Math.max(...data.buckets.map((bucket) => bucket.runs))
  return (
    <div className="diagnostic-stack">
      <section className="panel evidence">
        <dl className="metrics">{metrics.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}</dl>
        <p className="muted">{data.has_more ? '仅统计最近 100 次匹配的运行。' : '统计当前匹配的运行。'}
          完整用量上报 {totals.metered_calls ?? '—'} / {totals.model_calls ?? '—'} 轮，未上报的值显示为 —。</p>
        <h2>运行趋势 · 每 {data.bucket_seconds / 60} 分钟</h2>
        <div className="evidence-table">
          <table className="trace-table">
            <thead><tr>{['时段起点', '运行量', '成功率', 'P50', 'P95', '首 Token P95', '输入 / 输出', '缓存读取'].map((l) => <th key={l}>{l}</th>)}</tr></thead>
            <tbody>{data.buckets.map((b) => <tr key={b.start}>
              <td>{when(b.start)}</td><td><span className="volume" style={{ width: (b.runs * 52 / peak) + 'px' }} />{b.runs}</td>
              <td>{ratio(b.success, b.runs)}</td><td>{ms(b.p50_ms)}</td><td>{ms(b.p95_ms)}</td>
              <td>{ms(b.p95_ttft_ms)}</td><td>{b.input_tokens ?? '—'} / {b.output_tokens ?? '—'}</td>
              <td>{b.cache_read_tokens ?? '—'}</td>
            </tr>)}</tbody>
          </table>
        </div>
        {Object.keys(data.errors).length > 0 && <div>异常与取消 {Object.entries(data.errors).map(([code, amount]) =>
          <Tag key={code}>{code} · {amount}</Tag>)}</div>}
      </section>
      <div className="trace-grid">
        <section className="panel evidence">
          <h2>入口对比</h2>
          {data.entries.map((entry) => <div className="log-heading" key={entry.entry_id}>
            <Tag>{entry.entry_kind}</Tag><strong>{entry.entry_id}</strong>
            <span>{entry.runs} 次 · 成功 {ratio(entry.success, entry.runs)} · P95 {ms(entry.p95_ms)}</span>
          </div>)}
        </section>
        <section className="panel evidence">
          <h2>调用耗时排名</h2>
          {!data.stages.length && <p className="muted">暂无环节明细</p>}
          {data.stages.map((s, i) => <div className="log-heading" key={i}>
            <strong>{stageName(s)}</strong>{s.component_id}
            <span>{s.calls} 次 · 已计时 {s.timed_calls} 次 · 累计 {ms(s.total_ms)} · 出错 {s.error} 次</span>
          </div>)}
        </section>
      </div>
    </div>
  )
}

function Waterfall({ spans, go, location, logs, content }: Props & { spans: Timeline }) {
  const root = spans.find((s) => !s.parent_span_id)
  if (!root) return <Alert showIcon type="warning" title="根运行尚未写入，请稍后刷新" />
  const scale = Math.max(root.duration_ms ?? 0, 1)
  const id = root.correlation_id
  const startDay = utcDay(root.start_time)
  const endDay = finishDay(root)
  const models = spans.filter(s => s.name === 'model.finished')
  const complete = models.length > 0 && models.length === root.model_calls && models.every(s => s.duration_ms != null)
  const modelTime = complete ? models.reduce((sum, s) => sum + (s.duration_ms ?? 0), 0) : undefined
  const metrics = [
    ['请求耗时', ms(root.duration_ms)], ['累计模型耗时', ms(modelTime)], ['首 Token', ms(root.ttft_ms)],
    ['输入 Token', root.input_tokens], ['输出 Token', root.output_tokens], ['缓存读取', root.cache_read_tokens],
    ['推理 Token', root.reasoning_tokens],
  ]
  const link = window.location.origin + pagePath({ view: 'overview', trace: root.trace_id })
  return (
    <section className="panel evidence" aria-label="调用时间轴">
      <div className="log-heading">
        <h2>{root.entry_id} · 调用时间轴</h2>
        {root.status != null && <Tag>HTTP {root.status}</Tag>}
        {root.outcome && <Tag color={root.outcome === 'success' ? 'success' : 'error'}>{traceOutcomeNames[root.outcome]}</Tag>}
        {root.error_code && <code>{root.error_code}</code>}
        <Typography.Text copyable={{ text: link }}>复制链接</Typography.Text>
        {logs && id && <Button onClick={() => go({ view: 'logs', id, trace: root.trace_id, day: endDay })}>查请求日志</Button>}
        {logs && id && startDay !== endDay && <Button
          onClick={() => go({ view: 'logs', id, trace: root.trace_id, day: startDay })}>查开始日日志</Button>}
        {content && root.entry_kind !== 'api' &&
          <Button onClick={() => go({ view: 'content', id, trace: root.trace_id })}>查内容追踪</Button>}
      </div>
      <div className="trace-ids">
        {id && <span>请求 ID <Typography.Text copyable>{id}</Typography.Text></span>}
        <span>追踪 ID <Typography.Text copyable>{root.trace_id}</Typography.Text></span>
      </div>
      <p className="muted">{when(root.start_time)} · {root.protocol} · 构建 {root.revision ?? '—'} · 配置 {root.config_revision ?? '—'}
        {location.id && !location.trace && ' · 请求 ID 对应的最近一次运行'}
        {startDay !== endDay && ' · 跨 UTC 日期，默认查看结束日的日志'}</p>
      <dl className="metrics">{metrics.map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value ?? '—'}</dd></div>)}</dl>
      <p>模型调用 {root.model_calls ?? '—'} 轮 · 工具执行 {root.tool_calls ?? '—'} 次 · 超限拒绝 {root.tool_limit_rejections ?? '—'} 次
        {' · '}完整上报用量 {root.metered_calls ?? '—'} 轮</p>
      <p className="muted">展开节点查看脱敏字段。重叠区间可能并行，累计模型耗时可能超过请求耗时。未上报的值显示为 —。</p>
      <div>
        {spans.map(s => {
          const offset = s.offset_ms
          const start = Math.min(100, Math.max(0, offset ?? 0) * 100 / scale)
          const kind = s.skill_name ? 'skill' : s.model_id ? 'model' : s.tool_name ? 'tool' : s.step_name ? 'step' : 'root'
          return <details key={s.span_id} className={'span-detail ' + kind}>
            <summary className="timing">
              <span className="log-heading">
                <strong>{s.model_round && '第 ' + s.model_round + ' 轮 '}
                  {s.parent_span_id ? stageName(s) : root.entry_kind === 'api' ? 'HTTP 请求' : '整次运行'}</strong>
                {s.component_id} {s.step_id} {s.error_code}
                {s.outcome && <span className={'outcome ' + s.outcome}>{traceOutcomeNames[s.outcome]}</span>}
              </span>
              {offset == null || s.duration_ms == null ? <span className="muted">{s.duration_ms == null ? '未计时' : '开始位置未知'}</span>
                : <span className="track" aria-label={'开始偏移 ' + ms(offset)}><i style={{
                  left: start + '%', width: Math.min(100 - start, s.duration_ms * 100 / scale) + '%',
                }} /></span>}
              <span>{ms(s.duration_ms)}</span>
            </summary>
            <div className="span-fields">
              <p>节点 ID <code>{s.span_id}</code> · 开始偏移 {ms(offset)}{s.task_id && ' · 任务 ID ' + s.task_id}</p>
              {s.input_tokens != null || s.output_tokens != null || s.model_id ?
                <p>输入 {s.input_tokens ?? '—'} / 输出 {s.output_tokens ?? '—'} Token · 缓存读取 {s.cache_read_tokens ?? '—'} · 推理 {s.reasoning_tokens ?? '—'}</p> : null}
              <p className="muted">{content && root.entry_kind !== 'api'
                ? '如需查看输入输出，请进入本次内容追踪，按实际调用树选择节点。'
                : '仅记录元数据，未开放本次调用的输入输出。'}</p>
              <pre>{JSON.stringify(s, null, 2)}</pre>
            </div>
          </details>
        })}
      </div>
      <details><summary>查看脱敏元数据</summary><pre>{JSON.stringify(spans, null, 2)}</pre></details>
    </section>
  )
}
