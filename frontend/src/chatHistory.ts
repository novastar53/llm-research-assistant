import type { ChatTurn } from './types'

export interface HistoryMessage {
  role: 'user' | 'assistant'
  content: string
  contextExperimentId: string | null
  contextCommit: string | null
}

export const MAX_HISTORY_MESSAGES = 10
export const MAX_HISTORY_CHARS = 24_000

/**
 * Bound ephemeral conversation history by message count and characters,
 * keeping the newest turns and preserving the exact experiment/revision
 * context under which each earlier turn was asked and answered.
 */
export function buildChatHistory(
  messages: HistoryMessage[],
  maxMessages: number = MAX_HISTORY_MESSAGES,
  maxChars: number = MAX_HISTORY_CHARS,
): ChatTurn[] {
  const recent: ChatTurn[] = []
  let used = 0
  for (let index = messages.length - 1; index >= 0 && recent.length < maxMessages; index--) {
    const msg = messages[index]
    const prefix = msg.contextExperimentId
      ? `[Explorer context: ${msg.contextExperimentId} @ ${msg.contextCommit ?? 'HEAD'}]\n`
      : '[Explorer context: repository-wide]\n'
    const room = Math.max(0, maxChars - prefix.length - 64)
    const body = msg.content.length > room ? `${msg.content.slice(0, room)}\n[truncated]` : msg.content
    const content = `${prefix}${body}`
    const cost = content.length + 32
    if (recent.length > 0 && used + cost > maxChars) break
    recent.push({ role: msg.role, content })
    used += cost
  }
  return recent.reverse()
}
