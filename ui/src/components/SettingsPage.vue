<script setup lang="ts">
import { ref, onMounted, watch, computed, nextTick } from 'vue'
import { useAuthStore } from '../stores/auth'
import { useSettingsStore } from '../stores/settings'
import { useTheme, type Theme } from '../composables/useTheme'
import { authFetch } from '../utils/authFetch'
import ModelCatalogEditor from './ModelCatalogEditor.vue'
import FeedManager from './FeedManager.vue'
import BlueskyAccount from './BlueskyAccount.vue'

const authStore = useAuthStore()
const settingsStore = useSettingsStore()
// The Bluesky section tests the deployment's account, an admin's business (#483).
const isAdmin = computed(() => authStore.user?.role === 'admin')

const uiVersion =
  __APP_BUILD__ !== 'dev'
    ? `Moirai UI v${__APP_VERSION__} (build ${__APP_BUILD__})`
    : `Moirai UI v${__APP_VERSION__}`
const aboutDescription =
  'Moirai is a GenAI-native press review platform powered by the Model Context Protocol (MCP).'
const availableModels = ref([])
const loadingModels = ref(false)
const allowPublicRead = ref(false)
const iterationInterval = ref(600)
const schedulerEnabled = ref(true)
const showSchedulerLogs = ref(false)
const schedulerLogsDialog = ref<HTMLDialogElement | null>(null)
let schedulerLogsOpener: HTMLElement | null = null
const schedulerLogs = ref<SchedulerLogEntry[]>([])
const schedulerLogsLoading = ref(false)
const schedulerLogsError = ref('')
const availableOpenAiModels = ref([])
const availableGeminiModels = ref([])
const availableAisaModels = ref<string[]>([])
// AISA availability comes from the server environment (AISA-managed Secret)
const aisaStatus = ref<{ available: boolean; base_url: string; default_model: string } | null>(null)
const verboseChatExport = ref(false)
type SettingsTab = 'user' | 'feeds' | 'system' | 'about'
const tabs: { id: SettingsTab; label: string }[] = [
  { id: 'user', label: 'User' },
  { id: 'feeds', label: 'Feeds' },
  { id: 'system', label: 'System' },
  { id: 'about', label: 'About' },
]
const activeTab = ref<SettingsTab>('user')
// The provider's own fields follow the choice: one provider's at a time.
const providerOptions = [
  { value: 'ollama', label: 'Ollama' },
  { value: 'openai', label: 'OpenAI' },
  { value: 'gemini', label: 'Gemini' },
  { value: 'aisa', label: 'AISA' },
]

// Create computed properties for settings store values
const llmEndpoint = computed({
  get: () => settingsStore.llmEndpoint,
  set: (value: string) => {
    settingsStore.llmEndpoint = value
  },
})
const ollamaEndpointUrl = computed({
  get: () => settingsStore.ollamaEndpointUrl,
  set: (value: string) => {
    settingsStore.ollamaEndpointUrl = value
  },
})
const openaiApiKey = computed({
  get: () => settingsStore.openaiApiKey,
  set: (value: string) => {
    settingsStore.openaiApiKey = value
  },
})
const openaiModelName = computed({
  get: () => settingsStore.openaiModel,
  set: (value: string) => {
    settingsStore.openaiModel = value
  },
})
const geminiApiKey = computed({
  get: () => settingsStore.geminiApiKey,
  set: (value: string) => {
    settingsStore.geminiApiKey = value
  },
})
const geminiModelName = computed({
  get: () => settingsStore.geminiModel,
  set: (value: string) => {
    settingsStore.geminiModel = value
  },
})
const aisaModelName = computed({
  get: () => settingsStore.aisaModel,
  set: (value: string) => {
    settingsStore.aisaModel = value
  },
})
const modelName = computed({
  get: () => settingsStore.ollamaModel,
  set: (value: string) => {
    settingsStore.ollamaModel = value
  },
})

interface ComponentVersion {
  name: string
  version: string
}

interface SchedulerLogEntry {
  timestamp: string
  event: string
  message: string
  metadata?: Record<string, string>
}

const buildComponentVersions = (config?: {
  version?: string
  components?: Record<string, string>
}) => {
  const apiVersion = config?.components?.api ?? config?.version ?? 'unknown'
  const mcpVersion = config?.components?.mcp ?? 'unknown'
  const couchdbVersion = config?.components?.couchdb ?? 'unknown'
  const redisVersion = config?.components?.redis ?? 'unknown'

  return [
    { name: 'UI', version: uiVersion },
    { name: 'API', version: apiVersion },
    { name: 'MCP Server', version: mcpVersion },
    { name: 'CouchDB', version: couchdbVersion },
    { name: 'Redis', version: redisVersion },
  ]
}

