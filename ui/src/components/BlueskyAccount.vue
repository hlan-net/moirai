<script setup lang="ts">
// The deployment's Bluesky account (#483): which account shared posts go out
// under, and a test of its sign-in. The account is set in the deployment's
// Secret only (BLUESKY_HANDLE, BLUESKY_APP_PASSWORD); this shows and tests
// it, it does not set it.
import { onMounted, ref } from 'vue'
import { authFetch } from '../utils/authFetch'

interface BlueskyAccountInfo {
  handle: string
  display_name: string | null
  avatar: string | null
  did: string | null
  // Where the sign-in went (#562); bsky.social unless the account's server is its own.
  service?: string | null
}

const BLUESKY_SERVICE = 'https://bsky.social'

type TestState = 'idle' | 'testing' | 'success' | 'failure'

const loading = ref(true)
const loadError = ref('')
const handle = ref('')
const testState = ref<TestState>('idle')
const testError = ref('')
const account = ref<BlueskyAccountInfo | null>(null)
const avatarFailed = ref(false)

const loadHandle = async () => {
  loading.value = true
  loadError.value = ''
  try {
    const res = await authFetch('/api/auth/config', { requireAuth: false })
    if (!res.ok) throw new Error(`Error ${res.status}`)
    const data = await res.json()
    handle.value = typeof data.bluesky_handle === 'string' ? data.bluesky_handle : ''
  } catch (error) {
    loadError.value = error instanceof Error ? error.message : 'Could not load the configuration.'
  } finally {
    loading.value = false
  }
}

const testSignIn = async () => {
  testState.value = 'testing'
  testError.value = ''
  account.value = null
  avatarFailed.value = false
  try {
    const res = await authFetch('/api/bluesky/account/test', { method: 'POST' })
    const data = await res.json().catch(() => ({}))
    if (res.ok) {
      account.value = data as BlueskyAccountInfo
      testState.value = 'success'
      return
    }
    if (res.status === 429) {
      testError.value = 'Too many sign-in tests; wait a minute and try again.'
    } else if (res.status === 403) {
      testError.value = 'Only admins can test the Bluesky sign-in.'
    } else {
      testError.value = typeof data.error === 'string' ? data.error : `Error ${res.status}`
    }
    testState.value = 'failure'
  } catch {
    testError.value = 'Could not reach the server.'
    testState.value = 'failure'
  }
}

onMounted(() => {
  void loadHandle()
})
</script>

<template>
  <section class="settings-group bluesky-account" data-testid="bluesky-account">
    <h2 class="settings-group-title">Bluesky</h2>

    <div v-if="loading" class="settings-state">Loading...</div>
    <div v-else-if="loadError" class="settings-state settings-error">{{ loadError }}</div>

    <p v-else-if="!handle" class="settings-desc" data-testid="bluesky-off">
      Sharing to Bluesky is off. To turn it on, set <code>BLUESKY_HANDLE</code> and
      <code>BLUESKY_APP_PASSWORD</code> (an app password, not the account's password): in Helm, a
      Secret with those keys named in <code>bluesky.existingSecret</code>; with Docker Compose, the
      environment variables of the same names.
    </p>

    <template v-else>
      <div class="settings-row inline">
        <span class="settings-label">
          <span data-testid="bluesky-handle">@{{ handle }}</span>
          <small>
            Shared Issues and articles are posted under this account. It is set in the deployment's
            Secret, not here.
          </small>
        </span>
        <button
          type="button"
          class="settings-btn"
          :disabled="testState === 'testing'"
          :aria-busy="testState === 'testing'"
          @click="testSignIn"
        >
          {{ testState === 'testing' ? 'Testing...' : 'Test sign-in' }}
        </button>
      </div>

      <div aria-live="polite">
        <div
          v-if="testState === 'success' && account"
          class="account-card"
          data-testid="bluesky-account-card"
        >
          <img
            v-if="account.avatar && !avatarFailed"
            :src="account.avatar"
            alt=""
            class="avatar"
            referrerpolicy="no-referrer"
            @error="avatarFailed = true"
          />
          <div v-else class="avatar avatar-placeholder" aria-hidden="true">
            {{ (account.display_name || account.handle).charAt(0).toUpperCase() }}
          </div>
          <div class="account-text">
            <div class="account-name">{{ account.display_name || account.handle }}</div>
            <div class="meta">@{{ account.handle }}</div>
            <div v-if="account.did" class="meta did">{{ account.did }}</div>
            <div
              v-if="account.service && account.service !== BLUESKY_SERVICE"
              class="meta"
              data-testid="bluesky-account-service"
            >
              Signed in at {{ account.service }}
            </div>
          </div>
          <span class="notice">Signed in</span>
        </div>
        <p
          v-else-if="testState === 'failure'"
          class="settings-error"
          data-testid="bluesky-test-error"
        >
          {{ testError }}
        </p>
      </div>
    </template>
  </section>
</template>

<style scoped>
.meta {
  opacity: 0.75;
  font-size: 0.9rem;
}
.notice {
  color: var(--accent-text);
  font-size: 0.9rem;
}
code {
  padding: 1px 5px;
  border-radius: 3px;
  background: color-mix(in srgb, var(--text-color) 10%, transparent);
  font-size: 0.85em;
}
.account-card {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 12px 0;
  border-bottom: 1px solid var(--border-color);
}
.avatar {
  width: 48px;
  height: 48px;
  border-radius: 50%;
  object-fit: cover;
  flex-shrink: 0;
}
.avatar-placeholder {
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--input-bg);
  color: var(--input-text);
  font-weight: bold;
}
.account-text {
  flex: 1;
  min-width: 0;
}
.account-name {
  font-weight: bold;
}
.did {
  overflow-wrap: anywhere;
  font-size: 0.8rem;
}
</style>
