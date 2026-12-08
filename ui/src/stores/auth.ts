import { defineStore } from 'pinia'
import { ref, computed } from 'vue'
import axios from 'axios'
import router from '../router'

export const useAuthStore = defineStore('auth', () => {
  const token = ref<string | null>(localStorage.getItem('token'))
  const user = ref<any>(null)
  const basicAuth = ref(false)
  const initialized = ref(false)
  let initPromise: Promise<void> | null = null
  const isAuthenticated = computed(() => !!token.value || basicAuth.value)

  // Configure axios defaults
  if (token.value) {
    axios.defaults.headers.common['Authorization'] = `Bearer ${token.value}`
  }

  async function login(email: string, password: string) {
    try {
      const response = await axios.post('/api/auth/login', { email, password })
      const data = response.data
      setToken(data.access_token)
      user.value = {
        id: data.user_id,
        email: data.email,
        role: data.role,
      }
      return true
    } catch (error) {
      console.error('Login failed', error)
      return false
    }
  }

  // True when signed in. Otherwise what the API said when it refused (403:
  // registration is closed and this GitHub user has no account, #452), or
  // false for any other failure.
  async function loginWithGithub(code: string): Promise<boolean | string> {
    try {
      const response = await axios.post('/api/auth/login/github', { code })
      const data = response.data
      setToken(data.access_token)
      user.value = {
        id: data.user_id,
        email: data.email,
        role: data.role,
      }
      return true
    } catch (error) {
      console.error('GitHub login failed', error)
      if (axios.isAxiosError(error) && error.response?.status === 403) {
        const message = error.response.data?.message
        if (typeof message === 'string' && message) return message
      }
      return false
    }
  }

  function setToken(newToken: string) {
    token.value = newToken
    localStorage.setItem('token', newToken)
    axios.defaults.headers.common['Authorization'] = `Bearer ${newToken}`
  }

  function logout() {
    token.value = null
    user.value = null
    basicAuth.value = false
    localStorage.removeItem('token')
    delete axios.defaults.headers.common['Authorization']
    // Already at the sign-in page, or on the way there as the app starts: a
    // push would drop the query, and with it the code a return from GitHub
    // carries (a stored token that ended while the browser was away, #453).
    if (!globalThis.location.hash.startsWith('#/login')) {
      router.push('/login')
    }
  }

  async function fetchUser() {
    if (!token.value) return
    try {
      const response = await axios.get('/api/auth/me')
      user.value = response.data
    } catch (error) {
      console.error('Fetch user failed', error)
      logout()
    }
  }

  async function initialize() {
    if (initialized.value) return
    if (initPromise) return initPromise
    initPromise = (async () => {
      if (token.value) {
        await fetchUser()
      }
      if (!token.value) {
        try {
          const response = await axios.get('/api/auth/me')
          user.value = response.data
          basicAuth.value = true
        } catch (error) {
          console.warn('Basic auth check failed', error)
          basicAuth.value = false
        }
      }
      initialized.value = true
    })()
    return initPromise
  }

  // Initialize when router guard runs

  return {
    token,
    user,
    isAuthenticated,
    initialized,
    login,
    loginWithGithub,
    logout,
    fetchUser,
    initialize,
  }
})
