// A conversation of the side column as Markdown, for the clipboard: what was
// said, and what one needs to judge it later. What it was about (with the
// link or id that finds it again), when, and what answered each message.
// Everything is read as text or a number: a stored conversation and the
// subject's own data may hold anything.

export interface ExportedMessage {
  role: 'user' | 'assistant'
  content: string
  /** When the message was sent or answered (ISO 8601); older messages have none. */
  at?: string
  tool_calls?: unknown[]
  tool_execution_errors?: number
  timing_ms?: number
  llm?: {
    provider: string
    model: string
    catalog_entry?: string
    endpoint?: string
    served_model?: string
    llm_turns?: number
    prompt_tokens?: number
    completion_tokens?: number
  }
}

export interface ExportedConversation {
  contextType: 'article' | 'issue'
  entityId: string
  entityData: Record<string, unknown>
  messages: ExportedMessage[]
  sessionId?: string | null
  /** The address of the page with the subject open. */
  pageUrl?: string
  appVersion?: string
  copiedAt: Date
}

const str = (value: unknown): string => (typeof value === 'string' ? value.trim() : '')

// One line, whatever the value held: a list item must not break.
const line = (value: unknown): string => str(value).replaceAll(/\s+/g, ' ')

// The summary of a feed is often HTML; the copy is text.
const plain = (value: unknown): string =>
  line(
    // A space before each tag: paragraphs and line breaks must not run together.
    new DOMParser().parseFromString(str(value).replaceAll('<', ' <'), 'text/html').body.textContent
  )

const isoTime = (value: unknown): string => {
  const text = str(value)
  if (!text) return ''
  const time = new Date(text)
  return Number.isNaN(time.getTime()) ? text : time.toISOString()
}

const records = (value: unknown): Record<string, unknown>[] =>
  Array.isArray(value)
    ? value.filter((v): v is Record<string, unknown> => !!v && typeof v === 'object')
    : []

const namedOne = (item: Record<string, unknown>): string => {
  const title = line(item.title)
  const id = line(item.id ?? item._id)
  if (!id) return title
  return title ? `${title} (\`${id}\`)` : `\`${id}\``
}

const named = (items: Record<string, unknown>[]): string =>
  items.map(namedOne).filter(Boolean).join(', ')

type Row = [label: string, value: string]

// Only the rows that have something to say.
const listed = (rows: Row[]): string[] =>
  rows.filter(([, value]) => value).map(([label, value]) => `- ${label}: ${value}`)

const articleRows = (conversation: ExportedConversation): Row[] => {
  const data = conversation.entityData
  return [
    ['Subject', 'article'],
    ['Source', line(data.feed_title)],
    ['Published', isoTime(data.published)],
    ['Link', line(data.link) || conversation.entityId],
    ['Feed', line(data.feed_url)],
    ['Events and trends', named(records(data.issues))],
    ['Summary', plain(data.summary)],
  ]
}

const issueRows = (conversation: ExportedConversation): Row[] => {
  const data = conversation.entityData
  const members = records(data.members)
  const articles = members.filter((m) => m.type === 'article').length
  const issues = members.filter((m) => m.type === 'issue').length
  const origin = line(data.origin)
  const counts = [articles ? `${articles} article(s)` : '', issues ? `${issues} issue(s)` : '']
  return [
    ['Subject', line(data.kind) || 'issue'],
    ['Id', `\`${conversation.entityId}\``],
    ['Status', line(data.status)],
    ['Origin', origin ? `\`${origin}\`` : ''],
    ['Created', isoTime(data.created_at)],
    ['Members', counts.filter(Boolean).join(', ')],
    ['Part of', named(records(data.parent_issues))],
    ['Description', plain(data.description)],
  ]
}

const PROVIDER_NAMES: Record<string, string> = {
  ollama: 'Ollama',
  openai: 'OpenAI',
  gemini: 'Gemini',
  aisa: 'AISA',
}

/**
 * What answered a message, as rows in the order one asks: what, where, how
 * much. The "i" of an answer shows these rows, and the copy lists the same.
 */
