/**
 * Pure domain utilities for the Building Setup Wizard (Epic E13 / R7, #076).
 *
 * Keeps all text cells strictly as strings (never parses numbers into floats so
 * decimal commas like "45,36" are preserved verbatim for the server).
 */

import type {
  CheckResponse,
  ColumnInfo,
  DraftSource,
  LeftOutView,
  ObjectKind,
  ProblemCode,
  ProblemView,
  RegisterWarningView,
  ResourceInfo,
  ResourceType,
  SetupRow,
} from '@/api/schema.js'

export const SETUP_STORAGE_KEY = 'building_setup_wizard_draft_v1'
export const MAX_SETUP_CSV_BYTES = 5 * 1024 * 1024 // 5 MB
export const MAX_SETUP_ROWS = 10_000
export const MAX_SETUP_CELL_LENGTH = 200
export const MAX_SETUP_REF = 1_000_000

export const OBJECT_SYNC_COLUMNS = ['entrance', 'floor', 'area_m2', 'kind'] as const
export const METER_COLUMNS = [
  'resource',
  'unit',
  'serial_number',
  'location',
  'initial_value',
  'max_monthly_delta',
] as const

export const DEFAULT_SETUP_COLUMNS: ColumnInfo[] = [
  { name: 'apartment', required: true },
  { name: 'entrance', required: true },
  { name: 'floor', required: false },
  { name: 'area_m2', required: true },
  { name: 'resource', required: true },
  { name: 'unit', required: false },
  { name: 'serial_number', required: false },
  { name: 'location', required: false },
  { name: 'initial_value', required: false },
  { name: 'max_monthly_delta', required: false },
  { name: 'kind', required: false },
]

export const DEFAULT_SETUP_RESOURCES: ResourceInfo[] = [
  {
    type: 'COLD_WATER',
    units: ['m3'],
    default_unit: 'm3',
    default_limit: '25.000',
    building_default_limit: '500.000',
  },
  {
    type: 'HOT_WATER',
    units: ['m3'],
    default_unit: 'm3',
    default_limit: '25.000',
    building_default_limit: '500.000',
  },
  {
    type: 'GAS',
    units: ['m3'],
    default_unit: 'm3',
    default_limit: '200.000',
    building_default_limit: '5000.000',
  },
  {
    type: 'ELECTRICITY',
    units: ['kWh'],
    default_unit: 'kWh',
    default_limit: '2000.000',
    building_default_limit: '50000.000',
  },
  {
    type: 'HEAT',
    units: ['MWh', 'kWh'],
    default_unit: 'MWh',
    default_limit: '5.000',
    building_default_limit: '200.000',
  },
]

export interface EntranceRange {
  entrance: number
  from: number
  to: number
}

export interface MeterSelection {
  type: ResourceType
  enabled: boolean
  count: number
}

export type WizardSourceChoice = DraftSource | 'CSV'

export interface WizardDraftState {
  step: number
  source: WizardSourceChoice
  apartmentsCount: number
  entrancesCount: number
  entranceRanges: EntranceRange[]
  parkingCount: number
  garagesCount: number
  meterSelections: MeterSelection[]
  buildingMeters: boolean
  rows: SetupRow[]
  nextRef: number
  fromUploadedCsv: boolean
  leftOut: LeftOutView[]
  ignoredColumns: string[]
  lastCheck: CheckResponse | null
  dirtySinceCheck: boolean
  warningsAcknowledged: boolean
}

export function createDefaultMeterSelections(
  resources: ResourceInfo[] = DEFAULT_SETUP_RESOURCES,
): MeterSelection[] {
  return resources.map((r) => ({
    type: r.type,
    enabled: r.type === 'COLD_WATER' || r.type === 'HOT_WATER',
    count: 1,
  }))
}

/**
 * Split `totalApartments` evenly into `entrancesCount` 1-based position ranges.
 * E.g. (48, 2) -> [{ entrance: 1, from: 1, to: 24 }, { entrance: 2, from: 25, to: 48 }].
 */
