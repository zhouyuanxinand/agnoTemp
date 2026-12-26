// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { installLayoutMocks } from './dom'
import { traceUsageSchema } from '../src/api/traces'
import { App } from '../src/app/App'
import { pagePath, readPage } from '../src/app/routes'
import { formatDuration } from '../src/components/duration'

vi.mock('../src/features/agents', () => ({ agents: [] }))

const health = { status: 'ok', profile: 'dev', provider: 'local', auth_required: false }
const entry = {
  id: 'alpha', name: 'alpha', description: '探针', kind: 'agent', protocol: 'agui',
  json_path: '/api/alpha', stream_path: '/api/alpha/agui',
}
const traceId = 'a'.repeat(32)
const otherId = 'b'.repeat(32)
const summaries = '/api/v1/traces/summaries?'
const start = '2026-12-25T03:00:00.100Z'
const end = '2026-12-25T03:00:00.200Z'

function span(id: string, name: string, type: string, extra: Record<string, unknown> = {}) {
  return { id, name, type, duration: '10ms', start_time: start, end_time: end, status: 'OK', ...extra }
}

const tree = [span('root', 'alpha.arun', 'AGENT', {
  input: 'synthetic-input', output: '{"value":"ok"}',
  spans: [
    // 模型消息的正文是嵌在 JSON 里的 JSON 文本，与接口实际返回的格式一致。
    span('model', 'alpha.model', 'LLM', {
      input: '[{"role":"user","content":"synthetic-input"}]',
      output: '[{"role":"assistant","content":"{\\"value\\":\\"\\\\u7ed3\\\\u6784\\\\u5316\\\\u7ed3\\\\u679c\\"}"}]',
    }),
    span('tool', 'lookup', 'TOOL', { status: 'ERROR', error: 'synthetic-error', input: '{"value":"synthetic-arg"}' }),
  ],
})]
const summary = {
  trace_id: traceId, name: 'alpha.arun', status: 'OK', duration: '42ms',
  start_time: start, end_time: end, total_spans: 3, error_count: 1, input: 'synthetic-input', run_id: 'run-1',
}
const traceOutput = { id: '9007199254740993', flag: 'true', empty: 'null', value: 'ok' }
const usage = {
  trace_id: traceId, correlation_id: 'trace-01', run_id: 'run-1', entry_id: 'alpha', entry_kind: 'agent',
  input_tokens: 16, output_tokens: 8, model_calls: 2, metered_calls: 2, tool_calls: 1, tool_errors: 1, duration_ms: 42,
  tool_limit_rejections: 3,
}
const page = {
  data: [summary, { ...summary, trace_id: otherId, name: 'beta.arun', status: 'ERROR', error_count: 0 }],
  meta: { page: 1, limit: 10, total_pages: 1, total_count: 2 },
}

type Handler = (url: string, init: RequestInit | undefined) => Response | Promise<Response> | undefined
const request = vi.fn<(input: RequestInfo | URL, init?: RequestInit) => Promise<Response>>()
let handle: Handler = () => undefined
let catalog: Response | undefined
const urls = () => request.mock.calls.map(([input]) => String(input))

function serve(handler: Handler) {
  handle = handler
}

beforeEach(() => {
  catalog = undefined
  handle = () => undefined
  request.mockReset().mockImplementation((input, init) => {
    const url = new URL(String(input), 'http://localhost')
    if (url.pathname === '/api/health') return Promise.resolve(Response.json(health))
    if (url.pathname === '/api/v1/catalog') return Promise.resolve(catalog?.clone()
      ?? Response.json([entry], { headers: { 'X-Trace-Viewer': 'bearer' } }))
    if (url.pathname === '/traces' && !url.search) return Promise.resolve(Response.json([]))
    return Promise.resolve(handle(url.pathname + url.search, init) ?? Response.json({}, { status: 500 }))
  })
  vi.stubGlobal('fetch', async (input: string, init?: RequestInit) => {
    const response = await request(input, init)
    if (input === '/api/health' && location.pathname === '/console/playground') response.headers.set('X-Run-Debug', 'enabled')
    return response
  })
  installLayoutMocks()
})
afterEach(cleanup)

