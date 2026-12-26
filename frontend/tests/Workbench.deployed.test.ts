import { mkdir, mkdtemp, writeFile } from 'node:fs/promises'
import { join, resolve } from 'node:path'
import { chromium, type Page } from 'playwright-core'
import { expect, it } from 'vitest'
import type { StreamEvent } from '../src/api/protocol'
import { readEventStream } from '../src/api/stream'
import { kindNames, type Entry } from '../src/features/catalog'
import { localService, runWait } from './liveService'
import {
  casesFor, expectCustomPreview, expectGenericPreview, expectWorkflowSteps,
  previewCases, previewInput, type PreviewCase,
} from './previewCases'

const port = process.env.AGENT_TEST_PORT
const traceKey = process.env.AGENT_TEST_TRACE_KEY?.trim()
const caseCount = Array.from(previewCases.values()).reduce((total, samples) => total + samples.length, 0)

async function openBrowser() {
  const failures: unknown[] = []
  for (const channel of [undefined, 'chrome', 'msedge']) {
    try {
      return await chromium.launch({ channel, headless: true })
    } catch (error) {
      failures.push(error)
    }
  }
  throw new AggregateError(failures,
    '无法启动 Chromium、Chrome 或 Edge，请在 frontend/ 执行 pnpm exec playwright-core install chromium')
}

// 只在调用前取样。记录浏览器实际使用的品牌文字字体，避免把 CSS 回退列表当作渲染字体。
async function screenshotDirectory(page: Page, dateHeader?: string) {
  const output = resolve(import.meta.dirname, '../../dist')
  await mkdir(output, { recursive: true })
  const folder = await mkdtemp(join(output, 'screenshots-'))
  await page.evaluate(() => document.fonts.ready.then(() => undefined))
  const session = await page.context().newCDPSession(page)
  await session.send('DOM.enable')
  await session.send('CSS.enable')
  const { root } = await session.send('DOM.getDocument')
  const { nodeId } = await session.send('DOM.querySelector', { nodeId: root.nodeId, selector: '.brand strong' })
  const fonts = nodeId ? (await session.send('CSS.getPlatformFontsForNode', { nodeId })).fonts : []
  await session.detach()
  const environment = await page.evaluate(() => ({
    browserTime: new Date().toISOString(),
    locale: navigator.language,
    timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
    deviceScaleFactor: window.devicePixelRatio,
  }))
  await writeFile(join(folder, 'environment.json'), JSON.stringify({
    ...environment, platform: process.platform, browser: page.context().browser()?.version(),
    responseTime: dateHeader ? new Date(dateHeader).toJSON() : null,
    fonts: fonts.map(font => font.familyName),
  }, null, 2))
  console.info('部署页面截图 · dist/' + folder.slice(output.length + 1))
  return folder
}

async function capture(page: Page, folder: string) {
  await page.evaluate(async () => {
    await document.fonts.ready
    await new Promise<void>(done => requestAnimationFrame(() => requestAnimationFrame(() => done())))
  })
  const size = page.viewportSize()!
  await page.screenshot({
    path: join(folder, size.width + 'x' + size.height + '.png'),
    animations: 'disabled', caret: 'hide', fullPage: true,
  })
}

type Readers = Awaited<ReturnType<typeof localService>>

