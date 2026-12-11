<script setup lang="ts">
// Sharing the side column's subject to Bluesky (#379). The server proposes a
// text; the reader reviews and edits it, and only "Post to Bluesky" sends it.
// Nothing shows unless the deployment has a Bluesky account.
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { authFetch } from '../utils/authFetch'
import { loadShareStatus } from '../utils/shareStatus'

// A Bluesky post holds 300 characters (SHARE_TEXT_MAX_CHARS in api/validation.py).
const MAX_CHARS = 300

const props = defineProps<{
  kind: 'article' | 'issue'
  // The document id of the article or the issue.
  id: string
  // What the subject is called in the text: "article", "event" or "trend".
  noun: string
}>()

type Stage = 'idle' | 'drafting' | 'review' | 'posting' | 'done'

const handle = ref<string | null>(null)
const stage = ref<Stage>('idle')
const text = ref('')
const link = ref<string | null>(null)
const error = ref('')
const postUrl = ref('')
const openButton = ref<HTMLButtonElement | null>(null)
const textArea = ref<HTMLTextAreaElement | null>(null)

let alive = true
onBeforeUnmount(() => (alive = false))

onMounted(async () => {
  const status = await loadShareStatus()
  if (alive && status.configured) handle.value = status.handle
})

const base = computed(
  () => `/api/${props.kind === 'article' ? 'articles' : 'issues'}/${encodeURIComponent(props.id)}`
)

// Counted as the server counts: by character, not by UTF-16 unit.
const length = computed(() => [...text.value.trim()].length)
const canPost = computed(() => length.value > 0 && length.value <= MAX_CHARS)

const request = async (path: string, body: Record<string, unknown>) => {
  const response = await authFetch(`${base.value}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ platform: 'bluesky', ...body }),
  })
  const data = await response.json().catch(() => ({}))
  if (!response.ok) throw new Error(data.error || data.message || `HTTP ${response.status}`)
  return data
}

const startDraft = async () => {
  error.value = ''
  stage.value = 'drafting'
  try {
    const draft = await request('/share/draft', {})
    if (!alive) return
    text.value = draft.text || ''
    link.value = draft.link || null
    stage.value = 'review'
    await nextTick()
    textArea.value?.focus()
  } catch (cause) {
    if (!alive) return
    console.error('Failed to draft the post:', cause)
    error.value = 'A post could not be written. Try again.'
    stage.value = 'idle'
  }
}

const cancel = async () => {
  error.value = ''
  text.value = ''
  stage.value = 'idle'
  await nextTick()
  openButton.value?.focus()
}

const post = async () => {
  if (!canPost.value || stage.value !== 'review') return
  error.value = ''
  stage.value = 'posting'
  try {
    const result = await request('/share', { text: text.value.trim() })
    if (!alive) return
    postUrl.value =
      typeof result.url === 'string' && result.url.startsWith('https://') ? result.url : ''
    stage.value = 'done'
  } catch (cause) {
    if (!alive) return
    console.error('Failed to post:', cause)
    error.value = 'The post was not sent. Try again.'
    stage.value = 'review'
  }
}
</script>

<template>
  <section v-if="handle" class="share" aria-label="Share to Bluesky">
    <button
      v-if="stage === 'idle' || stage === 'drafting'"
      ref="openButton"
      type="button"
      class="share-btn"
      :disabled="stage === 'drafting'"
      @click="startDraft"
    >
      {{ stage === 'drafting' ? 'Writing a post…' : 'Share to Bluesky' }}
    </button>

    <form v-else-if="stage === 'review' || stage === 'posting'" @submit.prevent="post">
      <textarea
        ref="textArea"
        v-model="text"
        class="share-text"
        rows="5"
        aria-label="Post text"
        aria-describedby="share-note"
        :disabled="stage === 'posting'"
        @keydown.esc.stop="cancel"
      ></textarea>
      <p id="share-note" class="share-note">
        <span :class="{ over: length > MAX_CHARS }">{{ length }} / {{ MAX_CHARS }}</span>
        · Posts as @{{ handle }}<template v-if="link">, with a link to the {{ noun }}</template
        >. Nothing is sent before you post.
      </p>
      <div class="share-actions">
        <button type="submit" class="share-post" :disabled="!canPost || stage === 'posting'">
          {{ stage === 'posting' ? 'Posting…' : 'Post to Bluesky' }}
        </button>
        <button type="button" class="share-btn" :disabled="stage === 'posting'" @click="cancel">
          Cancel
        </button>
      </div>
    </form>

    <p v-else class="share-note" role="status">
      Posted to Bluesky.
      <a v-if="postUrl" :href="postUrl" target="_blank" rel="noopener">Open the post</a>
    </p>

    <p v-if="error" class="share-error" role="alert">{{ error }}</p>
  </section>
</template>

<style scoped>
.share {
  flex-shrink: 0;
  padding: 8px 0;
  border-bottom: 1px solid var(--border-color);
}

.share-btn {
  padding: 4px 10px;
  background: transparent;
  border: 1px solid var(--border-color);
  border-radius: 4px;
  color: var(--text-color);
  font-size: 0.85rem;
  font-weight: 400;
  box-shadow: none;
  cursor: pointer;
}

.share-btn:hover:not(:disabled) {
  background: var(--button-bg);
  border-color: var(--primary-color);
}

.share-post {
  padding: 4px 12px;
  font-size: 0.85rem;
}

.share-btn:disabled,
.share-post:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.share-text {
  display: block;
  width: 100%;
  box-sizing: border-box;
  resize: vertical;
  padding: 6px 8px;
  border: 1px solid var(--border-color);
  border-radius: 4px;
  background: var(--input-bg);
  color: var(--input-text);
  font: inherit;
  font-size: 0.9rem;
  line-height: 1.4;
}

.share-note {
  margin: 6px 0;
  font-size: 0.8rem;
  opacity: 0.8;
}

.share-note .over {
  font-weight: 700;
  text-decoration: underline;
  text-decoration-color: #d33;
  text-decoration-thickness: 2px;
}

.share-actions {
  display: flex;
  gap: 8px;
}

/* Marked by a bar, not by coloured text, so it reads on both themes. */
.share-error {
  margin: 6px 0 0;
  padding-inline-start: 8px;
  border-inline-start: 3px solid #d33;
  font-size: 0.85rem;
}
</style>