export const answerDetails = (message: ExportedMessage): Row[] => {
  const llm = message.llm
  if (!llm) return []
  const catalog = llm.catalog_entry === 'default' ? 'environment default' : llm.catalog_entry
  const tokens = llm.prompt_tokens || llm.completion_tokens
  const rows: Row[] = [
    ['Model', llm.model],
    ['Answered as', llm.served_model ?? ''],
    ['Provider', PROVIDER_NAMES[llm.provider] || llm.provider],
    ['Endpoint', llm.endpoint ?? ''],
    ['Model catalog', catalog ?? ''],
    ['Model calls', llm.llm_turns ? String(llm.llm_turns) : ''],
    ['Tokens', tokens ? `${llm.prompt_tokens ?? 0} in, ${llm.completion_tokens ?? 0} out` : ''],
    ['Time', message.timing_ms ? `${(message.timing_ms / 1000).toFixed(1)} s` : ''],
  ]
  return rows.filter(([, value]) => value)
}

const toolNames = (message: ExportedMessage): string =>
  records(message.tool_calls)
    .map((call) => {
      const name = line(call.name) || 'tool'
      return call.status === 'error' ? `${name} (failed)` : name
    })
    .join(', ')

// Under an answer in the copy: the rows of its "i", then the tools it called.
const answerRows = (message: ExportedMessage): Row[] => [
  ...answerDetails(message),
  ['Tools', toolNames(message)],
]

const modelsOf = (messages: ExportedMessage[]): string =>
  [...new Set(messages.map((m) => m.llm?.served_model || m.llm?.model || '').filter(Boolean))].join(
    ', '
  )

const messageBlock = (message: ExportedMessage): string[] => {
  const who = message.role === 'user' ? 'You' : 'Moirai'
  const at = isoTime(message.at)
  const details = message.role === 'assistant' ? listed(answerRows(message)) : []
  return [
    '',
    `### ${who}${at ? ` · ${at}` : ''}`,
    '',
    str(message.content),
    ...(details.length ? ['', ...details] : []),
  ]
}

/** The conversation as Markdown: its subject, its own details, then the messages. */
export const conversationMarkdown = (conversation: ExportedConversation): string => {
  const { messages } = conversation
  // A conversation begun before messages had a time does not say when it began.
  const title = line(conversation.entityData.title) || conversation.entityId
  const subject =
    conversation.contextType === 'article' ? articleRows(conversation) : issueRows(conversation)
  const about: Row[] = [
    ['Started', isoTime(messages[0]?.at)],
    ['Copied', conversation.copiedAt.toISOString()],
    ['Messages', String(messages.length)],
    ['Models', modelsOf(messages)],
    ['Conversation id', conversation.sessionId ? `\`${conversation.sessionId}\`` : ''],
    ['Opened at', line(conversation.pageUrl)],
    ['Moirai', conversation.appVersion ? `v${conversation.appVersion}` : ''],
  ]
  const out = [
    `# ${title}`,
    '',
    ...listed(subject),
    '',
    '## Conversation',
    '',
    ...listed(about),
    ...messages.flatMap(messageBlock),
  ]
  return `${out.join('\n')}\n`
}

/** Puts text on the clipboard; false when the browser refuses. */
export const copyText = async (text: string): Promise<boolean> => {
  try {
    await navigator.clipboard.writeText(text)
    return true
  } catch {
    // Without a secure context (plain http on a home network) there is no
    // clipboard API; the older way still works there.
    const focused = document.activeElement
    const area = document.createElement('textarea')
    area.value = text
    area.setAttribute('readonly', '')
    area.style.position = 'fixed'
    area.style.opacity = '0'
    document.body.appendChild(area)
    area.select()
    try {
      return document.execCommand('copy')
    } catch {
      return false
    } finally {
      area.remove()
      // The reader goes on from the button, not from the top of the page.
      if (focused instanceof HTMLElement) focused.focus()
    }
  }
}