export function splitEntrancesEvenly(
  totalApartments: number,
  entrancesCount: number,
): EntranceRange[] {
  const total = Math.max(0, Math.floor(Number(totalApartments) || 0))
  const count = Math.max(1, Math.min(99, Math.floor(Number(entrancesCount) || 1)))
  if (total === 0) {
    return Array.from({ length: count }, (_, idx) => ({
      entrance: idx + 1,
      from: 1,
      to: 1,
    }))
  }
  const effectiveCount = Math.min(count, total)
  const base = Math.floor(total / effectiveCount)
  const remainder = total % effectiveCount
  const ranges: EntranceRange[] = []
  let cursor = 1
  for (let i = 0; i < effectiveCount; i += 1) {
    const size = base + (i < remainder ? 1 : 0)
    const from = cursor
    const to = cursor + size - 1
    ranges.push({ entrance: i + 1, from, to })
    cursor = to + 1
  }
  return ranges
}

/**
 * Serialize entrance ranges into the backend `entrances` string format (e.g. "1-24,25-48").
 */
export function buildEntrancesString(ranges: EntranceRange[]): string | null {
  if (!Array.isArray(ranges) || ranges.length === 0) return null
  const parts: string[] = []
  for (const r of ranges) {
    const from = Math.floor(Number(r.from))
    const to = Math.floor(Number(r.to))
    if (!Number.isFinite(from) || !Number.isFinite(to) || from < 1 || to < 1) {
      return null
    }
    parts.push(`${from}-${to}`)
  }
  return parts.join(',')
}

/**
 * Serialize enabled meter selections into the backend `meters` string format
 * (`TYPE` when count is 1, `TYPE:count` when count is 2..4).
 */
export function buildMetersString(selections: MeterSelection[]): string {
  const parts: string[] = []
  for (const sel of selections) {
    if (!sel.enabled) continue
    const clamped = Math.max(1, Math.min(4, Math.floor(Number(sel.count) || 1)))
    parts.push(clamped > 1 ? `${sel.type}:${clamped}` : sel.type)
  }
  return parts.join(',')
}

/**
 * Compute the next safe `ref` counter above all existing rows.
 */
export function computeNextRef(rows: SetupRow[], currentNextRef: number = 1): number {
  let maxRef = Math.max(0, currentNextRef - 1)
  for (const r of rows) {
    if (typeof r.ref === 'number' && Number.isFinite(r.ref) && r.ref > maxRef) {
      maxRef = r.ref
    }
  }
  return maxRef + 1
}

/**
 * Object identity key for grouping and syncing object-level cells across meter rows.
 * Empty `apartment` means a building meter row (not grouped with objects).
 */
export function getRowObjectKey(row: SetupRow): string | null {
  const apt = (row.cells.apartment || '').trim()
  if (!apt) return null
  const kind = normalizeSetupKind(row.cells.kind)
  return `${kind}::${apt.toLowerCase()}`
}

export function normalizeSetupKind(raw: string | undefined | null): ObjectKind {
  const upper = String(raw || '').trim().toUpperCase()
  if (upper === 'PARKING') return 'PARKING'
  if (upper === 'GARAGE') return 'GARAGE'
  return 'APARTMENT'
}

export function isBuildingMeterRow(row: SetupRow): boolean {
  return !(row.cells.apartment || '').trim()
}

/**
 * Update a single cell on `targetRef`.
 * When changing an object-level cell (`entrance`, `floor`, `area_m2`, `kind`) on an object row,
 * synchronizes the new value across ALL rows belonging to that same object so the server never
 * reports `OBJECT_DIFFERS`. When changing `kind` to PARKING/GARAGE, clears `entrance`.
 */
export function updateRowCellSynced(
  rows: SetupRow[],
  targetRef: number,
  column: string,
  value: string,
): SetupRow[] {
  const target = rows.find((r) => r.ref === targetRef)
  if (!target) return rows

  const objKey = getRowObjectKey(target)
  const isObjectSyncCol = (OBJECT_SYNC_COLUMNS as readonly string[]).includes(column)
  const shouldSync = Boolean(objKey) && isObjectSyncCol

  return rows.map((row) => {
    const matchesTarget = row.ref === targetRef
    const matchesObject = shouldSync && getRowObjectKey(row) === objKey
    if (!matchesTarget && !matchesObject) return row

    const nextCells = { ...row.cells }
    if (value === '') {
      delete nextCells[column]
    } else {
      nextCells[column] = value
    }

    if (column === 'kind') {
      const normalizedKind = normalizeSetupKind(value)
      if (normalizedKind === 'PARKING' || normalizedKind === 'GARAGE') {
        delete nextCells.entrance
      }
    }

    if (matchesTarget && column === 'resource') {
      // Clear unit if resource is cleared
      if (!value.trim()) {
        delete nextCells.unit
      }
    }

    return {
      ...row,
      cells: nextCells,
    }
  })
}

