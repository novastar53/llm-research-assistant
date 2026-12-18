import { useEffect, useRef, useState } from 'react'

import { api, isAbortError, toApiError } from './api'
import { buildChatHistory } from './chatHistory'
import { renderMarkdown } from './markdown'
import type { Revision } from './state'
import type { ApiError, ChatResponse, ChatSource, ChatStatus, Graph } from './types'

interface DisplayMessage {
  role: 'user' | 'assistant'
  content: string
  contextLabel: string
  contextExperimentId: string | null
  contextCommit: string | null
  response?: ChatResponse
}

interface ChatPanelProps {
  graph: Graph
  selectedId: string | null
  revision: Revision
  onOpenSource: (source: ChatSource) => void
  onClose: () => void
}

export function describeContext(graph: Graph, selectedId: string | null, revision: Revision) {
  const node = graph.nodes.find((item) => item.manifest.id === selectedId)
  if (!node) {
    return {
      label: 'Repository-wide (no experiment selected)',
      short: 'Repository-wide',
      experimentId: null as string | null,
      commit: null as string | null,
      pinned: false,
    }
  }
  const pinned = revision.kind === 'pinned'
  const commit = pinned ? revision.commit : node.commit
  return {
    label: `${node.manifest.id} @ ${commit.slice(0, 12)}${pinned ? ' (historical)' : ' (HEAD)'}`,
    short: `${node.manifest.id} @ ${commit.slice(0, 12)}`,
    experimentId: node.manifest.id,
    commit,
    pinned,
  }
}

/**
 * Ephemeral, read-only research copilot sidebar. Conversations live only in
 * component state (never written to Git or localStorage), and assistant
 * markdown goes through the same sanitized renderer as file previews.
 */
const PROFILE_STORAGE_KEY = 'scientist.chat.profile'

function readSavedProfile(): string | null {
  try {
    const storage = window.localStorage
    return storage && typeof storage.getItem === 'function'
      ? storage.getItem(PROFILE_STORAGE_KEY)
      : null
  } catch {
    return null
  }
}

function saveProfile(id: string) {
  try {
    const storage = window.localStorage
    if (storage && typeof storage.setItem === 'function') {
      storage.setItem(PROFILE_STORAGE_KEY, id)
    }
  } catch {
    // storage may be unavailable in private browsing; selection still works in-memory
  }
}

