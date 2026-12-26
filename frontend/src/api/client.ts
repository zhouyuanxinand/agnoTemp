import { healthSchema, parsePayload, readCapabilities, requestBody, RunError, runFailure } from './protocol'
import type { Endpoints, Fields, Health, Mode, Protocol, RunCapabilities, StreamEvent } from './protocol'
import { readEventStream } from './stream'

export async function getHealth(signal: AbortSignal): Promise<Health> {
  const response = await fetch('/api/health', { signal, cache: 'no-store' })
  if (!response.ok) throw new Error('健康检查未通过')
  return { ...healthSchema.parse(await response.json()),
    workbenchEnabled: response.headers.get('X-Run-Debug') === 'enabled' }
}

export class Unauthorized extends Error {
  constructor(id?: string) {
    super('访问令牌无效，请重新输入（HTTP 401' + (id ? '，请求 ID ' + id : '') + '）')
  }
}

// 只允许各类标识的公开格式进入诊断或复制命令。
const idFormats = {
  'X-Correlation-ID': /^[a-zA-Z0-9._-]{1,64}$/,
  'X-Run-ID': /^(?:[a-f0-9]{32}|[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12})$/i,
  'X-Gateway-ID': /^[a-f0-9]{32}$/,
}

function responseId(response: Response, name: keyof typeof idFormats, token: string, key?: string) {
  const value = response.headers.get(name)
  return value && value !== token && value !== key && idFormats[name].test(value) ? value : undefined
}

export async function getCatalog(signal: AbortSignal, token: string, method: 'GET' | 'HEAD' = 'GET') {
  const response = await fetch('/api/v1/catalog', {
    method, signal, cache: 'no-store', redirect: 'error',
    headers: token ? { Authorization: 'Bearer ' + token } : {},
  })
  if (response.status === 401) throw new Unauthorized(responseId(response, 'X-Correlation-ID', token))
  if (!response.ok) throw new Error('获取入口清单失败')
  const items: unknown = method === 'HEAD' ? [] : await response.json()
  return { items, capabilities: readCapabilities(response.headers) }
}

interface RunOptions {
  fields: Fields
  protocol: Protocol
  endpoints: Endpoints
  mode: Mode
  text: string
  token: string
  capabilities: RunCapabilities
  control?: RunControl
  signal: AbortSignal
  onRequest: (id: string, httpStatus?: number, runId?: string, gatewayId?: string) => void
  onEvent: (event: StreamEvent) => void
  onHeartbeat?: () => void
}

function randomHex(length: number): string {
  const source = globalThis.crypto
  if (typeof source?.getRandomValues !== 'function') {
    throw new RunError('浏览器无法生成请求 ID，请使用 HTTPS 或更换现代浏览器')
  }
  const bytes = source.getRandomValues(new Uint8Array(length))
  return Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
}

function requestId(): string {
  // 普通内网 HTTP 下可能只有 getRandomValues。与服务端一样使用 32 位十六进制 ID。
  return globalThis.crypto?.randomUUID?.() ?? randomHex(16)
}

export interface RunControl {
  runId: string
  key: string
  cancelPath: string
}

export function createControl(kind: 'agent' | 'team' | 'workflow', entry: string): RunControl {
  const runId = requestId()
  return { runId, key: randomHex(32), cancelPath: '/' + kind + 's/' + entry + '/runs/' + runId + '/cancel' }
}

export async function cancelRun(control: RunControl, token: string, signal: AbortSignal) {
  const headers: Record<string, string> = { 'X-Run-Key': control.key, 'X-Correlation-ID': requestId() }
  if (token) headers.Authorization = 'Bearer ' + token
  const response = await fetch(control.cancelPath, {
    method: 'POST', headers, redirect: 'error',
    signal: AbortSignal.any([signal, AbortSignal.timeout(8000)]),
  })
  if (response.status !== 202) throw new RunError('取消未确认')
}