function tracing(options: { list?: number | 'invalid'; usage?: false | 401 | 503 | 'invalid' } = {}) {
  serve((url) => {
    if (url.startsWith(summaries)) {
      if (options.list === 404 || options.list === 503) return Response.json({}, { status: options.list })
      if (options.list === 'invalid') return Response.json({ data: [{ trace_id: 'private-broken' }], meta: {} })
      return Response.json(page)
    }
    if (url === '/traces/' + traceId) return Response.json({ ...summary, output: JSON.stringify(traceOutput), tree, session_id: 'thread-1' })
    if (url === '/traces/' + otherId) return Response.json({ ...summary, trace_id: otherId, name: 'beta.arun', status: 'ERROR', tree: [] })
    if (url === '/api/v1/traces/usage?trace_id=' + traceId) {
      if (options.usage === false) return Response.json({}, { status: 404, headers: { 'X-Error-Code': 'TRACE_NOT_FOUND' } })
      if (options.usage === 'invalid') return Response.json({ trace_id: 'private-broken' })
      if (options.usage) return Response.json({}, { status: options.usage })
      return Response.json({ ...usage, revision: 'c'.repeat(64), config_revision: 'cfg.2' })
    }
    if (url === '/api/v1/traces/lookup?correlation_id=trace-01') return Response.json(usage)
    if (url.startsWith('/api/v1/traces/lookup?')) {
      // 追踪已启用但没有这条记录：平台接口附带固定标识。
      return Response.json({}, { status: 404, headers: { 'X-Error-Code': 'TRACE_NOT_FOUND' } })
    }
    return Response.json({ detail: 'not found' }, { status: 404 })
  })
}

async function setup() {
  history.replaceState(null, '', '/console/playground')
  const user = userEvent.setup()
  render(<App />)
  await screen.findByText(/开发环境/)
  return user
}

async function openTraces(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByText('追踪查看'))
  const key = screen.queryByLabelText('追踪查看令牌')
  if (key) {
    fireEvent.change(key, { target: { value: 'viewer-key' } })
    await user.click(screen.getByRole('button', { name: '打开追踪' }))
  }
  return screen.getByRole('main', { name: '追踪查看' })
}

