// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, expect, it, vi } from 'vitest'
import { App } from '../src/app/App'
import { kindNames } from '../src/features/catalog'
import { installLayoutMocks, previewText } from './dom'
import { localService, runWait } from './liveService'
import {
  casesFor, expectCustomPreview, expectGenericPreview, previewCases, previewInput, type ExpectedPreview,
} from './previewCases'

const port = process.env.AGENT_TEST_PORT
afterEach(cleanup)

// 仅在显式指定本机端口时联调，只向免令牌的 local 服务发送样本。
async function openWorkbench() {
  const { base, entries, workbenchEnabled } = await localService(port)
  const http = fetch
  installLayoutMocks()
  vi.stubGlobal('fetch', (path: string, init?: RequestInit) =>
    http(base + path, { ...init, redirect: 'error' }),
  )

  history.replaceState(null, '', '/console/playground')
  render(<App />)
  await screen.findByText(/本地模型/)
  if (entries.length) {
    const selector = within(screen.getByRole('radiogroup', { name: '选择入口' }))
    for (const { id, name } of entries) expect(selector.getByTitle(id).textContent).toBe(name)
  }
  return { entries, workbenchEnabled, user: userEvent.setup() }
}

if (previewCases.size === 0) {
  it.runIf(port)('空清单显示接入指引，保留健康状态', async () => {
    const { workbenchEnabled } = await openWorkbench()
    if (workbenchEnabled) expect(screen.getByRole('heading', { name: '尚未接入 Agent' })).toBeTruthy()
    else expect(screen.getByText('运行调试未开启')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /运行 Agent/ })).toBeNull()
  })
}

for (const id of previewCases.keys()) {
  it.runIf(port).each(casesFor(id))(`通过真实代理运行 ${id} 的流式和 JSON 样例 %#`, async (sample) => {
    const { user, entries } = await openWorkbench()
    const agent = entries.find((item) => item.id === id)
    if (!agent) throw new Error('未找到入口 ' + id)
    await user.click(within(screen.getByRole('radiogroup', { name: '选择入口' })).getByTitle(id))
    const input = screen.getByLabelText(agent.inputLabel)
    expect(input).toHaveProperty('value', previewInput(agent.example).draft)
    if (sample.text !== agent.example) fireEvent.change(input, { target: { value: sample.text } })
    expect(input).toHaveProperty('value', previewInput(sample.text).draft)
    const submit = screen.getByRole('button', { name: '运行 ' + kindNames[agent.kind] })
    const fillFields = () => fireEvent.change(screen.getByLabelText('JSON 字段'), {
      target: { value: JSON.stringify(sample.fields) },
    })
    if (sample.fields && agent.protocol === 'events') fillFields()
    await user.click(submit)
    const panel = screen.getByRole('region', { name: '运行结果' })
    const output = within(panel)
    const checkResult = async (view: ExpectedPreview) => {
      await output.findByText('已完成', { selector: '.succeeded' }, runWait)
      const preview = panel.querySelector<HTMLElement>('.output-body')
      if (!preview) throw new Error('未找到结果预览')
      if (agent.example) {
        expectCustomPreview(previewText(preview), view, id)
      } else {
        // Workflow 的步骤列表在 JSON 预览旁边，不能参与正文匹配。
        expectGenericPreview(preview.querySelector('pre')?.textContent ?? '', view, id)
      }
      await user.click(output.getByRole('tab', { name: 'JSON' }))
      const json = JSON.parse(panel.querySelector('pre')?.textContent ?? '')
      if (agent.example) expect(json).toMatchObject(view.expected)
      else expect(json).toStrictEqual(view.expected)
    }
    await checkResult(sample.stream ?? sample)
    await user.click(output.getByRole('tab', { name: '事件流' }))
    expect(output.getByText('RUN_FINISHED')).toBeTruthy()
    await user.click(screen.getByText('HTTP JSON'))
    if (sample.fields) fillFields()
    await user.click(submit)
    await checkResult(sample)
  }, runWait && 5000 + 2 * runWait.timeout)
}
