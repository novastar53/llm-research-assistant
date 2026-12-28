// @vitest-environment jsdom
import { act } from 'react'
import { createRoot, type Root } from 'react-dom/client'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { settleFeatures } from './settleFeatures'
import { ChatPanel, describeContext } from './ChatPanel'
import { buildChatHistory, MAX_HISTORY_CHARS, MAX_HISTORY_MESSAGES } from './chatHistory'
import { FilePanel } from './FilePanel'
import { initialState, reducer } from './state'
import type { ChatResponse, ChatStatus, Graph } from './types'

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true

const COMMIT_A = 'a'.repeat(40)
const COMMIT_B = 'b'.repeat(40)

const graph: Graph = {
  nodes: [
    {
      branch: 'experiments/baseline',
      commit: COMMIT_A,
      manifest: { id: 'baseline', title: 'Baseline', description: '', parents: [] },
    },
    {
      branch: 'experiments/double-q',
      commit: COMMIT_B,
      manifest: {
        id: 'double-q',
        title: 'Double Q',
        description: '',
        parents: [{ id: 'baseline', commit: COMMIT_A, relationship: 'extends' }],
      },
    },
  ],
  edges: [
    { source: 'baseline', target: 'double-q', source_commit: COMMIT_A, relationship: 'extends' },
  ],
}

const enabledStatus: ChatStatus = {
  enabled: true,
  model: 'qwen2.5:3b',
  base_url: 'http://127.0.0.1:11434/v1',
  destination: 'local',
  allow_hosted: false,
  max_steps: 6,
  error: null,
}

let root: Root | null = null
let container: HTMLDivElement | null = null

async function mount(element: React.ReactElement) {
  container = document.createElement('div')
  document.body.appendChild(container)
  root = createRoot(container)
  await act(async () => {
    root?.render(element)
    await new Promise((resolve) => setTimeout(resolve, 0))
  })
}

afterEach(async () => {
  if (root) await act(async () => root?.unmount())
  container?.remove()
  root = null
  container = null
  vi.unstubAllGlobals()
})

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  })
}

function click(element: Element) {
  element.dispatchEvent(new MouseEvent('click', { bubbles: true }))
}

function setValue(element: HTMLTextAreaElement | HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(element), 'value')?.set
  setter?.call(element, value)
  element.dispatchEvent(new Event('input', { bubbles: true }))
}

describe('copilot context and source navigation state', () => {
  it('describes repo-wide, HEAD, and pinned historical context', () => {
    expect(describeContext(graph, null, { kind: 'head' }).experimentId).toBeNull()
    const head = describeContext(graph, 'double-q', { kind: 'head' })
    expect(head.commit).toBe(COMMIT_B)
    expect(head.pinned).toBe(false)
    const pinned = describeContext(graph, 'baseline', { kind: 'pinned', commit: COMMIT_A })
    expect(pinned.label).toContain('(historical)')
    expect(pinned.commit).toBe(COMMIT_A)
  })

  it('open_source selects the exact cited revision and file, cleared on head/select', () => {
    const opened = reducer(initialState, {
      type: 'open_source',
      id: 'baseline',
      commit: COMMIT_A,
      path: 'experiment.md',
    })
    expect(opened.selectedId).toBe('baseline')
    expect(opened.revision).toEqual({ kind: 'pinned', commit: COMMIT_A })
    expect(opened.requestedFile).toMatchObject({ path: 'experiment.md', commit: COMMIT_A })
    expect(reducer(opened, { type: 'return_to_head' }).requestedFile).toBeNull()
    expect(reducer(opened, { type: 'select', id: 'double-q' }).requestedFile).toBeNull()
  })
})