const componentVersions = ref<ComponentVersion[]>(buildComponentVersions())
const copyStatus = ref('')
const aboutCopyText = computed(() => {
  // The address says which deployment the versions are of.
  const lines: string[] = ['About Moirai', window.location.origin]
  for (const component of componentVersions.value) {
    lines.push(component.name)
    lines.push(component.version)
  }
  lines.push(aboutDescription)
  return lines.join('\n')
})

// Auth Config
const githubClientId = ref('')
const githubClientSecret = ref('')

const { theme, setTheme } = useTheme()

const copyAbout = async () => {
  const text = aboutCopyText.value
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text)
    } else {
      const textarea = document.createElement('textarea')
      textarea.value = text
      textarea.setAttribute('readonly', 'true')
      textarea.style.position = 'absolute'
      textarea.style.left = '-9999px'
      document.body.appendChild(textarea)
      textarea.select()
      document.execCommand('copy')
      document.body.removeChild(textarea)
    }
    copyStatus.value = 'Copied'
  } catch (error) {
    console.error('Failed to copy about info', error)
    copyStatus.value = 'Copy failed'
  } finally {
    globalThis.setTimeout(() => {
      copyStatus.value = ''
    }, 2000)
  }
}

watch(llmEndpoint, (newEndpoint) => {
  if (newEndpoint === 'openai' && availableOpenAiModels.value.length === 0 && openaiApiKey.value) {
    void fetchOpenAiModels()
  } else if (newEndpoint === 'ollama' && availableModels.value.length === 0) {
    void fetchOllamaModels()
  } else if (
    newEndpoint === 'gemini' &&
    availableGeminiModels.value.length === 0 &&
    geminiApiKey.value
  ) {
    void fetchGeminiModels()
  } else if (newEndpoint === 'aisa' && availableAisaModels.value.length === 0) {
    void fetchAisaModels()
  }
})

watch(openaiApiKey, (newKey) => {
  if (!newKey) {
    availableOpenAiModels.value = []
  }
})

watch(geminiApiKey, (newKey) => {
  if (!newKey) {
    availableGeminiModels.value = []
  }
})

const fetchSchedulerLogs = async () => {
  schedulerLogsLoading.value = true
  schedulerLogsError.value = ''

  try {
    const res = await authFetch('/api/scheduler/logs?limit=50')
    if (res.ok) {
      const data = await res.json()
      schedulerLogs.value = Array.isArray(data?.logs) ? data.logs : []
    }
  } catch (e) {
    console.error('Error fetching scheduler logs', e)
    schedulerLogsError.value = 'Failed to load scheduler logs.'
    schedulerLogs.value = []
  } finally {
    schedulerLogsLoading.value = false
  }
}

const openSchedulerLogs = async () => {
  // A native modal dialog keeps focus inside it and closes on Escape. It is removed
  // from the page while still open, so focus is handed back to the opener here.
  schedulerLogsOpener =
    document.activeElement instanceof HTMLElement ? document.activeElement : null
  showSchedulerLogs.value = true
  await nextTick()
  schedulerLogsDialog.value?.showModal()
  await fetchSchedulerLogs()
}

const closeSchedulerLogs = () => {
  showSchedulerLogs.value = false
  schedulerLogsOpener?.focus()
  schedulerLogsOpener = null
}

const formatLogTimestamp = (timestamp: string) => {
  const parsed = new Date(timestamp)
  if (Number.isNaN(parsed.valueOf())) {
    return timestamp
  }
  return parsed.toLocaleString()
}
const saveSettings = async () => {
  // Save User Settings
  try {
    const userSettings = await settingsStore.saveToBackend()

    const res = await authFetch('/api/auth/me/settings', {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(userSettings),
    })
    if (!res.ok) {
      throw new Error('Failed to save user settings')
    }

    // Save System Config (Admin only or if allowed)
    const configRes = await authFetch('/api/config', {
      method: 'PUT',
      headers: authStore.token
        ? {
            Authorization: `Bearer ${authStore.token}`,
            'Content-Type': 'application/json',
          }
        : { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        allow_public_read: allowPublicRead.value,
        chat_export_verbose: verboseChatExport.value,
        iteration_interval: schedulerEnabled.value ? iterationInterval.value : 0,
        github_client_id: githubClientId.value,
        github_client_secret: githubClientSecret.value,
      }),
    })

    if (!configRes.ok) {
      if (configRes.status === 403) {
        console.warn('User does not have permission to update system config.')
      } else {
        throw new Error('Failed to save config')
      }
    }

    alert('Settings saved and applied immediately!')
  } catch (e) {
    console.error(e)
    alert('Failed to save settings.')
  }
}

