import { computed, onBeforeUnmount, ref, watch, type ComputedRef, type Ref, type WatchStopHandle } from 'vue'
import { useRoute } from 'vue-router'
import { asApiErrorLike } from '@/api/client.js'
import { getTranslationState, translateEntity } from '@/api/endpoints/translations.js'
import type { EntityType, Locale, TranslatedFields, TranslationState, TranslationView } from '@/api/schema.js'
import { localizeError } from '@/locales/index.js'
import { useSessionStore } from '@/stores/session.js'
import { DEFAULT_TRANSLATION_MAX_CHARS } from '@/utils/translations.js'

export interface TranslationSessionLike {
  authMode: string
  actingUserId: string
  backendOffline: boolean
  sessionRevision: number
  lang: Locale
}

const MAX_MEMORY_CACHE_ENTRIES = 200

const translationState = ref<TranslationState | null>(null)
const translationMemoryCache = new Map<string, TranslationView>()

let activeSession: TranslationSessionLike | null = null
let stateSeq = 0
let stateController: AbortController | null = null
let stateSessionWatcher: WatchStopHandle | null = null
let stateLangWatcher: WatchStopHandle | null = null
let loadedForKey: string | null = null

let getStateImpl: typeof getTranslationState = getTranslationState
let translateEntityImpl: typeof translateEntity = translateEntity

export const translationAvailable = computed<boolean>(() =>
  Boolean(translationState.value?.available),
)

export const translationMaxChars = computed<number>(() => {
  const n = Number(translationState.value?.max_chars)
  return Number.isFinite(n) && n > 0 ? n : DEFAULT_TRANSLATION_MAX_CHARS
})

function buildSessionKey(session: TranslationSessionLike | null): string {
  if (!session || session.authMode === 'none' || session.backendOffline) return ''
  return `${session.authMode}:${session.actingUserId}:${session.sessionRevision}`
}

function abortStateRequest(): void {
  if (stateController) {
    try {
      stateController.abort()
    } catch {
      /* ignore */
    }
    stateController = null
  }
}

export function clearTranslationMemoryCache(): void {
  translationMemoryCache.clear()
}

function buildCacheKey(
  entityType: EntityType,
  entityId: string,
  targetLocale: Locale,
  revisionKey: string,
): string {
  return `${entityType}:${entityId}:${targetLocale}:${revisionKey}`
}

function readMemoryCache(
  entityType: EntityType,
  entityId: string,
  targetLocale: Locale,
  revisionKey: string,
): TranslationView | null {
  return translationMemoryCache.get(buildCacheKey(entityType, entityId, targetLocale, revisionKey)) ?? null
}

function writeMemoryCache(
  entityType: EntityType,
  entityId: string,
  targetLocale: Locale,
  revisionKey: string,
  view: TranslationView,
): void {
  const key = buildCacheKey(entityType, entityId, targetLocale, revisionKey)
  if (translationMemoryCache.has(key)) {
    translationMemoryCache.delete(key)
  } else if (translationMemoryCache.size >= MAX_MEMORY_CACHE_ENTRIES) {
    const oldestKey = translationMemoryCache.keys().next().value
    if (oldestKey !== undefined) {
      translationMemoryCache.delete(oldestKey)
    }
  }
  translationMemoryCache.set(key, view)
}

function evictEntityCacheEntries(entityType: EntityType, entityId: string): void {
  const prefix = `${entityType}:${entityId}:`
  for (const key of Array.from(translationMemoryCache.keys())) {
    if (key.startsWith(prefix)) {
      translationMemoryCache.delete(key)
    }
  }
}

async function fetchTranslationStateOnce(force = false): Promise<void> {
  const sessionKey = buildSessionKey(activeSession)
  if (!sessionKey) {
    abortStateRequest()
    loadedForKey = null
    translationState.value = null
    clearTranslationMemoryCache()
    return
  }
  if (!force && loadedForKey === sessionKey) {
    return
  }

  abortStateRequest()
  const seq = ++stateSeq
  const controller = new AbortController()
  stateController = controller

  try {
    const res = await getStateImpl({ signal: controller.signal })
    if (seq !== stateSeq || buildSessionKey(activeSession) !== sessionKey) return
    loadedForKey = sessionKey
    translationState.value = {
      available: Boolean(res?.available),
      max_chars:
        Number.isFinite(Number(res?.max_chars)) && Number(res?.max_chars) > 0
          ? Number(res.max_chars)
          : DEFAULT_TRANSLATION_MAX_CHARS,
    }
    if (!translationState.value.available) {
      clearTranslationMemoryCache()
    }
  } catch (err: unknown) {
    const errLike = asApiErrorLike(err)
    if (
      seq !== stateSeq ||
      errLike.name === 'AbortError' ||
      errLike.errorCode === 'REQUEST_ABORTED'
    ) {
      return
    }
    // Fail-closed: hide translation buttons when state cannot be confirmed
    translationState.value = {
      available: false,
      max_chars: DEFAULT_TRANSLATION_MAX_CHARS,
    }
    clearTranslationMemoryCache()
  } finally {
    if (stateController === controller) {
      stateController = null
    }
  }
}