describe('bounded conversation history', () => {
  it('keeps only the newest turns within the message and character budgets', () => {
    const longHistory = Array.from({ length: MAX_HISTORY_MESSAGES + 4 }, (_, i) => ({
      role: i % 2 === 0 ? ('user' as const) : ('assistant' as const),
      content: `turn-${i} ${'x'.repeat(5000)}`,
      contextExperimentId: i % 2 === 0 ? 'baseline' : 'double-q',
      contextCommit: i % 2 === 0 ? COMMIT_A : COMMIT_B,
    }))
    const bounded = buildChatHistory(longHistory)
    const totalChars = bounded.reduce((sum, turn) => sum + turn.content.length, 0)
    expect(bounded.length).toBeLessThanOrEqual(MAX_HISTORY_MESSAGES)
    expect(totalChars).toBeLessThanOrEqual(MAX_HISTORY_CHARS)
    expect(bounded[bounded.length - 1].content).toContain(`turn-${MAX_HISTORY_MESSAGES + 3}`)
    expect(bounded[bounded.length - 1].content).toContain(`double-q @ ${COMMIT_B}`)
    // Earlier historical turns keep the exact revision they were asked under.
    expect(bounded.some((turn) => turn.content.includes(`baseline @ ${COMMIT_A}`))).toBe(true)
  })

  it('retains the latest question even when it alone exceeds the budget', () => {
    const huge = [
      {
        role: 'user' as const,
        content: 'y'.repeat(MAX_HISTORY_CHARS * 2),
        contextExperimentId: 'baseline',
        contextCommit: COMMIT_A,
      },
    ]
    const bounded = buildChatHistory(huge)
    expect(bounded).toHaveLength(1)
    expect(bounded[0].content.length).toBeLessThanOrEqual(MAX_HISTORY_CHARS)
    expect(bounded[0].content).toContain(`baseline @ ${COMMIT_A}`)
  })
})