const fetchOllamaModels = async () => {
  loadingModels.value = true
  try {
    const res = await authFetch('/api/models')
    if (res.ok) {
      availableModels.value = await res.json()
    }
  } catch (e) {
    console.error('Error fetching models:', e)
  } finally {
    loadingModels.value = false
  }
}

const fetchOpenAiModels = async () => {
  if (!openaiApiKey.value) {
    alert('Please provide an OpenAI API key.')
    return
  }
  loadingModels.value = true
  try {
    const res = await authFetch('/api/models?llm_endpoint=openai', {
      headers: {
        'x-openai-api-key': openaiApiKey.value,
      },
    })
    if (res.ok) {
      availableOpenAiModels.value = await res.json()
    }
  } catch (e) {
    console.error('Error fetching models:', e)
  } finally {
    loadingModels.value = false
  }
}

const fetchGeminiModels = async () => {
  if (!geminiApiKey.value) {
    alert('Please provide a Gemini API key.')
    return
  }
  loadingModels.value = true
  try {
    const res = await authFetch('/api/models?llm_endpoint=gemini', {
      headers: {
        'x-gemini-api-key': geminiApiKey.value,
      },
    })
    if (res.ok) {
      availableGeminiModels.value = await res.json()
    }
  } catch (e) {
    console.error('Error fetching models:', e)
  } finally {
    loadingModels.value = false
  }
}

const fetchAisaStatus = async () => {
  try {
    const res = await authFetch('/api/llm/providers')
    if (res.ok) {
      const providers = (await res.json()) as Array<{
        id: string
        available: boolean
        base_url?: string
        default_model?: string
      }>
      const aisa = providers.find((p) => p.id === 'aisa')
      if (aisa) {
        aisaStatus.value = {
          available: aisa.available,
          base_url: aisa.base_url || '',
          default_model: aisa.default_model || '',
        }
        if (!aisaModelName.value && aisa.default_model) aisaModelName.value = aisa.default_model
      }
    }
  } catch (e) {
    console.error('Error fetching LLM provider status:', e)
  }
}

const fetchAisaModels = async () => {
  loadingModels.value = true
  try {
    // No API key header: the server holds the AISA consumer key
    const res = await authFetch('/api/models?llm_endpoint=aisa')
    if (res.ok) {
      availableAisaModels.value = await res.json()
    }
  } catch (e) {
    console.error('Error fetching AISA models:', e)
  } finally {
    loadingModels.value = false
  }
}

const fetchUserProfile = async () => {
  try {
    const res = await authFetch('/api/auth/me')
    if (res.ok) {
      const data = await res.json()
      const settings = data.settings || {}
      // Load User Settings into store
      settingsStore.loadFromBackend(settings)
      if (settings.moirai_theme) setTheme(settings.moirai_theme as Theme)

      // Refresh models based on loaded settings
      if (settingsStore.llmEndpoint === 'ollama') void fetchOllamaModels()
      else if (settingsStore.llmEndpoint === 'openai' && settingsStore.openaiApiKey)
        void fetchOpenAiModels()
      else if (settingsStore.llmEndpoint === 'gemini' && settingsStore.geminiApiKey)
        void fetchGeminiModels()
      else if (settingsStore.llmEndpoint === 'aisa') void fetchAisaModels()
    }
  } catch (e) {
    console.error('Error fetching user profile', e)
  }
}

const fileInput = ref<HTMLInputElement | null>(null)

const exportSettings = async () => {
  // 1. Fetch server config
  let serverConfig = {}
  try {
    const res = await authFetch('/api/config')
    if (res.ok) {
      serverConfig = await res.json()
    }
  } catch (e) {
    console.error('Error fetching config for export', e)
  }

  // 2. Gather settings from store
  const clientSettings = await settingsStore.saveToBackend()

  // 3. Construct JSON
  const exportData = {
    version: 1,
    timestamp: new Date().toISOString(),
    client_settings: clientSettings,
    server_config: serverConfig,
  }

  // 4. Download file
  const dataStr =
    'data:text/json;charset=utf-8,' + encodeURIComponent(JSON.stringify(exportData, null, 2))
  const downloadAnchorNode = document.createElement('a')
  downloadAnchorNode.setAttribute('href', dataStr)
  downloadAnchorNode.setAttribute('download', 'moirai-settings.json')
  document.body.appendChild(downloadAnchorNode) // required for firefox
  downloadAnchorNode.click()
  downloadAnchorNode.remove()
}

