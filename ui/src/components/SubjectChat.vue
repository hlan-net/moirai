<script setup lang="ts">
// The conversation about one subject of the Stream page's side column (#376):
// an article or an issue. The subject is the chat's context, so the reader
// never names it. The conversation is stored in the chat history and found
// again by its subject, so opening the same subject continues it.
import { computed, nextTick, ref, useId, watch } from 'vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import { authFetch } from '../utils/authFetch'
import { answerDetails, conversationMarkdown, copyText } from '../utils/conversationExport'
import { answerParts } from '../utils/chatDrafts'

// What answered a message, as POST /api/chat tells it. Kept with the message,
// so a conversation opened again still says what each answer came from.
interface AnsweredBy {
  provider: string
  model: string
  catalog_entry?: string
  endpoint?: string
  served_model?: string
  llm_turns?: number
  prompt_tokens?: number
  completion_tokens?: number
}

interface ChatMessage {
  role: 'user' | 'assistant'
  content: string
  // When it was sent or answered; a message stored before the copy has none.
  at?: string
  tool_calls?: unknown[]
  tool_execution_errors?: number
  timing_ms?: number
  llm?: AnsweredBy
}

const props = defineProps<{
  contextType: 'article' | 'issue'
  entityId: string
  entityData: Record<string, unknown>
  placeholder: string
  // The reader can share this subject to Bluesky: a draft in an answer then
  // has a button that takes it to the share field.
  canShare?: boolean
}>()

const emit = defineEmits<{
  // The assistant used tools in its last answer; the subject may have changed.
  toolsUsed: []
  // The reader chose a draft of an answer as the text of a post.
  usePost: [text: string]
}>()

// Several conversations can be on the page; each names its own parts.
const chatId = useId()
const messages = ref<ChatMessage[]>([])
const input = ref('')
const loading = ref(false)
const restoring = ref(false)
const sessionId = ref<string | null>(null)
// The scrolling area: the subject's own text (the slot) and the messages.
const scroller = ref<HTMLElement | null>(null)

// Every load and send belongs to the subject it started on. If the reader
// has moved to another subject meanwhile, its result is dropped.
let generation = 0

const contextPayload = () => ({
  type: props.contextType,
  entity_id: props.entityId,
  entity_data: props.entityData,
})

const stripInternalReminders = (content: string) =>
  content.replace(/<system-reminder>[\s\S]*?<\/system-reminder>/gi, '').trim()

const renderMarkdown = (content: string) =>
  DOMPurify.sanitize(marked.parse(content || '') as string)

// Only what the page shows is taken from the answer, and only as text or a
// number: a stored conversation may hold anything.
const str = (value: unknown) => (typeof value === 'string' ? value.trim() : '')
const count = (value: unknown) =>
  typeof value === 'number' && Number.isFinite(value) && value > 0 ? value : undefined

const answeredBy = (raw: unknown): AnsweredBy | undefined => {
  if (!raw || typeof raw !== 'object') return undefined
  const llm = raw as Record<string, unknown>
  const provider = str(llm.provider)
  const model = str(llm.model)
  if (!provider && !model) return undefined
  return {
    provider,
    model,
    catalog_entry: str(llm.catalog_entry) || undefined,
    endpoint: str(llm.endpoint) || undefined,
    served_model: str(llm.served_model) || undefined,
    llm_turns: count(llm.llm_turns),
    prompt_tokens: count(llm.prompt_tokens),
    completion_tokens: count(llm.completion_tokens),
  }
}

// The answers whose details are open, by their place in the conversation.
const openDetails = ref(new Set<number>())
const toggleDetails = (index: number) => {
  const open = new Set(openDetails.value)
  if (!open.delete(index)) open.add(index)
  openDetails.value = open
}

// The whole conversation to the clipboard, with what it was about and what
// answered: something to keep beside one's notes, or to paste elsewhere.
const copyState = ref<'idle' | 'copied' | 'failed'>('idle')
let copyTimer: ReturnType<typeof setTimeout> | undefined