async function runCase(page: Page, base: string, agent: Entry, sample: PreviewCase, index: number, readers: Readers) {
  const input = page.getByLabel(agent.inputLabel, { exact: true })
  const preset = agent.example && index === 0
  const raw = preset ? sample.text : '  ' + sample.text + '\n'
  const { draft, submitted } = previewInput(raw)
  if (!preset) await input.fill(raw)
  expect(await input.inputValue()).toBe(draft)
  const output = page.getByRole('region', { name: '运行结果' })
  let httpResult: unknown
  for (const mode of ['json', 'stream'] as const) {
    // 首条定制样例先直接提交默认值，再通过按钮重新填入，避免 fill 掩盖换行差异。
    if (preset && mode === 'stream') {
      await input.clear()
      await page.getByRole('button', { name: '填入示例' }).click()
      expect(await input.inputValue()).toBe(draft)
    }
    const streamLabel = agent.protocol === 'events' ? '步骤流 SSE' : 'AG-UI 流式'
    await page.getByText(mode === 'json' ? 'HTTP JSON' : streamLabel, { exact: true }).click()
    const jsonBody = mode === 'json' || agent.protocol === 'events'
    // 切换到 AG-UI 会收起附加参数，切回 JSON 时仍需清空上一个样例的草稿。
    const fields = page.getByLabel('JSON 字段')
    if (jsonBody && (sample.fields || await fields.inputValue())) {
      if (!await fields.isVisible()) await page.getByText('附加参数').click()
      await fields.fill(sample.fields ? JSON.stringify(sample.fields) : '')
    }
    const started = performance.now()
    const [response] = await Promise.all([
      page.waitForResponse((reply) => reply.request().method() === 'POST'
        && reply.url() === new URL(agent.endpoints[mode], base).href, runWait),
      page.getByRole('button', { name: '运行 ' + kindNames[agent.kind] }).click(),
    ])
    const label = `${agent.id} · ${mode} · 样例 ${index + 1}`
    expect(response.status(), label).toBe(200)
    const requestId = response.request().headers()['x-correlation-id'] ?? ''
    expect(requestId, label).toMatch(/^[a-zA-Z0-9._-]{1,64}$/)
    expect(response.headers()['x-correlation-id'], label).toBe(requestId)
    const runId = response.request().headers()['x-run-id']
    expect(runId, label).toMatch(/^[a-f0-9-]{32,36}$/)
    expect(runId, label).not.toBe(requestId)
    expect(response.headers()['x-run-id'], label).toBe(runId)
    expect(response.headers()['x-run-key'], label).toBeUndefined()
    const body = response.request().postDataJSON()
    if (jsonBody) {
      expect(body, label).toEqual({ ...sample.fields, text: submitted })
    } else {
      expect(body.runId, label).toBe(runId)
      expect(body.threadId, label).not.toBe(runId)
      expect(body.messages[0].content, label).toBe(submitted)
    }
    if (mode === 'json') {
      httpResult = JSON.parse(agent.decode(await response.json()).json)
      if (agent.example) expect(httpResult, label).toMatchObject(sample.expected)
      else expect(httpResult, label).toStrictEqual(sample.expected)
    }
    await output.locator('.run-meta').getByText('已完成', { exact: true }).waitFor(runWait)
    await output.getByRole('tab', { name: '结果预览', selected: true }).waitFor()
    const preview = output.locator('.output-body')
    await preview.waitFor()
    const alternate = mode === 'stream' ? sample.stream : undefined
    const view = alternate ?? sample
    if (agent.example) {
      expectCustomPreview(await preview.innerText(), view, label)
    } else {
      expectGenericPreview(await preview.locator('pre').innerText(), view, label)
    }
    // 计时到可见预览核对完成。翻页和诊断验证不计入，整条用例通过后再输出。
    const previewMs = performance.now() - started
    await output.getByRole('tab', { name: 'JSON', exact: true }).click()
    const expected = agent.example ? alternate?.expected ?? httpResult : view.expected
    expect(JSON.parse(await output.locator('pre').innerText()), label).toEqual(expected)
    if (mode === 'stream') {
      await output.getByRole('tab', { name: '事件流' }).click()
      await output.getByText('RUN_FINISHED', { exact: true }).waitFor()
      if (agent.protocol === 'events') {
        // 复用浏览器本次 POST 的响应，只采集已校验的事件元数据，不重发任务。
        const events: StreamEvent[] = []
        await readEventStream(new Response(await response.text()).body!, event => events.push(event),
          { protocol: 'events', runId, requireStepIds: true })
        const rows = await output.locator('.event-log li span:visible').evaluateAll(spans =>
          spans.map(span => [span.parentElement?.querySelector('code')?.textContent ?? '', span.textContent ?? '']))
        expectWorkflowSteps(events, rows, sample.steps, label)
      }
    }
    const toggle = output.getByRole('button', { name: '运行诊断' })
    await toggle.click()
    const info = output.getByRole('region', { name: '本次运行诊断' })
    expect(await info.innerText(), label).toContain('HTTP 200')
    expect(await info.innerText(), label).toContain(runId)
    expect(await info.locator('.trace-command').textContent(), label).toContain('--correlation-id=' + requestId)
    expect(await info.getByText('首段内容').count(), label).toBe(mode === 'stream' ? 1 : 0)
    expect(await info.getByText('响应头耗时').count(), label).toBe(1)
    expect(await info.getByText('首个事件').count(), label).toBe(mode === 'stream' ? 1 : 0)
    expect(await info.getByText('心跳次数').count(), label).toBe(mode === 'stream' ? 1 : 0)
    expect(await info.getByRole('button', { name: '复制诊断' }).count(), label).toBe(1)
    expect(await info.innerText(), label).not.toContain(response.request().headers()['x-run-key']!)
    // 每个入口用首条样例核验两种协议的追踪。未开启查看时只核验流式运行后的提示。
    if (index === 0 && (traceKey || mode === 'stream')) {
      await checkTraces(page, requestId, view.traceInput ?? submitted, view.expected, readers)
    }
    await toggle.click()
    console.info(`${label} · 提交至预览核验 ${previewMs.toFixed(1)} ms`)
  }
}