/**
 * Add a new meter row immediately after the last row of the object containing `targetRef`,
 * copying its object-level cells and leaving meter cells empty.
 */
export function addMeterRowToObject(
  rows: SetupRow[],
  targetRef: number,
  nextRef: number,
): { rows: SetupRow[]; nextRef: number; addedRef: number | null } {
  const target = rows.find((r) => r.ref === targetRef)
  if (!target) return { rows, nextRef, addedRef: null }
  const objKey = getRowObjectKey(target)
  if (!objKey) return { rows, nextRef, addedRef: null }

  let lastIdx = -1
  for (let i = 0; i < rows.length; i += 1) {
    if (getRowObjectKey(rows[i]) === objKey) lastIdx = i
  }
  if (lastIdx < 0) return { rows, nextRef, addedRef: null }

  const newCells: Record<string, string> = {}
  for (const col of ['apartment', ...OBJECT_SYNC_COLUMNS]) {
    if (target.cells[col]) newCells[col] = target.cells[col]
  }
  const newRow: SetupRow = { ref: nextRef, cells: newCells }
  const updated = [...rows.slice(0, lastIdx + 1), newRow, ...rows.slice(lastIdx + 1)]
  return { rows: updated, nextRef: nextRef + 1, addedRef: nextRef }
}

/**
 * Delete a single meter row.
 * If it is the ONLY row for an object, keep the object row and clear its meter cells
 * (an object without meters is represented as one row with empty meter cells).
 */
export function deleteMeterRow(rows: SetupRow[], targetRef: number): SetupRow[] {
  const target = rows.find((r) => r.ref === targetRef)
  if (!target) return rows
  const objKey = getRowObjectKey(target)

  if (!objKey) {
    return rows.filter((r) => r.ref !== targetRef)
  }

  const sameObjectRows = rows.filter((r) => getRowObjectKey(r) === objKey)
  if (sameObjectRows.length > 1) {
    return rows.filter((r) => r.ref !== targetRef)
  }

  return rows.map((row) => {
    if (row.ref !== targetRef) return row
    const nextCells = { ...row.cells }
    for (const col of METER_COLUMNS) {
      delete nextCells[col]
    }
    return { ...row, cells: nextCells }
  })
}

/**
 * Delete all rows belonging to the object of `targetRef`.
 */
export function deleteObjectRows(rows: SetupRow[], targetRef: number): SetupRow[] {
  const target = rows.find((r) => r.ref === targetRef)
  if (!target) return rows
  const objKey = getRowObjectKey(target)
  if (!objKey) return rows.filter((r) => r.ref !== targetRef)
  return rows.filter((r) => getRowObjectKey(r) !== objKey)
}

/**
 * Add a new empty object row of the given `kind` right after the last row of that kind
 * (and before building meters).
 */
export function addObjectRow(
  rows: SetupRow[],
  kind: ObjectKind,
  nextRef: number,
): { rows: SetupRow[]; nextRef: number; addedRef: number } {
  const newCells: Record<string, string> = {}
  if (kind !== 'APARTMENT') {
    newCells.kind = kind
  }
  const newRow: SetupRow = { ref: nextRef, cells: newCells }

  // Find insertion index: after last row of the same kind, or before first building meter
  let insertIdx = -1
  for (let i = 0; i < rows.length; i += 1) {
    if (!isBuildingMeterRow(rows[i]) && normalizeSetupKind(rows[i].cells.kind) === kind) {
      insertIdx = i + 1
    }
  }
  if (insertIdx === -1) {
    const firstBuildingIdx = rows.findIndex((r) => isBuildingMeterRow(r))
    insertIdx = firstBuildingIdx === -1 ? rows.length : firstBuildingIdx
  }

  const updated = [...rows.slice(0, insertIdx), newRow, ...rows.slice(insertIdx)]
  return { rows: updated, nextRef: nextRef + 1, addedRef: nextRef }
}

/**
 * Append a new building meter row at the end of the table.
 */