const COPY_LABELS = { idle: 'Copy conversation', copied: 'Copied', failed: 'Could not copy' }
const copyLabel = computed(() => COPY_LABELS[copyState.value])

const copyConversation = async () => {
  const text = conversationMarkdown({
    contextType: props.contextType,
    entityId: props.entityId,
    entityData: props.entityData,
    messages: messages.value,
    sessionId: sessionId.value,
    pageUrl: window.location.href,
    appVersion: __APP_VERSION__,
    copiedAt: new Date(),
  })
  copyState.value = (await copyText(text)) ? 'copied' : 'failed'
  clearTimeout(copyTimer)
  copyTimer = setTimeout(() => (copyState.value = 'idle'), 2500)
}

const scrollToEnd = async () => {
  await nextTick()
  if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight
}

// A new subject starts from its own text, at the top.
const scrollToStart = () => {
  if (scroller.value) scroller.value.scrollTop = 0
}

const restore = async () => {
  const mine = ++generation
  messages.value = []
  openDetails.value = new Set()
  copyState.value = 'idle'
  sessionId.value = null
  input.value = ''
  loading.value = false
  restoring.value = true
  scrollToStart()
  try {
    const params = new URLSearchParams({
      context_type: props.contextType,
      entity_id: props.entityId,
    })
    const response = await authFetch(`/api/chat/history?${params.toString()}`)
    if (mine !== generation || !response.ok) return
    const sessions = await response.json()
    const latest = Array.isArray(sessions) ? sessions[0] : null
    if (!latest) return
    sessionId.value = latest._id
    messages.value = (Array.isArray(latest.messages) ? latest.messages : [])
      .filter((m: ChatMessage) => (m.role === 'user' || m.role === 'assistant') && m.content)
      .map((m: ChatMessage) => ({ ...m, llm: answeredBy(m.llm) }))
    void scrollToEnd()
  } catch (error) {
    if (mine === generation) console.error('Failed to load the conversation:', error)
  } finally {
    if (mine === generation) restoring.value = false
  }
}

const ensureSession = async (firstMessage: string, context: object, mine: number) => {
  if (sessionId.value) return
  const response = await authFetch('/api/chat/history', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ title: firstMessage.slice(0, 60), context }),
  })
  if (!response.ok) return
  const created = await response.json()
  // The session belongs to the subject it was created for.
  if (mine === generation) sessionId.value = created._id
}

const sessionModel = () => {
  const llm = [...messages.value].reverse().find((m) => m.llm)?.llm
  return llm ? { model: llm.served_model || llm.model, llm_endpoint: llm.provider } : {}
}

