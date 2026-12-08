import { ref } from 'vue'
import { createI18n } from 'vue-i18n'
import type { Locale } from '../api/schema.js'
import { formatMonthName } from '../utils/dates.js'
import en from './en.js'

export interface SupportedLocaleOption {
  code: Locale
  label: string
}

export const SUPPORTED_LOCALES: SupportedLocaleOption[] = [
  { code: 'en', label: 'EN' },
  { code: 'et', label: 'ET' },
  { code: 'ru', label: 'RU' },
]

export type LocaleDictionary = typeof en
type MutableLocaleDictionary = Record<string, unknown>

const LANG_KEY = 'hoa_ui_lang'

/**
 * Reactive counter incremented whenever a lazy locale dictionary chunk finishes loading.
 * Consumed by `session.t`, `localizeError`, `useTranslations`, and layout title watchers
 * so UI and `document.title` re-evaluate immediately when `et.ts` / `ru.ts` arrives.
 */
export const localeMessagesRevision = ref<number>(0)

export function readStoredLocale(): Locale {
  try {
    const saved = localStorage.getItem(LANG_KEY)
    if (saved && SUPPORTED_LOCALES.some((l) => l.code === saved)) {
      return saved as Locale
    }
  } catch {
    /* ignore */
  }
  return 'en'
}

const MESSAGES: Record<Locale, MutableLocaleDictionary> = {
  en: en as unknown as MutableLocaleDictionary,
  et: {},
  ru: {},
}

const loadedLocales = new Set<Locale>(['en'])

const LOCALE_LOADERS: Record<Locale, () => Promise<MutableLocaleDictionary>> = {
  en: async () => en as unknown as MutableLocaleDictionary,
  et: () => import('./et.js').then((mod) => mod.default as unknown as MutableLocaleDictionary),
  ru: () => import('./ru.js').then((mod) => mod.default as unknown as MutableLocaleDictionary),
}

const inFlightLoads = new Map<Locale, Promise<MutableLocaleDictionary>>()

export const i18n = createI18n({
  legacy: false,
  globalInjection: true,
  locale: readStoredLocale(),
  fallbackLocale: 'en',
  messages: MESSAGES as Record<string, Record<string, never>>,
})

export function normalizeLocaleCode(newLocale: unknown): Locale {
  const code =
    newLocale &&
    typeof newLocale === 'object' &&
    'code' in newLocale &&
    typeof (newLocale as { code?: unknown }).code === 'string'
      ? (newLocale as { code: string }).code
      : typeof newLocale === 'string'
        ? newLocale
        : ''
  return SUPPORTED_LOCALES.some((l) => l.code === code) ? (code as Locale) : 'en'
}

export function isLocaleLoaded(localeCode: unknown): boolean {
  return loadedLocales.has(normalizeLocaleCode(localeCode))
}

/**
 * Test-only helper to simulate a cold (unloaded) lazy locale chunk in unit tests.
 */
export function evictLocaleForTest(
  localeCode: 'et' | 'ru',
  customLoader: (() => Promise<MutableLocaleDictionary>) | null = null,
): void {
  if (localeCode !== 'et' && localeCode !== 'ru') return
  loadedLocales.delete(localeCode)
  inFlightLoads.delete(localeCode)
  MESSAGES[localeCode] = {}
  i18n.global.setLocaleMessage(localeCode, {} as Record<string, never>)
  if (customLoader) {
    LOCALE_LOADERS[localeCode] = customLoader
  } else if (localeCode === 'et') {
    LOCALE_LOADERS.et = () =>
      import('./et.js').then((mod) => mod.default as unknown as MutableLocaleDictionary)
  } else {
    LOCALE_LOADERS.ru = () =>
      import('./ru.js').then((mod) => mod.default as unknown as MutableLocaleDictionary)
  }
  localeMessagesRevision.value += 1
}

/**
 * Lazy-load a locale dictionary chunk on demand and register it with vue-i18n.
 */
export async function ensureLocaleLoaded(localeCode: unknown): Promise<MutableLocaleDictionary> {
  const valid = normalizeLocaleCode(localeCode)
  if (loadedLocales.has(valid)) return MESSAGES[valid]
  const existing = inFlightLoads.get(valid)
  if (existing) return existing

  const loader = LOCALE_LOADERS[valid]
  const promise = loader()
    .then((dict) => {
      MESSAGES[valid] = dict
      loadedLocales.add(valid)
      i18n.global.setLocaleMessage(valid, dict as Record<string, never>)
      localeMessagesRevision.value += 1
      return dict
    })
    .finally(() => {
      inFlightLoads.delete(valid)
    })

  inFlightLoads.set(valid, promise)
  return promise
}

// Under Node/Vite-SSR test runners, preload et & ru so synchronous assertions work,
// while production client Vite builds replace import.meta.env.SSR with false and code-split them.
if (typeof import.meta.env === 'undefined' || import.meta.env.SSR) {
  await Promise.all([ensureLocaleLoaded('et'), ensureLocaleLoaded('ru')])
}

/**
 * Synchronize vue-i18n locale, localStorage, and document.documentElement.lang.
 * Triggers lazy dictionary loading automatically if the locale chunk is not yet loaded.
 */
export function setI18nLocale(newLocale: unknown): Locale {
  const valid = normalizeLocaleCode(newLocale)
  if (!loadedLocales.has(valid)) {
    ensureLocaleLoaded(valid).catch(() => {})
  }
  i18n.global.locale.value = valid
  try {
    localStorage.setItem(LANG_KEY, valid)
  } catch {
    /* ignore */
  }
  if (typeof document !== 'undefined' && document.documentElement) {
    document.documentElement.lang = valid
  }
  return valid
}

