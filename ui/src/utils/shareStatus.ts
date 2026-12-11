// Where the deployment can share to (GET /api/share/status, #379). Asked once
// per page load: the answer changes only when the deployment's credentials do.
import { authFetch } from './authFetch'

export interface ShareStatus {
  configured: boolean
  handle: string | null
}

const NOT_CONFIGURED: ShareStatus = { configured: false, handle: null }

let pending: Promise<ShareStatus> | null = null

const fetchStatus = async (): Promise<ShareStatus> => {
  // A failed check hides the action; it must not send the reader to the login.
  const response = await authFetch('/api/share/status', { requireAuth: false })
  if (!response.ok) throw new Error(`HTTP ${response.status}`)
  const bluesky = (await response.json())?.bluesky
  return bluesky?.configured && typeof bluesky.handle === 'string'
    ? { configured: true, handle: bluesky.handle }
    : NOT_CONFIGURED
}

export const loadShareStatus = (): Promise<ShareStatus> => {
  pending ??= fetchStatus().catch((error) => {
    console.warn('Share status check failed:', error)
    // Not kept: the next subject asks again.
    pending = null
    return NOT_CONFIGURED
  })
  return pending
}