export function addBuildingMeterRow(
  rows: SetupRow[],
  nextRef: number,
  defaultResource: ResourceType = 'COLD_WATER',
): { rows: SetupRow[]; nextRef: number; addedRef: number } {
  const newRow: SetupRow = {
    ref: nextRef,
    cells: { resource: defaultResource },
  }
  return { rows: [...rows, newRow], nextRef: nextRef + 1, addedRef: nextRef }
}

/**
 * Bulk helper: fill `location` on all rows matching `resourceType` (optionally only empty ones).
 */
export function bulkFillLocationByResource(
  rows: SetupRow[],
  resourceType: ResourceType,
  locationValue: string,
  onlyEmpty: boolean = false,
): SetupRow[] {
  const trimmed = locationValue.trim()
  return rows.map((row) => {
    if (isBuildingMeterRow(row)) return row
    if ((row.cells.resource || '').trim().toUpperCase() !== resourceType) return row
    if (onlyEmpty && (row.cells.location || '').trim()) return row
    const nextCells = { ...row.cells }
    if (trimmed) {
      nextCells.location = trimmed
    } else {
      delete nextCells.location
    }
    return { ...row, cells: nextCells }
  })
}

/**
 * Bulk helper: set `unit` on all rows matching `resourceType`.
 */
export function bulkSetUnitByResource(
  rows: SetupRow[],
  resourceType: ResourceType,
  unitValue: string,
): SetupRow[] {
  const trimmed = unitValue.trim()
  return rows.map((row) => {
    if ((row.cells.resource || '').trim().toUpperCase() !== resourceType) return row
    const nextCells = { ...row.cells }
    if (trimmed) {
      nextCells.unit = trimmed
    } else {
      delete nextCells.unit
    }
    return { ...row, cells: nextCells }
  })
}

/**
 * Paste a newline-separated column of values starting at `startRef` into consecutive rows
 * for `column`, preserving object-cell sync when applicable.
 */
export function applyPastedColumn(
  rows: SetupRow[],
  startRef: number,
  column: string,
  rawClipboardText: string,
): SetupRow[] {
  const lines = rawClipboardText.replace(/\r\n/g, '\n').replace(/\r/g, '\n').split('\n')
  // Trim single trailing empty line common in spreadsheet copy
  if (lines.length > 1 && lines[lines.length - 1] === '') {
    lines.pop()
  }
  const startIdx = rows.findIndex((r) => r.ref === startRef)
  if (startIdx < 0 || lines.length === 0) return rows

  let next = rows
  for (let i = 0; i < lines.length && startIdx + i < next.length; i += 1) {
    const val = lines[i].split('\t')[0].trim().slice(0, MAX_SETUP_CELL_LENGTH)
    const targetRef = next[startIdx + i].ref
    next = updateRowCellSynced(next, targetRef, column, val)
  }
  return next
}

function escapeCsvCell(value: string): string {
  if (value.includes(';') || value.includes('"') || value.includes('\n') || value.includes('\r')) {
    return `"${value.replace(/"/g, '""')}"`
  }
  return value
}

/**
 * Build a `;`-separated UTF-8 BOM CSV string from the current wizard rows,
 * preserving exact column order and raw decimal strings (e.g. "45,36") as typed.
 */
export function buildSetupCsvFromRows(
  rows: SetupRow[],
  columns: ColumnInfo[] = DEFAULT_SETUP_COLUMNS,
): string {
  const colNames = columns.map((c) => c.name)
  const headerLine = colNames.map(escapeCsvCell).join(';')
  const dataLines = rows.map((row) =>
    colNames.map((col) => escapeCsvCell(row.cells[col] ?? '')).join(';'),
  )
  return `\uFEFF${[headerLine, ...dataLines].join('\r\n')}\r\n`
}

/**
 * Resolve a human-readable row label for problem messages:
 * - For uploaded spreadsheets: the spreadsheet row number (`ref`).
 * - For drafted rows: the object's number if available, else the `ref`.
 */
export function resolveRowDisplayLabel(
  refNum: number | string,
  rows: SetupRow[],
  fromUploadedCsv: boolean,
): string {
  const num = Number(refNum)
  if (fromUploadedCsv || !Number.isFinite(num)) {
    return String(refNum)
  }
  const found = rows.find((r) => r.ref === num)
  const apt = found?.cells?.apartment?.trim()
  return apt ? apt : String(refNum)
}

