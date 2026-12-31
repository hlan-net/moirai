<script setup lang="ts">
// Share a subject of the side column to Bluesky, reviewed before posting: an
// article (#379) or an Event or a Trend (#474). The server proposes a text
// (nothing is posted), or the reader brings one from the conversation; the
// reader edits it; Post sends exactly that text. Cancel discards it and
// calls nothing.
import { computed, nextTick, ref, useId, watch } from 'vue'
import { authFetch } from '../utils/authFetch'

// Several columns can each hold a share field; each names its own parts.
const shareId = useId()

const props = defineProps<{
  // The share route: `${route}/preview` proposes, `route` posts.
  route: string
  // What else the requests name the subject by, e.g. an article's link.
  subject?: Record<string, string>
  // The handle of the account the post goes out under.
  account: string
  // A text the reader chose in the conversation; `n` tells one choice from
  // the next, so the same text can be brought again.
  draft?: { text: string; n: number }
}>()

const state = ref<'idle' | 'loading' | 'editing' | 'sending' | 'shared'>('idle')
const text = ref('')
const maxChars = ref(300)
const error = ref('')
// Said by the preview when the model did not write the text (#495).
const notice = ref('')
const postUrl = ref('')
// An Issue is posted once (#494): the server names the earlier post.
const alreadyShared = ref(false)
// The latest post's URI, from that refusal. Posting again is a choice of its
// own: `repostOf` is set by "Post again…" and names the post it follows, so a
// request that is sent twice still posts once.
const earlierUri = ref('')
const repostOf = ref('')
// The reader has been told that an earlier share did not finish and its post
// may be out (#506): by the preview, or by the refusal of a text from the
// conversation, which had no preview. The server posts only after that.
const toldUnfinished = ref(false)

// Counted as the server counts: in characters, not UTF-16 units, of the text
// without the blanks around it. An article's link is not in the count: it
// goes out as a link card beside the text.
const chars = (value: string) => Array.from(value).length
const remaining = computed(() => maxChars.value - chars(text.value.trim()))
const hasCard = computed(() => Boolean(props.subject?.link))
const canPost = computed(
  () => state.value === 'editing' && text.value.trim().length > 0 && remaining.value >= 0
)

const subjectKey = computed(() => `${props.route} ${JSON.stringify(props.subject ?? {})}`)

// Each request has a number, and an answer is used only while its number is
// the newest: the subject alone would let the answer for one that was left
// and opened again land on its fresh form.
let latest = 0

// Another subject starts over.
watch(subjectKey, () => {
  latest += 1
  state.value = 'idle'
  text.value = ''
  error.value = ''
  notice.value = ''
  postUrl.value = ''
  alreadyShared.value = false
  earlierUri.value = ''
  repostOf.value = ''
  toldUnfinished.value = false
})

