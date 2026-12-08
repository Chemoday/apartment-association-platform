import { safeTelHref } from './safeUrls.js'

export const EMERGENCY_SERVICE_ROLES = [
  'EMERGENCY_DISPATCH',
  'ELEVATOR',
  'PLUMBER',
  'ELECTRICIAN',
  'HEATING',
  'LOCKSMITH',
  'MANAGEMENT',
  'CUSTOM',
] as const

export type EmergencyServiceRole = (typeof EMERGENCY_SERVICE_ROLES)[number]

export interface EmergencyServiceItem {
  id: string
  role: EmergencyServiceRole | string
  custom_role_label?: string | null
  service_name: string
  phone?: string | null
  hours?: string | null
  is_24h: boolean
  note?: string | null
  sort_order: number
}

const KNOWN_ROLE_SET = new Set<string>(EMERGENCY_SERVICE_ROLES)

const ROLE_ICON_MAP: Record<EmergencyServiceRole, string> = {
  EMERGENCY_DISPATCH: 'emergency',
  ELEVATOR: 'elevator',
  PLUMBER: 'water_damage',
  ELECTRICIAN: 'bolt',
  HEATING: 'thermostat',
  LOCKSMITH: 'key',
  MANAGEMENT: 'support_agent',
  CUSTOM: 'build',
}

/**
 * Resolve Material Symbols icon name for a building service role.
 */
export function resolveEmergencyRoleIcon(role: string | null | undefined): string {
  const key = String(role || '').trim().toUpperCase()
  if (key in ROLE_ICON_MAP) {
    return ROLE_ICON_MAP[key as EmergencyServiceRole]
  }
  return 'build'
}

/**
 * Resolve display label for a service role with safe fallback for CUSTOM or unknown values.
 */
export function resolveEmergencyRoleLabel(
  item: Pick<EmergencyServiceItem, 'role' | 'custom_role_label'>,
  t: (key: string) => string,
): string {
  const role = String(item.role || '').trim().toUpperCase()
  if (role === 'CUSTOM') {
    const custom = String(item.custom_role_label || '').trim()
    return custom || t('dashboard.emergencyServices.roles.CUSTOM')
  }
  if (KNOWN_ROLE_SET.has(role)) {
    return t(`dashboard.emergencyServices.roles.${role}`)
  }
  const custom = String(item.custom_role_label || '').trim()
  return custom || t('dashboard.emergencyServices.roles.CUSTOM')
}

/**
 * Sort services cleanly: 24/7 dispatch priority first, then Chairman's explicit sort_order.
 */
export function sortEmergencyServices(
  items: readonly EmergencyServiceItem[],
): EmergencyServiceItem[] {
  return [...items].sort((a, b) => {
    if (a.is_24h !== b.is_24h) return a.is_24h ? -1 : 1
    return (a.sort_order ?? 0) - (b.sort_order ?? 0)
  })
}

/**
 * Validate phone via strict E.164 safeTelHref helper before rendering a `tel:` hyperlink.
 */
export function resolveEmergencyTelHref(phone: string | null | undefined): string | null {
  return safeTelHref(phone)
}

/**
 * Format E.164 phone for calmer visual scanning without modifying the underlying tel: href.
 */
export function formatEmergencyPhoneDisplay(phone: string | null | undefined): string {
  const trimmed = String(phone || '').trim()
  if (!trimmed) return '—'
  if (/^\+372\d{7,8}$/.test(trimmed)) {
    const national = trimmed.slice(4)
    if (national.length === 7) {
      return `+372 ${national.slice(0, 3)} ${national.slice(3)}`
    }
    return `+372 ${national.slice(0, 4)} ${national.slice(4)}`
  }
  return trimmed
}
