<script setup lang="ts">
import { ref, onMounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useAuthStore } from '../stores/auth'
import { OAUTH_CALLBACK_PATH, startOAuthState, takeOAuthState } from '../utils/oauthReturn'

const emit = defineEmits(['success'])

const email = ref('')
const password = ref('')
const isLogin = ref(true) // Toggle between Login and Register
const errorMessage = ref('')
const loading = ref(false)
// Sign-in with GitHub is offered when the deployment has a client id.
const githubClientId = ref('')
// Creating an account is offered when the deployment allows it (#452).
const allowRegistration = ref(false)

const authStore = useAuthStore()
const route = useRoute()
const router = useRouter()

const handleAuth = async () => {
  loading.value = true
  errorMessage.value = ''

  try {
    if (isLogin.value) {
      const success = await authStore.login(email.value, password.value)
      if (success) {
        emit('success')
        // Only redirect if we are not handling success in parent (e.g. modal)
        // But here we just emit success. The parent decides what to do?
        // Actually, for the standalone page, we want redirect. For modal, we want close.
        // Let's let the parent handle the success.
      } else {
        errorMessage.value = 'Invalid email or password'
      }
    } else {
      // Register (We need to add a register action to store or call API directly)
      // For now, assuming store has register or we call axios directly
      // Let's implement basic register call here for MVP
      const res = await fetch('/api/auth/register', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ email: email.value, password: password.value }),
      })

      if (res.ok) {
        // Auto login after register
        await authStore.login(email.value, password.value)
        emit('success')
      } else {
        const data = await res.json()
        errorMessage.value = data.message || 'Registration failed'
      }
    }
  } catch (e) {
    console.error('Auth error:', e)
    errorMessage.value = 'An error occurred'
  } finally {
    loading.value = false
  }
}

const fetchAuthConfig = async () => {
  try {
    const res = await fetch('/api/auth/config')
    if (res.ok) {
      const data = await res.json()
      githubClientId.value = data.github_client_id || ''
      allowRegistration.value = data.allow_registration === true
    }
  } catch (e) {
    console.error('Failed to fetch auth config', e)
  }
}

const handleGithubLogin = () => {
  // Redirect to GitHub
  const redirectUri = globalThis.location.origin + OAUTH_CALLBACK_PATH
  const scope = 'user:email'
  const state = startOAuthState()
  const authUrl = `https://github.com/login/oauth/authorize?client_id=${githubClientId.value}&redirect_uri=${encodeURIComponent(redirectUri)}&scope=${scope}&state=${state}`
  globalThis.location.href = authUrl
}

const checkGithubCallback = async () => {
  // The code GitHub gave arrives in the route's query (see oauthReturn.ts).
  const code = typeof route.query.code === 'string' ? route.query.code : ''
  const state = typeof route.query.state === 'string' ? route.query.state : ''
  // GitHub answers with an error in place of a code when the user said no,
  // or when the OAuth app is set up wrongly.
  const refused = typeof route.query.error === 'string' ? route.query.error : ''
  if (refused) {
    await router.replace({ path: route.path, query: {} })
    takeOAuthState(state) // that sign-in is over
    errorMessage.value =
      refused === 'access_denied' ? 'GitHub sign-in was cancelled' : 'GitHub Login Failed'
    return
  }
  if (code) {
    loading.value = true
    try {
      // A code is good for one exchange: it leaves the address first, so a
      // reload does not send it again.
      await router.replace({ path: route.path, query: {} })
      // Only a return this tab asked for: a code from somewhere else would
      // sign this browser in to somebody else's account.
      if (!takeOAuthState(state)) {
        errorMessage.value = 'GitHub Login Failed'
        return
      }
      const result = await authStore.loginWithGithub(code)
      if (result === true) {
        emit('success')
      } else {
        // A refusal says why (registration is closed); other failures do not.
        errorMessage.value = result || 'GitHub Login Failed'
      }
    } catch (e) {
      console.error(e)
      errorMessage.value = 'GitHub Login Error'
    } finally {
      loading.value = false
    }
  }
}

