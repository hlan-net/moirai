<script setup lang="ts">
// Share an article to Bluesky, reviewed before posting (#379). The server
// proposes a text (nothing is posted); the reader edits it; Post sends exactly
// that text. Cancel discards it and calls nothing.
import { computed, ref, watch } from 'vue'
import { authFetch } from '../utils/authFetch'

const props = defineProps<{
  // The article's link: what the stream knows an article by.
  link: string
}>()

const state = ref<'idle' | 'loading' | 'editing' | 'sending' | 'shared'>('idle')
const text = ref('')
const maxChars = ref(300)
const error = ref('')
const postUrl = ref('')

const remaining = computed(() => maxChars.value - text.value.length)
const canPost = computed(
  () => state.value === 'editing' && text.value.trim().length > 0 && remaining.value >= 0
)

// Another article starts over.
watch(
  () => props.link,
  () => {
    state.value = 'idle'
    text.value = ''
    error.value = ''
    postUrl.value = ''
  }
)

const errorOf = async (response: Response, fallback: string) => {
  try {
    const body = await response.json()
    return body.error || body.message || fallback
  } catch {
    return fallback
  }
}

const post = async (path: string, extra: Record<string, string> = {}) =>
  authFetch(`/api/articles/share${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ platform: 'bluesky', link: props.link, ...extra }),
  })

const propose = async () => {
  const link = props.link
  state.value = 'loading'
  error.value = ''
  try {
    const response = await post('/preview')
    if (link !== props.link) return
    if (!response.ok) {
      error.value = await errorOf(response, 'The post could not be proposed.')
      state.value = 'idle'
      return
    }
    const body = await response.json()
    text.value = body.text || ''
    maxChars.value = body.max_chars || 300
    state.value = 'editing'
  } catch (failure) {
    console.error('Failed to propose a post:', failure)
    if (link !== props.link) return
    error.value = 'The post could not be proposed.'
    state.value = 'idle'
  }
}

const send = async () => {
  if (!canPost.value) return
  const link = props.link
  state.value = 'sending'
  error.value = ''
  try {
    const response = await post('', { text: text.value })
    if (link !== props.link) return
    if (!response.ok) {
      // The text stays for another try.
      error.value = await errorOf(response, 'The post failed.')
      state.value = 'editing'
      return
    }
    const body = await response.json()
    postUrl.value = body.url || ''
    state.value = 'shared'
  } catch (failure) {
    console.error('Failed to share the article:', failure)
    if (link !== props.link) return
    error.value = 'The post failed.'
    state.value = 'editing'
  }
}

const cancel = () => {
  state.value = 'idle'
  text.value = ''
  error.value = ''
}
</script>

<template>
  <div class="article-share">
    <template v-if="state === 'shared'">
      <p class="share-done" role="status">
        Shared
        <template v-if="postUrl">
          ·
          <a :href="postUrl" target="_blank" rel="noopener">Open the post</a>
        </template>
      </p>
    </template>

    <template v-else-if="state === 'editing' || state === 'sending'">
      <label class="share-label" for="share-text">Post to Bluesky</label>
      <textarea
        id="share-text"
        v-model="text"
        rows="6"
        :disabled="state === 'sending'"
        aria-describedby="share-count"
      ></textarea>
      <div class="share-row">
        <span
          id="share-count"
          class="share-count"
          :class="{ over: remaining < 0 }"
          aria-live="polite"
          >{{ remaining }}</span
        >
        <button type="button" class="share-cancel" :disabled="state === 'sending'" @click="cancel">
          Cancel
        </button>
        <button type="button" class="share-post" :disabled="!canPost" @click="send">
          {{ state === 'sending' ? 'Posting…' : 'Post' }}
        </button>
      </div>
    </template>

    <button
      v-else
      type="button"
      class="share-open"
      :disabled="state === 'loading'"
      @click="propose"
    >
      {{ state === 'loading' ? 'Preparing…' : 'Share to Bluesky' }}
    </button>

    <p v-if="error" class="share-error" role="alert">{{ error }}</p>
  </div>
</template>

<style scoped>
.article-share {
  margin: 0 0 8px;
}

.share-label {
  display: block;
  margin-bottom: 4px;
  font-size: 0.75rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.04em;
  opacity: 0.7;
}

textarea {
  width: 100%;
  box-sizing: border-box;
  padding: 6px 8px;
  border: 1px solid var(--border-color);
  border-radius: 4px;
  background: var(--input-bg, transparent);
  color: var(--text-color);
  font: inherit;
  font-size: 0.9rem;
  resize: vertical;
}

.share-row {
  display: flex;
  align-items: center;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 6px;
}

.share-count {
  margin-inline-end: auto;
  font-size: 0.8rem;
  opacity: 0.8;
}

.share-count.over {
  color: var(--error-color, #d9534f);
  font-weight: 700;
  opacity: 1;
}

.share-open,
.share-cancel,
.share-post {
  padding: 3px 12px;
  border: 1px solid var(--border-color);
  border-radius: 4px;
  background: transparent;
  color: var(--text-color);
  font-size: 0.85rem;
  box-shadow: none;
  cursor: pointer;
}

.share-open:hover:not(:disabled),
.share-cancel:hover:not(:disabled),
.share-post:hover:not(:disabled) {
  background: var(--button-bg);
  border-color: var(--primary-color);
}

button:disabled {
  cursor: not-allowed;
  opacity: 0.5;
}

.share-done {
  margin: 0;
  font-size: 0.85rem;
}

.share-error {
  margin: 6px 0 0;
  font-size: 0.85rem;
  color: var(--error-color, #d9534f);
}
</style>
