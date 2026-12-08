import test from 'node:test'
import assert from 'node:assert/strict'
import { i18n } from '../locales/index.js'
import type { ProblemCode, SetupRow } from '../api/schema.js'
import {
  addBuildingMeterRow,
  addMeterRowToObject,
  addObjectRow,
  applyPastedColumn,
  buildEntrancesString,
  buildMetersString,
  buildSetupCsvFromRows,
  bulkFillLocationByResource,
  bulkSetUnitByResource,
  clearWizardDraft,
  deleteMeterRow,
  deleteObjectRows,
  formatSetupProblemMessage,
  hasSavedWizardDraft,
  loadWizardDraft,
  saveWizardDraft,
  splitEntrancesEvenly,
  updateRowCellSynced,
} from './setupWizard.js'

test('splitEntrancesEvenly and buildEntrancesString distribute apartments evenly (#076)', () => {
  const r2 = splitEntrancesEvenly(48, 2)
  assert.deepEqual(r2, [
    { entrance: 1, from: 1, to: 24 },
    { entrance: 2, from: 25, to: 48 },
  ])
  assert.equal(buildEntrancesString(r2), '1-24,25-48')

  const r3 = splitEntrancesEvenly(10, 3)
  assert.deepEqual(r3, [
    { entrance: 1, from: 1, to: 4 },
    { entrance: 2, from: 5, to: 7 },
    { entrance: 3, from: 8, to: 10 },
  ])
  assert.equal(buildEntrancesString(r3), '1-4,5-7,8-10')
})

test('buildMetersString builds TYPE[:count] string from controls (#076)', () => {
  const s = buildMetersString([
    { type: 'COLD_WATER', enabled: true, count: 2 },
    { type: 'HOT_WATER', enabled: true, count: 1 },
    { type: 'ELECTRICITY', enabled: false, count: 1 },
    { type: 'GAS', enabled: true, count: 4 },
  ])
  assert.equal(s, 'COLD_WATER:2,HOT_WATER,GAS:4')
})

test('updateRowCellSynced syncs object cells across all rows of an object and preserves decimal comma (#076)', () => {
  const rows: SetupRow[] = [
    { ref: 1, cells: { apartment: '14', entrance: '1', area_m2: '45,36', resource: 'COLD_WATER' } },
    { ref: 2, cells: { apartment: '14', entrance: '1', area_m2: '45,36', resource: 'HOT_WATER' } },
    { ref: 3, cells: { apartment: '15', entrance: '1', area_m2: '52,00', resource: 'COLD_WATER' } },
  ]

  // Updating area_m2 on row 1 updates row 2 (same object) but not row 3, preserving decimal comma
  const syncedArea = updateRowCellSynced(rows, 1, 'area_m2', '48,75')
  assert.equal(syncedArea[0].cells.area_m2, '48,75')
  assert.equal(syncedArea[1].cells.area_m2, '48,75')
  assert.equal(syncedArea[2].cells.area_m2, '52,00')

  // Switching kind to PARKING clears entrance across all rows of that object
  const switchedKind = updateRowCellSynced(syncedArea, 1, 'kind', 'PARKING')
  assert.equal(switchedKind[0].cells.kind, 'PARKING')
  assert.equal(switchedKind[1].cells.kind, 'PARKING')
  assert.equal(switchedKind[0].cells.entrance, undefined)
  assert.equal(switchedKind[1].cells.entrance, undefined)
  assert.equal(switchedKind[2].cells.entrance, '1')
})

test('row actions preserve stable refs and keep at least one row per object (#076)', () => {
  let rows: SetupRow[] = [
    { ref: 1, cells: { apartment: '1', entrance: '1', area_m2: '40', resource: 'COLD_WATER' } },
  ]
  let nextRef = 2

  // Add second meter to Apt 1 -> gets ref 2
  const addedMeter = addMeterRowToObject(rows, 1, nextRef)
  rows = addedMeter.rows
  nextRef = addedMeter.nextRef
  assert.equal(rows.length, 2)
  assert.equal(rows[1].ref, 2)
  assert.equal(rows[1].cells.apartment, '1')
  assert.equal(rows[1].cells.resource, undefined)

  // Delete ref 2 -> ref 1 remains
  rows = deleteMeterRow(rows, 2)
  assert.equal(rows.length, 1)
  assert.equal(rows[0].ref, 1)

  // Delete last meter on Apt 1 -> row stays with meter cells cleared
  rows = deleteMeterRow(rows, 1)
  assert.equal(rows.length, 1)
  assert.equal(rows[0].cells.apartment, '1')
  assert.equal(rows[0].cells.resource, undefined)

  // Add parking + building meter -> refs never reused (3, 4)
  const addedParking = addObjectRow(rows, 'PARKING', nextRef)
  rows = addedParking.rows
  nextRef = addedParking.nextRef
  assert.equal(addedParking.addedRef, 3)

  const addedBldg = addBuildingMeterRow(rows, nextRef, 'HOT_WATER')
  rows = addedBldg.rows
  assert.equal(addedBldg.addedRef, 4)
  assert.equal(addedBldg.nextRef, 5)

  // Delete Apt 1 object -> removes Apt 1 completely
  rows = deleteObjectRows(rows, 1)
  assert.equal(rows.some((r) => r.ref === 1), false)
  assert.equal(rows.length, 2)
})