const triggerImport = () => {
  fileInput.value?.click()
}

const importSettings = async (event: Event) => {
  const target = event.target as HTMLInputElement
  if (!target.files || target.files.length === 0) return

  const file = target.files.item(0)
  if (!file) return
  const reader = new FileReader()

  reader.onload = async (e) => {
    try {
      if (!e.target?.result) return
      const content = e.target.result as string
      const data = JSON.parse(content)

      // Validate basic structure
      if (!data.client_settings || !data.server_config) {
        alert('Invalid settings file format.')
        return
      }

      if (!confirm('This will overwrite your current settings and reload the page. Continue?')) {
        return
      }

      // Restore client settings via store
      if (data.client_settings) {
        settingsStore.loadFromBackend(data.client_settings)
      }

      // Restore server config
      try {
        const res = await authFetch('/api/config', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(data.server_config),
        })
        if (!res.ok) {
          console.error('Failed to restore server config during import')
          alert('Settings imported, but server configuration failed to update.')
        }
      } catch (err) {
        console.error('Error updating server config:', err)
      }

      alert('Settings imported successfully! Reloading...')
      location.reload()
    } catch (err) {
      console.error('Error parsing settings file:', err)
      alert('Failed to parse settings file.')
    }
  }

  reader.readAsText(file)
  // Reset input so same file can be selected again
  target.value = ''
}

const fetchConfig = async () => {
  try {
    const res = await authFetch('/api/config')
    if (res.ok) {
      const config = await res.json()
      console.log('Config loaded:', config)
      componentVersions.value = buildComponentVersions(config)
      if (config.allow_public_read !== undefined) allowPublicRead.value = config.allow_public_read
      if (config.chat_export_verbose !== undefined) {
        verboseChatExport.value = Boolean(config.chat_export_verbose)
      }
      if (config.iteration_interval !== undefined) {
        const intervalValue = Number(config.iteration_interval)
        schedulerEnabled.value = intervalValue > 0
        if (intervalValue > 0) {
          iterationInterval.value = intervalValue
        }
      }
      if (config.github_client_id) githubClientId.value = config.github_client_id
      if (config.github_client_secret) githubClientSecret.value = config.github_client_secret
    }
  } catch (e) {
    console.error('Error fetching system config via axios', e)
    componentVersions.value = buildComponentVersions()
  }
}

onMounted(() => {
  void fetchUserProfile()
  // Still fetch system config for version and system-wide settings
  void fetchConfig()
  void fetchAisaStatus()
})
</script>

