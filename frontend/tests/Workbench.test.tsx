// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { installLayoutMocks, previewText } from './dom'
import { expectCustomPreview } from './previewCases'
import { App } from '../src/app/App'
import { agents } from '../src/features/agents'
import { probe } from './probe'

vi.mock('../src/features/agents', () => ({ agents: [] }))

const payload = { value: '返回内容' }
const health = { status: 'ok', profile: 'dev', provider: 'local', auth_required: false }

function agui(init: RequestInit | undefined, options: { long?: boolean; failure?: boolean } = {}) {
  const { runId, threadId } = JSON.parse(String(init?.body))
  const messageId = 'result'
  const text = JSON.stringify(payload)
  const deltas = options.failure ? ['private-partial'] : options.long ? ['', ...text] : [text]
  const events = [
    { type: 'RUN_STARTED', runId, threadId },
    ...Array.from({ length: options.long ? 75 : 0 }, () => ({ type: 'CUSTOM', value: 'private-event' })),
    { type: 'TEXT_MESSAGE_START', messageId },
    ...deltas.map((delta) => ({ type: 'TEXT_MESSAGE_CONTENT', messageId, delta })),
    { type: 'TEXT_MESSAGE_END', messageId },
    options.failure ? { type: 'RUN_ERROR', message: 'secret' } : { type: 'RUN_FINISHED', runId, threadId },
  ]
  return new Response(events.map((event) => 'data: ' + JSON.stringify(event) + '\n\n').join(''), {
    headers: { 'Content-Type': 'text/event-stream', 'X-Correlation-ID': 'it-test-123' },
  })
}

const request = vi.fn<typeof fetch>()
const catalogRequest = vi.fn<typeof fetch>()
const flow = {
  id: 'pipe', name: '流程', description: '工作流探针', kind: 'workflow', protocol: 'events',
  json_path: '/api/pipe', stream_path: '/api/pipe/events',
}

beforeEach(() => {
  history.replaceState(null, '', '/console/playground')
  agents.splice(0, agents.length, probe('alpha'), probe('beta'))
  request.mockReset()
  catalogRequest.mockReset().mockImplementation(async () => Response.json(agents.map((item) => ({
    id: item.id, name: item.name, description: item.description,
    kind: 'agent', protocol: 'agui', json_path: item.endpoints.json, stream_path: item.endpoints.stream,
  }))))
  vi.stubGlobal('fetch', async (input: string, init?: RequestInit) => {
    if (input === '/api/v1/catalog') return catalogRequest(input, init)
    const response = await request(input, init)
    if (input === '/api/health') response.headers.set('X-Run-Debug', 'enabled')
    return response
  })
  installLayoutMocks()
})
afterEach(cleanup)

async function setup() {
  const user = userEvent.setup()
  render(<App />)
  await screen.findByText(/开发环境/)
  return user
}

async function openDiagnostics(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: '运行诊断' }))
  return screen.getByRole('region', { name: '本次运行诊断' })
}

