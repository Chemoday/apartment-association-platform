import type {
  EntityType,
  Locale,
  QuestionTranslation,
  TranslationSourceLocale,
} from '@/api/schema.js'

/**
 * Pure translation helpers shared across UI, server mock routes, and offline demo (#070, #071).
 */

export const DEFAULT_TRANSLATION_MAX_CHARS = 12000
export const MIN_TRANSLATABLE_CHARS = 4
export const VALID_TRANSLATION_ENTITY_TYPES: readonly EntityType[] = [
  'POST',
  'COMMENT',
  'ISSUE',
  'POLL',
] as const
export const VALID_TRANSLATION_LOCALES: readonly Locale[] = ['en', 'et', 'ru'] as const

const LETTER_REGEX = /\p{L}/u
const CYRILLIC_REGEX = /[\u0400-\u04FF]/
const ESTONIAN_DIACRITIC_REGEX = /[õäöüÕÄÖÜ]/

export function isValidTranslationEntityType(value: unknown): value is EntityType {
  return (
    typeof value === 'string' &&
    (VALID_TRANSLATION_ENTITY_TYPES as readonly string[]).includes(value)
  )
}

export function isValidTranslationLocale(value: unknown): value is Locale {
  return (
    typeof value === 'string' &&
    (VALID_TRANSLATION_LOCALES as readonly string[]).includes(value)
  )
}

/**
 * Check whether the combined fields have enough translatable content (>= 4 chars and at least one letter).
 */
export function hasTranslatableText(fields: Array<string | null | undefined>): boolean {
  const joined = fields
    .map((f) => (typeof f === 'string' ? f.trim() : ''))
    .filter((f) => f.length > 0)
    .join(' ')
  return joined.length >= MIN_TRANSLATABLE_CHARS && LETTER_REGEX.test(joined)
}

/**
 * Total character length across all non-empty string fields.
 */
export function totalTranslatableChars(fields: Array<string | null | undefined>): number {
  let total = 0
  for (const field of fields) {
    if (typeof field === 'string') {
      total += field.length
    }
  }
  return total
}

/**
 * Deterministic source locale detector used by mock server and offline demo.
 */
export function detectMockSourceLocale(text: string): TranslationSourceLocale {
  const sample = String(text || '')
  if (CYRILLIC_REGEX.test(sample)) return 'ru'
  if (ESTONIAN_DIACRITIC_REGEX.test(sample)) return 'et'
  if (LETTER_REGEX.test(sample)) return 'en'
  return 'other'
}

/**
 * Deterministic hex content version hash (pure JS, works identically in Node and browser).
 */
export function computeMockContentVersion(parts: Array<string | null | undefined>): string {
  const input = parts.map((p) => (p == null ? '' : String(p))).join('\u001f')
  let h1 = 0x811c9dc5
  let h2 = 0x01000193
  for (let i = 0; i < input.length; i += 1) {
    const ch = input.charCodeAt(i)
    h1 ^= ch
    h1 = Math.imul(h1, 0x01000193) >>> 0
    h2 ^= ch + i
    h2 = Math.imul(h2, 0x85ebca6b) >>> 0
  }
  return `${h1.toString(16).padStart(8, '0')}${h2.toString(16).padStart(8, '0')}`
}

/**
 * Format a mock translated string while keeping empty strings empty (e.g., poll without description).
 */
export function formatMockTranslatedText(text: string, targetLocale: Locale): string {
  if (!text) return ''
  return `[${targetLocale}] ${text}`
}

export interface PollQuestionLike {
  id?: string
  question_id?: string
  text: string
  options?: Array<{ id?: string; option_id?: string; value: string }> | null
}

/**
 * Build mock translated poll questions preserving exact question_id and option_id order.
 */
export function buildMockPollQuestionTranslations(
  questions: PollQuestionLike[] | null | undefined,
  targetLocale: Locale,
  sameLanguage: boolean,
): QuestionTranslation[] {
  return (questions || []).map((q) => ({
    question_id: q.question_id ?? q.id ?? '',
    text: sameLanguage ? q.text : formatMockTranslatedText(q.text, targetLocale),
    options: (q.options || []).map((opt) => ({
      option_id: opt.option_id ?? opt.id ?? '',
      value: sameLanguage ? opt.value : formatMockTranslatedText(opt.value, targetLocale),
    })),
  }))
}

