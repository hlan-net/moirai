// The parts of a chat answer: its text, and the drafts in it. A draft is a
// fenced code block with no language (or `text`): the chat is told to put
// each draft of a post alone in one, so the side column can offer to take it
// to the share field. A block that names another language is code, and stays
// with the text.

export interface AnswerPart {
  kind: 'text' | 'draft'
  text: string
}

// A fence line: three backticks and, when it opens a block, its language.
const DRAFT_LANGUAGES = new Set(['', 'text', 'txt', 'plain', 'plaintext'])
const fenceOf = (line: string): string | null => {
  const trimmed = line.trim()
  return trimmed.startsWith('```') ? trimmed.slice(3).trim().toLowerCase() : null
}

// Read line by line, not with one expression over the whole answer: an
// answer is a model's text, and may open many blocks it never closes.
export const answerParts = (content: string): AnswerPart[] => {
  const parts: AnswerPart[] = []
  const push = (kind: AnswerPart['kind'], lines: string[]) => {
    const text = lines.join('\n')
    if (text.trim()) parts.push({ kind, text: kind === 'draft' ? text.trim() : text })
  }
  let text: string[] = []
  // The lines of the block that is open, and whether it is a draft.
  let block: string[] | null = null
  let opener = ''
  let isDraft = false
  for (const line of (content || '').split(/\r?\n/)) {
    const fence = fenceOf(line)
    if (block === null) {
      if (fence === null) {
        text.push(line)
      } else {
        block = []
        opener = line
        isDraft = DRAFT_LANGUAGES.has(fence)
      }
    } else if (fence === '') {
      if (isDraft) {
        push('text', text)
        push('draft', block)
        text = []
      } else {
        // Code in a named language stays with the text, fences and all.
        text.push(opener, ...block, line)
      }
      block = null
    } else {
      block.push(line)
    }
  }
  // A block that was never closed is text as it was written.
  if (block !== null) text.push(opener, ...block)
  push('text', text)
  return parts
}