async function controlledRequest() {
  catalogRequest.mockResolvedValueOnce(Response.json([{
    id: 'alpha', name: 'alpha', description: '探针', kind: 'agent', protocol: 'agui',
    json_path: '/api/alpha', stream_path: '/api/alpha/agui',
  }], { headers: { 'X-Run-Control': 'cancel-v1' } }))
  let finish!: (value: Response) => void
  request.mockResolvedValueOnce(Response.json(health)).mockReturnValueOnce(
    new Promise<Response>((resolve) => { finish = resolve }),
  )
  const user = await setup()
  await user.click(screen.getByRole('button', { name: '运行 Agent' }))
  const init = request.mock.calls[1]?.[1]
  const headers = new Headers(init?.headers)
  const body = JSON.parse(String(init?.body))
  const runId = headers.get('X-Run-ID')!
  const key = headers.get('X-Run-Key')!
  const id = headers.get('X-Correlation-ID')
  expect(new Set([id, runId, body.threadId]).size).toBe(3)
  expect(body.runId).toBe(runId)
  expect(key).toMatch(/^[a-f0-9]{64}$/)
  expect(String(init?.body)).not.toContain(key)
  function respond(last: object) {
    const stream = [
      { type: 'RUN_STARTED', runId, threadId: body.threadId },
      { type: 'TEXT_MESSAGE_START', messageId: 'm' },
      { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm', delta: JSON.stringify(payload) },
      { type: 'TEXT_MESSAGE_END', messageId: 'm' },
      { threadId: body.threadId, ...last },
    ].map((event) => 'data: ' + JSON.stringify(event) + '\n\n').join('')
    finish(new Response(stream, {
      headers: { 'Content-Type': 'text/event-stream', 'X-Run-ID': runId },
    }))
  }
  return { user, runId, threadId: body.threadId, key, id, respond, finish, signal: init?.signal }
}

describe('Agent 调试台', () => {
  it('运行中切到观测再返回，保持原请求、草稿、终态且不重发', async () => {
    const { user, runId, respond, signal, key } = await controlledRequest()
    const input = screen.getByRole('textbox') as HTMLTextAreaElement
    const draft = input.value
    await user.click(screen.getByText('追踪查看'))
    expect(location.pathname).toBe('/console/traces')
    expect(signal?.aborted).toBe(false)
    expect(location.href).not.toContain(key)
    respond({ type: 'RUN_FINISHED', runId })
    await user.click(screen.getByText('运行调试'))
    await screen.findByText('已完成')
    expect(screen.getByRole('textbox')).toHaveProperty('value', draft)
    expect(request.mock.calls.map(([url]) => url)).toEqual(['/api/health', '/api/alpha/agui'])
    expect(catalogRequest).toHaveBeenCalledTimes(1)
  })

  it('按入口声明解释能力，步骤可区分，复制的诊断只含本次运行元数据', async () => {
    catalogRequest.mockResolvedValueOnce(Response.json([flow], { headers: {
      'X-Stream-Features': 'keepalive, step-id, private-extension', 'X-Run-Timeout-Seconds': '90',
    } }))
    const stream = [
      { type: 'RUN_STARTED', runId: 'flow' },
      { type: 'STEP_STARTED', stepName: 'Prepare', stepId: 's1' },
      { type: 'STEP_FINISHED', stepName: 'Prepare', stepId: 's1' },
      { type: 'TEXT_MESSAGE_CONTENT', delta: '{"value":"private-result"}' },
      { type: 'RUN_FINISHED', runId: 'flow' },
    ].map((event) => 'data: ' + JSON.stringify(event) + '\n\n').join('')
    request.mockResolvedValueOnce(Response.json(health)).mockResolvedValueOnce(
      new Response(': ping\n\n' + stream, { headers: {
        'Content-Type': 'text/event-stream', 'X-Correlation-ID': 'flow-123',
      } }),
    )
    const user = await setup()
    fireEvent.change(screen.getByLabelText('输入正文'), { target: { value: 'private-input' } })
    await user.click(screen.getByRole('button', { name: '请求示例' }))
    const dialog = within(await screen.findByRole('dialog'))
    expect(dialog.getByText('入口能力')).toBeTruthy()
    expect(dialog.getByText(/90 秒/)).toBeTruthy()
    expect(dialog.getByText(/stepId/)).toBeTruthy()
    expect(dialog.getByText(/仅停止接收/)).toBeTruthy()
    expect(screen.getByRole('dialog').textContent).not.toContain('private')
    await user.keyboard('{Escape}')
    await user.click(screen.getByRole('button', { name: /运行 Workflow/ }))
    await screen.findByText('已完成')
    await user.click(screen.getByRole('tab', { name: '事件流' }))
    expect(screen.getAllByText(/s1 · Prepare/)).toHaveLength(2)
    const details = await openDiagnostics(user)
    expect(details.textContent).toContain('响应头耗时')
    expect(details.textContent).toContain('首个事件')
    expect(details.textContent).toContain('心跳次数1')
    expect(details.textContent).not.toContain('private')
    await user.click(within(details).getByRole('button', { name: '复制诊断' }))
    const copied = await navigator.clipboard.readText()
    expect(copied).not.toMatch(/private|Prepare|stepName|token|key|delta/i)
    expect(JSON.parse(copied)).toMatchObject({
      correlationId: 'flow-123', protocol: 'events', status: 'completed', heartbeats: 1, chunks: 1,
    })
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('取消用独立请求，202 后继续等终态，凭证和不完整输出不能进入页面', async () => {
    vi.stubGlobal('crypto', { getRandomValues: crypto.getRandomValues.bind(crypto) })
    const { user, runId, key, id, respond, signal } = await controlledRequest()
    expect(runId).toMatch(/^[a-f0-9]{32}$/)
    request.mockResolvedValueOnce(new Response(null, { status: 202 }))
    const cancel = screen.getByRole('button', { name: '取消运行' })
    await user.click(cancel)
    await user.click(cancel)
    expect(request).toHaveBeenCalledTimes(3)
    const [url, options] = request.mock.calls[2]!
    expect(url).toBe('/agents/alpha/runs/' + runId + '/cancel')
    expect(options?.method).toBe('POST')
    expect(new Headers(options?.headers).get('X-Run-Key')).toBe(key)
    expect(new Headers(options?.headers).get('X-Correlation-ID')).not.toBe(id)
    expect(signal?.aborted).toBe(false)
    expect(screen.getByText(/等待服务端确认/)).toBeTruthy()
    respond({ type: 'RUN_ERROR', code: 'RUN_CANCELLED', message: 'private-error' })
    await screen.findByText('服务端已取消本次运行')
    const info = await openDiagnostics(user)
    expect(info.textContent).toContain(runId)
    expect(info.textContent).toContain('RUN_CANCELLED')
    expect(info.textContent).not.toContain('http.request.rejected')
    expect(document.body.textContent).not.toContain(key)
    expect(document.body.textContent).not.toMatch(/已完成|返回内容|private-error/)
    await user.click(within(info).getByRole('button', { name: '复制诊断' }))
    const copied = await navigator.clipboard.readText()
    expect(JSON.parse(copied)).toMatchObject({ runId, status: 'cancelled', code: 'RUN_CANCELLED' })
    expect(copied).not.toContain(key)
    expect(copied).not.toMatch(/private-error|初始内容|返回内容|delta/)
  })

  it('响应运行 ID 不匹配时释放流，拒绝把其他运行的结果显示为成功', async () => {
    const { user, finish, key } = await controlledRequest()
    const cancel = vi.fn()
    finish(new Response(new ReadableStream({ cancel }), {
      headers: { 'Content-Type': 'text/event-stream', 'X-Run-ID': 'other', 'X-Correlation-ID': key },
    }))
    await screen.findByText('响应运行 ID 不匹配')
    expect(cancel).toHaveBeenCalledOnce()
    const info = await openDiagnostics(user)
    expect(info.textContent).toContain('OUTPUT_INVALID')
    expect(document.body.textContent).not.toContain(key)
    expect(screen.queryByText('已完成')).toBeNull()
  })

  it.each(['事件流线程 ID 不匹配', '消息分片不匹配'])('响应头正确也拒绝错误的 AG-UI 帧 · %s', async (error) => {
    const { user, runId, threadId, finish } = await controlledRequest()
    const frames = [
      { type: 'RUN_STARTED', runId, threadId: error.includes('线程') ? undefined : threadId },
      { type: 'TEXT_MESSAGE_CONTENT', delta: JSON.stringify(payload) },
      { type: 'RUN_FINISHED', runId, threadId },
    ]
    finish(new Response(frames.map((frame) => 'data: ' + JSON.stringify(frame) + '\n\n').join(''), {
      headers: { 'Content-Type': 'text/event-stream', 'X-Run-ID': runId },
    }))
    await screen.findByText(error)
    expect((await openDiagnostics(user)).textContent).toContain('OUTPUT_INVALID')
    expect(document.body.textContent).not.toMatch(/返回内容|已完成/)
  })

  it('取消请求和运行完成并发时，已校验结果优先于迟到的控制响应', async () => {
    const { user, runId, respond } = await controlledRequest()
    let reject!: (response: Response) => void
    request.mockReturnValueOnce(new Promise((resolve) => { reject = resolve }))
    await user.click(screen.getByRole('button', { name: '取消运行' }))
    respond({ type: 'RUN_FINISHED', runId })
    await screen.findByText('返回内容')
    reject(new Response('private-error', { status: 404 }))
    await openDiagnostics(user)
    expect(screen.getByText('已完成')).toBeTruthy()
    expect(document.body.textContent).not.toMatch(/取消请求未确认|private-error/)
  })

  it('取消失败仍保留原连接，可单独停止接收，不能声称后端已取消', async () => {
    const { user, respond, signal } = await controlledRequest()
    request.mockResolvedValueOnce(new Response('private-error', { status: 404 }))
    await user.click(screen.getByRole('button', { name: '取消运行' }))
    await screen.findByText(/取消请求未确认/)
    expect(signal?.aborted).toBe(false)
    await user.click(screen.getByText('停止接收'))
    expect(signal?.aborted).toBe(true)
    respond({ type: 'RUN_ERROR', code: 'RUN_CANCELLED' })
    await screen.findByText(/已停止接收响应/)
    expect(document.body.textContent).not.toMatch(/已取消|private-error/)
  })

  it('HTTP JSON 切换到 AG-UI 提醒附加参数未发送，切回后保留草稿', async () => {
    request.mockResolvedValueOnce(Response.json(health)).mockImplementationOnce(async (_, init) => agui(init))
    const user = await setup()
    await user.click(screen.getByText('HTTP JSON'))
    fireEvent.change(screen.getByLabelText('JSON 字段'), { target: { value: '{"choice":"first"}' } })
    await user.click(screen.getByText('AG-UI 流式'))
    expect(screen.getByText(/AG-UI 仅发送正文/)).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '运行 Agent' }))
    await screen.findByText('已完成')
    expect(request.mock.calls[1]?.[1]?.body).not.toContain('choice')
    await user.click(screen.getByText('HTTP JSON'))
    expect(screen.getByLabelText('JSON 字段')).toHaveProperty('value', '{"choice":"first"}')
  })

  it('扩展请求示例指向当前接口的字段定义，不复制正文或参数草稿', async () => {
    request.mockResolvedValueOnce(Response.json(health))
    const user = await setup()
    await user.click(screen.getByText('HTTP JSON'))
    fireEvent.change(screen.getByLabelText('alpha 输入'), { target: { value: 'private-body' } })
    fireEvent.change(screen.getByLabelText('JSON 字段'), { target: { value: '{"extra":"private-field"}' } })
    await user.click(screen.getByRole('button', { name: '请求示例' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('必填')
    expect(dialog.textContent).toContain('POST /api/alpha')
    expect(within(dialog).getByRole('link', { name: /OpenAPI/ }).getAttribute('href')).toBe('/docs')
    expect(dialog.textContent).not.toContain('private')
  })

  it('生产环境的示例指引开发者核对必填字段，不链接已关闭的文档', async () => {
    request.mockResolvedValueOnce(Response.json({ ...health, profile: 'prod' }))
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByText('HTTP JSON'))
    await user.click(screen.getByRole('button', { name: '请求示例' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog.textContent).toContain('必填')
    expect(within(dialog).queryByRole('link')).toBeNull()
  })

  it('JSON 超时与消息正文分离，诊断保留公开错误码', async () => {
    request.mockResolvedValueOnce(Response.json(health))
      .mockResolvedValueOnce(new Response('private-body', { status: 504, headers: { 'X-Error-Code': 'RUN_TIMEOUT' } }))
    const user = await setup()
    await user.click(screen.getByText('HTTP JSON'))
    await user.click(screen.getByRole('button', { name: '运行 Agent' }))
    await screen.findByText(/执行超时/)
    const info = await openDiagnostics(user)
    expect(info.textContent).toContain('RUN_TIMEOUT')
    expect(info.textContent).toContain('HTTP 504')
    expect(document.body.textContent).not.toContain('private-body')
  })

  it('网关 504 未给出执行终态时保留未知结果，不重发请求', async () => {
    const gatewayId = 'c'.repeat(32)
    request.mockResolvedValueOnce(Response.json(health))
      .mockResolvedValueOnce(new Response('private-body', { status: 504, headers: { 'X-Gateway-ID': gatewayId } }))
    const user = await setup()
    await user.click(screen.getByText('HTTP JSON'))
    await user.click(screen.getByRole('button', { name: '运行 Agent' }))
    const info = await openDiagnostics(user)
    expect(info.textContent).toContain('TRANSPORT_TIMEOUT')
    expect(info.textContent).toContain('结果未确认')
    expect(info.textContent).toContain('HTTP 504')
    expect(info.textContent).toContain('网关日志')
    expect(info.textContent).toContain(gatewayId)
    await user.click(within(info).getByRole('button', { name: '复制诊断' }))
    const copied = JSON.parse(await navigator.clipboard.readText())
    expect(copied.gatewayId).toBe(gatewayId)
    expect(copied.correlationId).toBe(new Headers(request.mock.calls[1]?.[1]?.headers).get('X-Correlation-ID'))
    expect(document.body.textContent).not.toMatch(/执行超时|private-body|RUN_TIMEOUT/)
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('运行中与等待取消时禁止刷新入口，结束后保留本次诊断并恢复刷新', async () => {
    const { user, runId, respond, signal } = await controlledRequest()
    const refresh = screen.getByRole('button', { name: '刷新入口' })
    expect(refresh).toHaveProperty('disabled', true)
    await user.click(refresh)
    expect(signal?.aborted).toBe(false)
    expect(catalogRequest).toHaveBeenCalledTimes(1)
    expect(screen.getByLabelText('alpha 输入')).toHaveProperty('value', '初始内容')
    request.mockResolvedValueOnce(new Response(null, { status: 202 }))
    await user.click(screen.getByRole('button', { name: '取消运行' }))
    expect(refresh).toHaveProperty('disabled', true)
    respond({ type: 'RUN_ERROR', code: 'RUN_CANCELLED' })
    await screen.findByText('服务端已取消本次运行')
    expect(refresh).toHaveProperty('disabled', false)
    expect((await openDiagnostics(user)).textContent).toContain(runId)
  })

  it('同名入口显示各自 ID，选择后只调用对应入口', async () => {
    agents.length = 0
    const entries = ['first', 'second'].map((id) => ({
      ...flow, id, name: '同名', json_path: '/api/' + id, stream_path: '/api/' + id + '/events',
    }))
    catalogRequest.mockResolvedValueOnce(Response.json(entries))
    request.mockResolvedValueOnce(Response.json(health)).mockResolvedValueOnce(Response.json(payload))
    const user = await setup()
    const selector = within(screen.getByRole('radiogroup', { name: '选择入口' }))
    expect(selector.getByTitle('first').textContent).toContain('同名 · first')
    const second = selector.getByTitle('second')
    expect(second.textContent).toContain('同名 · second')
    await user.click(second)
    await user.click(screen.getByText('HTTP JSON'))
    fireEvent.change(screen.getByLabelText('输入正文'), { target: { value: '内容' } })
    await user.click(screen.getByRole('button', { name: '运行 Workflow' }))
    await screen.findByText('已完成')
    expect(request.mock.calls.map(([url]) => url)).toEqual(['/api/health', '/api/second'])
  })

  it('将兼容接口标识为 OpenAI 兼容', async () => {
    request.mockResolvedValueOnce(Response.json({ ...health, provider: 'openai' }))
    await setup()
    expect(screen.getByText('开发环境 · OpenAI 兼容')).toBeTruthy()
    expect(request).toHaveBeenCalledTimes(1)
  })

  it('空项目检查服务状态和入口清单并提示接入，不发起运行请求', async () => {
    agents.length = 0
    request.mockResolvedValueOnce(Response.json(health))
    await setup()
    expect(screen.getByRole('heading', { name: '尚未接入 Agent' })).toBeTruthy()
    expect(screen.queryByText('运行诊断')).toBeNull()
    expect(screen.queryByRole('button', { name: /运行 Agent/ })).toBeNull()
    expect(screen.queryByRole('textbox')).toBeNull()
    expect(catalogRequest.mock.calls.map(([url]) => url)).toEqual(['/api/v1/catalog'])
    expect(request.mock.calls.map(([url]) => url)).toEqual(['/api/health'])
  })

  it('按本次请求诊断 JSON 运行，使用服务端关联 ID 和实际环境联查，不额外发请求', async () => {
    request.mockResolvedValueOnce(Response.json({ ...health, profile: 'test' }))
      .mockResolvedValueOnce(Response.json(payload, { headers: { 'X-Correlation-ID': 'req_42.abc-01' } }))
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByText('HTTP JSON'))
    await user.click(screen.getByRole('button', { name: /运行 Agent/ }))
    await screen.findByText('已完成')
    const panel = await openDiagnostics(user)
    const info = within(panel)
    expect(info.getByText('req_42.abc-01')).toBeTruthy()
    expect(info.getByText('HTTP 200')).toBeTruthy()
    expect(info.getByText('JSON')).toBeTruthy()
    expect(info.getByText('校验通过')).toBeTruthy()
    expect(info.queryByText('首段内容')).toBeNull()
    expect(panel.textContent).toContain(
      'uv run --locked python -m app.core.trace_report --profile test --correlation-id=req_42.abc-01',
    )
    expect(panel.textContent).not.toMatch(/初始内容|返回内容/)
    expect(request).toHaveBeenCalledTimes(2)
    expect(catalogRequest).toHaveBeenCalledTimes(1)
    await user.click(screen.getByText('AG-UI 流式'))
    expect(screen.queryByText('运行诊断')).toBeNull()
    expect(document.body.textContent).not.toContain('req_42.abc-01')
  })

  it('从 AG-UI 展示结构化输出，可查看 JSON、请求 ID 和事件序列', async () => {
    request.mockResolvedValueOnce(Response.json(health)).mockImplementationOnce(async (_, init) => agui(init))
    const user = await setup()
    await user.click(screen.getByRole('button', { name: /运行 Agent/ }))
    await screen.findByText('返回内容')
    expect(screen.getByText('已完成')).toBeTruthy()
    expect(screen.getByText(/ID it-test-/)).toBeTruthy()
    expect(request.mock.calls[1]?.[0]).toBe('/api/alpha/agui')
    await user.click(screen.getByRole('tab', { name: 'JSON' }))
    expect(screen.getByText(/"value"/).textContent).toContain('返回内容')
    await user.click(screen.getByRole('tab', { name: '事件流' }))
    expect(screen.getByText('RUN_FINISHED')).toBeTruthy()
  })

  it('内网 HTTP 缺少 randomUUID 时，两种调用都生成独立的请求 ID', async () => {
    vi.stubGlobal('crypto', { getRandomValues: crypto.getRandomValues.bind(crypto) })
    request.mockResolvedValueOnce(Response.json(health)).mockImplementationOnce(async (_, init) => agui(init))
      .mockResolvedValueOnce(Response.json(payload))
    const user = await setup()
    const button = screen.getByRole('button', { name: /运行 Agent/ })
    await user.click(button)
    await screen.findByText('已完成')
    const stream = request.mock.calls[1]?.[1]
    const id = new Headers(stream?.headers).get('X-Correlation-ID')
    expect(id).toMatch(/^[a-zA-Z0-9._-]{1,64}$/)
    const body = JSON.parse(String(stream?.body))
    expect(body).toMatchObject({
      runId: expect.stringMatching(/^[a-f0-9]{32}$/),
      threadId: expect.stringMatching(/^[a-f0-9]{32}$/),
    })
    expect(new Set([id, body.runId, body.threadId]).size).toBe(3)
    expect(new Headers(stream?.headers).has('X-Run-Key')).toBe(false)
    expect((await openDiagnostics(user)).textContent).toContain(body.runId)
    await user.click(screen.getByText('HTTP JSON'))
    await user.click(button)
    await screen.findByText('已完成')
    const next = new Headers(request.mock.calls[2]?.[1]?.headers).get('X-Correlation-ID')
    expect(next).toMatch(/^[a-zA-Z0-9._-]{1,64}$/)
    expect(next).not.toBe(id)
  })

  it('浏览器无法生成请求 ID 时提示更换浏览器或使用 HTTPS，且不发送正文', async () => {
    vi.stubGlobal('crypto', undefined)
    request.mockResolvedValueOnce(Response.json(health))
    const user = await setup()
    await user.click(screen.getByRole('button', { name: /运行 Agent/ }))
    await screen.findByText(/无法生成请求 ID.*HTTPS/)
    expect(request.mock.calls.map(([url]) => url)).toEqual(['/api/health'])
  })

  it('分开保存两个草稿，beta支持快捷键和 JSON 模式', async () => {
    request.mockResolvedValueOnce(Response.json(health)).mockResolvedValueOnce(
      Response.json({ value: '返回内容乙' }),
    )
    const user = await setup()
    const source = screen.getByLabelText('alpha 输入')
    fireEvent.change(source, { target: { value: '第一段输入' } })
    await user.click(screen.getByText('beta'))
    await user.click(screen.getByText('HTTP JSON'))
    const notes = screen.getByLabelText('beta 输入')
    fireEvent.change(notes, { target: { value: '第二段输入' } })
    fireEvent.keyDown(notes, { key: 'Enter', ctrlKey: true })
    await screen.findByText('返回内容乙')
    expect(request.mock.calls[1]?.[0]).toBe('/api/beta')
    expect(JSON.parse(String(request.mock.calls[1]?.[1]?.body))).toEqual({ text: '第二段输入' })
    await user.click(screen.getByText('alpha'))
    expect((screen.getByLabelText('alpha 输入') as HTMLTextAreaElement).value).toBe('第一段输入')
    expect(screen.queryByText('返回内容乙')).toBeNull()
  })

  it('ID 与对象原型属性同名时仍能读写独立草稿', async () => {
    request.mockResolvedValueOnce(Response.json(health))
    // 隔离额外业务包，真实项目也可能已经注册 constructor。
    const others = agents.splice(1, agents.length - 1, probe('constructor'))
    try {
      const user = await setup()
      await user.click(screen.getByText('constructor'))
      expect(screen.getByDisplayValue('初始内容')).toBeTruthy()
      fireEvent.change(screen.getByLabelText('constructor 输入'), { target: { value: '独立草稿' } })
      await user.click(screen.getByText('alpha'))
      expect(screen.queryByDisplayValue('独立草稿')).toBeNull()
      await user.click(screen.getByText('constructor'))
      expect(screen.getByDisplayValue('独立草稿')).toBeTruthy()
    } finally {
      agents.splice(1, 1, ...others)
    }
  })

  it('只在请求头携带服务令牌，401 不展示上游错误正文', async () => {
    request.mockResolvedValueOnce(Response.json({ ...health, auth_required: true }))
      .mockResolvedValueOnce(new Response('provider-secret', {
        status: 401, headers: { 'X-Correlation-ID': 'rejected-401' },
      }))
    const user = await setup()
    const button = screen.getByRole('button', { name: /加载入口/ }) as HTMLButtonElement
    expect(button.disabled).toBe(true)
    expect(catalogRequest).not.toHaveBeenCalled()
    fireEvent.change(screen.getByLabelText('服务令牌'), { target: { value: 'test-token' } })
    await user.click(button)
    expect(new Headers(catalogRequest.mock.calls[0]?.[1]?.headers).get('Authorization')).toBe('Bearer test-token')
    await user.click(await screen.findByRole('button', { name: /运行 Agent/ }))
    await screen.findByText(/访问令牌无效/)
    expect(screen.getByText(/HTTP 401.*rejected-401/)).toBeTruthy()
    expect(document.body.textContent).not.toContain('test-token')
    expect(screen.getByLabelText('服务令牌')).toHaveProperty('value', '')
    const options = request.mock.calls[1]?.[1]
    expect(new Headers(options?.headers).get('Authorization')).toBe('Bearer test-token')
    expect(String(options?.body)).not.toContain('test-token')
    expect(document.body.textContent).not.toContain('provider-secret')
    expect(screen.queryByText('API 文档')).toBeNull()
  })

  it('请求被拒绝时丢弃非法响应 ID，用发送时的 ID 查 HTTP 日志', async () => {
    request.mockResolvedValueOnce(Response.json(health)).mockResolvedValueOnce(
      new Response('private-request', {
        status: 422, headers: { 'X-Correlation-ID': 'bad; echo private-meta' },
      }),
    )
    const user = await setup()
    await user.click(screen.getByRole('button', { name: /运行 Agent/ }))
    await screen.findByText(/输入不符合接口要求/)
    const panel = await openDiagnostics(user)
    const sent = new Headers(request.mock.calls[1]?.[1]?.headers).get('X-Correlation-ID')
    expect(panel.textContent).toContain(sent)
    expect(panel.textContent).toContain('HTTP 422')
    expect(panel.textContent).toContain('http.request.rejected')
    expect(document.body.textContent).not.toMatch(/private-request|private-meta|trace_report|run\.finished/)
  })

  it('HTTP 500 优先提示检查请求失败日志，避免假定已进入执行器', async () => {
    request.mockResolvedValueOnce(Response.json(health)).mockResolvedValueOnce(
      new Response('private-reason', {
        status: 500, headers: { 'X-Correlation-ID': 'req-before-run' },
      }),
    )
    const user = await setup()
    await user.click(screen.getByRole('button', { name: /运行 Agent/ }))
    await screen.findByText(/请求失败，HTTP 500/)
    const panel = await openDiagnostics(user)
    expect(panel.textContent).toContain('req-before-run')
    expect(panel.textContent).toContain('http.request.failed')
    expect(panel.textContent).toContain('run.started')
    expect(document.body.textContent).not.toContain('private-reason')
    expect(request).toHaveBeenCalledTimes(2)
  })

  it('清单鉴权失败时丢弃被错误回显为关联 ID 的令牌', async () => {
    request.mockResolvedValueOnce(Response.json({ ...health, auth_required: true }))
    catalogRequest.mockResolvedValueOnce(new Response('private-reason', {
      status: 401, headers: { 'X-Correlation-ID': 'private-token' },
    }))
    const user = await setup()
    fireEvent.change(screen.getByLabelText('服务令牌'), { target: { value: 'private-token' } })
    await user.click(screen.getByRole('button', { name: /加载入口/ }))
    await screen.findByText(/HTTP 401/)
    expect(document.body.textContent).not.toMatch(/private-token|private-reason/)
    expect(screen.getByLabelText('服务令牌')).toHaveProperty('value', '')
  })

  it('默认载入和重新填入示例时，计数和两种请求都使用文本框的换行', async () => {
    const example = '\u3000甲\r\n乙\r丙 '
    agents[0] = { ...probe('alpha'), example }
    request.mockResolvedValueOnce(Response.json(health))
      .mockImplementationOnce(async (_, init) => agui(init))
      .mockResolvedValueOnce(Response.json(payload))
    const user = await setup()
    const input = screen.getByLabelText('alpha 输入')
    const run = screen.getByRole('button', { name: '运行 Agent' })
    expect(input).toHaveProperty('value', '\u3000甲\n乙\n丙 ')
    expect(screen.getByText('5 / 6000')).toBeTruthy()
    await user.click(run)
    await screen.findByText('已完成')
    expect(JSON.parse(String(request.mock.calls[1]?.[1]?.body)).messages[0].content).toBe('甲\n乙\n丙')
    await user.click(screen.getByText('HTTP JSON'))
    fireEvent.change(input, { target: { value: '用户草稿' } })
    await user.click(screen.getByRole('button', { name: '填入示例' }))
    expect(input).toHaveProperty('value', '\u3000甲\n乙\n丙 ')
    expect(screen.getByText('5 / 6000')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: '运行 Agent' }))
    await screen.findByText('已完成')
    expect(JSON.parse(String(request.mock.calls[2]?.[1]?.body))).toEqual({ text: '甲\n乙\n丙' })
    await user.click(screen.getByRole('button', { name: '请求示例' }))
    const dialog = await screen.findByRole('dialog')
    expect(JSON.parse(dialog.querySelector('pre')?.textContent ?? '')).toEqual({ text: '甲\n乙\n丙' })
  })

  it('含 CRLF 的 6000 码点示例与手动输入同样可运行', async () => {
    const example = '甲'.repeat(5998) + '\r\n乙'
    agents[0] = { ...probe('alpha'), example }
    request.mockResolvedValueOnce(Response.json(health))
    await setup()
    const input = screen.getByLabelText('alpha 输入')
    const submit = screen.getByRole('button', { name: '运行 Agent' })
    expect(screen.getByText('6000 / 6000')).toBeTruthy()
    expect(submit).toHaveProperty('disabled', false)
    fireEvent.change(input, { target: { value: '' } })
    fireEvent.change(input, { target: { value: example } })
    expect(screen.getByText('6000 / 6000')).toBeTruthy()
    expect(submit).toHaveProperty('disabled', false)
  })

  it('定制预览保留行内节点的顺序、连续空格和完整的禁显行', () => {
    const { container } = render(<section>
      <div>结果：<strong>甲</strong></div>
      <p>得分 <span>99</span> 分</p>
      <span>A  </span><span>B</span><br /><span>已完成</span>
      <span hidden>不展示</span>
    </section>)
    const text = previewText(container)
    expectCustomPreview(text, {
      expected: {}, visible: ['结果：甲', '得分 99 分', 'A  B', '已完成'],
      absent: ['甲', 'A B', '不展示'],
    }, '行内节点')
    expect(() => expectCustomPreview(text, {
      expected: {}, visible: ['已完成'], absent: ['结果：甲'],
    }, '禁显行')).toThrow(/禁显行/)
  })

  it('按去掉两端空白后的 Unicode 字符计数，提交时保留正文和原始草稿', async () => {
    request.mockResolvedValueOnce(Response.json(health)).mockResolvedValueOnce(Response.json(payload))
    const user = await setup()
    await user.click(screen.getByText('HTTP JSON'))
    const source = screen.getByLabelText('alpha 输入') as HTMLTextAreaElement
    const button = screen.getByRole('button', { name: /运行 Agent/ }) as HTMLButtonElement
    const body = '🚀\n' + '工'.repeat(5998)
    const draft = '\u3000\t' + body + '\n\u0085'
    fireEvent.change(source, { target: { value: draft } })
    expect(screen.getByText('6000 / 6000')).toBeTruthy()
    expect(button.disabled).toBe(false)
    await user.click(button)
    await screen.findByText('已完成')
    expect(JSON.parse(String(request.mock.calls[1]?.[1]?.body))).toEqual({ text: body })
    expect(source.value).toBe(draft)
    fireEvent.change(source, { target: { value: body + '多\n' } })
    expect(screen.getByText('6001 / 6000')).toBeTruthy()
    expect(button.disabled).toBe(true)
  })

  it('空内容和超长内容不提交，停止后忽略迟到的响应', async () => {
    let finish!: (value: Response) => void
    request.mockResolvedValueOnce(Response.json(health)).mockReturnValueOnce(
      new Promise<Response>((resolve) => { finish = resolve }),
    )
    const user = await setup()
    const source = screen.getByLabelText('alpha 输入')
    const button = screen.getByRole('button', { name: /运行 Agent/ }) as HTMLButtonElement
    for (const value of ['   ', '工'.repeat(6001)]) {
      fireEvent.change(source, { target: { value } })
      expect(button.disabled).toBe(true)
    }
    await user.click(screen.getByText('填入示例'))
    await user.click(button)
    await user.click(screen.getByRole('button', { name: /停止运行/ }))
    expect(request.mock.calls[1]?.[1]?.signal?.aborted).toBe(true)
    finish(agui(request.mock.calls[1]?.[1]))
    await waitFor(() => expect(screen.getByText(/已停止接收响应/)).toBeTruthy())
    expect(screen.queryByText('返回内容')).toBeNull()
    const info = within(await openDiagnostics(user))
    expect(info.getByText('已停止接收')).toBeTruthy()
    expect(info.getByText('未收到响应头')).toBeTruthy()
    expect(info.getByText(/^\d+ ms$/)).toBeTruthy()
    expect(info.queryByText(/it-test-123|trace_report/)).toBeNull()
  })

  it('服务离线时可重新连接，错误格式不能显示为成功', async () => {
    request.mockRejectedValueOnce(new TypeError('offline'))
      .mockResolvedValueOnce(Response.json(health))
      .mockResolvedValueOnce(Response.json({ unexpected: true }))
    const user = userEvent.setup()
    render(<App />)
    await user.click(await screen.findByRole('button', { name: /重新连接/ }))
    await screen.findByText(/开发环境/)
    await user.click(screen.getByText('HTTP JSON'))
    await user.click(screen.getByRole('button', { name: /运行 Agent/ }))
    await screen.findByText(/响应字段不符合约定/)
    expect(screen.queryByText('已完成')).toBeNull()
  })
  it('没有前端组件时也能运行 Workflow，显示步骤并发送自定义字段', async () => {
    const events = [
      { type: 'RUN_STARTED', runId: 'flow' },
      { type: 'STEP_STARTED', stepName: '准备' },
      { type: 'STEP_FINISHED', stepName: '准备' },
      { type: 'TEXT_MESSAGE_CONTENT', delta: JSON.stringify(payload) },
      { type: 'RUN_FINISHED', runId: 'flow' },
    ]
    catalogRequest.mockResolvedValueOnce(Response.json([flow]))
    request.mockResolvedValueOnce(Response.json(health)).mockResolvedValueOnce(
      new Response(events.map((e) => 'data: ' + JSON.stringify(e) + '\n\n').join(''), {
        headers: { 'Content-Type': 'text/event-stream' },
      }),
    )
    const user = await setup()
    expect(screen.getByText('步骤流 SSE')).toBeTruthy()
    fireEvent.change(screen.getByLabelText('输入正文'), { target: { value: '流程输入' } })
    await user.click(screen.getByText('附加参数'))
    const fields = screen.getByLabelText('JSON 字段')
    fireEvent.change(fields, { target: { value: '{"text":"替换"}' } })
    const button = screen.getByRole('button', { name: /运行 Workflow/ })
    expect(button).toHaveProperty('disabled', true)
    fireEvent.change(fields, { target: { value: '{"choice":"first"}' } })
    await user.click(button)
    await screen.findByText('已完成')
    expect(request.mock.calls[1]?.[0]).toBe('/api/pipe/events')
    expect(JSON.parse(String(request.mock.calls[1]?.[1]?.body))).toEqual({
      text: '流程输入', choice: 'first',
    })
    expect(screen.getByText(/返回内容/)).toBeTruthy()
    await user.click(screen.getByRole('tab', { name: '事件流' }))
    expect(screen.getAllByText('准备')).toHaveLength(2)
  })

  it('刷新入口后按最新清单显示，拒绝无效服务目录', async () => {
    catalogRequest.mockResolvedValueOnce(Response.json([]))
      .mockResolvedValueOnce(Response.json([{ ...flow, stream_path: '//elsewhere' }]))
    request.mockImplementation(async () => Response.json(health))
    const user = await setup()
    await user.click(screen.getByRole('button', { name: /刷新入口/ }))
    await screen.findByText(/入口清单/)
    expect(screen.queryByRole('button', { name: /运行/ })).toBeNull()
    await user.click(screen.getByRole('button', { name: /重新连接/ }))
    expect(await screen.findByLabelText('alpha 输入')).toBeTruthy()
  })

  it('合并连续文本分片并限制事件列表，长流仍校验完整结果、保留终止事件', async () => {
    request.mockResolvedValueOnce(Response.json(health))
      .mockImplementationOnce(async (_, init) => agui(init, { long: true }))
    const user = await setup()
    await user.click(screen.getByRole('button', { name: /运行 Agent/ }))
    await screen.findByText('返回内容')
    await user.click(screen.getByRole('tab', { name: '事件流' }))
    expect(screen.getByText('TEXT_MESSAGE_CONTENT')).toBeTruthy()
    expect(screen.getByText('RUN_FINISHED')).toBeTruthy()
    expect(screen.getAllByRole('listitem')).toHaveLength(64)
    expect(screen.getByText(/最近 64 组/)).toBeTruthy()
    expect(screen.getByRole('list', { name: '运行事件' }).textContent).toMatch(/\+\d+ ms/)
    expect(document.body.textContent).not.toMatch(/返回内容|private-event/)
    const info = await openDiagnostics(user)
    expect(info.textContent).toContain('文本分片16')
  })

  it('连接中断时不把底层异常原文展示到页面', async () => {
    request.mockResolvedValueOnce(Response.json(health)).mockRejectedValueOnce(new Error('private-error'))
    const user = await setup()
    await user.click(screen.getByRole('button', { name: /运行 Agent/ }))
    await screen.findByRole('alert')
    expect(document.body.textContent).not.toContain('private-error')
    expect(screen.queryByText('已完成')).toBeNull()
  })

  it('失败的流式输出不能留在预览、JSON 和事件日志里', async () => {
    request.mockResolvedValueOnce(Response.json(health))
      .mockImplementationOnce(async (_, init) => agui(init, { failure: true }))
    const user = await setup()
    await user.click(screen.getByRole('button', { name: /运行 Agent/ }))
    await screen.findByText(/运行失败/)
    for (const name of ['结果预览', 'JSON', '事件流']) {
      await user.click(screen.getByRole('tab', { name }))
      expect(document.body.textContent).not.toContain('private-partial')
    }
    expect(screen.getByRole('button', { name: '复制 JSON' })).toHaveProperty('disabled', true)
    expect(screen.getByText('RUN_ERROR')).toBeTruthy()
    const info = within(await openDiagnostics(user))
    expect(info.getByText('HTTP 200')).toBeTruthy()
    expect(info.getByText('失败')).toBeTruthy()
    expect(info.getByText('AG-UI')).toBeTruthy()
    expect(info.getByText('首段内容')).toBeTruthy()
    expect(document.body.textContent).not.toMatch(/private-partial|secret/)
  })
})