// 从运行诊断打开追踪查看页。服务未开放追踪查看时核对页面说明原因，启用后核对按请求 ID 找到刚才的运行。
async function checkTraces(page: Page, requestId: string, input: string, expected: Record<string, unknown>, readers: Readers) {
  const output = page.getByRole('region', { name: '运行结果' })
  await output.getByRole('button', { name: '查看追踪' }).click()
  const view = page.getByRole('main', { name: '追踪查看' })
  await view.waitFor()
  const detail = view.getByRole('region', { name: '追踪详情' })
  const head = detail.locator('.trace-head')
  if (traceKey) {
    const key = view.getByLabel('追踪查看令牌')
    if (await key.isVisible()) {
      await key.fill(traceKey)
      await view.getByRole('button', { name: '打开追踪' }).click()
    }
    if (readers.traceOverview) {
      const timeline = view.getByRole('region', { name: '调用时间轴' })
      await timeline.filter({ hasText: requestId }).waitFor(runWait)
      expect(await timeline.innerText()).not.toContain(input)
      if (readers.logViewer) await timeline.getByRole('button', { name: '查请求日志' }).click()
    }
    if (readers.logViewer) {
      const row = view.locator('.log-record').filter({ hasText: 'run.finished' }).first()
      await row.locator('summary').click()
      const line = await row.locator('pre').innerText()
      expect(JSON.parse(line)).toMatchObject({ event: 'run.finished', correlation_id: requestId, outcome: 'success' })
      if (readers.traceOverview) {
        const trace = new URL(page.url()).searchParams.get('trace_id')
        expect(trace).toMatch(/^[a-f0-9]{32}$/)
        expect(JSON.parse(line).trace_id).toBe(trace)
      }
      expect(line).not.toContain(traceKey)
      expect(line).not.toContain(input)
    }
    if ((readers.traceOverview || readers.logViewer) && readers.traceViewer) {
      await view.getByText('内容追踪', { exact: true }).click()
    }
  }
  if (traceKey && readers.traceViewer) {
    await head.filter({ hasText: requestId }).waitFor(runWait)
    expect(await detail.locator('.trace-ids').innerText(), '追踪详情').toContain(requestId)
    expect(await detail.getByText('本次运行的输入与输出').count(), '追踪详情').toBe(1)
    const io = detail.locator('details.trace-io')
    await io.locator('summary').click()
    const [shownInput, shownOutput] = await io.locator('pre').allInnerTexts()
    expect(shownInput?.trim(), '追踪输入').toBe(input)
    expect(JSON.parse(shownOutput ?? ''), '追踪输出').toMatchObject(expected)
    console.info('追踪查看页 · 已按请求 ID 核对本次运行的输入和输出')
  } else if (!traceKey) {
    await view.getByText('服务未开放追踪查看').waitFor(runWait)
    expect(await head.count()).toBe(0)
    console.info('追踪查看页 · 服务未开放追踪查看，页面已说明原因')
  }
  const viewport = page.viewportSize()!
  await page.setViewportSize({ width: 320, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth), '追踪查看页 320 像素宽度').toBeLessThanOrEqual(320)
  await page.setViewportSize(viewport)
  await page.getByText('运行调试', { exact: true }).click()
  await output.waitFor()
}