const persist = async (context: object) => {
  if (!sessionId.value) return
  try {
    await authFetch(`/api/chat/history/${sessionId.value}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      // The session names the model of its latest answer, as the export shows it.
      body: JSON.stringify({ messages: messages.value, context, ...sessionModel() }),
    })
  } catch (error) {
    console.error('Failed to save the conversation:', error)
  }
}

const send = async () => {
  const text = input.value.trim()
  if (!text || loading.value || restoring.value) return
  // The subject of this message is fixed here: every request below uses this
  // context, and stops if the reader has moved to another subject meanwhile.
  const mine = generation
  const context = contextPayload()
  const history = messages.value.map(({ role, content }) => ({ role, content }))
  input.value = ''
  messages.value.push({ role: 'user', content: text, at: new Date().toISOString() })
  loading.value = true
  void scrollToEnd()

  let usedTools = false
  try {
    await ensureSession(text, context, mine)
    if (mine !== generation) return
    // No model or provider is sent: the server uses the deployment's chat model.
    const response = await authFetch('/api/chat', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text, history, context }),
    })
    if (mine !== generation) return
    if (response.ok) {
      const payload = await response.json()
      const toolCalls = Array.isArray(payload.tool_calls) ? payload.tool_calls : []
      usedTools = toolCalls.length > 0
      messages.value.push({
        role: 'assistant',
        content: stripInternalReminders(payload.response || ''),
        at: new Date().toISOString(),
        tool_calls: toolCalls,
        tool_execution_errors: Number(payload.tool_execution_errors || 0),
        timing_ms: Number(payload.timing_ms || 0),
        llm: answeredBy(payload.llm),
      })
    } else {
      const body = await response.text()
      messages.value.push({
        role: 'assistant',
        content: `Error: ${body || response.statusText}`,
        at: new Date().toISOString(),
      })
    }
  } catch (error) {
    if (mine !== generation) return
    messages.value.push({
      role: 'assistant',
      content: `Error: ${String(error)}`,
      at: new Date().toISOString(),
    })
  } finally {
    if (mine === generation) {
      loading.value = false
      await persist(context)
      void scrollToEnd()
      if (usedTools) emit('toolsUsed')
    }
  }
}

const onKeydown = (event: KeyboardEvent) => {
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault()
    void send()
  }
}

watch(() => `${props.contextType}:${props.entityId}`, restore, { immediate: true })
</script>

<template>
  <section class="subject-chat" aria-label="Conversation">
    <!-- One scrolling area from the header down: what the subject is, then
         the conversation about it. Only the conversation is a live region. -->
    <div ref="scroller" class="chat-scroll">
      <slot />
      <div class="chat-log" role="log" aria-live="polite">
        <p v-if="restoring" class="chat-hint">Loading the conversation…</p>
        <p v-else-if="messages.length === 0" class="chat-hint">{{ placeholder }}</p>
        <div
          v-for="(message, index) in messages"
          :key="index"
          class="chat-message"
          :class="message.role"
        >
          <div class="chat-role">
            {{ message.role === 'user' ? 'You' : 'Moirai' }}
            <button
              v-if="message.llm"
              type="button"
              class="chat-info"
              aria-label="What answered this"
              title="What answered this"
              :aria-expanded="openDetails.has(index)"
              :aria-controls="`chat-llm-${chatId}-${index}`"
              @click="toggleDetails(index)"
            >
              i
            </button>
          </div>
          <dl
            v-if="message.llm && openDetails.has(index)"
            :id="`chat-llm-${chatId}-${index}`"
            class="chat-llm"
          >
            <template v-for="[label, value] in answerDetails(message)" :key="label">
              <dt>{{ label }}</dt>
              <dd>{{ value }}</dd>
            </template>
          </dl>
          <div v-if="message.role === 'user'" class="chat-text">{{ message.content }}</div>
          <template v-else>
            <template v-for="(part, at) in answerParts(message.content)" :key="at">
              <div v-if="part.kind === 'draft'" class="chat-draft">
                <pre class="chat-draft-text">{{ part.text }}</pre>
                <button
                  v-if="canShare"
                  type="button"
                  class="chat-draft-use"
                  aria-label="Use as the Bluesky post"
                  title="Use as the Bluesky post"
                  @click="emit('usePost', part.text)"
                >
                  <svg viewBox="0 0 24 24" width="14" height="14" aria-hidden="true">
                    <path
                      d="M12 10.8c-1.087-2.114-4.046-6.053-6.798-7.995C2.566.944 1.561 1.266.902 1.565.139 1.908 0 3.08 0 3.768c0 .69.378 5.65.624 6.479.815 2.736 3.713 3.66 6.383 3.364.136-.02.275-.039.415-.056-.138.022-.276.04-.415.056-3.912.58-7.387 2.005-2.83 7.078 5.013 5.19 6.87-1.113 7.823-4.308.953 3.195 2.05 9.271 7.733 4.308 4.267-4.308 1.172-6.498-2.74-7.078a8.741 8.741 0 0 1-.415-.056c.14.017.279.036.415.056 2.67.297 5.568-.628 6.383-3.364.246-.828.624-5.79.624-6.478 0-.69-.139-1.861-.902-2.206-.659-.298-1.664-.62-4.3 1.24C16.046 4.748 13.087 8.687 12 10.8Z"
                    />
                  </svg>
                </button>
              </div>
              <div v-else class="chat-text markdown" v-html="renderMarkdown(part.text)"></div>
            </template>
          </template>
          <div v-if="message.tool_calls?.length" class="chat-meta">
            {{ message.tool_calls.length }} tool call{{ message.tool_calls.length === 1 ? '' : 's'
            }}<span v-if="message.tool_execution_errors">
              , {{ message.tool_execution_errors }} failed</span
            >
          </div>
        </div>
        <p v-if="loading" class="chat-hint">Thinking…</p>
        <p v-else-if="messages.length > 0" class="chat-copy-row">
          <button
            type="button"
            class="chat-copy"
            :class="copyState"
            :aria-label="copyLabel"
            :title="copyState === 'idle' ? 'Copy the conversation with its details' : copyLabel"
            @click="copyConversation"
          >
            <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true">
              <path v-if="copyState === 'copied'" d="M3 8.5l3.2 3.2L13 5" />
              <path v-else-if="copyState === 'failed'" d="M4 4l8 8M12 4l-8 8" />
              <template v-else>
                <rect x="5.5" y="5.5" width="8" height="8" rx="1.5" />
                <path
                  d="M10.5 3.5v-.5a1.5 1.5 0 0 0-1.5-1.5H4A1.5 1.5 0 0 0 2.5 3v5A1.5 1.5 0 0 0 4 9.5h.5"
                />
              </template>
            </svg>
          </button>
          <span class="chat-copy-said" aria-live="polite">{{
            copyState === 'idle' ? '' : copyLabel
          }}</span>
        </p>
      </div>
    </div>

    <form class="chat-form" @submit.prevent="send">
      <textarea
        v-model="input"
        class="chat-input"
        rows="2"
        aria-label="Message"
        :placeholder="placeholder"
        :disabled="restoring"
        @keydown="onKeydown"
      ></textarea>
      <button type="submit" class="chat-send" :disabled="loading || restoring || !input.trim()">
        Send
      </button>
    </form>
  </section>
</template>

<style scoped>
.subject-chat {
  display: flex;
  flex-direction: column;
  flex: 1;
  min-height: 0;
}

.chat-scroll {
  flex: 1;
  min-height: 80px;
  overflow-y: auto;
  padding-inline-end: 6px;
}

.chat-log {
  padding: 4px 2px;
}

.chat-hint {
  margin: 8px 0;
  font-size: 0.85rem;
  font-style: italic;
  opacity: 0.7;
}

.chat-message {
  margin: 0 0 12px;
}

.chat-role {
  font-size: 0.75rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  opacity: 0.7;
  display: flex;
  align-items: center;
  gap: 6px;
}

.chat-text {
  font-size: 0.9rem;
  line-height: 1.45;
  overflow-wrap: anywhere;
}

.chat-message.user .chat-text {
  white-space: pre-wrap;
}

.chat-text.markdown :deep(p) {
  margin: 0.3em 0;
}

/* An answer's headings stay the size of the column's own text. */
.chat-text.markdown :deep(h1),
.chat-text.markdown :deep(h2),
.chat-text.markdown :deep(h3),
.chat-text.markdown :deep(h4),
.chat-text.markdown :deep(h5),
.chat-text.markdown :deep(h6) {
  margin: 0.8em 0 0.3em;
  font-size: inherit;
  line-height: 1.3;
}

.chat-text.markdown :deep(ul),
.chat-text.markdown :deep(ol) {
  margin: 0.3em 0;
  padding-inline-start: 1.3em;
}

.chat-text.markdown :deep(pre) {
  overflow-x: auto;
  padding: 8px;
  border-radius: 4px;
  background: var(--button-bg);
  font-size: 0.8rem;
}

/* A draft of a post: its text as written, and the way to the share field. */
.chat-draft {
  display: flex;
  align-items: flex-start;
  gap: 6px;
  margin: 0.5em 0;
}

.chat-draft-text {
  flex: 1;
  min-width: 0;
  margin: 0;
  padding: 8px;
  border-radius: 4px;
  background: var(--button-bg);
  font: inherit;
  font-size: 0.85rem;
  line-height: 1.45;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}

.chat-draft-use {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  flex-shrink: 0;
  width: 24px;
  height: 24px;
  /* Smaller than the page's buttons on purpose; see ::after for the finger. */
  min-width: 0;
  min-height: 0;
  margin-top: 4px;
  padding: 0;
  box-shadow: none;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: inherit;
  opacity: 0.7;
  cursor: pointer;
  position: relative;
}

.chat-draft-use svg {
  fill: currentColor;
}

/* Room for a finger around the icon. */
.chat-draft-use::after {
  content: '';
  position: absolute;
  inset: -8px;
}

.chat-draft-use:hover,
.chat-draft-use:focus-visible {
  opacity: 1;
  background: var(--border-color);
}

.chat-meta {
  margin-top: 2px;
  font-size: 0.75rem;
  opacity: 0.65;
}

/* What answered: a small "i" beside the name opens it; nothing else shows. */
.chat-info {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 16px;
  height: 16px;
  /* Smaller than the page's buttons on purpose; see ::after for the finger. */
  min-width: 0;
  min-height: 0;
  padding: 0;
  box-shadow: none;
  border: 1px solid currentColor;
  border-radius: 50%;
  background: transparent;
  color: inherit;
  font: inherit;
  font-size: 0.7rem;
  font-style: italic;
  font-weight: 700;
  line-height: 1;
  text-transform: none;
  letter-spacing: 0;
  cursor: pointer;
  position: relative;
}

/* A finger needs more than 16 px: the area around the circle counts too. */
.chat-info::after {
  content: '';
  position: absolute;
  inset: -10px;
}

.chat-info:hover,
.chat-info[aria-expanded='true'] {
  background: var(--border-color);
}

.chat-llm {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: 2px 10px;
  margin: 4px 0 6px;
  padding: 4px 8px;
  border-inline-start: 2px solid var(--border-color);
  font-size: 0.75rem;
}

.chat-llm dt {
  opacity: 0.65;
}

.chat-llm dd {
  margin: 0;
  overflow-wrap: anywhere;
}

/* The copy of the conversation: a small icon after its last message. */
.chat-copy-row {
  display: flex;
  align-items: center;
  gap: 8px;
  /* The focus ring needs the room at the start. */
  margin: 0 0 8px 2px;
}

.chat-copy {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  /* Smaller than the page's buttons on purpose; see ::after for the finger. */
  min-width: 0;
  min-height: 0;
  padding: 0;
  box-shadow: none;
  border: 0;
  border-radius: 4px;
  background: transparent;
  color: inherit;
  opacity: 0.7;
  cursor: pointer;
  position: relative;
}

.chat-copy svg {
  fill: none;
  stroke: currentColor;
  stroke-width: 1.4;
  stroke-linecap: round;
  stroke-linejoin: round;
}

/* Room for a finger around the icon. */
.chat-copy::after {
  content: '';
  position: absolute;
  inset: -8px;
}

.chat-copy:hover,
.chat-copy:focus-visible,
.chat-copy.copied,
.chat-copy.failed {
  opacity: 1;
  background: var(--border-color);
}

.chat-copy-said {
  font-size: 0.75rem;
  opacity: 0.7;
}

.chat-form {
  display: flex;
  gap: 8px;
  align-items: flex-end;
  padding-top: 8px;
  border-top: 1px solid var(--border-color);
}

.chat-input {
  flex: 1;
  resize: vertical;
  min-height: 2.6em;
  padding: 6px 8px;
  border: 1px solid var(--border-color);
  border-radius: 4px;
  background: var(--input-bg);
  color: var(--input-text);
  font: inherit;
  font-size: 0.9rem;
}

.chat-send {
  padding: 8px 14px;
  font-size: 0.9rem;
}

.chat-send:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}
</style>