interface ErrorObjectInput {
  errorCode?: string
  traceId?: string
  payload?: Record<string, unknown> | null
}

/**
 * Localize an error_code from the API without relying on English developer message.
 * Supports `localizeError(errObj)`, `localizeError(errObj, lang)`, `localizeError(errObj, tFn)`,
 * and `localizeError(errorCode, payload, lang)`.
 */
export function localizeError(
  errorOrCode: unknown,
  payload: Record<string, unknown> | string | ((...args: unknown[]) => unknown) | null | undefined = {},
  lang?: string,
): string {
  let normalizedPayload: Record<string, unknown> = {}
  let resolvedLang = lang
  if (typeof payload === 'string') {
    resolvedLang = payload
    normalizedPayload = {}
  } else if (payload && typeof payload === 'object') {
    normalizedPayload = payload
  }

  if (errorOrCode && typeof errorOrCode === 'object') {
    const err = errorOrCode as ErrorObjectInput
    const errPayload = err.payload && typeof err.payload === 'object' ? err.payload : {}
    const code =
      err.errorCode ||
      (typeof errPayload.error_code === 'string' ? errPayload.error_code : '') ||
      'DEFAULT'
    const mergedPayload: Record<string, unknown> = {
      ...errPayload,
      trace_id:
        err.traceId || (typeof errPayload.trace_id === 'string' ? errPayload.trace_id : '') || '',
      ...normalizedPayload,
    }
    return localizeError(code, mergedPayload, resolvedLang)
  }

  // Touch reactive revision so computed callers (e.g. ErrorCard) re-evaluate when lazy locale loads
  void localeMessagesRevision.value
  const errorCode = typeof errorOrCode === 'string' ? errorOrCode : 'DEFAULT'
  const activeLocale = normalizeLocaleCode(resolvedLang || i18n.global.locale.value || 'en')
  const localeErrors = loadedLocales.has(activeLocale)
    ? (MESSAGES[activeLocale]?.errors as Record<string, string> | undefined)
    : undefined
  const dict = localeErrors || (MESSAGES.en.errors as Record<string, string>)

  let key = dict[errorCode] ? errorCode : 'DEFAULT'
  if (
    (errorCode === 'PASSWORD_TOO_WEAK' || errorCode === 'RATE_LIMITED') &&
    normalizedPayload.reason
  ) {
    const reasonKey = `${errorCode}_${String(normalizedPayload.reason).toUpperCase()}`
    if (dict[reasonKey]) {
      key = reasonKey
    }
  }

  const validationErrors = normalizedPayload.errors
  if (errorCode === 'VALIDATION_ERROR' && Array.isArray(validationErrors)) {
    const messages = validationErrors
      .map((e) =>
        e && typeof e === 'object' && typeof (e as { message?: unknown }).message === 'string'
          ? (e as { message: string }).message.trim()
          : '',
      )
      .filter(Boolean)
    if (messages.length > 0) {
      return messages.join(' ')
    }
  }

  const rawSeconds = Number(
    normalizedPayload.retry_after_seconds ?? normalizedPayload.seconds ?? 60,
  )
  const seconds = Number.isFinite(rawSeconds) && rawSeconds > 0 ? Math.ceil(rawSeconds) : 60
  const minutes = Math.max(1, Math.ceil(seconds / 60))

  const previousValue =
    normalizedPayload.previous_value ||
    (activeLocale === 'et' ? 'eelmine' : activeLocale === 'ru' ? 'предыдущее' : 'previous')
  const allowedStatusesRaw = Array.isArray(normalizedPayload.allowed_statuses)
    ? normalizedPayload.allowed_statuses
    : []
  const allowedStatuses =
    allowedStatusesRaw.join(', ') ||
    (activeLocale === 'et' ? 'puudub' : activeLocale === 'ru' ? 'нет' : 'none')
  const traceId = typeof normalizedPayload.trace_id === 'string' ? normalizedPayload.trace_id : ''
  const traceSuffix = traceId
    ? activeLocale === 'et'
      ? ` Veakood: ${traceId}`
      : activeLocale === 'ru'
        ? ` Код ошибки: ${traceId}`
        : ` Error code: ${traceId}`
    : ''

  const targetPeriod =
    typeof normalizedPayload.target_period_code === 'string'
      ? normalizedPayload.target_period_code
      : ''
  const month = targetPeriod
    ? formatMonthName(targetPeriod, activeLocale)
    : typeof normalizedPayload.month === 'string'
      ? normalizedPayload.month
      : ''

  const rawDate =
    typeof normalizedPayload.date === 'string' && normalizedPayload.date.trim()
      ? normalizedPayload.date.trim()
      : typeof normalizedPayload.self_confirmable_from === 'string' &&
          normalizedPayload.self_confirmable_from.trim()
        ? normalizedPayload.self_confirmable_from.trim().slice(0, 10)
        : ''
  if (key === 'NOT_CONFIRMABLE_YET' && !rawDate && dict.NOT_CONFIRMABLE_YET_NO_DATE) {
    key = 'NOT_CONFIRMABLE_YET_NO_DATE'
  }

  return String(
    i18n.global.t(
      `errors.${key}`,
      {
        ...normalizedPayload,
        date: rawDate,
        month,
        seconds,
        minutes,
        previous_value: previousValue,
        allowed_statuses: allowedStatuses,
        trace_suffix: traceSuffix,
      },
      { locale: activeLocale },
    ),
  )
}

/**
 * Get dictionary for current language.
 */
export function useTranslations(lang?: string): LocaleDictionary {
  void localeMessagesRevision.value
  const activeLocale = normalizeLocaleCode(lang || i18n.global.locale.value || 'en')
  return (loadedLocales.has(activeLocale) ? MESSAGES[activeLocale] : MESSAGES.en) as LocaleDictionary
}