// A text from the conversation goes into the field as it is: no proposal is
// asked for, and nothing is posted until the reader presses Post. It
// replaces a text being edited (the reader asked for it), not a post that
// is on its way or out.
const field = ref<HTMLTextAreaElement | null>(null)
watch(
  () => props.draft?.n,
  async () => {
    const brought = props.draft?.text.trim()
    if (!brought || state.value === 'sending' || state.value === 'shared') return
    latest += 1
    text.value = brought
    error.value = ''
    notice.value = 'From the conversation. Nothing is posted until you press Post.'
    // This text replaces the warning of a preview: it is said again.
    toldUnfinished.value = false
    state.value = 'editing'
    await nextTick()
    field.value?.scrollIntoView({ block: 'center' })
    field.value?.focus({ preventScroll: true })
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

const post = async (path: string, extra: Record<string, string | boolean> = {}) =>
  authFetch(`${props.route}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      platform: 'bluesky',
      ...props.subject,
      ...(repostOf.value ? { repost_of: repostOf.value } : {}),
      ...extra,
    }),
  })

// 409: shared before, and the earlier post is shown instead of a new one.
// Or another share of the Issue is under way, or one did not finish (#506):
// that is said, and the reader stays where they were (`back`).
const showEarlierPost = async (
  response: Response,
  mine: number,
  back: 'idle' | 'editing' | 'shared'
) => {
  let body: { url?: string; uri?: string; reason?: string; error?: string } = {}
  try {
    body = await response.json()
  } catch {
    // No body: "Already shared" still says it.
  }
  if (mine !== latest) return
  if (body.reason && body.reason !== 'shared') {
    if (body.reason === 'unfinished') toldUnfinished.value = true
    error.value = body.error || 'This is being shared right now.'
    state.value = back
    return
  }
  // A text the reader was about to post is kept for "Post again…".
  if (back === 'idle') text.value = ''
  postUrl.value = body.url || ''
  earlierUri.value = body.uri || ''
  repostOf.value = ''
  alreadyShared.value = true
  notice.value = ''
  state.value = 'shared'
}

const propose = async () => {
  const mine = ++latest
  // Where to go when there is no proposal: back to the earlier post, or start.
  const back = repostOf.value ? 'shared' : 'idle'
  state.value = 'loading'
  error.value = ''
  notice.value = ''
  try {
    const response = await post('/preview')
    if (mine !== latest) return
    if (response.status === 409) return showEarlierPost(response, mine, back)
    if (!response.ok) {
      const message = await errorOf(response, 'The post could not be proposed.')
      if (mine !== latest) return
      error.value = message
      state.value = back
      return
    }
    const body = await response.json()
    if (mine !== latest) return
    toldUnfinished.value = Boolean(body.unfinished)
    const kept = repostOf.value ? text.value.trim() : ''
    text.value = kept || body.text || ''
    maxChars.value = body.max_chars || 300
    // The model did not write the text (#495), or an earlier share did not
    // finish and its post may be out (#506): the server says which.
    notice.value =
      body.warning || (body.generated === false ? 'The model did not write this text.' : '')
    // The reader's own text is not the model's to excuse.
    if (kept && !body.unfinished) notice.value = ''
    state.value = 'editing'
  } catch (failure) {
    console.error('Failed to propose a post:', failure)
    if (mine !== latest) return
    error.value = 'The post could not be proposed.'
    state.value = back
  }
}

// Another post about an Issue shared before (#494): the same review again.
const proposeAgain = () => {
  repostOf.value = earlierUri.value
  return propose()
}

const send = async () => {
  if (!canPost.value) return
  const mine = ++latest
  state.value = 'sending'
  error.value = ''
  try {
    const response = await post('', {
      text: text.value,
      ...(toldUnfinished.value ? { after_unfinished: true } : {}),
    })
    if (mine !== latest) return
    if (response.status === 409) return showEarlierPost(response, mine, 'editing')
    if (!response.ok) {
      // The text stays for another try.
      const message = await errorOf(response, 'The post failed.')
      if (mine !== latest) return
      error.value = message
      state.value = 'editing'
      return
    }
    const body = await response.json()
    if (mine !== latest) return
    postUrl.value = body.url || ''
    // Posted but not recorded on the Issue: said, so that nobody posts again.
    error.value = body.warning || ''
    notice.value = ''
    alreadyShared.value = false
    repostOf.value = ''
    state.value = 'shared'
  } catch (failure) {
    console.error('Failed to share:', failure)
    if (mine !== latest) return
    error.value = 'The post failed.'
    state.value = 'editing'
  }
}

const cancel = () => {
  latest += 1
  state.value = 'idle'
  text.value = ''
  error.value = ''
  notice.value = ''
  repostOf.value = ''
  toldUnfinished.value = false
}
</script>

<template>
  <div class="bluesky-share">
    <template v-if="state === 'shared'">
      <p class="share-done" role="status">
        {{ alreadyShared ? 'Already shared' : 'Shared' }}
        <template v-if="postUrl">
          ·
          <a :href="postUrl" target="_blank" rel="noopener">Open the post</a>
        </template>
      </p>
      <button
        v-if="alreadyShared && earlierUri"
        type="button"
        class="share-open share-again"
        @click="proposeAgain"
      >
        Post again…
      </button>
    </template>

    <template v-else-if="state === 'editing' || state === 'sending'">
      <label class="share-label" :for="`share-text-${shareId}`">Post to Bluesky</label>
      <p class="share-account">Posting as @{{ account }}</p>
      <p v-if="repostOf" class="share-notice">
        This will be another post. The
        <a :href="postUrl" target="_blank" rel="noopener">earlier one</a> stays on Bluesky.
      </p>
      <p v-if="notice" class="share-notice" role="status">{{ notice }}</p>
      <textarea
        :id="`share-text-${shareId}`"
        ref="field"
        v-model="text"
        rows="6"
        :disabled="state === 'sending'"
        :aria-describedby="`share-count-${shareId}`"
      ></textarea>
      <p v-if="hasCard" class="share-card-note">
        The article's link is attached as a card and does not count.
      </p>
      <div class="share-row">
        <span
          :id="`share-count-${shareId}`"
          class="share-count"
          :class="{ over: remaining < 0 }"
          aria-live="polite"
          >{{ remaining }}</span
        >
        <button type="button" class="share-cancel" :disabled="state === 'sending'" @click="cancel">
          Cancel
        </button>
        <button type="button" class="share-post" :disabled="!canPost" @click="send">
          {{ state === 'sending' ? 'Posting…' : repostOf ? 'Post again' : 'Post' }}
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
.bluesky-share {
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

.share-account,
.share-notice {
  margin: 0 0 4px;
  font-size: 0.8rem;
}

.share-account,
.share-card-note {
  opacity: 0.8;
}

.share-card-note {
  margin: 4px 0 0;
  font-size: 0.8rem;
}

.share-notice {
  font-weight: 700;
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

.share-notice {
  margin: 0 0 6px;
  padding: 4px 8px;
  border-inline-start: 3px solid var(--primary-color);
  font-size: 0.85rem;
}

.share-again {
  margin-top: 6px;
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