/**
 * Build O(1) lookup maps from translated poll questions by question_id and option_id (#071).
 */
export function indexPollQuestionTranslations(
  translatedQuestions: QuestionTranslation[] | null | undefined,
): {
  questionTextById: Map<string, string>
  optionValueById: Map<string, string>
} {
  const questionTextById = new Map<string, string>()
  const optionValueById = new Map<string, string>()
  if (!Array.isArray(translatedQuestions)) {
    return { questionTextById, optionValueById }
  }
  for (const q of translatedQuestions) {
    if (q && typeof q.question_id === 'string' && typeof q.text === 'string') {
      questionTextById.set(q.question_id, q.text)
    }
    for (const opt of q?.options || []) {
      if (opt && typeof opt.option_id === 'string' && typeof opt.value === 'string') {
        optionValueById.set(opt.option_id, opt.value)
      }
    }
  }
  return { questionTextById, optionValueById }
}

/**
 * Compute a deterministic revision fingerprint for a poll's translatable fields
 * so draft edits immediately invalidate in-memory cached translations (#071).
 */
export function buildPollContentRevision(
  poll:
    | {
        title?: string | null
        description?: string | null
        questions?: PollQuestionLike[] | null
      }
    | null
    | undefined,
): string {
  if (!poll) return ''
  const parts: Array<string | null | undefined> = [poll.title ?? '', poll.description ?? '']
  for (const q of poll.questions || []) {
    parts.push(q.question_id ?? q.id ?? '', q.text ?? '')
    for (const opt of q.options || []) {
      parts.push(opt.option_id ?? opt.id ?? '', opt.value ?? '')
    }
  }
  return computeMockContentVersion(parts)
}

export interface MockTranslationOutcome {
  ok: true
  view: {
    entity_type: EntityType
    entity_id: string
    target_locale: Locale
    source_locale: TranslationSourceLocale
    same_language: boolean
    content_version: string
    fields: {
      title: string | null
      body: string | null
      description: string | null
      questions: QuestionTranslation[] | null
    }
  }
}

export interface MockTranslationError {
  ok: false
  status: number
  errorCode: string
  message: string
  extra?: Record<string, unknown>
}

export interface MockTranslationContext {
  enabled: boolean
  maxChars?: number
  payload: unknown
  callerUserId: string
  findPost: (id: string) => {
    id: string
    title: string
    body: string
    author_user_id: string
    hidden_at?: string | null
  } | null
  findComment: (id: string) => {
    id: string
    body: string
    author_user_id: string
    hidden_at?: string | null
  } | null
  findIssue: (id: string) => {
    id: string
    title: string
    description: string
    reporter_user_id: string
  } | null
  findPoll: (id: string) => {
    id: string
    title: string
    description: string
    created_by_user_id?: string | null
    questions: PollQuestionLike[]
  } | null
}

/**
 * Shared mock evaluator for POST /api/v1/translations used by both server routes and offline demo.
 */
