import { apiRequest } from '../client.js'
import type { TranslationRequest, TranslationState, TranslationView } from '../schema.js'

/**
 * Fetch whether user-content translation is available for the caller's building (#070).
 */
export function getTranslationState(
  options: { signal?: AbortSignal } = {},
): Promise<TranslationState> {
  return apiRequest<TranslationState>('/translations', {
    ...(options?.signal ? { signal: options.signal } : {}),
  })
}

/**
 * Request an AI translation for a post, comment, issue report, or poll into `target_locale` (#070, #071).
 */
export function translateEntity(
  payload: TranslationRequest,
  options: { signal?: AbortSignal } = {},
): Promise<TranslationView> {
  return apiRequest<TranslationView>('/translations', {
    method: 'POST',
    body: {
      entity_type: payload.entity_type,
      entity_id: payload.entity_id,
      target_locale: payload.target_locale,
    },
    ...(options?.signal ? { signal: options.signal } : {}),
  })
}