<template>
  <div class="settings-page">
    <div class="page-header">
      <h1>Settings</h1>
      <span v-if="authStore.user?.email" class="signed-in-as">{{ authStore.user.email }}</span>
    </div>

    <div class="tabs">
      <button
        v-for="tab in tabs"
        :key="tab.id"
        type="button"
        :class="['tab-btn', { active: activeTab === tab.id }]"
        :aria-pressed="activeTab === tab.id"
        @click="activeTab = tab.id"
      >
        {{ tab.label }}
      </button>
    </div>

    <!-- Feeds: feed management, moved here from the Dashboard (#375) -->
    <div v-if="activeTab === 'feeds'" class="tab-content">
      <FeedManager />
    </div>

    <!-- User -->
    <div v-show="activeTab === 'user'" class="tab-content">
      <section class="settings-group">
        <h2 class="settings-group-title">Appearance</h2>
        <div class="settings-row">
          <label class="settings-label" for="theme">Theme</label>
          <select
            id="theme"
            class="settings-field"
            :value="theme"
            @change="setTheme(($event.target as HTMLSelectElement).value as Theme)"
          >
            <option value="light">Light</option>
            <option value="dark">Dark</option>
            <option value="auto">Auto (System)</option>
          </select>
        </div>
      </section>

      <section class="settings-group">
        <h2 class="settings-group-title">Chat model</h2>
        <p class="settings-desc">The model your own conversations use.</p>
        <div class="settings-row">
          <span id="provider-label" class="settings-label">Provider</span>
          <div class="provider-choice" role="radiogroup" aria-labelledby="provider-label">
            <label v-for="option in providerOptions" :key="option.value">
              <input
                type="radio"
                :value="option.value"
                v-model="llmEndpoint"
                :disabled="option.value === 'aisa' && aisaStatus !== null && !aisaStatus.available"
              />
              <span>{{ option.label }}</span>
            </label>
          </div>
        </div>

        <template v-if="llmEndpoint === 'ollama'">
          <div class="settings-row">
            <label class="settings-label" for="ollama-url">Endpoint URL</label>
            <input id="ollama-url" class="settings-field" type="text" v-model="ollamaEndpointUrl" />
          </div>
          <div class="settings-row">
            <label class="settings-label" for="ollama-model">
              Model
              <small v-if="loadingModels">Loading available models...</small>
              <small v-else-if="availableModels.length"
                >The models your Ollama instance provides.</small
              >
              <small v-else
                >Must be pulled in your Ollama instance. (Could not fetch the list.)</small
              >
            </label>
            <select
              v-if="availableModels.length"
              id="ollama-model"
              class="settings-field"
              v-model="modelName"
            >
              <option v-for="model in availableModels" :key="model" :value="model">
                {{ model }}
              </option>
            </select>
            <input
              v-else
              id="ollama-model"
              class="settings-field"
              v-model="modelName"
              placeholder="e.g. gemma3:1b"
            />
          </div>
        </template>

        <template v-else-if="llmEndpoint === 'openai'">
          <div class="settings-row">
            <label class="settings-label" for="openai-api-key">API key</label>
            <input
              id="openai-api-key"
              class="settings-field"
              type="password"
              autocomplete="off"
              v-model="openaiApiKey"
            />
          </div>
          <div class="settings-row">
            <label class="settings-label" for="openai-model">
              Model
              <small v-if="loadingModels">Loading available models...</small>
              <small v-else-if="!openaiApiKey">Add an API key to list the available models.</small>
            </label>
            <div class="settings-controls model-controls">
              <select
                v-if="availableOpenAiModels.length"
                id="openai-model"
                class="settings-field"
                v-model="openaiModelName"
              >
                <option v-for="model in availableOpenAiModels" :key="model" :value="model">
                  {{ model }}
                </option>
              </select>
              <input v-else id="openai-model" class="settings-field" v-model="openaiModelName" />
              <button
                type="button"
                class="settings-btn"
                :disabled="!openaiApiKey || loadingModels"
                @click="fetchOpenAiModels"
              >
                {{ loadingModels ? 'Loading...' : 'Fetch Models' }}
              </button>
            </div>
          </div>
        </template>

        <template v-else-if="llmEndpoint === 'gemini'">
          <div class="settings-row">
            <label class="settings-label" for="gemini-api-key">API key</label>
            <input
              id="gemini-api-key"
              class="settings-field"
              type="password"
              autocomplete="off"
              v-model="geminiApiKey"
            />
          </div>
          <div class="settings-row">
            <label class="settings-label" for="gemini-model">
              Model
              <small v-if="loadingModels">Loading available models...</small>
              <small v-else-if="!geminiApiKey">Add an API key to list the available models.</small>
            </label>
            <div class="settings-controls model-controls">
              <select
                v-if="availableGeminiModels.length"
                id="gemini-model"
                class="settings-field"
                v-model="geminiModelName"
              >
                <option v-for="model in availableGeminiModels" :key="model" :value="model">
                  {{ model }}
                </option>
              </select>
              <input v-else id="gemini-model" class="settings-field" v-model="geminiModelName" />
              <button
                type="button"
                class="settings-btn"
                :disabled="!geminiApiKey || loadingModels"
                @click="fetchGeminiModels"
              >
                {{ loadingModels ? 'Loading...' : 'Fetch Models' }}
              </button>
            </div>
          </div>
        </template>

        <template v-else-if="llmEndpoint === 'aisa'">
          <div class="settings-row inline">
            <span class="settings-label">
              Connection
              <small v-if="aisaStatus === null">Checking AISA availability...</small>
              <small v-else-if="aisaStatus.available">
                Connected via <code>{{ aisaStatus.base_url }}</code>. Credentials are managed by the
                cluster; no API key is needed here.
              </small>
              <small v-else>
                AISA is not configured on this deployment. The other providers keep working.
                Operators enable it with <code>aisa.enabled=true</code> in the Helm chart (or
                <code>AISA_BASE_URL</code>/<code>AISA_API_KEY</code>).
              </small>
            </span>
            <span v-if="aisaStatus?.available" class="settings-chip accent">Connected</span>
          </div>
          <div class="settings-row">
            <label class="settings-label" for="aisa-model">
              Model
              <small v-if="availableAisaModels.length"
                >Only models with a healthy backend are listed.</small
              >
              <small v-else-if="aisaStatus?.default_model"
                >Consumer default model: {{ aisaStatus.default_model }}</small
              >
            </label>
            <div class="settings-controls model-controls">
              <select
                v-if="availableAisaModels.length"
                id="aisa-model"
                class="settings-field"
                v-model="aisaModelName"
              >
                <option v-for="model in availableAisaModels" :key="model" :value="model">
                  {{ model }}
                </option>
              </select>
              <input
                v-else
                id="aisa-model"
                class="settings-field"
                v-model="aisaModelName"
                :placeholder="aisaStatus?.default_model || 'e.g. qwen3:8b'"
              />
              <button
                type="button"
                class="settings-btn"
                :disabled="!aisaStatus?.available || loadingModels"
                @click="fetchAisaModels"
              >
                {{ loadingModels ? 'Loading...' : 'Fetch Models' }}
              </button>
            </div>
          </div>
        </template>
      </section>
    </div>

    <!-- System -->
    <div v-show="activeTab === 'system'" class="tab-content">
      <section class="settings-group">
        <h2 class="settings-group-title">Access</h2>
        <div class="settings-row inline">
          <label class="settings-label" for="public-read">
            Public Stream
            <small>Anyone can read the Stream page without logging in.</small>
          </label>
          <input
            id="public-read"
            class="settings-switch"
            type="checkbox"
            v-model="allowPublicRead"
          />
        </div>
        <details class="settings-fold">
          <summary>
            <span class="settings-fold-title">
              GitHub sign-in
              <small>{{ githubClientId ? 'Client set' : 'Not set here' }}</small>
            </span>
          </summary>
          <div class="settings-fold-body">
            <p class="settings-desc">
              From a GitHub OAuth app whose callback URL is this site's <code>/login</code>. The
              environment variables <code>GITHUB_CLIENT_ID</code> and
              <code>GITHUB_CLIENT_SECRET</code> take precedence over these.
            </p>
            <div class="settings-row">
              <label class="settings-label" for="github-client-id">GitHub Client ID</label>
              <input
                id="github-client-id"
                class="settings-field"
                type="text"
                v-model="githubClientId"
                autocomplete="off"
                placeholder="e.g. Ov23li..."
              />
            </div>
            <div class="settings-row">
              <label class="settings-label" for="github-client-secret">GitHub Client Secret</label>
              <input
                id="github-client-secret"
                class="settings-field"
                type="password"
                v-model="githubClientSecret"
                autocomplete="new-password"
              />
            </div>
          </div>
        </details>
      </section>

      <section class="settings-group">
        <h2 class="settings-group-title">Feed refresh</h2>
        <div class="settings-row inline">
          <label class="settings-label" for="scheduler-enabled">
            Scheduler
            <small v-if="schedulerEnabled">Feeds refresh on the interval below.</small>
            <small v-else>Paused. Turn this on to resume automatic updates.</small>
          </label>
          <input
            id="scheduler-enabled"
            class="settings-switch"
            type="checkbox"
            v-model="schedulerEnabled"
          />
        </div>
        <div class="settings-row inline">
          <label class="settings-label" for="interval">
            Interval
            <small>Seconds between checks for new articles.</small>
          </label>
          <input
            id="interval"
            class="settings-field short"
            type="number"
            v-model="iterationInterval"
            min="60"
            step="60"
            :disabled="!schedulerEnabled"
          />
        </div>
        <div class="settings-row inline">
          <span class="settings-label">
            Scheduler logs
            <small>The last 50 entries.</small>
          </span>
          <button type="button" class="settings-btn" @click="openSchedulerLogs">
            View Scheduler Logs
          </button>
        </div>
      </section>

      <ModelCatalogEditor />

      <BlueskyAccount v-if="isAdmin" />

      <section class="settings-group">
        <h2 class="settings-group-title">Chat export</h2>
        <div class="settings-row inline">
          <label class="settings-label" for="verbose-chat-export">
            Verbose export
            <small
              >Include tool calls, metadata and a trace summary in exported chat markdown, for all
              users.</small
            >
          </label>
          <input
            id="verbose-chat-export"
            class="settings-switch"
            type="checkbox"
            v-model="verboseChatExport"
          />
        </div>
      </section>

      <section class="settings-group">
        <h2 class="settings-group-title">Backup</h2>
        <div class="settings-row">
          <span class="settings-label">
            Settings file
            <small
              >Export to a JSON file or restore from one. The export includes your API keys.</small
            >
          </span>
          <div class="settings-controls">
            <button type="button" class="settings-btn" @click="exportSettings">
              Export Settings
            </button>
            <button type="button" class="settings-btn" @click="triggerImport">
              Import Settings
            </button>
            <input
              type="file"
              ref="fileInput"
              style="display: none"
              accept=".json"
              aria-label="Settings file to import"
              @change="importSettings"
            />
          </div>
        </div>
      </section>
    </div>

    <!-- About -->
    <div v-show="activeTab === 'about'" class="tab-content">
      <section class="settings-group">
        <h2 class="settings-group-title">About Moirai</h2>
        <p class="settings-desc">{{ aboutDescription }}</p>
        <div class="version-list">
          <div v-for="component in componentVersions" :key="component.name" class="version-row">
            <span class="version-name">{{ component.name }}</span>
            <span class="version-value">{{ component.version }}</span>
          </div>
        </div>
        <div class="settings-actions">
          <button type="button" class="settings-btn" @click="copyAbout">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
              <path
                d="M8 8V4a2 2 0 0 1 2-2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2h-4v4a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V10a2 2 0 0 1 2-2h2zm2 0h4a2 2 0 0 1 2 2v2h2V4h-8v4zm4 4H6v8h8v-8z"
              />
            </svg>
            Copy details
          </button>
          <span v-if="copyStatus" class="copy-status" aria-live="polite">{{ copyStatus }}</span>
        </div>
      </section>
    </div>

    <div v-if="activeTab === 'user' || activeTab === 'system'" class="settings-actions end">
      <button type="button" class="settings-btn primary" @click="saveSettings">Save</button>
    </div>

    <div v-if="showSchedulerLogs" class="modal-backdrop">
      <dialog
        ref="schedulerLogsDialog"
        class="modal-panel"
        aria-labelledby="scheduler-logs-title"
        @close="closeSchedulerLogs"
        @mousedown.self="closeSchedulerLogs"
      >
        <div class="modal-header">
          <h3 id="scheduler-logs-title">Scheduler Logs</h3>
          <button type="button" class="settings-btn" @click="closeSchedulerLogs">Close</button>
        </div>
        <div class="modal-body">
          <div v-if="schedulerLogsLoading" class="modal-state">Loading logs...</div>
          <div v-else-if="schedulerLogsError" class="modal-state">{{ schedulerLogsError }}</div>
          <div v-else-if="!schedulerLogs.length" class="modal-state">No scheduler logs yet.</div>
          <ul v-else class="scheduler-logs">
            <li
              v-for="(log, index) in schedulerLogs"
              :key="`${log.timestamp}-${index}`"
              class="scheduler-log"
            >
              <div class="log-line">
                <span class="log-time">{{ formatLogTimestamp(log.timestamp) }}</span>
                <span class="log-event">{{ log.event }}</span>
              </div>
              <div class="log-message">{{ log.message }}</div>
              <div v-if="log.metadata" class="log-meta">
                <span v-for="(value, key) in log.metadata" :key="key">{{ key }}={{ value }}</span>
              </div>
            </li>
          </ul>
        </div>
        <div class="modal-footer">
          <button
            type="button"
            class="settings-btn"
            :disabled="schedulerLogsLoading"
            @click="fetchSchedulerLogs"
          >
            Refresh
          </button>
        </div>
      </dialog>
    </div>
  </div>
</template>

<style scoped>
/* The Stream page's frame: one column, a header with a line under it. */
.settings-page {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  box-sizing: border-box;
  width: 100%;
  max-width: 900px;
  margin: 0 auto;
  padding: 20px 20px 60px;
  text-align: left;
}

.page-header {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  justify-content: space-between;
  gap: 4px 12px;
}

.page-header h1 {
  margin: 0;
  font-size: 2rem;
}

.signed-in-as {
  font-size: 0.9rem;
  opacity: 0.8;
  overflow-wrap: anywhere;
}

/* No overflow here: a tab's line sits on the row's own (margin-bottom: -2px), and a
   row that scrolls sideways would then also scroll up and down and show a scrollbar. */
.tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 0 20px;
  margin: 10px 0 0;
  border-bottom: 2px solid var(--border-color);
}