export function evaluateMockTranslationRequest(
  ctx: MockTranslationContext,
): MockTranslationOutcome | MockTranslationError {
  const maxChars = ctx.maxChars ?? DEFAULT_TRANSLATION_MAX_CHARS

  if (!ctx.enabled) {
    return {
      ok: false,
      status: 403,
      errorCode: 'TRANSLATION_DISABLED',
      message: 'Translation is currently disabled for this building.',
    }
  }

  const body =
    ctx.payload && typeof ctx.payload === 'object'
      ? (ctx.payload as Record<string, unknown>)
      : {}
  const entityType = body.entity_type
  const entityId = typeof body.entity_id === 'string' ? body.entity_id.trim() : ''
  const targetLocale = body.target_locale

  const validationErrors: Array<{ loc: string[]; message: string; type: string }> = []
  if (!isValidTranslationEntityType(entityType)) {
    validationErrors.push({
      loc: ['body', 'entity_type'],
      message: 'entity_type must be POST, COMMENT, ISSUE, or POLL.',
      type: 'value_error',
    })
  }
  if (!entityId) {
    validationErrors.push({
      loc: ['body', 'entity_id'],
      message: 'entity_id is required.',
      type: 'value_error',
    })
  }
  if (!isValidTranslationLocale(targetLocale)) {
    validationErrors.push({
      loc: ['body', 'target_locale'],
      message: 'target_locale must be en, et, or ru.',
      type: 'value_error',
    })
  }
  if (validationErrors.length > 0) {
    return {
      ok: false,
      status: 422,
      errorCode: 'VALIDATION_ERROR',
      message: 'Invalid translation request.',
      extra: { errors: validationErrors },
    }
  }

  const validType = entityType as EntityType
  const validLocale = targetLocale as Locale

  if (validType === 'POST') {
    const post = ctx.findPost(entityId)
    if (!post) {
      return {
        ok: false,
        status: 404,
        errorCode: 'SOURCE_NOT_FOUND',
        message: 'Post not found.',
      }
    }
    if (post.author_user_id === ctx.callerUserId) {
      return {
        ok: false,
        status: 403,
        errorCode: 'OWN_CONTENT',
        message: 'Cannot translate your own post.',
      }
    }
    if (post.hidden_at) {
      return {
        ok: false,
        status: 422,
        errorCode: 'NOTHING_TO_TRANSLATE',
        message: 'Hidden post has no text to translate.',
      }
    }
    const parts = [post.title || '', post.body || '']
    if (!hasTranslatableText(parts)) {
      return {
        ok: false,
        status: 422,
        errorCode: 'NOTHING_TO_TRANSLATE',
        message: 'Not enough text to translate.',
      }
    }
    if (totalTranslatableChars(parts) > maxChars) {
      return {
        ok: false,
        status: 422,
        errorCode: 'TEXT_TOO_LONG',
        message: 'Text exceeds maximum translatable length.',
      }
    }
    const sourceLocale = detectMockSourceLocale(parts.join(' '))
    const sameLanguage = sourceLocale === validLocale
    return {
      ok: true,
      view: {
        entity_type: 'POST',
        entity_id: post.id,
        target_locale: validLocale,
        source_locale: sourceLocale,
        same_language: sameLanguage,
        content_version: computeMockContentVersion(parts),
        fields: {
          title: sameLanguage ? post.title : formatMockTranslatedText(post.title, validLocale),
          body: sameLanguage ? post.body : formatMockTranslatedText(post.body, validLocale),
          description: null,
          questions: null,
        },
      },
    }
  }

  if (validType === 'COMMENT') {
    const comment = ctx.findComment(entityId)
    if (!comment) {
      return {
        ok: false,
        status: 404,
        errorCode: 'SOURCE_NOT_FOUND',
        message: 'Comment not found.',
      }
    }
    if (comment.author_user_id === ctx.callerUserId) {
      return {
        ok: false,
        status: 403,
        errorCode: 'OWN_CONTENT',
        message: 'Cannot translate your own comment.',
      }
    }
    if (comment.hidden_at) {
      return {
        ok: false,
        status: 422,
        errorCode: 'NOTHING_TO_TRANSLATE',
        message: 'Hidden comment has no text to translate.',
      }
    }
    const parts = [comment.body || '']
    if (!hasTranslatableText(parts)) {
      return {
        ok: false,
        status: 422,
        errorCode: 'NOTHING_TO_TRANSLATE',
        message: 'Not enough text to translate.',
      }
    }
    if (totalTranslatableChars(parts) > maxChars) {
      return {
        ok: false,
        status: 422,
        errorCode: 'TEXT_TOO_LONG',
        message: 'Text exceeds maximum translatable length.',
      }
    }
    const sourceLocale = detectMockSourceLocale(comment.body)
    const sameLanguage = sourceLocale === validLocale
    return {
      ok: true,
      view: {
        entity_type: 'COMMENT',
        entity_id: comment.id,
        target_locale: validLocale,
        source_locale: sourceLocale,
        same_language: sameLanguage,
        content_version: computeMockContentVersion(parts),
        fields: {
          title: null,
          body: sameLanguage ? comment.body : formatMockTranslatedText(comment.body, validLocale),
          description: null,
          questions: null,
        },
      },
    }
  }

  if (validType === 'ISSUE') {
    const issue = ctx.findIssue(entityId)
    if (!issue) {
      return {
        ok: false,
        status: 404,
        errorCode: 'SOURCE_NOT_FOUND',
        message: 'Issue not found.',
      }
    }
    if (issue.reporter_user_id === ctx.callerUserId) {
      return {
        ok: false,
        status: 403,
        errorCode: 'OWN_CONTENT',
        message: 'Cannot translate your own issue report.',
      }
    }
    const parts = [issue.title || '', issue.description || '']
    if (!hasTranslatableText(parts)) {
      return {
        ok: false,
        status: 422,
        errorCode: 'NOTHING_TO_TRANSLATE',
        message: 'Not enough text to translate.',
      }
    }
    if (totalTranslatableChars(parts) > maxChars) {
      return {
        ok: false,
        status: 422,
        errorCode: 'TEXT_TOO_LONG',
        message: 'Text exceeds maximum translatable length.',
      }
    }
    const sourceLocale = detectMockSourceLocale(parts.join(' '))
    const sameLanguage = sourceLocale === validLocale
    return {
      ok: true,
      view: {
        entity_type: 'ISSUE',
        entity_id: issue.id,
        target_locale: validLocale,
        source_locale: sourceLocale,
        same_language: sameLanguage,
        content_version: computeMockContentVersion(parts),
        fields: {
          title: sameLanguage ? issue.title : formatMockTranslatedText(issue.title, validLocale),
          body: null,
          description: sameLanguage
            ? issue.description
            : formatMockTranslatedText(issue.description, validLocale),
          questions: null,
        },
      },
    }
  }

  // POLL
  const poll = ctx.findPoll(entityId)
  if (!poll) {
    return {
      ok: false,
      status: 404,
      errorCode: 'SOURCE_NOT_FOUND',
      message: 'Poll not found.',
    }
  }
  if (poll.created_by_user_id && poll.created_by_user_id === ctx.callerUserId) {
    return {
      ok: false,
      status: 403,
      errorCode: 'OWN_CONTENT',
      message: 'Cannot translate your own poll.',
    }
  }
  const pollParts: string[] = [poll.title || '', poll.description || '']
  for (const q of poll.questions || []) {
    pollParts.push(q.text || '')
    for (const opt of q.options || []) {
      pollParts.push(opt.value || '')
    }
  }
  if (!hasTranslatableText(pollParts)) {
    return {
      ok: false,
      status: 422,
      errorCode: 'NOTHING_TO_TRANSLATE',
      message: 'Not enough text to translate.',
    }
  }
  if (totalTranslatableChars(pollParts) > maxChars) {
    return {
      ok: false,
      status: 422,
      errorCode: 'TEXT_TOO_LONG',
      message: 'Text exceeds maximum translatable length.',
    }
  }
  const sourceLocale = detectMockSourceLocale(pollParts.join(' '))
  const sameLanguage = sourceLocale === validLocale
  const normalizedDescription = poll.description ?? ''
  return {
    ok: true,
    view: {
      entity_type: 'POLL',
      entity_id: poll.id,
      target_locale: validLocale,
      source_locale: sourceLocale,
      same_language: sameLanguage,
      content_version: computeMockContentVersion(pollParts),
      fields: {
        title: sameLanguage ? poll.title : formatMockTranslatedText(poll.title, validLocale),
        body: null,
        description:
          normalizedDescription === ''
            ? ''
            : sameLanguage
              ? normalizedDescription
              : formatMockTranslatedText(normalizedDescription, validLocale),
        questions: buildMockPollQuestionTranslations(poll.questions, validLocale, sameLanguage),
      },
    },
  }
}

