import assert from 'node:assert/strict'
import test from 'node:test'
import { buildDefaultEmergencyServices } from '../mocks/emergencyServices.js'
import {
  formatEmergencyPhoneDisplay,
  resolveEmergencyRoleIcon,
  resolveEmergencyRoleLabel,
  resolveEmergencyTelHref,
  sortEmergencyServices,
  type EmergencyServiceItem,
} from './emergencyServices.js'

const t = (key: string) => key

test('buildDefaultEmergencyServices provides 4 core building roles with strict E.164 phone links', () => {
  const items = buildDefaultEmergencyServices(t)
  assert.equal(items.length, 4)
  assert.deepEqual(
    items.map((item) => item.role),
    ['EMERGENCY_DISPATCH', 'ELEVATOR', 'PLUMBER', 'ELECTRICIAN'],
  )
  for (const item of items) {
    assert.ok(item.phone, `Expected phone for ${item.role}`)
    assert.equal(resolveEmergencyTelHref(item.phone), `tel:${item.phone}`)
  }
})

test('resolveEmergencyTelHref fails closed on unsafe or malformed phone strings', () => {
  assert.equal(resolveEmergencyTelHref('+3726001122'), 'tel:+3726001122')
  assert.equal(resolveEmergencyTelHref(['javascript', ':alert(1)'].join('')), null)
  assert.equal(resolveEmergencyTelHref('tel:6001122'), null)
  assert.equal(resolveEmergencyTelHref('600 1122'), null)
  assert.equal(resolveEmergencyTelHref(''), null)
  assert.equal(resolveEmergencyTelHref(null), null)
})

test('sortEmergencyServices prioritizes 24/7 entries then preserves sort_order', () => {
  const unsorted: EmergencyServiceItem[] = [
    {
      id: '3',
      role: 'PLUMBER',
      service_name: 'Plumber',
      is_24h: false,
      sort_order: 1,
    },
    {
      id: '2',
      role: 'ELEVATOR',
      service_name: 'Elevator',
      is_24h: true,
      sort_order: 5,
    },
    {
      id: '1',
      role: 'EMERGENCY_DISPATCH',
      service_name: 'Dispatch',
      is_24h: true,
      sort_order: 2,
    },
  ]
  const sorted = sortEmergencyServices(unsorted)
  assert.deepEqual(
    sorted.map((s) => s.id),
    ['1', '2', '3'],
  )
})

test('resolveEmergencyRoleLabel, icon mapping, and phone display formatting handle custom and unknown values safely', () => {
  assert.equal(
    resolveEmergencyRoleLabel({ role: 'CUSTOM', custom_role_label: 'Roof Access' }, t),
    'Roof Access',
  )
  assert.equal(
    resolveEmergencyRoleLabel({ role: 'CUSTOM', custom_role_label: '   ' }, t),
    'dashboard.emergencyServices.roles.CUSTOM',
  )
  assert.equal(
    resolveEmergencyRoleLabel({ role: 'PLUMBER' }, t),
    'dashboard.emergencyServices.roles.PLUMBER',
  )
  assert.equal(resolveEmergencyRoleIcon('ELEVATOR'), 'elevator')
  assert.equal(resolveEmergencyRoleIcon('UNKNOWN_ROLE'), 'build')
  assert.equal(formatEmergencyPhoneDisplay('+3726001122'), '+372 600 1122')
  assert.equal(formatEmergencyPhoneDisplay('+37255001122'), '+372 5500 1122')
  assert.equal(formatEmergencyPhoneDisplay(null), '—')
})