it.runIf(port)('从部署页面逐个运行入口并核对 HTTP 和流式结果', async () => {
  const readers = await localService(port)
  const { base, entries: agents, traceViewer, traceOverview, logViewer } = readers
  expect(Boolean(traceViewer || traceOverview || logViewer), '查看能力须与本次验收的 AGENT_TEST_TRACE_KEY 配置一致').toBe(Boolean(traceKey))
  const browser = await openBrowser()
  try {
    const screenshots = process.env.AGENT_TEST_SCREENSHOTS === '1'
    const page = await browser.newPage({
      serviceWorkers: 'block',
      ...(screenshots && { locale: 'zh-CN', timezoneId: 'UTC', deviceScaleFactor: 1 }),
    })
    page.setDefaultTimeout(5000)
    const errors: Error[] = []
    page.on('pageerror', (error) => errors.push(error))
    await page.route('**/*', (route) =>
      new URL(route.request().url()).origin === base ? route.continue() : route.abort())
    const home = await page.goto(base + '/')
    expect(home?.ok()).toBe(true)
    await page.getByRole('heading', { name: 'Agent 服务已就绪' }).waitFor()
    expect(await page.getByRole('button', { name: '运行调试' }).count()).toBe(readers.workbenchEnabled ? 1 : 0)
    const entry = await page.goto(base + '/home/index.html')
    expect(entry?.ok()).toBe(true)
    await page.getByText(/本地模型/).waitFor()
    expect(page.url()).toBe(base + '/console/playground')
    await page.reload()
    await page.getByText(/本地模型/).waitFor()
    expect(await page.locator('.agent-switch input[type=radio]').count()).toBe(agents.length)
    if (!agents.length) {
      if (readers.workbenchEnabled) await page.getByRole('heading', { name: '尚未接入 Agent' }).waitFor()
      else await page.getByText('运行调试未开启', { exact: true }).waitFor()
      expect(await page.getByRole('button', { name: /运行 Agent/ }).count()).toBe(0)
      expect(await page.getByRole('textbox').count()).toBe(0)
      expect(await page.getByRole('button', { name: '运行诊断' }).count()).toBe(0)
    }
    const viewport = page.viewportSize()
    const folder = screenshots ? await screenshotDirectory(page, entry?.headers().date) : undefined
    if (folder) await capture(page, folder)
    for (const width of [320, 390]) {
      await page.setViewportSize({ width, height: 844 })
      if (folder) await capture(page, folder)
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width)
      if (agents.length) {
        const switcher = page.locator('.agent-switch')
        expect(await switcher.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1)
        await page.getByRole('button', { name: '请求示例' }).click()
        const drawer = page.getByRole('dialog')
        await drawer.getByText('入口能力').waitFor()
        expect(await drawer.innerText()).toContain('支持请求取消')
        expect(await drawer.innerText()).toContain('空闲时发送心跳')
        const body = drawer.locator('.ant-drawer-body')
        expect(await body.evaluate((node) => node.scrollWidth - node.clientWidth)).toBeLessThanOrEqual(1)
        await page.keyboard.press('Escape')
        await drawer.waitFor({ state: 'hidden' })
      }
    }
    if (viewport) await page.setViewportSize(viewport)
    for (const agent of agents) {
      const cases = casesFor(agent.id)
      const option = page.locator('.agent-switch').getByTitle(agent.id, { exact: true })
      expect(await option.textContent()).toBe(agent.name)
      await option.click()
      const input = page.getByLabel(agent.inputLabel, { exact: true })
      expect(await input.inputValue()).toBe(previewInput(agent.example).draft)
      if (agent.example) expect(cases[0].text, agent.id).toBe(agent.example)
      for (const [index, sample] of cases.entries()) await runCase(page, base, agent, sample, index, readers)
    }
    expect(errors).toEqual([])
  } finally {
    await browser.close()
  }
}, (traceKey ? 45000 : 30000) + 2 * caseCount * (runWait?.timeout ?? 0))