export async function runAgent(options: RunOptions): Promise<unknown> {
  const { keepalive, timeoutSeconds } = options.capabilities
  const clock = new AbortController()
  const signal = AbortSignal.any([options.signal, clock.signal])
  // 给服务端留出回送终态的时间。心跳可延长空闲等待，不能延长已声明的总时限。
  const deadline = timeoutSeconds ? performance.now() + (timeoutSeconds + 10) * 1000 : Infinity
  let timer: ReturnType<typeof setTimeout> | undefined
  function arm(wait: number) {
    clearTimeout(timer)
    timer = setTimeout(() => clock.abort(), Math.min(wait, Math.max(0, deadline - performance.now())))
  }
  const activity = () => arm(keepalive ? 45_000 : 130_000)
  arm(options.mode === 'stream' && keepalive ? 30_000 : 130_000)
  try {
    return await sendRun(options, signal, activity)
  } catch (error) {
    if (clock.signal.aborted) throw runFailure('TRANSPORT_TIMEOUT')
    throw error
  } finally {
    clearTimeout(timer)
  }
}

async function sendRun(options: RunOptions, signal: AbortSignal, activity: () => void): Promise<unknown> {
  const { endpoints, mode, text, token, onRequest, onEvent, control } = options
  const id = requestId()
  const agui = mode === 'stream' && options.protocol === 'agui'
    ? { protocol: 'agui' as const, runId: control?.runId ?? requestId(), threadId: requestId() }
    : undefined
  const runId = control?.runId ?? agui?.runId
  onRequest(id, undefined, runId)
  const headers: Record<string, string> = {
    'Content-Type': 'application/json',
    Accept: mode === 'stream' ? 'text/event-stream' : 'application/json',
    'X-Correlation-ID': id,
  }
  if (token) headers.Authorization = 'Bearer ' + token
  if (control) {
    headers['X-Run-ID'] = control.runId
    headers['X-Run-Key'] = control.key
  }
  const response = await fetch(endpoints[mode], {
    method: 'POST', headers, signal, redirect: 'error',
    body: JSON.stringify(requestBody(mode, text, runId ?? id, options.protocol, options.fields, agui?.threadId)),
  })
  const receivedId = responseId(response, 'X-Correlation-ID', token, control?.key)
  const correlationId = receivedId ?? id
  const gatewayId = receivedId ? undefined : responseId(response, 'X-Gateway-ID', token, control?.key)
  const responseRun = response.headers.get('X-Run-ID')
  const publicRunId = runId ?? responseId(response, 'X-Run-ID', token, control?.key)
  onRequest(correlationId, response.status, publicRunId, gatewayId)
  if (response.status === 401) throw new Unauthorized(correlationId)
  if (response.status === 422) throw runFailure('INPUT_VALIDATION_FAILED')
  const code = response.headers.get('X-Error-Code')
  if ((control || (agui && responseRun !== null)) && (response.ok || code === 'RUN_CANCELLED')
    && responseRun !== runId) {
    await response.body?.cancel().catch(() => undefined)
    throw new RunError('响应运行 ID 不匹配', 'OUTPUT_INVALID')
  }
  if (response.status === 504 && code !== 'RUN_TIMEOUT') throw runFailure('TRANSPORT_TIMEOUT')
  if (!response.ok) throw runFailure(code, '请求失败，HTTP ' + response.status + '。请用请求 ID 查看服务端日志')
  const mime = response.headers.get('content-type')?.split(';', 1)[0]?.trim().toLowerCase()
  if (mode === 'json' && mime === 'application/json') return parsePayload(await response.text())
  if (mode === 'json' || !response.body || mime !== 'text/event-stream') {
    await response.body?.cancel().catch(() => undefined)
    throw new RunError(mode === 'json' ? '未收到 JSON 响应，请检查服务地址' : '未收到事件流，请检查服务地址',
      'OUTPUT_INVALID')
  }
  activity()
  return readEventStream(response.body, onEvent, {
    ...(agui ?? { protocol: 'events', runId: responseRun ?? undefined, requireStepIds: options.capabilities.stepIds }),
    onHeartbeat: options.onHeartbeat, onActivity: activity,
  })
}