export function ChatPanel({ graph, selectedId, revision, onOpenSource, onClose }: ChatPanelProps) {
  const [status, setStatus] = useState<ChatStatus | null>(null)
  const [statusError, setStatusError] = useState<ApiError | null>(null)
  const [selectedProfile, setSelectedProfile] = useState<string | null>(readSavedProfile)
  const [messages, setMessages] = useState<DisplayMessage[]>([])
  const [input, setInput] = useState('')
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const abortRef = useRef<AbortController | null>(null)
  const scrollRef = useRef<HTMLDivElement | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    api
      .chatStatus(controller.signal)
      .then(setStatus)
      .catch((err: unknown) => {
        if (!isAbortError(err)) setStatusError(toApiError(err))
      })
    return () => controller.abort()
  }, [])

  useEffect(() => () => abortRef.current?.abort(), [])

  useEffect(() => {
    if (scrollRef.current) scrollRef.current.scrollTop = scrollRef.current.scrollHeight
  }, [messages, loading])

  const context = describeContext(graph, selectedId, revision)
  const disabled = Boolean(statusError) || (status !== null && !status.enabled)
  const profiles = status?.profiles ?? []
  const activeProfile =
    profiles.find((p) => p.id === selectedProfile) ??
    profiles.find((p) => p.id === status?.active_profile) ??
    profiles[0] ??
    null

  const send = () => {
    const text = input.trim()
    if (!text || loading || disabled) return
    const history = buildChatHistory(messages)
    const nextMessages = [
      ...messages,
      {
        role: 'user' as const,
        content: text,
        contextLabel: context.label,
        contextExperimentId: context.experimentId,
        contextCommit: context.commit,
      },
    ].slice(-20)
    setMessages(nextMessages)
    setInput('')
    setError(null)
    setLoading(true)
    const controller = new AbortController()
    abortRef.current = controller
    api
      .chat(
        {
          messages: [
            ...history,
            { role: 'user', content: text },
          ],
          experiment_id: context.experimentId,
          commit: context.commit,
          profile: activeProfile?.id ?? null,
        },
        controller.signal,
      )
      .then((response) => {
        setMessages((current) => [
          ...current,
          {
            role: 'assistant' as const,
            content: response.answer,
            contextLabel: context.label,
            contextExperimentId: context.experimentId,
            contextCommit: context.commit,
            response,
          },
        ].slice(-20))
      })
      .catch((err: unknown) => {
        if (!isAbortError(err)) {
          setError(toApiError(err))
        }
      })
      .finally(() => {
        if (abortRef.current === controller) setLoading(false)
      })
  }

  const cancel = () => {
    abortRef.current?.abort()
    setLoading(false)
    setError({ code: 'cancelled', message: 'Request cancelled; no repository changes were made.' })
  }

  return (
    <aside className="chat-panel" aria-label="Research copilot">
      <header className="chat-panel__header">
        <div>
          <h2>Research Copilot</h2>
          <div className="chat-panel__status" title={status?.base_url ?? undefined}>
            {statusError ? (
              <span className="badge badge--stale">status unavailable</span>
            ) : status === null ? (
              <span className="badge">checking…</span>
            ) : status.enabled ? (
              <>
                <span
                  className={`status-dot status-dot--${activeProfile?.destination ?? status.destination}`}
                  aria-hidden="true"
                />
                {profiles.length > 1 ? (
                  <select
                    className="chat-panel__model-select"
                    aria-label="Copilot model"
                    value={activeProfile?.id ?? ''}
                    disabled={loading}
                    onChange={(event) => {
                      setSelectedProfile(event.target.value)
                      saveProfile(event.target.value)
                    }}
                  >
                    {profiles.map((profile) => (
                      <option key={profile.id} value={profile.id} title={profile.base_url}>
                        {profile.label} ({profile.destination})
                      </option>
                    ))}
                  </select>
                ) : (
                  <>
                    <span className="mono">{status.model}</span>
                    <span className="badge">{status.destination}</span>
                  </>
                )}
              </>
            ) : (
              <span className="badge">not configured</span>
            )}
          </div>
        </div>
        <div className="chat-panel__header-actions">
          {messages.length > 0 && (
            <button onClick={() => setMessages([])} disabled={loading} title="Clear ephemeral chat history">
              Clear
            </button>
          )}
          <button className="chat-panel__close" onClick={onClose} title="Close copilot" aria-label="Close copilot">
            ×
          </button>
        </div>
      </header>

      <div className="chat-panel__context" title={context.commit ?? undefined}>
        Context: <span className="mono">{context.label}</span>
        {context.pinned && <span className="badge badge--pinned">pinned</span>}
      </div>

      <div className="chat-panel__messages" ref={scrollRef}>
        {disabled && (
          <div className="chat-panel__notice">
            <p>Copilot is not configured on this server. The read-only explorer is unaffected.</p>
            <p className="muted">
              Start a local model in Ollama and restart with{' '}
              <code>scientist serve --chat --chat-model qwen2.5:3b</code>. Hosted endpoints require{' '}
              <code>--chat-allow-hosted</code>.
            </p>
            {statusError && (
              <p className="error">
                [{statusError.code}] {statusError.message}
              </p>
            )}
          </div>
        )}
        {!disabled && messages.length === 0 && (
          <p className="muted">
            Ask about the selected experiment, compare sibling branches, trace pinned parent evidence,
            or find unexplored follow-ups. Only committed files are read.
          </p>
        )}
        {messages.map((msg, index) => (
          <div key={index} className={`chat-message chat-message--${msg.role}`}>
            <div className="chat-message__meta">
              {msg.role === 'user' ? 'You' : 'Copilot'}
              {msg.role === 'assistant' && msg.response?.model && (
                <span className="mono"> [{msg.response.model}]</span>
              )}{' '}
              <span className="muted">· {msg.contextLabel}</span>
            </div>
            {msg.role === 'assistant' ? (
              <div
                className="markdown-preview chat-message__body"
                dangerouslySetInnerHTML={{ __html: renderMarkdown(msg.content) }}
              />
            ) : (
              <p className="chat-message__body">{msg.content}</p>
            )}
            {msg.response && (
              <>
                {msg.response.warnings.map((warning, wIndex) => (
                  <p key={wIndex} className="chat-message__warning">
                    {warning}
                  </p>
                ))}
                {msg.response.dropped_sources.length > 0 && (
                  <p className="chat-message__warning">
                    {msg.response.dropped_sources.length} citation(s) omitted because the file was not
                    read at that exact revision in this session.
                  </p>
                )}
                {msg.response.sources.length > 0 && (
                  <ul className="chat-sources">
                    {msg.response.sources.map((source) => (
                      <li key={`${source.experiment_id}-${source.commit}-${source.path}`}>
                        <button
                          className="chat-source"
                          title={`${source.experiment_id} · ${source.path} @ ${source.commit}${source.detail ? ` (${source.detail})` : ''}`}
                          onClick={() => onOpenSource(source)}
                        >
                          <span className="chat-source__exp">{source.experiment_id}</span>
                          <span className="mono">{source.path}</span>
                          <span className="mono muted">@{source.commit.slice(0, 12)}</span>
                          {source.status === 'partial' && <span className="badge">partial</span>}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
                {msg.response.usage?.reported && (
                  <div className="chat-message__usage muted">
                    {msg.response.steps} step(s) · {msg.response.usage.prompt_tokens} prompt +{' '}
                    {msg.response.usage.completion_tokens} completion ({msg.response.usage.total_tokens} total) tokens
                  </div>
                )}
              </>
            )}
          </div>
        ))}
        {loading && <p className="muted">Reading committed evidence…</p>}
        {error && (
          <p className="error" role="alert">
            [{error.code}] {error.message}
          </p>
        )}
      </div>

      <form
        className="chat-panel__input"
        onSubmit={(event) => {
          event.preventDefault()
          send()
        }}
      >
        <textarea
          aria-label="Ask the research copilot"
          rows={3}
          value={input}
          disabled={disabled}
          placeholder={disabled ? 'Copilot is not configured' : 'Ask about the research graph…'}
          onChange={(event) => setInput(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === 'Enter' && !event.shiftKey) {
              event.preventDefault()
              send()
            }
          }}
        />
        <div className="chat-panel__actions">
          <span className="muted">Ephemeral · read-only</span>
          {loading ? (
            <button type="button" onClick={cancel}>
              Cancel
            </button>
          ) : (
            <button type="submit" disabled={disabled || !input.trim()}>
              Send
            </button>
          )}
        </div>
      </form>
    </aside>
  )
}
