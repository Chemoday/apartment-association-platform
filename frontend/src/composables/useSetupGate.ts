import { computed, ref } from 'vue'
import { asApiErrorLike } from '@/api/client.js'
import { getSetupState } from '@/api/endpoints/setup.js'
import type { SetupStateResponse } from '@/api/schema.js'
import { useSessionStore } from '@/stores/session.js'

const setupState = ref<SetupStateResponse | null>(null)
const setupLoading = ref<boolean>(false)
const setupError = ref<unknown>(null)
let loadedSessionKey = ''
let activeController: AbortController | null = null
let requestSeq = 0

function abortSetupRequest(): void {
  requestSeq += 1
  if (activeController) {
    try {
      activeController.abort()
    } catch {
      /* ignore */
    }
    activeController = null
  }
  setupLoading.value = false
}

export function resetSetupGateForTest(): void {
  abortSetupRequest()
  setupState.value = null
  setupError.value = null
  loadedSessionKey = ''
}

/**
 * Shared setup gate composable (`GET /api/v1/setup`, #076).
 * Only asks the backend for a signed-in chairman, once per session (and when refreshed).
 */
export function useSetupGate() {
  const session = useSessionStore()

  const isEligibleChairman = computed<boolean>(
    () => session.isSignedIn && session.buildingRole === 'CHAIRMAN',
  )

  const isSetupOpen = computed<boolean>(
    () => isEligibleChairman.value && setupState.value?.state === 'OPEN',
  )

  function currentSessionKey(): string {
    return `${session.actingUserId}:${session.sessionRevision}:${session.buildingRole}`
  }

  async function ensureSetupState(force: boolean = false): Promise<SetupStateResponse | null> {
    if (!isEligibleChairman.value) {
      abortSetupRequest()
      setupState.value = null
      setupError.value = null
      loadedSessionKey = ''
      return null
    }

    const key = currentSessionKey()
    if (!force && loadedSessionKey === key && setupState.value !== null) {
      return setupState.value
    }

    abortSetupRequest()
    const seq = ++requestSeq
    const controller = new AbortController()
    activeController = controller
    setupLoading.value = true
    setupError.value = null

    try {
      const res = await getSetupState({ signal: controller.signal })
      if (seq !== requestSeq) return null
      setupState.value = res
      loadedSessionKey = key
      return res
    } catch (err: unknown) {
      const errLike = asApiErrorLike(err)
      if (
        seq !== requestSeq ||
        errLike.errorCode === 'REQUEST_ABORTED' ||
        errLike.name === 'AbortError'
      ) {
        return null
      }
      setupError.value = err
      setupState.value = null
      return null
    } finally {
      if (seq === requestSeq) {
        setupLoading.value = false
        activeController = null
      }
    }
  }

  return {
    setupState,
    setupLoading,
    setupError,
    isEligibleChairman,
    isSetupOpen,
    ensureSetupState,
    refreshSetupState: () => ensureSetupState(true),
  }
}
