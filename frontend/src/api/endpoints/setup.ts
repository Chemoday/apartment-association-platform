import { ApiError, apiRequest, apiUpload } from '../client.js'
import type {
  ApplyResponse,
  CheckResponse,
  CsvResponse,
  DraftRequest,
  DraftResponse,
  SetupRow,
  SetupStateResponse,
} from '../schema.js'
import { MAX_SETUP_CSV_BYTES } from '../../utils/setupWizard.js'

/**
 * GET /api/v1/setup — gate & metadata for the building setup wizard (chairman only).
 */
export function getSetupState(
  options: { signal?: AbortSignal } = {},
): Promise<SetupStateResponse> {
  return apiRequest<SetupStateResponse>('/setup', { signal: options.signal })
}

/**
 * POST /api/v1/setup/draft — build initial editable rows from REGISTER or COUNT.
 */
export function draftSetup(
  payload: DraftRequest,
  options: { signal?: AbortSignal } = {},
): Promise<DraftResponse> {
  return apiRequest<DraftResponse>('/setup/draft', {
    method: 'POST',
    body: payload,
    signal: options.signal,
  })
}

/**
 * POST /api/v1/setup/draft/csv — download `building-template.csv` (`;` separated, decimal commas).
 */
export async function downloadSetupDraftCsv(
  payload: DraftRequest,
  options: { signal?: AbortSignal } = {},
): Promise<Blob> {
  const response = await apiRequest<Response>('/setup/draft/csv', {
    method: 'POST',
    body: payload,
    raw: true,
    signal: options.signal,
  })
  return response.blob()
}

/**
 * POST /api/v1/setup/csv — upload raw spreadsheet file bytes with `Content-Type: text/csv`.
 * Rejects files over 5 MB before sending.
 */
export function uploadSetupCsv(
  file: File | Blob,
  options: { signal?: AbortSignal; onProgress?: (loaded: number, total: number) => void } = {},
): Promise<CsvResponse> {
  if (file.size > MAX_SETUP_CSV_BYTES) {
    return Promise.reject(
      new ApiError(413, {
        error_code: 'FILE_TOO_LARGE',
        message: 'File exceeds the 5 MB limit.',
      }),
    )
  }
  return apiUpload<CsvResponse>('/setup/csv', {
    method: 'POST',
    body: file,
    contentType: 'text/csv',
    signal: options.signal,
    onProgress: options.onProgress,
  })
}

/**
 * POST /api/v1/setup/check — live non-mutating check of all rows.
 */
export function checkSetupRows(
  rows: SetupRow[],
  options: { signal?: AbortSignal } = {},
): Promise<CheckResponse> {
  return apiRequest<CheckResponse>('/setup/check', {
    method: 'POST',
    body: { rows },
    signal: options.signal,
  })
}

/**
 * POST /api/v1/setup/apply — atomically create objects and meters.
 */
export function applySetupRows(
  rows: SetupRow[],
  options: { signal?: AbortSignal } = {},
): Promise<ApplyResponse> {
  return apiRequest<ApplyResponse>('/setup/apply', {
    method: 'POST',
    body: { rows },
    signal: options.signal,
  })
}
