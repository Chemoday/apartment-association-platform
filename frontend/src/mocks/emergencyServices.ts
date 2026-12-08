import type { EmergencyServiceItem } from '@/utils/emergencyServices.js'

/**
 * Demo-mode synthetic emergency & duty service directory fixture (#075 compliant).
 * Used ONLY when `session.isDemoMode` is true until the backend directory endpoint lands
 * (see ../tasks/backend/007-emergency-services-contacts.md).
 */
export function buildDefaultEmergencyServices(
  t: (key: string) => string,
): EmergencyServiceItem[] {
  return [
    {
      id: 'seed-dispatch',
      role: 'EMERGENCY_DISPATCH',
      service_name: t('dashboard.emergencyServices.seed.dispatchName'),
      phone: '+3726001122',
      hours: t('dashboard.emergencyServices.hours247'),
      is_24h: true,
      note: t('dashboard.emergencyServices.seed.dispatchNote'),
      sort_order: 1,
    },
    {
      id: 'seed-elevator',
      role: 'ELEVATOR',
      service_name: t('dashboard.emergencyServices.seed.elevatorName'),
      phone: '+3726003344',
      hours: t('dashboard.emergencyServices.hours247'),
      is_24h: true,
      note: t('dashboard.emergencyServices.seed.elevatorNote'),
      sort_order: 2,
    },
    {
      id: 'seed-plumber',
      role: 'PLUMBER',
      service_name: t('dashboard.emergencyServices.seed.plumberName'),
      phone: '+3725504455',
      hours: t('dashboard.emergencyServices.seed.workdayHours'),
      is_24h: false,
      note: t('dashboard.emergencyServices.seed.plumberNote'),
      sort_order: 3,
    },
    {
      id: 'seed-electrician',
      role: 'ELECTRICIAN',
      service_name: t('dashboard.emergencyServices.seed.electricianName'),
      phone: '+3725506677',
      hours: t('dashboard.emergencyServices.seed.workdayHours'),
      is_24h: false,
      note: t('dashboard.emergencyServices.seed.electricianNote'),
      sort_order: 4,
    },
  ]
}