.tab-btn,
.tab-btn:hover {
  min-width: 0;
  margin-bottom: -2px;
  padding: 10px 0;
  background: transparent;
  border: none;
  border-bottom: 2px solid transparent;
  border-radius: 0;
  box-shadow: none;
  color: var(--text-color);
  font-size: 1rem;
  font-weight: 500;
  white-space: nowrap;
  opacity: 0.7;
  cursor: pointer;
}

.tab-btn:hover {
  opacity: 1;
}

.tab-btn:focus:not(:focus-visible) {
  outline: none;
}

.tab-btn.active {
  border-bottom-color: var(--accent-text);
  opacity: 1;
}

/* The provider: radio buttons drawn as one segmented control. */
.provider-choice {
  display: flex;
  flex-wrap: wrap;
}

.provider-choice label {
  cursor: pointer;
}

.provider-choice input {
  position: absolute;
  opacity: 0;
}

.provider-choice span {
  display: block;
  min-height: 36px;
  box-sizing: border-box;
  margin-left: -1px;
  padding: 6px 14px;
  border: 1px solid var(--border-color);
}

.provider-choice label:first-child span {
  margin-left: 0;
  border-radius: 4px 0 0 4px;
}

.provider-choice label:last-child span {
  border-radius: 0 4px 4px 0;
}