onMounted(() => {
  void fetchAuthConfig()
  void checkGithubCallback()
})
</script>

<template>
  <div class="login-card">
    <slot name="header">
      <h1>Moirai</h1>
      <h2>{{ isLogin ? 'Sign In' : 'Create Account' }}</h2>
    </slot>

    <div v-if="errorMessage" class="error-alert">{{ errorMessage }}</div>

    <form @submit.prevent="handleAuth">
      <div class="form-group">
        <label for="email">Email</label>
        <input type="email" id="email" v-model="email" required />
      </div>

      <div class="form-group">
        <label for="password">Password</label>
        <input type="password" id="password" v-model="password" required />
      </div>

      <button type="submit" :disabled="loading" class="primary-btn">
        {{ loading ? 'Processing...' : isLogin ? 'Sign In' : 'Register' }}
      </button>
    </form>

    <template v-if="githubClientId">
      <div class="divider">OR</div>

      <div class="social-login">
        <button type="button" class="github-btn" @click="handleGithubLogin">
          Sign in with GitHub
        </button>
      </div>
    </template>

    <div v-if="allowRegistration || !isLogin" class="switch-mode">
      <p v-if="isLogin">
        Don't have an account? <a href="#" @click.prevent="isLogin = false">Register</a>
      </p>
      <p v-else>Already have an account? <a href="#" @click.prevent="isLogin = true">Sign In</a></p>
    </div>
  </div>
</template>

<style scoped>
.login-card {
  background: var(--card-bg, white);
  padding: 2rem;
  border-radius: 8px;
  width: 100%;
  max-width: 400px;
  text-align: center;
}

h1 {
  margin-bottom: 0.5rem;
  color: var(--primary-color, #3498db);
}

h2 {
  margin-bottom: 1.5rem;
  font-weight: normal;
  color: var(--text-color);
}

.form-group {
  margin-bottom: 1rem;
  text-align: left;
}

label {
  display: block;
  margin-bottom: 0.5rem;
  font-weight: bold;
}

input {
  width: 100%;
  padding: 0.75rem;
  border: 1px solid var(--border-color, #ddd);
  border-radius: 4px;
  background-color: var(--input-bg, #fff);
  color: var(--input-text, #333);
}

.primary-btn {
  width: 100%;
  padding: 0.75rem;
  background-color: var(--primary-color, #3498db);
  color: white;
  border: none;
  border-radius: 4px;
  cursor: pointer;
  font-size: 1rem;
  margin-top: 1rem;
}

.primary-btn:disabled {
  opacity: 0.7;
  cursor: not-allowed;
}

.divider {
  margin: 1.5rem 0;
  display: flex;
  align-items: center;
  color: var(--text-muted, #777);
}

.divider::before,
.divider::after {
  content: '';
  flex: 1;
  border-bottom: 1px solid var(--border-color, #ddd);
}

.divider::before {
  margin-right: 0.5em;
}

.divider::after {
  margin-left: 0.5em;
}

.social-login button {
  width: 100%;
  padding: 0.75rem;
  margin-bottom: 0.5rem;
  border: 1px solid var(--border-color, #ddd);
  border-radius: 4px;
  background-color: var(--card-bg, white);
  cursor: pointer;
  display: flex;
  justify-content: center;
  align-items: center;
  color: var(--text-color);
}

.error-alert {
  background-color: #ffebee;
  color: #c62828;
  padding: 0.75rem;
  border-radius: 4px;
  margin-bottom: 1rem;
}

.switch-mode {
  margin-top: 1.5rem;
  font-size: 0.9rem;
}

a {
  color: var(--primary-color, #3498db);
  text-decoration: none;
}

.github-btn {
  background-color: #24292e;
  color: white !important;
  border-color: #24292e !important;
}
.github-btn:hover {
  background-color: #1a1e22 !important;
}
</style>
