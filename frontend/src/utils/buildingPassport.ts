import type { Classified, EEBuildingFacts } from '@/api/schema.js'

/**
 * Pure domain formatting, classified code translation, schema guard,
 * and demo register fixture helpers for Building Passport (#034).
 * Contract: docs/API.md section 1 & docs/FRONTEND_GUIDE.md section 21.
 */

export const SUPPORTED_BUILDING_SCHEMAS = {
  EE: 'ee/1',
} as const

/**
 * Known EHR classified codes mapped to translation keys under `buildingPassport.codes.*`.
 * Any unknown code safely falls back to `label_et` as provided by the register.
 */
export const KNOWN_CLASSIFIED_CODES = new Set<string>([
  '11222', // apartment building (3+ apts)
  '11221', // two-apartment residential building
  '11101', // single-family dwelling
  'K', // in use / active
  'E', // under construction
  'O', // planned
  'L', // demolished
  'ERA', // private ownership
  'RIIGI', // state ownership
  'KOV', // municipal ownership
  'KEK', // existing building energy certificate
  'ETA', // calculated energy label (design)
  'KEHTIV', // valid
  'KEHTETU', // invalid / expired
  'VUNDAMENT', // foundation type
  'VALISSEIN', // exterior wall material
  'KATUS', // roof material
  'KYTE', // heating system
])

/**
 * Check whether `facts` matches a supported country & schema pair (`EE` + `ee/1`).
 * Unknown countries/schemas return `false` so UI safely renders the empty state.
 */
export function isSupportedBuildingFacts(facts: unknown): facts is EEBuildingFacts {
  if (!facts || typeof facts !== 'object') return false
  const f = facts as Record<string, unknown>
  if (f.country_code !== 'EE' || f.schema !== 'ee/1') return false
  if (!f.building || typeof f.building !== 'object') return false
  return true
}

/**
 * Format a decimal string from the register strictly as-is (NEVER converting to Number),
 * appending optional unit (`m²`, `m³`, `m`). Returns `'-'` for null/undefined/empty.
 */
export function formatRegisterDecimal(value: string | null | undefined, unit: string = ''): string {
  if (typeof value !== 'string') return '-'
  const trimmed = value.trim()
  if (!trimmed) return '-'
  return unit ? `${trimmed} ${unit}` : trimmed
}

/**
 * Format an optional integer count. Returns `'-'` for null/undefined/non-finite.
 */
export function formatRegisterInt(value: number | null | undefined): string {
  if (
    value === null ||
    value === undefined ||
    typeof value !== 'number' ||
    !Number.isFinite(value)
  ) {
    return '-'
  }
  return String(value)
}

/**
 * Format an optional text/date string. Returns `'-'` for null/undefined/empty.
 */
export function formatRegisterText(value: string | null | undefined): string {
  if (typeof value !== 'string') return '-'
  const trimmed = value.trim()
  return trimmed ? trimmed : '-'
}

/**
 * Resolve a register `Classified` `{ code, label_et }` into a localized string:
 * uses translated known code when available, else falls back to `label_et`, else `code` or `'-'`.
 */
export function resolveClassifiedLabel(
  classified: Classified | null | undefined,
  t?: ((key: string) => string) | null,
): string {
  if (!classified || typeof classified !== 'object') return '-'
  const code = typeof classified.code === 'string' ? classified.code.trim() : ''
  if (code && KNOWN_CLASSIFIED_CODES.has(code) && typeof t === 'function') {
    const key = `buildingPassport.codes.${code}`
    const translated = t(key)
    if (translated && translated !== key) {
      return translated
    }
  }
  if (typeof classified.label_et === 'string' && classified.label_et.trim()) {
    return classified.label_et.trim()
  }
  if (code) return code
  return '-'
}

/**
 * Resolve localized label for `EEUnit.kind` (`APARTMENT`, `NON_RESIDENTIAL`, `COMMON`, `OTHER`).
 */
export function resolveUnitKindLabel(
  kind: string | null | undefined,
  t?: ((key: string) => string) | null,
): string {
  const normalized = typeof kind === 'string' ? kind.trim().toUpperCase() : 'OTHER'
  const known = ['APARTMENT', 'NON_RESIDENTIAL', 'COMMON', 'OTHER'].includes(normalized)
    ? normalized
    : 'OTHER'
  if (typeof t === 'function') {
    const key = `buildingPassport.unitKinds.${known}`
    const translated = t(key)
    if (translated && translated !== key) return translated
  }
  return known
}

export const KNOWN_CERT_VALUE_TYPES = new Set<string>(['ETA', 'KEK'])

/**
 * Resolve localized label for `EEEnergyCertificate.value_type` (`ETA`, `KEK`, or raw register code),
 * kept separate from `KNOWN_CLASSIFIED_CODES` (`document_kind` uses the same acronyms with different meanings).
 */
export function resolveCertValueTypeLabel(
  valueType: string | null | undefined,
  t?: ((key: string) => string) | null,
): string {
  if (typeof valueType !== 'string') return ''
  const trimmed = valueType.trim()
  if (!trimmed) return ''
  const upper = trimmed.toUpperCase()
  if (KNOWN_CERT_VALUE_TYPES.has(upper) && typeof t === 'function') {
    const key = `buildingPassport.certValueTypes.${upper}`
    const translated = t(key)
    if (translated && translated !== key) return translated
  }
  return trimmed
}

/**
 * Pick the primary energy certificate class for summary cards (e.g. `'C'`), or `null`.
 */
export function getPrimaryEnergyClass(facts: EEBuildingFacts | null | undefined): string | null {
  if (!isSupportedBuildingFacts(facts)) return null
  const certs = Array.isArray(facts.energy_certificates) ? facts.energy_certificates : []
  const withClass = certs.filter(
    (c): c is typeof c & { energy_class: string } =>
      Boolean(c && typeof c.energy_class === 'string' && c.energy_class.trim() !== ''),
  )
  if (withClass.length === 0) return null
  const validCert = withClass.find((c) => String(c.state?.code || '').toUpperCase() === 'KEHTIV')
  return (validCert || withClass[0]).energy_class.trim()
}

export const REGISTRY_QUERY_MIN_LENGTH = 3
export const REGISTRY_QUERY_MAX_LENGTH = 200
export const REGISTRY_CODE_PATTERN = /^\d{6,12}$/

/**
 * Collapse consecutive whitespace and trim a register search query string.
 */
export function normalizeRegistrySearchQuery(raw: unknown): string {
  if (typeof raw !== 'string') return ''
  return raw.replace(/\s+/g, ' ').trim()
}

/**
 * Validate search input: returns `'EMPTY'` when blank (triggers default address `{}`),
 * `'TOO_SHORT'` (1..2 chars), `'TOO_LONG'` (>200 chars), or `'VALID'`.
 */
export function validateRegistrySearchQuery(
  raw: unknown,
): 'EMPTY' | 'TOO_SHORT' | 'TOO_LONG' | 'VALID' {
  const normalized = normalizeRegistrySearchQuery(raw)
  if (!normalized) return 'EMPTY'
  if (normalized.length < REGISTRY_QUERY_MIN_LENGTH) return 'TOO_SHORT'
  if (normalized.length > REGISTRY_QUERY_MAX_LENGTH) return 'TOO_LONG'
  return 'VALID'
}