.provider-choice input:checked + span {
  position: relative;
  background: var(--primary-color);
  border-color: var(--primary-color);
  color: #fff;
}

.provider-choice input:disabled + span {
  opacity: 0.5;
  cursor: not-allowed;
}

.provider-choice input:focus-visible + span {
  position: relative;
  outline: 2px solid var(--accent-text);
  outline-offset: 2px;
}

.model-controls {
  flex: 0 1 300px;
  flex-wrap: nowrap;
}

.model-controls .settings-field {
  flex: 1 1 auto;
}

@media (max-width: 520px) {
  .model-controls {
    flex-basis: 100%;
  }
}

code {
  padding: 1px 5px;
  border-radius: 3px;
  background: color-mix(in srgb, var(--text-color) 10%, transparent);
  font-size: 0.85em;
}

.version-list {
  font-variant-numeric: tabular-nums;
}

.version-row {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  padding: 10px 0;
  border-bottom: 1px solid var(--border-color);
}

.version-name {
  font-weight: 500;
}

.version-value {
  text-align: right;
  opacity: 0.8;
}

.copy-status {
  align-self: center;
  font-size: 0.85rem;
  opacity: 0.7;
}

.modal-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(12, 14, 18, 0.45);
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 24px;
  z-index: 200;
}

.modal-panel {
  background: var(--card-bg);
  color: var(--text-color);
  border: 1px solid var(--border-color);
  border-radius: 12px;
  width: min(90vw, 720px);
  max-height: 80vh;
  display: flex;
  flex-direction: column;
  box-shadow: 0 24px 48px rgba(0, 0, 0, 0.25);
  padding: 0;
  margin: auto;
}