describe('ChatPanel', () => {
  it('shows the disabled state without breaking when no model is configured', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => jsonResponse({ ...enabledStatus, enabled: false, model: null, destination: 'disabled' })),
    )
    await mount(
      <ChatPanel graph={graph} selectedId={null} revision={{ kind: 'head' }} onOpenSource={vi.fn()} onClose={vi.fn()} />,
    )
    expect(container?.textContent).toContain('not configured')
    expect(container?.textContent).toContain('read-only explorer is unaffected')
    expect(container?.querySelector('textarea')?.disabled).toBe(true)
  })

  it('sends the pinned revision, renders verified sources, and navigates on click', async () => {
    const source = {
      experiment_id: 'baseline',
      commit: COMMIT_A,
      path: 'experiment.md',
      title: 'Baseline',
      status: 'full' as const,
      detail: 'entire file',
      truncated: false,
    }
    const response: ChatResponse = {
      answer: 'Baseline reported **0.50** score.',
      sources: [source],
      dropped_sources: [],
      tool_calls: [],
      steps: 2,
      incomplete: false,
      warnings: [],
      usage: { prompt_tokens: 120, completion_tokens: 25, total_tokens: 145, reported: true },
    }
    const calls: { url: string; init?: RequestInit }[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init })
        return url === '/api/chat/status' ? jsonResponse(enabledStatus) : jsonResponse(response)
      }),
    )
    const onOpenSource = vi.fn()
    await mount(
      <ChatPanel
        graph={graph}
        selectedId="baseline"
        revision={{ kind: 'pinned', commit: COMMIT_A }}
        onOpenSource={onOpenSource}
        onClose={vi.fn()}
      />,
    )
    expect(container?.textContent).toContain(`baseline @ ${COMMIT_A.slice(0, 12)}`)

    const textarea = container!.querySelector('textarea')!
    await act(async () => setValue(textarea, 'What did this establish?'))
    const form = container!.querySelector('form')!
    await act(async () => {
      form.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })

    const chatCall = calls.find((c) => c.url === '/api/chat')!
    expect(JSON.parse(String(chatCall.init?.body))).toEqual({
      messages: [{ role: 'user', content: 'What did this establish?' }],
      experiment_id: 'baseline',
      commit: COMMIT_A,
      profile: null,
    })
    await settleFeatures(container!)
    expect(container?.querySelector('.chat-message--assistant strong')?.textContent).toBe('0.50')
    expect(container?.textContent).toContain('120 prompt + 25 completion (145 total) tokens')

    const sourceButton = container!.querySelector<HTMLButtonElement>('.chat-source')!
    await act(async () => click(sourceButton))
    expect(onOpenSource).toHaveBeenCalledWith(source)
  })

  it('switches between configured model profiles in the GUI', async () => {
    const multiStatus: ChatStatus = {
      ...enabledStatus,
      model: 'sabi-noema-1.5',
      destination: 'hosted',
      allow_hosted: true,
      active_profile: 'default',
      profiles: [
        {
          id: 'default',
          label: 'Sabi-Noema 1.5',
          model: 'sabi-noema-1.5',
          base_url: 'https://example.modal.run/v1',
          destination: 'hosted',
        },
        {
          id: 'ollama',
          label: 'Qwen 2.5 3B (local)',
          model: 'qwen2.5:3b',
          base_url: 'http://127.0.0.1:11434/v1',
          destination: 'local',
        },
      ],
    }
    const response: ChatResponse = {
      answer: 'Local answer.',
      sources: [],
      dropped_sources: [],
      tool_calls: [],
      steps: 1,
      incomplete: false,
      warnings: [],
      usage: null,
      model: 'qwen2.5:3b',
    }
    const store = new Map<string, string>()
    const storageMock = {
      getItem: (key: string) => store.get(key) ?? null,
      setItem: (key: string, value: string) => void store.set(key, value),
      removeItem: (key: string) => void store.delete(key),
    }
    Object.defineProperty(window, 'localStorage', { value: storageMock, configurable: true })
    const calls: { url: string; init?: RequestInit }[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string, init?: RequestInit) => {
        calls.push({ url, init })
        return url === '/api/chat/status' ? jsonResponse(multiStatus) : jsonResponse(response)
      }),
    )
    await mount(
      <ChatPanel graph={graph} selectedId={null} revision={{ kind: 'head' }} onOpenSource={vi.fn()} onClose={vi.fn()} />,
    )
    const select = container!.querySelector<HTMLSelectElement>('select[aria-label="Copilot model"]')!
    expect(select).toBeTruthy()
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['default', 'ollama'])

    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(select), 'value')?.set
    await act(async () => {
      setter?.call(select, 'ollama')
      select.dispatchEvent(new Event('change', { bubbles: true }))
    })
    expect(storageMock.getItem('scientist.chat.profile')).toBe('ollama')

    await act(async () => setValue(container!.querySelector('textarea')!, 'switch check'))
    await act(async () => {
      container!.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    const chatCall = calls.find((c) => c.url === '/api/chat')!
    expect(JSON.parse(String(chatCall.init?.body)).profile).toBe('ollama')
    expect(container?.textContent).toContain('[qwen2.5:3b]')
  })

  it('marks partially delivered sources with a partial badge and detail tooltip', async () => {
    const response: ChatResponse = {
      answer: 'Only part of the file fit in the budget.',
      sources: [
        {
          experiment_id: 'double-q',
          commit: COMMIT_B,
          path: 'experiment.md',
          title: 'Double Q',
          status: 'partial',
          detail: 'lines 1-10 of 100 (budget-truncated)',
          truncated: true,
        },
      ],
      dropped_sources: [],
      tool_calls: [],
      steps: 1,
      incomplete: false,
      warnings: [],
      usage: null,
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) =>
        url === '/api/chat/status' ? jsonResponse(enabledStatus) : jsonResponse(response),
      ),
    )
    await mount(
      <ChatPanel graph={graph} selectedId={null} revision={{ kind: 'head' }} onOpenSource={vi.fn()} onClose={vi.fn()} />,
    )
    await act(async () => setValue(container!.querySelector('textarea')!, 'partial?'))
    await act(async () => {
      container!.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    const badge = container!.querySelector('.chat-source .badge')
    expect(badge?.textContent).toBe('partial')
    expect(container!.querySelector<HTMLButtonElement>('.chat-source')?.title).toContain('budget-truncated')
  })

  it('escapes untrusted HTML in user and assistant messages', async () => {
    const response: ChatResponse = {
      answer: '<script>alert("x")</script><img src="x" onerror="alert(1)"> safe text',
      sources: [],
      dropped_sources: [],
      tool_calls: [],
      steps: 1,
      incomplete: false,
      warnings: [],
      usage: null,
    }
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) =>
        url === '/api/chat/status' ? jsonResponse(enabledStatus) : jsonResponse(response),
      ),
    )
    await mount(
      <ChatPanel graph={graph} selectedId={null} revision={{ kind: 'head' }} onOpenSource={vi.fn()} onClose={vi.fn()} />,
    )
    await act(async () => setValue(container!.querySelector('textarea')!, '<b>bold?</b>'))
    await act(async () => {
      container!.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    await settleFeatures(container!)
    expect(container?.querySelector('script')).toBeNull()
    expect(container?.querySelector('img')).toBeNull()
    expect(container?.querySelector('.chat-message--user b')).toBeNull()
    expect(container?.textContent).toContain('safe text')
  })

  it('cancels an in-flight request and surfaces provider errors', async () => {
    let rejectChat: ((err: Error) => void) | null = null
    vi.stubGlobal(
      'fetch',
      vi.fn((url: string) => {
        if (url === '/api/chat/status') return Promise.resolve(jsonResponse(enabledStatus))
        return new Promise<Response>((_resolve, reject) => {
          rejectChat = reject
        })
      }),
    )
    await mount(
      <ChatPanel graph={graph} selectedId={null} revision={{ kind: 'head' }} onOpenSource={vi.fn()} onClose={vi.fn()} />,
    )
    await act(async () => setValue(container!.querySelector('textarea')!, 'slow question'))
    await act(async () => container!.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true })))
    const cancelButton = Array.from(container!.querySelectorAll('button')).find((b) => b.textContent === 'Cancel')!
    await act(async () => {
      click(cancelButton)
      rejectChat?.(new DOMException('Aborted', 'AbortError'))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(container?.textContent).toContain('[cancelled]')

    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) =>
        url === '/api/chat/status'
          ? jsonResponse(enabledStatus)
          : jsonResponse({ error: { code: 'chat_provider_error', message: 'connection refused' } }, 502),
      ),
    )
    await act(async () => setValue(container!.querySelector('textarea')!, 'again'))
    await act(async () => {
      container!.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }))
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(container?.textContent).toContain('[chat_provider_error] connection refused')
  })
})

describe('FilePanel source preview', () => {
  it('opens a requested committed file at the exact pinned revision', async () => {
    const calls: string[] = []
    vi.stubGlobal(
      'fetch',
      vi.fn(async (url: string) => {
        calls.push(url)
        if (url.includes('/files')) {
          return jsonResponse({ commit: COMMIT_A, files: [{ path: 'experiment.md', size: 10, kind: 'file' }] })
        }
        return jsonResponse({ path: 'experiment.md', commit: COMMIT_A, content: 'historical journal' })
      }),
    )
    await mount(
      <FilePanel
        experimentId="baseline"
        revision={{ kind: 'pinned', commit: COMMIT_A }}
        requestedFile={{ path: 'experiment.md', commit: COMMIT_A, nonce: 1 }}
      />,
    )
    await settleFeatures(container!)
    expect(calls.some((u) => u.includes('/file?') && u.includes(`commit=${COMMIT_A}`) && u.includes('path=experiment.md'))).toBe(true)
    expect(container?.textContent).toContain('historical journal')
  })
})
