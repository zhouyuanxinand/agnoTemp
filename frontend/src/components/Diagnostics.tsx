import { Alert, Button, Input, Segmented, Spin, Tag, Typography } from 'antd'
import { useEffect, useState } from 'react'
import { Unauthorized } from '../api/client'
import { getLogs, getOverview, getTimeline, TraceError, traceOutcomeNames, validRequestId } from '../api/traces'
import type { Overview, Timeline } from '../api/traces'

export interface Location {
  view: 'overview' | 'logs' | 'content'
  id?: string
  trace?: string
  day?: string
  cursor?: string
  hours?: number
}

interface Props {
  token: string
  lock: (reason?: string) => void
  location: Location
  go: (location: Location) => void
  overview?: boolean
  logs?: boolean
  content: boolean
}

const clock = new Intl.DateTimeFormat('zh-CN', { dateStyle: 'short', timeStyle: 'medium' })
const when = (time: string) => clock.format(new Date(time))
const ms = (value?: number | null) => value == null ? '—' : value + ' ms'
const ratio = (ok: number, runs: number) => runs ? Math.round(ok / runs * 1000) / 10 + '%' : '—'
const utcDay = (time: string) => new Date(time).toISOString().slice(0, 10)
const stageName = (row: Overview['stages'][number] | Timeline[number]) =>
  row.model_id ? '模型 · ' + row.model_id : row.tool_name ? '工具 · ' + row.tool_name
    : row.step_name ? '步骤 · ' + row.step_name : row.name

async function load(location: Location, token: string, signal: AbortSignal) {
  const { view, id, day, trace, cursor, hours } = location
  const params = new URLSearchParams()
  if (id && !validRequestId(id, token)) throw new TraceError('请填写有效的请求 ID', 'invalid')
  if (view === 'logs') {
    if (day) params.set('date', day)
    if (id) params.set('correlation_id', id)
    if (cursor) params.set('cursor', cursor)
    return { type: 'logs' as const, data: await getLogs(params, token, signal) }
  }
  if (id || trace) {
    if (trace) params.set('trace_id', trace)
    else if (id) params.set('correlation_id', id)
    return { type: 'timeline' as const, data: await getTimeline(params, token, signal) }
  }
  if (hours) params.set('since', new Date(Date.now() - hours * 3600000).toISOString())
  return { type: 'overview' as const, data: await getOverview(params, token, signal) }
}

export function Diagnostics(props: Props) {
  const { location, token, lock, go } = props
  const [result, setResult] = useState<Awaited<ReturnType<typeof load>>>()
  const [error, setError] = useState<string>()
  useEffect(() => {
    const controller = new AbortController()
    setResult(undefined)
    setError(undefined)
    load(location, token, controller.signal)
      .then((response) => { if (!controller.signal.aborted) setResult(response) })
      .catch((cause: unknown) => {
        if (controller.signal.aborted) return
        if (cause instanceof Unauthorized) lock(cause.message)
        else if (cause instanceof TraceError && cause.kind === 'missing')
          setError('该请求暂无追踪。未进入执行器、未采样或尚未写入时，可先查请求日志。')
        else if (cause instanceof TraceError && cause.kind === 'unavailable' && location.view === 'logs')
          setError('应用日志暂时不可读，请检查服务端日志目录权限。')
        else setError(cause instanceof TraceError ? cause.message : '查询失败，请检查连接和服务版本')
      })
    return () => controller.abort()
  }, [token, location, lock])

  const logView = location.view === 'logs'
  const detail = !logView && (location.id || location.trace)
  return (
    <>
      <form className="trace-toolbar" key={JSON.stringify(location)} onSubmit={(event) => {
        event.preventDefault()
        const fields = new FormData(event.currentTarget)
        go({ view: location.view, hours: location.hours, id: String(fields.get('id')).trim() || undefined,
          day: logView ? String(fields.get('date')) : undefined })
      }}>
        {logView ? <Input aria-label="日志日期 UTC" className="log-date" type="date" name="date" required
          defaultValue={location.day || new Date().toISOString().slice(0, 10)} />
          : detail ? <Button onClick={() => go({ view: 'overview', hours: location.hours })}>返回概览</Button>
          : <Segmented aria-label="概览时段" value={location.hours ?? 0}
              options={[{ value: 1, label: '1 小时' }, { value: 24, label: '24 小时' }, { value: 0, label: '最近 100 次' }]}
              onChange={(hours) => go({ view: 'overview', hours })} />}
        <Input aria-label="查询请求 ID" name="id" className="trace-search" allowClear
          defaultValue={location.id} placeholder="请求 ID" maxLength={64} autoComplete="off" />
        <Button type="primary" htmlType="submit">查询</Button>
        <Button onClick={() => go({ ...location, cursor: undefined })}>刷新</Button>
      </form>
      {error && <Alert type="warning" showIcon title={error} action={props.logs && detail
        ? <Button onClick={() => go({ ...location, view: 'logs' })}>查请求日志</Button> : undefined} />}
      {!error && !result && <Spin size="small" />}
      {result?.type === 'overview' && (result.data.store === 'ready'
        ? <Summary data={result.data} go={go} hours={location.hours} />
        : <Alert type="info" showIcon title="元数据追踪库尚未就绪，请在运行后刷新" />)}
      {result?.type === 'timeline' && <Waterfall {...props} spans={result.data} />}
      {result?.type === 'logs' && <LogRows {...props} data={result.data} />}
    </>
  )
}