.modal-panel::backdrop {
  background: transparent; /* .modal-backdrop dims the page */
}

.modal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 16px 18px;
  border-bottom: 1px solid var(--border-color);
}

.modal-header h3 {
  margin: 0;
}

.modal-body {
  padding: 16px 18px;
  overflow: auto;
}

.modal-footer {
  padding: 12px 18px;
  border-top: 1px solid var(--border-color);
  display: flex;
  justify-content: flex-end;
}

.modal-state {
  color: var(--text-color);
  opacity: 0.8;
}

.scheduler-logs {
  list-style: none;
  margin: 0;
  padding: 0;
  display: grid;
  gap: 12px;
}

.scheduler-log {
  padding: 10px 12px;
  border: 1px solid var(--border-color);
  border-radius: 8px;
  background: color-mix(in srgb, var(--card-bg) 80%, var(--input-bg));
}

.log-line {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  font-size: 0.9rem;
  opacity: 0.8;
}

.log-event {
  text-transform: capitalize;
  font-weight: 600;
}

.log-message {
  margin-top: 6px;
}

.log-meta {
  margin-top: 6px;
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  font-size: 0.85rem;
  opacity: 0.75;
}

.log-meta span {
  background: var(--input-bg);
  padding: 2px 6px;
  border-radius: 4px;
  border: 1px solid var(--border-color);
}
</style>
