import { afterEach, describe, expect, it, vi } from 'vitest'
import { healthSchema, requestBody, parseFields, readCapabilities } from '../src/api/protocol'
import { runAgent } from '../src/api/client'
import { probe } from './probe'

describe('前后端约定', () => {
  it('识别已支持的模型提供方，拒绝未知值', () => {
    const health = { status: 'ok', profile: 'dev', auth_required: false }
    for (const provider of ['local', 'azure', 'openai']) {
      expect(healthSchema.parse({ ...health, provider }).provider).toBe(provider)
    }
    expect(healthSchema.safeParse({ ...health, provider: 'unknown' }).success).toBe(false)
  })

  it('生成不同的 JSON 和 AG-UI 请求', () => {
    expect(requestBody('json', '中文输入', '001')).toEqual({ text: '中文输入' })
    expect(requestBody('stream', '中文输入', '001')).toEqual({
      threadId: 'thread-001', runId: '001',
      messages: [{ id: 'm-001', role: 'user', content: '中文输入' }],
      state: {}, tools: [], context: [], forwardedProps: {},
    })
  })

  it('按声明的输出契约解析，拒绝无效字段', () => {
    const feature = probe('probe')
    expect(JSON.parse(feature.decode({ value: 'ok' }).json)).toEqual({ value: 'ok' })
    for (const raw of [null, {}, { value: ' ' }, { value: 1 }, { value: 'ok', extra: 1 }]) {
      expect(() => feature.decode(raw)).toThrow(/响应字段不符合约定/)
    }
  })
})

it('附加参数保留字符串编号和安全数值，拒绝会被舍入或变成 null 的数字', () => {
  expect(parseFields('{"values":["9007199254740993",9007199254740991,-9007199254740991,1.25]}'))
    .toEqual({ values: ['9007199254740993', Number.MAX_SAFE_INTEGER, Number.MIN_SAFE_INTEGER, 1.25] })
  for (const raw of ['9007199254740993', '-9007199254740993', '1e400']) {
    expect(() => parseFields('{"rows":[{"id":' + raw + '}]}')).toThrow(/字符串/)
  }
})

it('Workflow 两种调用都发送校验字段，AG-UI 只发送正文', () => {
  const fields = parseFields('{"choice": "first"}')
  for (const mode of ['stream', 'json'] as const) {
    expect(requestBody(mode, '内容', '001', 'events', fields)).toEqual({ text: '内容', choice: 'first' })
  }
  expect(requestBody('stream', '内容', '001', 'agui', fields)).not.toHaveProperty('choice')
  for (const invalid of ['null', '[]', '1', '{"text":"覆盖"}', '{"__proto__":{}}', '{']) {
    expect(() => parseFields(invalid)).toThrow()
  }
})

