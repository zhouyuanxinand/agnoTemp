import { execFileSync } from 'node:child_process'
import { resolve } from 'node:path'
import { expect } from 'vitest'
import { z } from 'zod'
import { healthSchema, readCapabilities } from '../src/api/protocol'
import { agents } from '../src/features/agents'
import { resolveCatalog } from '../src/features/catalog'
import type { AgentFeature } from '../src/features/defineAgent'
import { previewCases } from './previewCases'

declare const __PROXY_RULES__: Record<'server' | 'preview', string[]>

// 仅显式指定慢任务时调整等待结果的时限，保留页面加载和其他操作的快检设置。
const override = process.env.AGENT_TEST_RUN_TIMEOUT
const seconds = Number(override)
if (override && (!Number.isInteger(seconds) || seconds < 1 || seconds > 3600)) {
  throw new Error('AGENT_TEST_RUN_TIMEOUT 必须为 1 至 3600 秒')
}
export const runWait = seconds ? { timeout: seconds * 1000 } : undefined

export function proxyMatcher(key: 'server' | 'preview') {
  const rules = __PROXY_RULES__[key]
  return (path: string) => {
    const url = new URL(path, 'http://localhost')
    const target = url.pathname + url.search
    return rules.filter((rule) =>
      rule.startsWith('^') ? new RegExp(rule).test(target) : target.startsWith(rule))
  }
}

export function checkEntryProxies(entries: AgentFeature[]) {
  for (const key of ['server', 'preview'] as const) {
    const matches = proxyMatcher(key)
    for (const { id, endpoints } of entries) {
      for (const path of Object.values(endpoints)) {
        expect(matches(path), `${key} 未代理 ${id} 的 ${path}，请检查 vite.config.ts`).not.toHaveLength(0)
      }
    }
  }
}

// 直接运行 Vitest 时也复用同一份隔离判断。每个联调文件只做一次只读预检。
let checkedPort: string | undefined

// 两种联调都先确认本机端口、免令牌 local 服务、注册表和路由，再发送示例。
export async function localService(port: string | undefined) {
  if (!port || !/^\d{1,5}$/.test(port) || Number(port) < 1 || Number(port) > 65535) {
    throw new Error('AGENT_TEST_PORT 必须是本机端口')
  }
  const base = 'http://127.0.0.1:' + Number(port)
  const probe = await fetch(base + '/api/health', { redirect: 'error' })
  expect(probe.ok).toBe(true)
  const health = healthSchema.parse(await probe.json())
  expect(health.provider).toBe('local')
  expect(health.auth_required).toBe(false)
  const catalog = await fetch(base + '/api/v1/catalog', { redirect: 'error' })
  expect(catalog.ok).toBe(true)
  const entries = resolveCatalog(await catalog.json(), agents)
  expect(catalog.headers.get('Cache-Control')).toContain('no-store')
  const capabilities = readCapabilities(catalog.headers)
  const headers = await fetch(base + '/api/v1/catalog', { method: 'HEAD', redirect: 'error' })
  expect(headers.ok).toBe(true)
  expect(await headers.text()).toBe('')
  expect(readCapabilities(headers.headers)).toEqual(capabilities)
  const workbenchEnabled = probe.headers.get('X-Run-Debug') === 'enabled'
  if (entries.length) expect(workbenchEnabled, '登记入口后，页面演练需显式开启 AGENT_WORKBENCH_ENABLED=true').toBe(true)
  expect(capabilities.canCancel).toBe(entries.length > 0)
  expect(capabilities.keepalive).toBe(entries.length > 0)
  expect(capabilities.stepIds).toBe(entries.some((entry) => entry.kind === 'workflow'))
  expect(capabilities.timeoutSeconds !== undefined).toBe(entries.length > 0)
  checkEntryProxies(entries)
  const ids = entries.map(({ id }) => id).sort()
  expect([...previewCases.keys()].sort()).toEqual(ids)
  if (ids.length && checkedPort !== port) {
    execFileSync('uv', [
      'run', 'python', '-X', 'utf8', '-m', 'tests', 'smoke', '--preflight', '--port', port,
      ...ids.flatMap((id) => ['--expect-entry', id]),
    ], { cwd: resolve('..'), stdio: ['ignore', 'ignore', 'inherit'] })
    checkedPort = port
  }
  for (const { id } of agents) expect(ids).toContain(id)
  const schema = await fetch(base + '/openapi.json', { redirect: 'error' })
  expect(schema.ok).toBe(true)
  const { paths } = z.object({ paths: z.record(z.string(), z.unknown()) }).parse(await schema.json())
  for (const { endpoints } of entries) {
    expect(paths[endpoints.json]).toHaveProperty('post')
    expect(paths[endpoints.stream]).toHaveProperty('post')
  }
  expect(capabilities.traceViewer).toBe(Object.hasOwn(paths, '/traces'))
  expect(capabilities.traceViewer).toBe(Object.hasOwn(paths, '/api/v1/traces/summaries'))
  expect(Boolean(capabilities.traceOverview)).toBe(Object.hasOwn(paths, '/api/v1/traces/overview'))
  expect(Boolean(capabilities.traceOverview)).toBe(Object.hasOwn(paths, '/api/v1/traces/timeline'))
  expect(Boolean(capabilities.logViewer)).toBe(Object.hasOwn(paths, '/api/v1/traces/logs'))
  return { base, entries, workbenchEnabled, ...capabilities }
}
