import react from '@vitejs/plugin-react'
import { defineConfig, loadEnv, type Connect, type Plugin } from 'vite'
import agentIdRules from '../backend/app/resources/agent_id.json'

export type AgentIdRules = typeof agentIdRules
export const contractDefines = { __AGENT_ID_RULES__: agentIdRules }

// 新业务优先放在 /api 下。需要其他路径时，在这里登记最小的同源前缀，不带尾斜杠。
const agentProxyPrefixes = ['/api']
const businessPath = new RegExp(agentIdRules.routePattern)
// 追踪查询沿用 Agno 的路径，供调试台的追踪查看页访问。
const proxyPrefixes = [
  ...agentProxyPrefixes, '/agents', '/teams', '/workflows', '/health', '/docs', '/openapi.json',
  '/traces', '/trace_session_stats',
]

function port(env: Record<string, string>, name: string, fallback: number) {
  const raw = env[name]
  if (!raw) return fallback
  if (!/^[1-9]\d{0,4}$/.test(raw) || Number(raw) > 65535) {
    throw new Error(name + ' 必须是 1 至 65535 的整数')
  }
  return Number(raw)
}

function proxyTargets(primary: string, extra?: string) {
  const targets = new Map(proxyPrefixes.map(prefix => [prefix, primary] as const))
  if (extra) {
    try {
      const routes: unknown = JSON.parse(extra)
      if (!routes || typeof routes !== 'object' || Array.isArray(routes)) throw new Error()
      for (const [prefix, target] of Object.entries(routes)) {
        if (!/^\/[\p{L}\p{N}_.~-]+(?:\/[\p{L}\p{N}_.~-]+)*$/u.test(prefix)
          || prefix === '/api' || !businessPath.test(prefix) || typeof target !== 'string') throw new Error()
        const url = new URL(target)
        if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password
          || url.pathname !== '/' || url.search || url.hash) throw new Error()
        targets.set(prefix, url.origin)
      }
    } catch {
      throw new Error('API_PROXY_ROUTES 只能将业务前缀映射到不含凭据的 HTTP(S) 源地址。主后端使用 API_PROXY_TARGET，不能覆盖 /api 或平台保留路径')
    }
  }
  // Vite 采用首个匹配项。更具体的路径优先，保留原始 Host 供同源回跳使用。
  return [...targets].sort(([a], [b]) => b.length - a.length)
}

// 浏览器使用 History 地址，静态资源仍由 /home/ 提供。只改写页面导航。
const pageShell: Connect.NextHandleFunction = (req, res, next) => {
  const path = req.url?.split('?')[0] ?? ''
  if (path === '/' || /^\/(app|console)\//.test(path)) {
    if (!['GET', 'HEAD'].includes(req.method ?? '') || path.split('/').at(-1)?.includes('.')) {
      res.statusCode = 404
      res.end()
      return
    }
    req.url = '/home/index.html'
  }
  next()
}

const historyPages: Plugin = {
  name: 'platform-pages',
  configureServer(server) { server.middlewares.use(pageShell) },
  configurePreviewServer(server) { server.middlewares.use(pageShell) },
}

export default defineConfig(({ mode, command }) => {
  const env = command === 'serve'
    ? loadEnv(mode, process.cwd(), ['API_PROXY_', 'AGENT_DEV_PORT', 'AGENT_PREVIEW_PORT'])
    : {}
  const targets = proxyTargets(env.API_PROXY_TARGET || 'http://127.0.0.1:7777', env.API_PROXY_ROUTES)
  const proxy = Object.fromEntries(
    targets.map(([prefix, target]) => {
      // Vite 对普通字符串按开头匹配。限制路径段边界，避免 /api 也代理 /apiary。
      const path = new URL(prefix, 'http://localhost').pathname
      const literal = path.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
      return [`^${literal}(?:[/?]|$)`, { target, changeOrigin: false }]
    }),
  )

  return {
    base: '/home/',
    define: contractDefines,
    appType: 'mpa',
    plugins: [react(), historyPages],
    server: { host: '127.0.0.1', port: port(env, 'AGENT_DEV_PORT', 5173), strictPort: true, proxy },
    preview: { host: '127.0.0.1', port: port(env, 'AGENT_PREVIEW_PORT', 4173), strictPort: true, proxy },
    build: {
      // 已发布的页面与静态资源 URL 保持兼容。Nginx 对入口文件启用重新校验。
      cssCodeSplit: false,
      rollupOptions: {
        output: {
          entryFileNames: 'index.js',
          manualChunks(id) {
            if (/\/node_modules\/(react|react-dom|scheduler)\//.test(id)) return 'react'
            if (id.includes('/node_modules/zod/')) return 'contracts'
            if (/\/node_modules\/(antd|@rc-component|@ant-design)\//.test(id)) return 'antd'
          },
          assetFileNames: (asset) =>
            asset.names.some((name) => name.endsWith('.css'))
              ? 'index.css'
              : 'assets/[name]-[hash][extname]',
        },
      },
    },
  }
})