describe('追踪查看页', () => {
  it('首页默认隐藏运行调试，直接进入观测只查能力头，返回不泄露令牌', async () => {
    history.replaceState(null, '', '/')
    catalog = Response.json([entry], { headers: { 'X-Log-Viewer': 'bearer' } })
    serve(url => url.startsWith('/api/v1/traces/logs')
      ? Response.json({ items: [], date: '2026-12-25', next: null }) : undefined)
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: '日志与观测' }))
    expect(location.pathname).toBe('/console/logs')
    expect(screen.queryByText('运行调试')).toBeNull()
    expect(request.mock.calls.map(([url, init]) => [url, init?.method])).toEqual([
      ['/api/health', undefined], ['/api/v1/catalog', 'HEAD'],
    ])
    fireEvent.change(screen.getByLabelText('追踪查看令牌'), { target: { value: 'viewer-key' } })
    await user.click(screen.getByRole('button', { name: '打开追踪' }))
    await screen.findByText(/没有日志/)
    fireEvent.change(screen.getByLabelText('查询请求 ID'), { target: { value: 'viewer-key' } })
    await user.click(screen.getByRole('button', { name: '查询' }))
    expect(location.href).not.toContain('viewer-key')
    expect(urls().join(' ')).not.toContain('viewer-key')
    act(() => history.back())
    await screen.findByRole('heading', { name: 'Agent 服务已就绪' })
    act(() => history.forward())
    await screen.findByRole('region', { name: '原始日志' })
    expect(screen.queryByText('运行调试')).toBeNull()
    expect(urls().filter(url => url.includes('/catalog'))).toHaveLength(1)
  })

  it('直接打开同一请求的指定追踪，显示普通 API、轮次、Skill 和上报的零值', async () => {
    history.replaceState(null, '', '/console/traces/' + traceId + '?token=private')
    catalog = Response.json([], { headers: { 'X-Trace-Overview': 'bearer', 'X-Log-Viewer': 'bearer' } })
    const root = { ...usage, entry_kind: 'api', entry_id: 'POST /api/items/{id}', protocol: 'http',
      status: 200, model_calls: 1, duration_ms: 8393, end_time: end }
    serve(url => {
      if (url.startsWith('/api/v1/traces/overview')) return Response.json({
        items: [{ ...root, trace_id: otherId }, root], store: 'ready', has_more: false, runs: 2,
        totals: { success: 2, ttft_samples: 0 }, bucket_seconds: 60, buckets: [], stages: [], entries: [], errors: {},
      })
      if (url === '/api/v1/traces/timeline?trace_id=' + traceId) return Response.json([
        { ...root, name: 'http.request', parent_span_id: null, span_id: 'p', start_time: start, offset_ms: 0 },
        { name: 'model.finished', model_id: 'local', model_round: 1, trace_id: traceId, parent_span_id: 'p', span_id: 'm',
          input_tokens: 0, duration_ms: 1210, start_time: start, offset_ms: 0 },
        { name: 'tool.finished', tool_name: 'get_skill_instructions', skill_name: 'skill-a', trace_id: traceId,
          parent_span_id: 'p', span_id: 't', duration_ms: 3.86, start_time: start, offset_ms: 1300 },
      ])
    })
    const user = userEvent.setup()
    render(<App />)
    fireEvent.change(await screen.findByLabelText('追踪查看令牌'), { target: { value: 'viewer-key' } })
    await user.click(screen.getByRole('button', { name: '打开追踪' }))
    const timeline = within(await screen.findByRole('region', { name: '调用时间轴' }))
    expect(location.search).toBe('')
    expect(timeline.getByText('Skill · skill-a')).toBeTruthy()
    expect(timeline.getByText('3.86 ms')).toBeTruthy()
    expect(timeline.getAllByText('8.393 s')).toHaveLength(2)
    await user.click(timeline.getByText(/第 1 轮 模型 · local/))
    expect(timeline.getByText(/输入 0 \/ 输出 — Token/)).toBeTruthy()
    expect(screen.queryByText('查内容追踪')).toBeNull()
    expect(urls().some(url => url.includes('timeline?correlation_id') || url.startsWith('/traces'))).toBe(false)
    expect(document.querySelector('.run-line[aria-current]')?.textContent).toContain(usage.correlation_id)
  })

  it('日志按调用分组，只折叠成功探活，保留失败事件和原始行', async () => {
    history.replaceState(null, '', '/console/logs?date=2026-12-25')
    catalog = Response.json([], { headers: { 'X-Log-Viewer': 'bearer' } })
    const items = [200, 503, 503].map((status, i) => ({
      file: '2026-12-25-0.log',
      line: JSON.stringify({ timestamp: end, trace_id: i ? traceId : null, correlation_id: i ? 'failure' : 'health-ok',
        route: '/api/health', status, level: i ? 'ERROR' : 'INFO', event: i ? 'http.request.failed' : 'http.request.completed' }),
    }))
    serve(url => url === '/api/v1/traces/logs?date=2026-12-25' ? Response.json({ date: '2026-12-25', next: null, items }) : undefined)
    render(<App />)
    const user = userEvent.setup()
    fireEvent.change(await screen.findByLabelText('追踪查看令牌'), { target: { value: 'viewer-key' } })
    await user.click(screen.getByRole('button', { name: '打开追踪' }))
    await screen.findByRole('button', { name: 'failure' })
    expect(screen.getAllByText('HTTP 503')).toHaveLength(2)
    expect(screen.queryByText('HTTP 200')).toBeNull()
    await user.click(screen.getByRole('checkbox', { name: /显示成功/ }))
    expect(screen.getByText('HTTP 200')).toBeTruthy()
    expect(screen.getAllByText(/原始 JSON ·/)).toHaveLength(3)
  })

  it('跨 UTC 日期的调用从深链接查结束日日志，刷新仍按追踪区分复用的请求 ID', async () => {
    history.replaceState(null, '', '/console/traces/' + traceId)
    catalog = Response.json([], { headers: { 'X-Trace-Overview': 'bearer', 'X-Log-Viewer': 'bearer' } })
    const root = { ...usage, name: 'agent.run', span_id: 'p', parent_span_id: null,
      start_time: '2026-12-24T23:59:59.900Z', end_time: '2026-12-25T00:00:00.100Z', duration_ms: 200 }
    serve(url => {
      if (url.startsWith('/api/v1/traces/overview')) return Response.json({ store: 'missing' })
      if (url === '/api/v1/traces/timeline?trace_id=' + traceId) return Response.json([root])
      if (url.startsWith('/api/v1/traces/logs?date=2026-12-24')) return Response.json({
        date: '2026-12-24', next: null, items: [{ file: '2026-12-24-0.log', line: JSON.stringify({
          timestamp: root.start_time, level: 'INFO', event: 'run.finished', trace_id: otherId, correlation_id: usage.correlation_id,
        }) }],
      })
      if (url.startsWith('/api/v1/traces/logs?')) return Response.json({ date: '2026-12-25', next: null, items: [] })
    })
    const user = userEvent.setup()
    render(<App />)
    fireEvent.change(await screen.findByLabelText('追踪查看令牌'), { target: { value: 'viewer-key' } })
    await user.click(screen.getByRole('button', { name: '打开追踪' }))
    await user.click(await screen.findByRole('button', { name: '查请求日志' }))
    await screen.findByRole('region', { name: '原始日志' })
    expect(readPage(new URL(location.href))).toMatchObject({
      view: 'logs', day: '2026-12-25', trace: traceId, id: usage.correlation_id,
    })
    expect(urls()).toContain('/api/v1/traces/logs' + location.search)
    await user.click(screen.getByRole('button', { name: '查询' }))
    expect(location.search).toContain('trace_id=' + traceId)
    await user.click(await screen.findByRole('button', { name: '同一请求 ID 的全部日志' }))
    expect(location.search).not.toContain('trace_id=')
    expect(location.search).toContain('correlation_id=' + usage.correlation_id)
    act(() => history.back())
    await screen.findByText(/仅本次调用/)
    act(() => history.back())
    await user.click(await screen.findByRole('button', { name: '查开始日日志' }))
    expect(location.search).toContain('date=2026-12-24')
    await screen.findByText('返回的日志与查询条件不符')
    expect(screen.queryByRole('region', { name: '原始日志' })).toBeNull()
  })

  it('URL 只保留公开定位字段，耗时缺失、零值与长耗时可区分', () => {
    const parse = (path: string) => readPage(new URL(path, 'http://localhost'))
    expect(parse('/console/traces/bad')).toBe('missing')
    expect(parse('/app/example')).toBe('missing')
    expect(parse('/home/index.html')).toBe('playground')
    const logs = parse('/console/logs?date=2026-12-25&correlation_id=req-1&cursor=1-25&api_key=private')
    expect(logs).toEqual({ view: 'logs', id: 'req-1', day: '2026-12-25', cursor: '1-25' })
    if (typeof logs === 'object') expect(parse(pagePath(logs))).toEqual(logs)
    expect([null, 0, 3.86, 1000, '22763.9ms'].map(formatDuration)).toEqual(['—', '0 ms', '3.86 ms', '1 s', '22.764 s'])
  })

  it('只开元数据和日志时按需联查，时间轴保留未计时步骤，不请求原文', async () => {
    const row = { ...usage, outcome: 'success', protocol: 'json', end_time: end }
    const raw = JSON.stringify({ timestamp: end, event: 'run.finished', level: 'INFO',
      correlation_id: usage.correlation_id, trace_id: traceId, duration_ms: 42, entry_id: 'alpha', outcome: 'success' })
    catalog = Response.json([entry], { headers: { 'X-Trace-Overview': 'bearer', 'X-Log-Viewer': 'bearer' } })
    serve((url) => {
      if (url.startsWith('/api/v1/traces/overview')) return Response.json({
        items: [row], store: 'ready', has_more: false, runs: 1, totals: { success: 1, p50_ms: 42, p95_ms: 42 },
        bucket_seconds: 60, buckets: [{ start, runs: 1, success: 1 }], stages: [], errors: {}, entries: [],
      })
      if (url === '/api/v1/traces/timeline?trace_id=' + traceId) return Response.json([
        { ...row, name: 'agent.run', start_time: start, offset_ms: 0, span_id: 'p', parent_span_id: null },
        { trace_id: traceId, name: 'workflow.step.finished', step_name: 'prepare',
          start_time: start, span_id: 's', parent_span_id: 'p' },
      ])
      if (url === '/api/v1/traces/logs?date=2026-12-25&correlation_id=trace-01&trace_id=' + traceId) return Response.json({
        date: '2026-12-25', next: null, items: [{ file: '2026-12-25-0.log', line: raw }],
      })
    })
    const user = await setup()
    expect(urls().some((url) => url.includes('/traces'))).toBe(false)
    const view = await openTraces(user)
    await user.click(await within(view).findByRole('button', { name: /trace-01/ }))
    expect(await within(view).findByText('未计时')).toBeTruthy()
    expect(within(view).getByText(/模型调用 2 轮.*工具执行 1 次.*超限拒绝 3 次/)).toBeTruthy()
    await user.click(within(view).getByRole('button', { name: '查请求日志' }))
    await user.click(await within(view).findByText(/原始 JSON · 2026-12-25-0.log/))
    expect(within(view).getByText(raw).textContent).toBe(raw)
    const logs = within(view).getByRole('region', { name: '原始日志' })
    expect(within(logs).getByText('alpha')).toBeTruthy()
    expect(within(logs).getByText('成功')).toBeTruthy()
    await user.click(within(view).getByRole('button', { name: '查看时间轴' }))
    expect(await within(view).findByText('未计时')).toBeTruthy()
    expect(urls().some((url) => url.startsWith('/traces') || url.includes('viewer-key'))).toBe(false)
    for (const [url, init] of request.mock.calls) {
      if (!String(url).startsWith('/api/v1/traces/')) continue
      expect(init?.cache).toBe('no-store')
      expect(new Headers(init?.headers).get('authorization')).toBe('Bearer viewer-key')
    }
    await user.click(within(view).getByRole('button', { name: '锁定追踪' }))
    expect(screen.queryByText(raw)).toBeNull()
  })

  it('零入口仍可查看日志，查看令牌失效后清除记录', async () => {
    catalog = Response.json([], { headers: { 'X-Log-Viewer': 'bearer' } })
    serve((url) => {
      if (url.startsWith('/api/v1/traces/logs')) return Response.json({}, { status: 401 })
    })
    const user = await setup()
    expect(screen.getByText('尚未接入 Agent')).toBeTruthy()
    await openTraces(user)
    expect(await screen.findByText(/HTTP 401/)).toBeTruthy()
    expect(screen.queryByRole('region', { name: '原始日志' })).toBeNull()
    expect(urls().some((url) => url.includes('overview'))).toBe(false)
  })

  it('拒绝携带路径或超长文本的版本标签', () => {
    expect(traceUsageSchema.safeParse({ ...usage, revision: 'private/build' }).success).toBe(false)
    expect(traceUsageSchema.safeParse({ ...usage, config_revision: 'x'.repeat(65) }).success).toBe(false)
  })

  it('切换视图不打断运行调试，列表分页并带时间范围查询', async () => {
    tracing()
    const user = await setup()
    expect(urls().some((url) => url.startsWith('/traces'))).toBe(false)
    const view = await openTraces(user)
    expect(view.hidden).toBe(false)
    // 切换后运行调试区只是隐藏，仍然保留在页面中。
    const workbench = screen.getByRole('region', { name: '输入与运行', hidden: true })
    expect(workbench.closest('[hidden]')).not.toBeNull()
    const rows = await waitFor(() => screen.getAllByRole('row'))
    expect(rows.map((row) => row.textContent).join('|')).toContain('beta.arun')
    expect(rows[2]?.textContent).toContain('出错')
    expect(urls().some(url => url.startsWith('/traces'))).toBe(false)
    const query = urls().find((url) => url.startsWith(summaries))!
    const params = new URL(query, 'http://localhost').searchParams
    expect(params.get('page')).toBe('1')
    // 默认查看最近一天的追踪。
    const ago = Date.now() - Date.parse(params.get('start_time')!)
    expect(ago).toBeGreaterThan(0)
    expect(ago).toBeLessThan(864e5 + 60e3)
    // 分段控件的单选框不直接接收鼠标事件，点击它所在的标签。
    await user.click(within(view).getByRole('radio', { name: '出错' }).closest('label')!)
    await waitFor(() => {
      const last = urls().filter((url) => url.startsWith(summaries)).at(-1)!
      expect(new URL(last, 'http://localhost').searchParams.get('status')).toBe('ERROR')
    })
    // 只有一页时不能继续向后翻页。
    expect((within(view).getByRole('button', { name: '下一页' }) as HTMLButtonElement).disabled).toBe(true)
    expect(within(view).queryByText('服务未开放追踪查看')).toBeNull()
    // 视图切换位于顶栏，切换后运行调试区恢复显示，追踪页面保留但被隐藏。
    await user.click(screen.getByText('运行调试'))
    expect(document.querySelector<HTMLElement>('main.traces')?.hidden).toBe(true)
    expect(workbench.closest('[hidden]')).toBeNull()
  })

  it('选中追踪后显示用量、调用树和环节的输入输出', async () => {
    tracing()
    const user = await setup()
    const view = await openTraces(user)
    await user.click(await within(view).findByRole('button', { name: 'alpha.arun' }))
    const usageList = (await within(view).findByText('输入 Token')).closest('dl')!
    expect(usageList?.textContent).toContain('16')
    expect(usageList?.textContent).toContain('1 次，失败 1')
    expect(usageList?.textContent).toContain('工具超限拒绝3 次')
    expect(usageList?.textContent).toContain('2 / 2 轮有用量')
    const detail = within(view).getByRole('region', { name: '追踪详情' })
    expect(detail.textContent).toContain('trace-01')
    expect(detail.textContent).toContain('run-1')
    expect(detail.textContent).toContain('构建版本 ' + 'c'.repeat(64))
    expect(detail.textContent).toContain('配置版本 cfg.2')
    expect(within(detail).getByText('本次运行的输入与输出').closest('details')?.open).toBe(false)
    const structure = within(detail).getByText('lookup')
    await user.click(structure)
    const node = within(detail).getByRole('complementary', { name: '环节详情' })
    // JSON 文本按缩进显示，参数值保持原样。
    expect(node.textContent).toMatch(/"value":\s*"synthetic-arg"/)
    expect(node.textContent).toContain('synthetic-error')
    expect(within(node).getByRole('heading', { name: '错误' })).toBeTruthy()
    await user.click(within(detail).getByText('alpha.model'))
    const model = within(detail).getByRole('complementary', { name: '环节详情' })
    // 嵌套在模型消息里的 JSON 会展开，中文直接显示而不是转义码。
    expect(model.textContent).toContain('结构化结果')
    expect(model.textContent).not.toContain('\\u7ed3')
    expect(model.textContent).toContain('"role": "assistant"')
    await user.click(within(detail).getByText('本次运行的输入与输出'))
    expect(within(detail).getByText('synthetic-input')).toBeTruthy()
    expect(JSON.parse(within(detail).getByText(/900719925474099/).textContent!)).toStrictEqual(traceOutput)
    expect(detail.textContent).toContain('运行成功，1 个环节出错')
    // 用量读取失败时仍然展示调用过程。
    expect(within(detail).queryByText('这条追踪没有并入用量记录')).toBeNull()
  })

  it('刷新追踪时重新核对当前详情，记录已清理时移除旧正文', async () => {
    tracing()
    const user = await setup()
    const view = await openTraces(user)
    await user.click(await within(view).findByRole('button', { name: 'alpha.arun' }))
    await within(view).findByText('synthetic-input')
    serve(url => url.endsWith('/' + traceId)
      ? Response.json({}, { status: 404, headers: { 'X-Error-Code': 'TRACE_NOT_FOUND' } })
      : Response.json({ data: [], meta: { ...page.meta, total_pages: 0, total_count: 0 } }))
    await user.click(within(view).getByRole('button', { name: '刷新追踪' }))
    await within(view).findByText(/所选范围内没有追踪记录/)
    expect(view.textContent).not.toContain('synthetic-input')
    expect(await within(view).findByText(/记录已清理/)).toBeTruthy()
  })

  it('从运行诊断按请求 ID 打开追踪，令牌只出现在请求头', async () => {
    request.mockImplementationOnce(() => Promise.resolve(Response.json({ ...health, auth_required: true })))
    request.mockImplementationOnce(() => Promise.resolve(Response.json([entry], { headers: { 'X-Trace-Viewer': 'bearer' } })))
    serve((url, init) => {
      if (url === '/api/alpha/agui') {
        const { runId, threadId } = JSON.parse(String(init?.body))
        const events = [
          { type: 'RUN_STARTED', runId, threadId },
          { type: 'TEXT_MESSAGE_START', messageId: 'm' },
          { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm', delta: '{"value":"返回内容"}' },
          { type: 'TEXT_MESSAGE_END', messageId: 'm' },
          { type: 'RUN_FINISHED', runId, threadId },
        ]
        return new Response(events.map((event) => 'data: ' + JSON.stringify(event) + '\n\n').join(''), {
          headers: { 'Content-Type': 'text/event-stream', 'X-Correlation-ID': 'trace-01' },
        })
      }
      if (url.startsWith(summaries)) return Response.json(page)
      if (url === '/traces/' + traceId) return Response.json({ ...summary, tree })
      if (url === '/api/v1/traces/usage?trace_id=' + traceId) return Response.json(usage)
      if (url === '/api/v1/traces/lookup?correlation_id=trace-01') return Response.json(usage)
      return Response.json({}, { status: 404 })
    })
    const user = await setup()
    fireEvent.change(screen.getByLabelText('服务令牌'), { target: { value: 'private-token' } })
    await user.click(screen.getByRole('button', { name: /加载入口/ }))
    await screen.findByText('输入正文')
    fireEvent.change(screen.getByLabelText('输入正文'), { target: { value: 'synthetic-input' } })
    await user.click(screen.getByRole('button', { name: '运行 Agent' }))
    await screen.findByText('已完成')
    await user.click(screen.getByRole('button', { name: '运行诊断' }))
    await user.click(screen.getByRole('button', { name: '查看追踪' }))
    const input = await screen.findByLabelText('追踪查看令牌')
    expect(urls().some((url) => url.includes('/traces'))).toBe(false)
    fireEvent.change(input, { target: { value: 'viewer-key' } })
    await user.click(screen.getByRole('button', { name: '打开追踪' }))
    const view = await screen.findByRole('main', { name: '追踪查看' })
    await waitFor(() => expect(within(view).getByRole('region', { name: '追踪详情' }).textContent).toContain('alpha.arun'))
    expect(urls()).toContain('/api/v1/traces/lookup?correlation_id=trace-01')
    const traceCalls = request.mock.calls.filter(([input]) => String(input).includes('/traces'))
    expect(traceCalls.length).toBeGreaterThan(2)
    for (const [, init] of traceCalls) {
      expect(new Headers(init?.headers).get('Authorization')).toBe('Bearer viewer-key')
    }
    expect(urls().join(' ')).not.toContain('private-token')
    expect(urls().join(' ')).not.toContain('viewer-key')
    const run = request.mock.calls.find(([input]) => String(input).includes('/api/alpha/agui'))
    expect(new Headers(run?.[1]?.headers).get('Authorization')).toBe('Bearer private-token')
    await user.click(within(view).getByRole('button', { name: '锁定追踪' }))
    expect(screen.queryByRole('region', { name: '追踪详情' })).toBeNull()
    expect((screen.getByLabelText('追踪查看令牌') as HTMLInputElement).value).toBe('')
    // 运行诊断里不出现追踪中的输入输出。
    expect(screen.getByRole('region', { name: '本次运行诊断', hidden: true }).textContent).not.toContain('返回内容')
  })

  it('未启用、存储不可用和数据不符合约定时给出固定提示', async () => {
    request.mockImplementationOnce(async () => Response.json(health))
    request.mockImplementationOnce(async () => Response.json([entry]))
    tracing({ list: 404 })
    let user = await setup()
    let view = await openTraces(user)
    expect(await within(view).findByText('服务未开放追踪查看')).toBeTruthy()
    // 写明当前环境的环境文件，以及没有该文件时从哪个模板复制。
    expect(view.textContent).toContain('AGENT_TRACE_ENABLED=true')
    expect(view.textContent).toContain('AGENT_CONTENT_TRACE_ENABLED=true')
    expect(view.textContent).toContain('AGENT_TRACE_API_KEY')
    expect(view.textContent).toContain('保存输入和输出')
    expect(view.textContent).toContain('backend/app/config/dev.env')
    expect(view.textContent).toContain('dev.env.example')
    expect(urls().some((url) => url.includes('/traces'))).toBe(false)
    expect(within(view).queryByRole('searchbox')).toBeNull()
    cleanup()
    request.mockClear()
    tracing({ list: 503 })
    user = await setup()
    view = await openTraces(user)
    expect(await within(view).findByText('追踪存储未启用或暂时不可用')).toBeTruthy()
    cleanup()
    request.mockClear()
    tracing({ list: 'invalid' })
    user = await setup()
    view = await openTraces(user)
    expect(await within(view).findByText(/追踪数据不符合约定/)).toBeTruthy()
    expect(view.textContent).not.toContain('private-broken')
  })

  it.each([503, 'invalid'] as const)('用量查询失败 %s 时提示原因并保留调用树', async (status) => {
    tracing({ usage: status })
    const user = await setup()
    const view = await openTraces(user)
    await user.click(await within(view).findByRole('button', { name: 'alpha.arun' }))
    const detail = within(view).getByRole('region', { name: '追踪详情' })
    expect(await within(detail).findByText('用量查询失败')).toBeTruthy()
    expect(detail.textContent).toContain(status === 503 ? '存储未启用或暂时不可用' : '数据不符合约定')
    expect(detail.textContent).toContain('本次运行的输入与输出')
    expect(detail.textContent).not.toContain('private-broken')
    expect(detail.textContent).not.toContain('没有并入用量记录')
  })

  it('用量返回 401 时清除追踪并且不锁定业务页面', async () => {
    tracing({ usage: 401 })
    const user = await setup()
    const view = await openTraces(user)
    await user.click(await within(view).findByRole('button', { name: 'alpha.arun' }))
    expect(await screen.findByLabelText('追踪查看令牌')).toBeTruthy()
    expect(screen.getByText(/HTTP 401/)).toBeTruthy()
    expect(screen.queryByRole('region', { name: '追踪详情' })).toBeNull()
    await user.click(screen.getByText('运行调试'))
    expect(screen.getByRole('button', { name: '运行 Agent' })).toBeTruthy()
  })

  it('按请求 ID 查找，找不到时不改动当前选择', async () => {
    tracing({ usage: false })
    const user = await setup()
    const view = await openTraces(user)
    const search = within(view).getByRole('searchbox', { name: '按请求 ID 查找追踪' })
    await user.type(search, 'viewer-key{Enter}')
    expect(urls().some((url) => url.includes('viewer-key'))).toBe(false)
    await user.clear(search)
    await user.type(search, 'missing-01')
    await user.click(within(view).getByRole('button', { name: /查\s*找/ }))
    expect(urls()).toContain('/api/v1/traces/lookup?correlation_id=missing-01')
    await waitFor(() => expect(screen.getByText(/没有找到该请求的追踪/)).toBeTruthy())
    expect(within(view).queryByRole('region', { name: '追踪详情' })?.textContent).toContain('选择一条追踪')
    await user.clear(search)
    await user.type(search, 'trace-01')
    await user.keyboard('{Enter}')
    await waitFor(() => expect(within(view).getByRole('region', { name: '追踪详情' }).textContent).toContain('alpha.arun'))
    expect(within(view).getByText(/这条追踪没有并入用量记录/)).toBeTruthy()
  })

  it('旧查询迟到时保留后一次查找或列表点击的选择', async () => {
    tracing()
    const respond = handle
    let release: () => void
    let signal: AbortSignal | undefined
    serve((url, init) => {
      if (!url.endsWith('correlation_id=slow')) return respond(url, init)
      signal = init?.signal ?? undefined
      return new Promise(resolve => { release = () => resolve(Response.json({ ...usage, trace_id: otherId })) })
    })
    const user = await setup()
    const view = await openTraces(user)
    const search = within(view).getByRole('searchbox')
    const detail = within(view).getByRole('region', { name: '追踪详情' })
    for (const action of ['search', 'select']) {
      await user.clear(search)
      await user.type(search, 'slow{Enter}')
      expect(signal?.aborted).toBe(false)
      if (action === 'search') {
        await user.clear(search)
        await user.type(search, 'trace-01{Enter}')
      } else {
        await user.click(within(view).getByRole('button', { name: 'alpha.arun' }))
      }
      await within(detail).findByRole('heading', { name: 'alpha.arun' })
      await act(async () => { release() })
      expect(signal?.aborted).toBe(true)
      expect(detail.textContent).toContain('alpha.arun')
      expect(urls()).not.toContain('/traces/' + otherId)
    }
  })

  it('已声明查看能力但查询路由未开放时，按请求 ID 查找只由横幅说明原因', async () => {
    tracing({ list: 404 })
    const user = await setup()
    const view = await openTraces(user)
    expect(await within(view).findByText('服务未开放追踪查看')).toBeTruthy()
    const search = within(view).getByRole('searchbox', { name: '按请求 ID 查找追踪' })
    await user.type(search, 'trace-01')
    await user.click(within(view).getByRole('button', { name: /查\s*找/ }))
    await waitFor(() => expect(urls()).toContain('/api/v1/traces/lookup?correlation_id=trace-01'))
    // 等查找请求处理完毕，同一原因不应再出现第二条提示。
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)) })
    expect(screen.queryByText(/没有找到该请求的追踪/)).toBeNull()
    expect(within(view).getByText('服务未开放追踪查看')).toBeTruthy()
  })

  it('列表已提示存储不可用时，查找失败不再重复弹出', async () => {
    tracing({ list: 503 })
    const user = await setup()
    const view = await openTraces(user)
    expect(await within(view).findByText('追踪存储未启用或暂时不可用')).toBeTruthy()
    const search = within(view).getByRole('searchbox', { name: '按请求 ID 查找追踪' })
    await user.type(search, 'trace-01')
    await user.click(within(view).getByRole('button', { name: /查\s*找/ }))
    await waitFor(() => expect(urls()).toContain('/api/v1/traces/lookup?correlation_id=trace-01'))
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 20)) })
    expect(screen.queryByText('追踪存储暂时不可用')).toBeNull()
  })

  it('调用过程正常但运行失败时，详情标明运行结果和失败类别', async () => {
    const failed = {
      ...usage, outcome: 'error', error_code: 'OUTPUT_VALIDATION_FAILED', error_type: 'ValidationError',
      metered_calls: undefined, tool_limit_rejections: undefined,
    }
    const failedTree = [span('root', 'alpha.arun', 'AGENT', {
      status: 'OK', input: 'synthetic-input', output: '{"value":0}',
      spans: [span('result', 'run.failed', 'UNKNOWN', { status: 'ERROR', error: '输出校验未通过（OUTPUT_VALIDATION_FAILED）' })],
    })]
    serve((url) => {
      if (url.startsWith(summaries)) return Response.json(page)
      if (url === '/traces/' + traceId) {
        return Response.json({ ...summary, status: 'ERROR', tree: failedTree })
      }
      if (url === '/api/v1/traces/usage?trace_id=' + traceId) return Response.json(failed)
      return Response.json({ detail: 'not found' }, { status: 404 })
    })
    const user = await setup()
    const view = await openTraces(user)
    await user.click(await within(view).findByRole('button', { name: 'alpha.arun' }))
    const detail = within(view).getByRole('region', { name: '追踪详情' })
    expect(await within(detail).findByText(/运行结果：出错/)).toBeTruthy()
    const outcome = within(detail).getByRole('status')
    expect(outcome.textContent).toBe('运行结果：出错 · OUTPUT_VALIDATION_FAILED（ValidationError）')
    expect(detail.textContent).not.toContain('构建版本')
    expect(detail.textContent).not.toContain('配置版本')
    expect(detail.textContent).toContain('— / 2 轮有用量')
    expect(detail.textContent).toContain('工具超限拒绝—')
    expect((within(detail).getByText('总耗时').closest('div') as HTMLElement).textContent).toContain('42 ms')
    // 平台追加的结果环节按名称标注，不显示内部类型。
    expect(within(detail).getByText('结果')).toBeTruthy()
    expect(within(detail).queryByText('环节')).toBeNull()
  })
})