function LogRows({ data, location, go, overview }: Props & { data: Awaited<ReturnType<typeof getLogs>> }) {
  const { date, items, next } = data
  return (
    <section className="panel evidence" aria-label="原始日志">
      <h2>{date} UTC · {items.length} 条</h2>
      {!items.length && <p className="muted">所选日期与请求 ID 下没有日志</p>}
      {items.map((row, i) => {
        const id = row.correlation_id
        const target = row.route ? [row.method, row.route].join(' ')
          : row.dependency || row.model_id || row.tool_name || row.step_name || row.entry_id
        return (
          <article className="log-record" key={i}>
            <div className="log-heading">
              <time>{row.timestamp.slice(11, 23)}</time>
              <Tag color={row.level === 'ERROR' ? 'error' : row.level === 'WARNING' ? 'warning' : 'default'}>{row.level}</Tag>
              <strong>{row.event}</strong>
              {target && <code>{target}</code>}
              {row.outcome && <span>{traceOutcomeNames[row.outcome]}</span>}
              {row.status != null && <span>HTTP {row.status}</span>}
              {row.duration_ms != null && <span>{ms(row.duration_ms)}</span>}
              {row.error_code && <code>{row.error_code}</code>}
            </div>
            {id && <div className="log-heading">
              <Button size="small" type="link" title="查看同一请求的日志"
                onClick={() => go({ view: 'logs', id, day: date })}>{id}</Button>
              {overview && <Button size="small" onClick={() => go({
                view: 'overview', id, trace: row.trace_id ?? undefined, day: date,
              })}>查看时间轴</Button>}
            </div>}
            <details><summary>原始 JSON · {row.file}</summary><pre>{row.line}</pre></details>
          </article>
        )
      })}
      {next && <Button onClick={() => go({ ...location, day: date, cursor: next })}>更早日志</Button>}
    </section>
  )
}

function Summary({ data, go, hours }: { data: Overview; go: Props['go']; hours?: number }) {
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
      <section className="panel evidence">
        <h2>最近运行</h2>
        {data.items.map((run) => <button key={run.trace_id} className="run-line" type="button" onClick={() => go({
          view: 'overview', id: run.correlation_id, trace: run.trace_id, day: utcDay(run.end_time), hours,
        })}>
          <time>{when(run.end_time)}</time><strong>{run.entry_id} · {run.protocol}</strong>
          <code>{run.correlation_id ?? run.trace_id}</code>
          <span>{run.outcome && traceOutcomeNames[run.outcome]} · {ms(run.duration_ms)}</span>
        </button>)}
      </section>
    </div>
  )
}

function Waterfall({ spans, go, location, logs, content }: Props & { spans: Timeline }) {
  const root = spans.find((s) => !s.parent_span_id)
  if (!root) return <Alert showIcon type="warning" title="根运行尚未写入，请稍后刷新" />
  const scale = Math.max(root.duration_ms ?? 0, 1)
  const id = root.correlation_id
  return (
    <section className="panel evidence" aria-label="调用时间轴">
      <div className="log-heading">
        <h2>{root.entry_id} · 调用时间轴</h2>
        {root.outcome && <Tag color={root.outcome === 'success' ? 'success' : 'error'}>{traceOutcomeNames[root.outcome]}</Tag>}
        {root.error_code && <code>{root.error_code}</code>}
        {logs && id && <Button onClick={() => go({ view: 'logs', id, day: location.day || utcDay(root.start_time) })}>查请求日志</Button>}
        {content && id && <Button onClick={() => go({ view: 'content', id })}>查内容追踪</Button>}
      </div>
      <div className="trace-ids">
        <span>请求 ID <Typography.Text copyable>{id}</Typography.Text></span>
        <span>追踪 ID <Typography.Text copyable>{root.trace_id}</Typography.Text></span>
      </div>
      <p className="muted">{when(root.start_time)} · {root.protocol} · 构建 {root.revision ?? '—'} · 配置 {root.config_revision ?? '—'}</p>
      <p>模型调用 {root.model_calls ?? '—'} 轮 · 工具执行 {root.tool_calls ?? '—'} 次 · 超限拒绝 {root.tool_limit_rejections ?? '—'} 次</p>
      <p>横轴从运行开始计时。条形重叠表示时间区间重叠，并行耗时不能相加。</p>
      {spans.map((s) => {
        const offset = s.offset_ms
        const start = Math.min(100, Math.max(0, offset ?? 0) * 100 / scale)
        return <div key={s.span_id} className="timing">
          <div className="log-heading">
            <strong>{s.parent_span_id ? stageName(s) : '整次运行'}</strong>
            {s.component_id} {s.step_id} {s.error_code}
            {s.outcome && <span>{traceOutcomeNames[s.outcome]}</span>}
          </div>
          {offset == null || s.duration_ms == null ? <span className="muted">{s.duration_ms == null ? '未计时' : '开始位置未知'}</span>
            : <div className="track" aria-label={`开始偏移 ${offset} ms`}><i style={{
              left: start + '%', width: Math.min(100 - start, s.duration_ms * 100 / scale) + '%',
            }} /></div>}
          <span>{ms(s.duration_ms)}</span>
        </div>
      })}
      <details><summary>查看脱敏元数据</summary><pre>{JSON.stringify(spans, null, 2)}</pre></details>
    </section>
  )
}