/**
 * Initialize session-scoped `GET /api/v1/translations` check (called once in AppLayout).
 */
export function startTranslationState(session: TranslationSessionLike): void {
  stopTranslationState()
  activeSession = session

  stateSessionWatcher = watch(
    () => [session.authMode, session.actingUserId, session.backendOffline, session.sessionRevision],
    () => {
      clearTranslationMemoryCache()
      loadedForKey = null
      translationState.value = null
      if (session.authMode === 'none' || session.backendOffline) {
        abortStateRequest()
        return
      }
      fetchTranslationStateOnce(true)
    },
    { immediate: true },
  )

  stateLangWatcher = watch(
    () => session.lang,
    () => {
      // Drop in-memory translations when interface language changes (#070)
      clearTranslationMemoryCache()
    },
  )
}

export function stopTranslationState(): void {
  ++stateSeq
  abortStateRequest()
  if (stateSessionWatcher) {
    stateSessionWatcher()
    stateSessionWatcher = null
  }
  if (stateLangWatcher) {
    stateLangWatcher()
    stateLangWatcher = null
  }
  activeSession = null
  loadedForKey = null
}

/**
 * Force re-fetch of `GET /api/v1/translations` (e.g. after chairman saves `translation.enabled`).
 */
export function refreshTranslationState(): Promise<void> {
  loadedForKey = null
  return fetchTranslationStateOnce(true)
}

/**
 * Immediately hide all translation buttons when API responds `403 TRANSLATION_DISABLED`.
 */
export function markTranslationDisabledFromApi(): void {
  translationState.value = {
    available: false,
    max_chars: translationState.value?.max_chars ?? DEFAULT_TRANSLATION_MAX_CHARS,
  }
  loadedForKey = null
  clearTranslationMemoryCache()
}

export function setTranslationApiForTest(overrides?: {
  getTranslationState?: typeof getTranslationState
  translateEntity?: typeof translateEntity
}): void {
  getStateImpl = overrides?.getTranslationState ?? getTranslationState
  translateEntityImpl = overrides?.translateEntity ?? translateEntity
}

export function resetTranslationStateForTest(initialState: TranslationState | null = null): void {
  stopTranslationState()
  translationState.value = initialState ? { ...initialState } : null
  clearTranslationMemoryCache()
  getStateImpl = getTranslationState
  translateEntityImpl = translateEntity
}

export interface UseEntityTranslationOptions {
  entityType: EntityType
  entityId: () => string | null | undefined
  editedAt?: () => string | null | undefined
  isMine?: () => boolean
  disabled?: () => boolean
}

export interface EntityTranslationController {
  canTranslate: ComputedRef<boolean>
  loading: Ref<boolean>
  showingTranslated: Ref<boolean>
  sameLanguage: Ref<boolean>
  errorMessage: Ref<string>
  errorCode: Ref<string>
  canRetry: ComputedRef<boolean>
  translation: Ref<TranslationView | null>
  translatedFields: ComputedRef<TranslatedFields | null>
  translate: () => Promise<void>
  showOriginal: () => void
  toggle: () => Promise<void>
}

function tryUseRoute() {
  try {
    return useRoute()
  } catch {
    return null
  }
}

/**
 * Per-entity translation controller for posts, comments, issues, and polls (#070, #071).
 */