/**
 * Format a `ProblemView` into the active interface language using `code` + `details`,
 * falling back to `problem.message` if a translation key is ever missing.
 */
export function formatSetupProblemMessage(
  problem: ProblemView,
  rows: SetupRow[],
  fromUploadedCsv: boolean,
  t: (key: string, params?: Record<string, unknown>) => string,
): string {
  const code: ProblemCode = problem.code
  const key = `setup.problems.${code}`
  const details = problem.details || {}
  const params: Record<string, unknown> = {}

  for (const [k, v] of Object.entries(details)) {
    if (Array.isArray(v)) {
      params[k] = v.join(', ')
    } else if (k === 'row') {
      params[k] = resolveRowDisplayLabel(v, rows, fromUploadedCsv)
    } else {
      params[k] = v
    }
  }

  const translated = t(key, params)
  if (translated && translated !== key) {
    return translated
  }
  return problem.message || code
}

/**
 * Format a `RegisterWarningView` into the active interface language.
 */
export function formatSetupWarningMessage(
  warning: RegisterWarningView,
  t: (key: string, params?: Record<string, unknown>) => string,
): string {
  const key = `setup.warnings.${warning.code}`
  const numbersList = (warning.numbers || []).join(', ')
  const translated = t(key, {
    numbers: numbersList,
    count: (warning.numbers || []).length,
    number: warning.numbers?.[0] || '',
    area: warning.area_m2 || '',
    registerArea: warning.register_area_m2 || '',
  })
  return translated && translated !== key ? translated : warning.code
}

/**
 * Format CSV upload / `INVALID_FILE` errors into localized user messages.
 */
export function formatSetupUploadError(
  err: {
    status?: number
    errorCode?: string
    payload?: Record<string, unknown> | null
    message?: string
  },
  t: (key: string, params?: Record<string, unknown>) => string,
): string {
  if (err.status === 413 || err.errorCode === 'FILE_TOO_LARGE') {
    return t('setup.fileErrors.FILE_TOO_LARGE')
  }
  if (err.status === 411 || err.errorCode === 'LENGTH_REQUIRED') {
    return t('setup.fileErrors.LENGTH_REQUIRED')
  }
  if (err.status === 408 || err.errorCode === 'UPLOAD_TIMEOUT') {
    return t('setup.fileErrors.UPLOAD_TIMEOUT')
  }
  if (err.errorCode === 'UPLOAD_INTERRUPTED') {
    return t('setup.fileErrors.UPLOAD_INTERRUPTED')
  }
  if (err.errorCode === 'INVALID_FILE') {
    const reason = String(err.payload?.reason || 'UNREADABLE')
    const row = err.payload?.row != null ? String(err.payload.row) : ''
    const column = err.payload?.column != null ? String(err.payload.column) : ''
    const key = `setup.fileErrors.${reason}`
    const translated = t(key, { row, column })
    if (translated && translated !== key) return translated
  }
  return err.message || t('setup.fileErrors.UNREADABLE')
}

// --- sessionStorage persistence (never localStorage, #076) --------------------------------------

export function hasSavedWizardDraft(): boolean {
  try {
    if (typeof sessionStorage === 'undefined') return false
    return Boolean(sessionStorage.getItem(SETUP_STORAGE_KEY))
  } catch {
    return false
  }
}

export function loadWizardDraft(): WizardDraftState | null {
  try {
    if (typeof sessionStorage === 'undefined') return null
    const raw = sessionStorage.getItem(SETUP_STORAGE_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<WizardDraftState>
    if (!parsed || typeof parsed !== 'object' || !Array.isArray(parsed.rows)) {
      return null
    }
    return parsed as WizardDraftState
  } catch {
    return null
  }
}

export function saveWizardDraft(state: WizardDraftState): void {
  try {
    if (typeof sessionStorage === 'undefined') return
    sessionStorage.setItem(SETUP_STORAGE_KEY, JSON.stringify(state))
  } catch {
    /* ignore quota / private mode */
  }
}

export function clearWizardDraft(): void {
  try {
    if (typeof sessionStorage === 'undefined') return
    sessionStorage.removeItem(SETUP_STORAGE_KEY)
  } catch {
    /* ignore */
  }
}
