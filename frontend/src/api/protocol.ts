import { z } from 'zod'

export const healthSchema = z.object({
  status: z.literal('ok'),
  profile: z.enum(['dev', 'test', 'prod']),
  provider: z.enum(['local', 'azure', 'openai']),
  auth_required: z.boolean(),
})

export type Health = z.infer<typeof healthSchema> & { workbenchEnabled?: boolean }
export type Mode = 'stream' | 'json'
export type Endpoints = Record<Mode, string>
export type Protocol = 'agui' | 'events'

export interface RunCapabilities {
  canCancel: boolean
  keepalive: boolean
  stepIds: boolean
  traceViewer: boolean
  traceOverview?: boolean
  logViewer?: boolean
  timeoutSeconds?: number | null
}

// 旧版或经代理丢失声明时不推断能力。off 与未声明的时限分别展示。
export function readCapabilities(headers: Headers): RunCapabilities {
  const features = headers.get('X-Stream-Features')?.split(',').map((item) => item.trim()) ?? []
  const limit = headers.get('X-Run-Timeout-Seconds') ?? ''
  const seconds = Number(limit)
  return {
    canCancel: headers.get('X-Run-Control') === 'cancel-v1',
    keepalive: features.includes('keepalive'),
    stepIds: features.includes('step-id'),
    traceViewer: headers.get('X-Trace-Viewer') === 'bearer',
    ...(headers.get('X-Trace-Overview') === 'bearer' && { traceOverview: true }),
    ...(headers.get('X-Log-Viewer') === 'bearer' && { logViewer: true }),
    timeoutSeconds: limit === 'off' ? null
      : /^\d+(?:\.\d+)?(?:e-\d+)?$/.test(limit) && seconds > 0 && seconds <= 110 ? seconds : undefined,
  }
}
// 仅为已知类型保留名称，扩展事件的内容与工具参数不进入运行诊断。
export const eventType = z.enum([
  'RUN_STARTED', 'RUN_FINISHED', 'RUN_ERROR', 'STEP_STARTED', 'STEP_FINISHED',
  'TEXT_MESSAGE_START', 'TEXT_MESSAGE_CONTENT', 'TEXT_MESSAGE_END',
  'TOOL_CALL_START', 'TOOL_CALL_ARGS', 'TOOL_CALL_END', 'TOOL_CALL_RESULT', 'CUSTOM', 'OTHER',
]).catch('OTHER')
export type StreamEvent = { type: z.infer<typeof eventType>; stepName?: string; stepId?: string }

const errorMessages = {
  AUTH_FAILED: '访问令牌无效，请重新输入',
  INPUT_VALIDATION_FAILED: '输入不符合接口要求，请检查正文、长度和附加参数',
  RUN_TIMEOUT: '执行超时，请缩短输入或检查运行时限',
  TRANSPORT_TIMEOUT: '等待响应超时，运行结果未确认。重新运行前请核对网关和服务端日志。',
  RUN_CANCELLED: '服务端已取消本次运行',
  MODEL_UNAVAILABLE: '模型服务暂时不可用，请用请求 ID 查看服务端日志',
  OUTPUT_INVALID: '输出未通过校验，请核对响应字段与输出契约',
  STREAM_INTERRUPTED: '连接提前结束，未收到完成事件，运行结果未确认',
  RUN_FAILED: 'Agent 运行失败，请查看服务端请求日志',
} as const
export type ErrorCode = keyof typeof errorMessages

// 只接受白名单错误码，不把上游异常、原始片段或动态文案放进界面。
export class RunError extends Error {
  constructor(message: string, readonly code: ErrorCode = 'RUN_FAILED') {
    super(message)
  }
}

function isErrorCode(value: unknown): value is ErrorCode {
  return typeof value === 'string' && Object.hasOwn(errorMessages, value)
}

export function runFailure(value: unknown, fallback?: string) {
  if (isErrorCode(value)) return new RunError(errorMessages[value], value)
  return new RunError(fallback ?? errorMessages.RUN_FAILED)
}

export type Fields = Record<string, unknown>
export const MAX_INPUT = 6000

// 默认示例和手动输入都按 textarea 的换行规则计数，编辑时保留首尾空白。
export function prepareText(value: string) {
  const draft = value.replace(/\r\n?/g, '\n')
  return { draft, submitted: draft.replace(/^\p{White_Space}+|\p{White_Space}+$/gu, '') }
}

// 附加参数、HTTP 结果和拼接后的流式结果共用同一数值边界。
export function parsePayload(source: string): unknown {
  try {
    return JSON.parse(source, (_key, value: unknown) => {
      if (typeof value === 'number' && Math.abs(value) > Number.MAX_SAFE_INTEGER) {
        throw new RunError('JSON 数值超出安全范围，长编号请使用字符串', 'OUTPUT_INVALID')
      }
      return value
    })
  } catch (error) {
    if (error instanceof RunError) throw error
    throw new RunError('接口未返回有效 JSON，请检查服务和代理配置', 'OUTPUT_INVALID')
  }
}

export function parseFields(source: string): Fields {
  if (!source.trim()) return {}
  const value = parsePayload(source)
  if (!value || Array.isArray(value) || typeof value !== 'object'
    || ['text', '__proto__', 'prototype', 'constructor'].some((key) => Object.hasOwn(value, key))) {
    throw new Error('附加参数需为 JSON 对象，正文请使用输入框')
  }
  return Object.fromEntries(Object.entries(value))
}

export function requestBody(
  mode: Mode, text: string, id: string, protocol: Protocol = 'agui', fields: Fields = {},
  thread = 'thread-' + id,
) {
  if (mode === 'json' || protocol === 'events') return { ...fields, text }
  return {
    threadId: thread,
    runId: id,
    messages: [{ id: 'm-' + id, role: 'user', content: text }],
    state: {},
    tools: [],
    context: [],
    forwardedProps: {},
  }
}