export function useEntityTranslation(
  options: UseEntityTranslationOptions,
): EntityTranslationController {
  const session = useSessionStore()
  const route = tryUseRoute()

  const loading = ref<boolean>(false)
  const showingTranslated = ref<boolean>(false)
  const sameLanguage = ref<boolean>(false)
  const hiddenForItem = ref<boolean>(false)
  const errorMessage = ref<string>('')
  const errorCode = ref<string>('')
  const translation = ref<TranslationView | null>(null)

  let reqSeq = 0
  let controller: AbortController | null = null

  function abortInFlight(): void {
    if (controller) {
      try {
        controller.abort()
      } catch {
        /* ignore */
      }
      controller = null
    }
    loading.value = false
  }

  function resetLocalState(resetHidden = false): void {
    ++reqSeq
    abortInFlight()
    showingTranslated.value = false
    sameLanguage.value = false
    errorMessage.value = ''
    errorCode.value = ''
    translation.value = null
    if (resetHidden) {
      hiddenForItem.value = false
    }
  }

  const canTranslate = computed<boolean>(() => {
    if (!translationAvailable.value) return false
    if (hiddenForItem.value) return false
    if (options.isMine?.()) return false
    if (options.disabled?.()) return false
    const id = options.entityId()
    return typeof id === 'string' && id.trim().length > 0
  })

  const translatedFields = computed<TranslatedFields | null>(() => {
    if (!showingTranslated.value || !translation.value || translation.value.same_language) {
      return null
    }
    return translation.value.fields
  })

  const canRetry = computed<boolean>(() => errorCode.value === 'AI_UNAVAILABLE')

  watch(
    () => options.entityId(),
    () => {
      resetLocalState(true)
    },
  )

  watch(
    () => options.editedAt?.() ?? '',
    (nextVal, prevVal) => {
      if (nextVal !== prevVal) {
        const id = options.entityId()
        if (id) {
          evictEntityCacheEntries(options.entityType, id)
        }
        resetLocalState(true)
      }
    },
  )

  watch(
    () => session.lang,
    () => {
      resetLocalState(false)
    },
  )

  watch(
    () => [session.authMode, session.actingUserId, session.sessionRevision],
    () => {
      resetLocalState(true)
    },
  )

  watch(
    () => Boolean(options.isMine?.() || options.disabled?.()),
    (isBlocked) => {
      if (isBlocked) {
        resetLocalState(false)
      }
    },
  )

  watch(
    () => translationAvailable.value,
    (available) => {
      if (!available) {
        resetLocalState(false)
      }
    },
  )

  if (route) {
    watch(
      () => route.fullPath,
      () => {
        if (controller) {
          ++reqSeq
          abortInFlight()
        }
      },
    )
  }

  onBeforeUnmount(() => {
    ++reqSeq
    abortInFlight()
  })

  async function translate(): Promise<void> {
    if (!canTranslate.value || loading.value) return
    const entityId = options.entityId()
    if (!entityId) return

    const targetLocale = session.lang as Locale
    const revisionKey = String(options.editedAt?.() ?? '')
    const startSessionKey = buildSessionKey(session)

    errorMessage.value = ''
    errorCode.value = ''
    sameLanguage.value = false

    const cached = readMemoryCache(options.entityType, entityId, targetLocale, revisionKey)
    if (cached) {
      translation.value = cached
      if (cached.same_language) {
        sameLanguage.value = true
        showingTranslated.value = false
      } else {
        showingTranslated.value = true
      }
      return
    }

    abortInFlight()
    const seq = ++reqSeq
    const nextController = new AbortController()
    controller = nextController
    loading.value = true

    try {
      const res = await translateEntityImpl(
        {
          entity_type: options.entityType,
          entity_id: entityId,
          target_locale: targetLocale,
        },
        { signal: nextController.signal },
      )
      if (
        seq !== reqSeq ||
        buildSessionKey(session) !== startSessionKey ||
        session.lang !== targetLocale ||
        options.entityId() !== entityId ||
        String(options.editedAt?.() ?? '') !== revisionKey ||
        options.isMine?.() ||
        options.disabled?.()
      ) {
        return
      }

      writeMemoryCache(options.entityType, entityId, targetLocale, revisionKey, res)
      translation.value = res
      if (res.same_language) {
        sameLanguage.value = true
        showingTranslated.value = false
      } else {
        showingTranslated.value = true
        sameLanguage.value = false
      }
    } catch (err: unknown) {
      const errLike = asApiErrorLike(err)
      if (
        seq !== reqSeq ||
        errLike.name === 'AbortError' ||
        errLike.errorCode === 'REQUEST_ABORTED'
      ) {
        return
      }

      const code = errLike.errorCode || ''
      if (code === 'TRANSLATION_DISABLED') {
        markTranslationDisabledFromApi()
        resetLocalState(false)
        return
      }
      if (code === 'NOTHING_TO_TRANSLATE' || code === 'OWN_CONTENT') {
        hiddenForItem.value = true
        showingTranslated.value = false
        errorMessage.value = ''
        errorCode.value = ''
        return
      }

      errorCode.value = code || 'DEFAULT'
      errorMessage.value = localizeError(errLike, session.lang)
    } finally {
      if (seq === reqSeq) {
        loading.value = false
        if (controller === nextController) {
          controller = null
        }
      }
    }
  }

  function showOriginal(): void {
    showingTranslated.value = false
  }

  async function toggle(): Promise<void> {
    if (showingTranslated.value) {
      showOriginal()
    } else {
      await translate()
    }
  }

  return {
    canTranslate,
    loading,
    showingTranslated,
    sameLanguage,
    errorMessage,
    errorCode,
    canRetry,
    translation,
    translatedFields,
    translate,
    showOriginal,
    toggle,
  }
}