describe('入口能力与等待时限', () => {
  afterEach(() => {
    vi.useRealTimers()
    vi.unstubAllGlobals()
  })

  it('只接受约定的控制能力、心跳、步骤标识和运行时限', () => {
    const parse = (limit: string) => readCapabilities(new Headers({
      'X-Run-Control': 'cancel-v1', 'X-Stream-Features': 'step-id, other, keepalive',
      'X-Run-Timeout-Seconds': limit, 'X-Trace-Viewer': 'bearer',
    }))
    expect(parse('0.5')).toEqual({ canCancel: true, keepalive: true, stepIds: true, traceViewer: true, timeoutSeconds: 0.5 })
    expect(parse('off').timeoutSeconds).toBeNull()
    for (const bad of ['0', '111', '-1', 'NaN', '1e500', '30 private']) {
      expect(parse(bad).timeoutSeconds).toBeUndefined()
    }
    expect(readCapabilities(new Headers({ 'X-Stream-Features': 'no-keepalive, no-step-id', 'X-Trace-Viewer': 'other' })))
      .toEqual({ canCancel: false, keepalive: false, stepIds: false, traceViewer: false })
  })

  const options = {
    mode: 'stream', protocol: 'events', fields: {}, endpoints: { json: '/api/p', stream: '/api/p/events' },
    text: 'private-input', token: '', onRequest: () => {}, onEvent: () => {},
    capabilities: { canCancel: false, keepalive: true, stepIds: false, traceViewer: false },
  } as const

  it.each(['stream', 'json'] as const)('%s 不显示已损失精度的编号，原样保留字符串编号', async (mode) => {
    const run = (value: string) => {
      const payload = '{"rows":[{"id":' + value + '}]}'
      const frames = [
        { type: 'RUN_STARTED', runId: 'one' },
        { type: 'TEXT_MESSAGE_CONTENT', delta: payload },
        { type: 'RUN_FINISHED', runId: 'one' },
      ]
      vi.stubGlobal('fetch', async () => mode === 'json'
        ? new Response(payload, { headers: { 'Content-Type': 'application/json' } })
        : new Response(frames.map((e) => 'data: ' + JSON.stringify(e) + '\n\n').join(''),
          { headers: { 'Content-Type': 'text/event-stream' } }))
      return runAgent({ ...options, mode, signal: new AbortController().signal })
    }
    await expect(run('9007199254740993')).rejects.toMatchObject({ code: 'OUTPUT_INVALID' })
    await expect(run('"9007199254740993"')).resolves.toEqual({ rows: [{ id: '9007199254740993' }] })
  })

  it('没有取消能力时也保留服务端的运行 ID，拒绝将令牌或随意的响应头放入诊断', async () => {
    const id = 'a'.repeat(32)
    for (const value of [id, 'b'.repeat(32), 'private-text']) {
      const onRequest = vi.fn()
      vi.stubGlobal('fetch', async () => Response.json({}, { headers: { 'X-Run-ID': value, 'X-Gateway-ID': value } }))
      await runAgent({ ...options, mode: 'json', token: 'b'.repeat(32), onRequest, signal: new AbortController().signal })
      const visible = value === id ? id : undefined
      expect(onRequest).toHaveBeenLastCalledWith(expect.any(String), 200, visible, visible)
    }
  })

  it.each(['missing-thread', 'other-thread', 'other-run', 'unframed', 'missing-end-thread'])(
    '没有取消能力时也拒绝错误的 AG-UI 响应 %s', async (problem) => {
      vi.stubGlobal('fetch', async (_: string, init: RequestInit) => {
        const body = JSON.parse(String(init.body))
        const runId = problem === 'other-run' ? 'other' : body.runId
        const threadId = problem === 'missing-thread' ? undefined
          : problem === 'other-thread' ? 'other' : body.threadId
        const frames = [
          { type: 'RUN_STARTED', runId, threadId },
          ...problem === 'unframed' ? [{ type: 'TEXT_MESSAGE_CONTENT', delta: '{}' }] : [
            { type: 'TEXT_MESSAGE_START', messageId: 'm' },
            { type: 'TEXT_MESSAGE_CONTENT', messageId: 'm', delta: '{}' },
            { type: 'TEXT_MESSAGE_END', messageId: 'm' },
          ],
          { type: 'RUN_FINISHED', runId, threadId: problem === 'missing-end-thread' ? undefined : threadId },
        ]
        return new Response(frames.map((e) => 'data: ' + JSON.stringify(e) + '\n\n').join(''),
          { headers: { 'Content-Type': 'text/event-stream' } })
      })
      await expect(runAgent({ ...options, protocol: 'agui', signal: new AbortController().signal }))
        .rejects.toMatchObject({ code: 'OUTPUT_INVALID' })
    },
  )

  it('步骤流只接收所有步骤完成后的一次最终正文', async () => {
    const first = { type: 'STEP_STARTED', stepName: 'one' }
    const last = { type: 'STEP_FINISHED', stepName: 'one' }
    const text = { type: 'TEXT_MESSAGE_CONTENT', delta: '{}' }
    for (const events of [
      [first, text, last], [text, first, last], [first, last, text, { ...text, delta: ' ' }],
      [first, last, { type: 'TEXT_MESSAGE_START', messageId: 'm' },
        { ...text, messageId: 'm' }, { type: 'TEXT_MESSAGE_END', messageId: 'm' }],
    ]) {
      const frames = [{ type: 'RUN_STARTED', runId: 'one' }, ...events, { type: 'RUN_FINISHED', runId: 'one' }]
      vi.stubGlobal('fetch', async () => new Response(
        frames.map((e) => 'data: ' + JSON.stringify(e) + '\n\n').join(''),
        { headers: { 'Content-Type': 'text/event-stream' } },
      ))
      await expect(runAgent({ ...options, signal: new AbortController().signal }))
        .rejects.toMatchObject({ code: 'OUTPUT_INVALID' })
    }
  })

  it.each(['stream', 'json'] as const)('等待 %s 响应受时限保护，超时不自动重发', async (mode) => {
    vi.useFakeTimers()
    const pending = vi.fn((_path: string, init: RequestInit) => new Promise<Response>((_, reject) => {
      init.signal!.addEventListener('abort', () => reject(new Error('private-detail')))
    }))
    vi.stubGlobal('fetch', pending)
    const result = runAgent({ ...options, mode, signal: new AbortController().signal,
      capabilities: { ...options.capabilities, timeoutSeconds: 5 } })
    const check = expect(result).rejects.toMatchObject({ code: 'TRANSPORT_TIMEOUT' })
    await vi.advanceTimersByTimeAsync(14_999)
    expect(pending.mock.calls[0]?.[1].signal?.aborted).toBe(false)
    await vi.advanceTimersByTimeAsync(1)
    expect(pending.mock.calls[0]?.[1].signal?.aborted).toBe(true)
    await check
    expect(pending).toHaveBeenCalledTimes(1)
    expect(vi.getTimerCount()).toBe(0)
  })

  it.each([
    { timeoutSeconds: null, remaining: 45_000 },
    { timeoutSeconds: 50, remaining: 20_000 },
  ])('心跳刷新空闲等待但不延长总时限 $timeoutSeconds，静默中断不视作取消', async ({
    timeoutSeconds, remaining,
  }) => {
    vi.useFakeTimers()
    const connection = new AbortController()
    let send!: () => void
    vi.stubGlobal('fetch', async (_path: string, init: RequestInit) => new Response(new ReadableStream({
      start(controller) {
        init.signal!.addEventListener('abort', () => controller.error(new Error('private-error')))
        send = () => controller.enqueue(new TextEncoder().encode(': ping\n\n'))
      },
    }), { headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } }))
    const result = runAgent({ ...options, signal: connection.signal,
      capabilities: { ...options.capabilities, timeoutSeconds } })
    const check = expect(result).rejects.toMatchObject({ code: 'TRANSPORT_TIMEOUT' })
    await vi.advanceTimersByTimeAsync(40_000)
    send()
    await vi.advanceTimersByTimeAsync(remaining - 1)
    expect(vi.getTimerCount()).toBe(1)
    await vi.advanceTimersByTimeAsync(1)
    expect(vi.getTimerCount()).toBe(0)
    await check
    expect(connection.signal.aborted).toBe(false)
  })

  it.each([['stream', 'text/event-stream-extra'], ['json', 'text/plain']] as const)(
    '拒绝错误的 %s 响应类型并释放连接', async (mode, contentType) => {
      const cancel = vi.fn()
      vi.stubGlobal('fetch', async () => new Response(new ReadableStream({
        start(controller) { controller.enqueue(new TextEncoder().encode('private-data\n\n')) },
        cancel,
      }), { headers: { 'Content-Type': contentType } }))
      const result = runAgent({ ...options, mode, signal: new AbortController().signal })
      await expect(result).rejects.toMatchObject({ code: 'OUTPUT_INVALID' })
      expect(cancel).toHaveBeenCalledOnce()
    },
  )
})