test('bulk helpers, column paste, and CSV export preserve decimal commas (#076)', () => {
  let rows: SetupRow[] = [
    { ref: 1, cells: { apartment: '1', entrance: '1', area_m2: '45,36', resource: 'HOT_WATER' } },
    { ref: 2, cells: { apartment: '2', entrance: '1', area_m2: '50,10', resource: 'HOT_WATER' } },
    { ref: 3, cells: { apartment: '2', entrance: '1', area_m2: '50,10', resource: 'ELECTRICITY' } },
  ]

  rows = bulkFillLocationByResource(rows, 'HOT_WATER', 'Kitchen')
  assert.equal(rows[0].cells.location, 'Kitchen')
  assert.equal(rows[1].cells.location, 'Kitchen')
  assert.equal(rows[2].cells.location, undefined)

  rows = bulkSetUnitByResource(rows, 'ELECTRICITY', 'kWh')
  assert.equal(rows[2].cells.unit, 'kWh')

  rows = applyPastedColumn(rows, 1, 'area_m2', '46,50\n51,25\n')
  assert.equal(rows[0].cells.area_m2, '46,50')
  assert.equal(rows[1].cells.area_m2, '51,25')
  assert.equal(rows[2].cells.area_m2, '51,25') // synced with Apt 2

  const csv = buildSetupCsvFromRows(rows)
  assert.ok(csv.startsWith('\uFEFFapartment;entrance;floor;area_m2;'))
  assert.ok(csv.includes('1;1;;46,50;HOT_WATER;;;Kitchen;;;'))
})

test('formatSetupProblemMessage localizes all 20 ProblemCodes across en, et, and ru (#076)', () => {
  const allCodes: ProblemCode[] = [
    'REQUIRED',
    'NOT_WHOLE_NUMBER',
    'NOT_A_NUMBER',
    'OUT_OF_RANGE',
    'TOO_MANY_DECIMALS',
    'TOO_LARGE',
    'NOT_POSITIVE',
    'NOT_ONE_LINE',
    'TOO_LONG',
    'NOT_FOR_BUILDING_METER',
    'UNKNOWN_KIND',
    'ENTRANCE_NOT_ALLOWED',
    'SAME_NUMBER',
    'SAME_LABEL',
    'OBJECT_DIFFERS',
    'UNKNOWN_RESOURCE',
    'UNIT_NOT_ALLOWED',
    'SPREADSHEET_EXPONENT',
    'DUPLICATE_LOCATION',
    'NO_OBJECTS',
  ]

  const rows: SetupRow[] = [
    { ref: 7, cells: { apartment: '14A', entrance: '1', area_m2: '45,36' } },
  ]

  for (const locale of ['en', 'et', 'ru'] as const) {
    const t = (key: string, params?: Record<string, unknown>) =>
      String(i18n.global.t(key, params || {}, { locale }))

    for (const code of allCodes) {
      const msg = formatSetupProblemMessage(
        {
          ref: 7,
          column: 'area_m2',
          code,
          message: 'fallback',
          details: {
            minimum: '1',
            maximum: '99',
            places: '2',
            row: '7',
            label: 'A',
            allowed: ['m3', 'kWh'],
          },
        },
        rows,
        false,
        t,
      )
      assert.ok(msg.length > 0, `Empty wording for ${code} in ${locale}`)
      assert.notEqual(msg, 'fallback', `Missing translation for ${code} in ${locale}`)
      assert.equal(msg.includes('{'), false, `Unresolved placeholder in ${code} (${locale}): ${msg}`)
      if (code === 'OBJECT_DIFFERS' || code === 'DUPLICATE_LOCATION' || code === 'SAME_NUMBER') {
        assert.ok(msg.includes('14A'), `Expected object number 14A in ${code} (${locale}): ${msg}`)
      }
    }
  }
})

test('wizard draft persistence uses sessionStorage only (#076)', () => {
  const store = new Map<string, string>()
  const prevSession = (globalThis as any).sessionStorage
  ;(globalThis as any).sessionStorage = {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => store.set(k, v),
    removeItem: (k: string) => store.delete(k),
  }

  try {
    assert.equal(hasSavedWizardDraft(), false)
    saveWizardDraft({
      step: 4,
      source: 'COUNT',
      apartmentsCount: 12,
      entrancesCount: 1,
      entranceRanges: [{ entrance: 1, from: 1, to: 12 }],
      parkingCount: 0,
      garagesCount: 0,
      meterSelections: [],
      buildingMeters: true,
      rows: [{ ref: 1, cells: { apartment: '1' } }],
      nextRef: 2,
      fromUploadedCsv: false,
      leftOut: [],
      ignoredColumns: [],
      lastCheck: null,
      dirtySinceCheck: true,
      warningsAcknowledged: false,
    })
    assert.equal(hasSavedWizardDraft(), true)
    const loaded = loadWizardDraft()
    assert.equal(loaded?.step, 4)
    assert.equal(loaded?.rows.length, 1)

    clearWizardDraft()
    assert.equal(hasSavedWizardDraft(), false)
  } finally {
    ;(globalThis as any).sessionStorage = prevSession
  }
})
