// The parts of a chat answer: its text, and the drafts in it. A draft is a
// fenced code block with no language (or `text`): the chat is told to put
// each draft of a post alone in one, so the side column can offer to take it
// to the share field. A block that names another language is code, and stays
// with the text.

export interface AnswerPart {
  kind: 'text' | 'draft'
  text: string
}

const FENCE = /^```[ \t]*(text|txt|plain|plaintext)?[ \t]*\r?\n([\s\S]*?)\r?\n?```[ \t]*$/gim

export const answerParts = (content: string): AnswerPart[] => {
  const parts: AnswerPart[] = []
  const push = (kind: AnswerPart['kind'], text: string) => {
    if (text.trim()) parts.push({ kind, text: kind === 'draft' ? text.trim() : text })
  }
  let from = 0
  for (const match of (content || '').matchAll(FENCE)) {
    push('text', content.slice(from, match.index))
    push('draft', match[2])
    from = match.index + match[0].length
  }
  push('text', (content || '').slice(from))
  return parts
}
