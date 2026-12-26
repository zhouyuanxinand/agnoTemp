import { afterEach, expect, it, vi } from 'vitest'
import viteConfig from '../vite.config'

afterEach(() => vi.unstubAllEnvs())

function settings(routes = '', dev = '', preview = '') {
  vi.stubEnv('AGENT_DEV_PORT', dev)
  vi.stubEnv('AGENT_PREVIEW_PORT', preview)
  vi.stubEnv('API_PROXY_TARGET', 'http://127.0.0.1:7777')
  vi.stubEnv('API_PROXY_ROUTES', routes)
  return viteConfig({ command: 'serve', mode: 'development' })
}

it('默认端口保持兼容，本机可分别配置开发和预览端口', () => {
  const defaults = settings()
  expect(defaults.server?.port).toBe(5173)
  expect(defaults.preview?.port).toBe(4173)
  const custom = settings('', '5218', '4218')
  expect(custom.server).toMatchObject({ port: 5218, strictPort: true })
  expect(custom.preview).toMatchObject({ port: 4218, strictPort: true })
  expect(() => settings('', '0')).toThrow('AGENT_DEV_PORT')
  expect(() => settings('', '', '65536')).toThrow('AGENT_PREVIEW_PORT')
  expect(() => settings('', '5e3')).toThrow('AGENT_DEV_PORT')
})

it('两个代理按最长路径段匹配，保留回跳的 Host 和端口', () => {
  const config = settings(JSON.stringify({
    '/api/files': 'http://127.0.0.1:7811',
    '/api/files/导出': 'http://127.0.0.1:7812',
  }))
  for (const proxy of [config.server?.proxy, config.preview?.proxy]) {
    const target = (path: string) => {
      const match = Object.keys(proxy ?? {}).find(rule => new RegExp(rule).test(encodeURI(path)))
      return match && proxy?.[match]
    }
    expect(target('/api/files/导出/42')).toMatchObject({ target: 'http://127.0.0.1:7812' })
    expect(target('/api/files?cursor=3')).toMatchObject({
      target: 'http://127.0.0.1:7811', changeOrigin: false,
    })
    expect(target('/api/files-extra')).toMatchObject({ target: 'http://127.0.0.1:7777' })
    expect(target('/apiary')).toBeUndefined()
    expect(target('/home/index.html')).toBeUndefined()
    expect(target('/console/logs')).toBeUndefined()
    expect(target('/app/files')).toBeUndefined()
    // 追踪查询沿用 Agno 的路径，同样受路径段边界约束。
    expect(target('/traces?limit=20')).toMatchObject({ target: 'http://127.0.0.1:7777' })
    expect(target('/traces/' + 'a'.repeat(32))).toMatchObject({ target: 'http://127.0.0.1:7777' })
    expect(target('/trace_session_stats')).toMatchObject({ target: 'http://127.0.0.1:7777' })
    expect(target('/traces-extra')).toBeUndefined()
  }
})

it('错误映射在启动前失败，不回显配置内容', () => {
  for (const routes of [
    'not-json', '[]', 'null', '{"api":"http://localhost"}',
    '{"/home":"http://localhost"}', '{"/a/../b":"http://localhost"}',
    '{"/console/traces":"http://localhost"}', '{"/app":"http://localhost"}',
    '{"/api/files":"http://name:private@localhost"}', '{"/files":"http://localhost/path"}',
  ]) {
    expect(() => settings(routes)).toThrow('API_PROXY_ROUTES')
    expect(() => settings(routes)).not.toThrow(/private/)
  }
})

it('额外服务不能接管主后端的清单、追踪与健康检查', () => {
  for (const prefix of ['/api', '/api/v1', '/api/v1/traces', '/traces', '/trace_session_stats', '/api/health']) {
    expect(() => settings(JSON.stringify({ [prefix]: 'http://127.0.0.1:7788' })), prefix).toThrow('API_PROXY_ROUTES')
  }
  expect(() => settings('{"/api/v10":"http://127.0.0.1:7788"}')).not.toThrow()
})
