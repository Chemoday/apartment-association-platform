import type { IncomingMessage } from 'http'
import type {
  CheckResponse,
  DraftRequest,
  LeftOutView,
  ProblemView,
  ResourceType,
  SetupCounts,
  SetupReason,
  SetupRow,
  SetupState,
} from '../../api/schema.js'
import {
  buildSetupCsvFromRows,
  DEFAULT_SETUP_COLUMNS,
  DEFAULT_SETUP_RESOURCES,
  MAX_SETUP_CELL_LENGTH,
  MAX_SETUP_CSV_BYTES,
  MAX_SETUP_ROWS,
  normalizeSetupKind,
} from '../../utils/setupWizard.js'
import { readBody, sendError, sendJson, type RouteContext } from '../http.js'
import { serverStore, type SeedUser } from '../state.js'

interface MockSetupStateStore {
  state: SetupState
  reason: SetupReason | null
  registerEnabled: boolean
}

const mockSetupStore: MockSetupStateStore = {
  state: process.env.MOCK_SETUP_OPEN === '1' ? 'OPEN' : 'NOT_AVAILABLE',
  reason: process.env.MOCK_SETUP_OPEN === '1' ? null : 'DEMO_INSTALLATION',
  registerEnabled: true,
}

export function setMockSetupStateForTest(
  state: SetupState,
  options: { reason?: SetupReason | null; registerEnabled?: boolean } = {},
): void {
  mockSetupStore.state = state
  mockSetupStore.reason =
    options.reason !== undefined
      ? options.reason
      : state === 'NOT_AVAILABLE'
        ? 'DEMO_INSTALLATION'
        : null
  if (typeof options.registerEnabled === 'boolean') {
    mockSetupStore.registerEnabled = options.registerEnabled
  }
}

export function resetMockSetupStateForTest(): void {
  const open = process.env.MOCK_SETUP_OPEN === '1'
  mockSetupStore.state = open ? 'OPEN' : 'NOT_AVAILABLE'
  mockSetupStore.reason = open ? null : 'DEMO_INSTALLATION'
  mockSetupStore.registerEnabled = true
}

function readRawBuffer(req: IncomingMessage): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = []
    req.on('data', (chunk: Buffer | string) => {
      chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(chunk))
    })
    req.on('end', () => resolve(Buffer.concat(chunks)))
    req.on('error', reject)
  })
}

const VALID_RESOURCES = new Set<string>(DEFAULT_SETUP_RESOURCES.map((r) => r.type))
const RESOURCE_MAP = new Map(DEFAULT_SETUP_RESOURCES.map((r) => [r.type, r]))
const KNOWN_COLUMNS = new Set<string>(DEFAULT_SETUP_COLUMNS.map((c) => c.name))

function parseEntrancesSpec(
  raw: string | null | undefined,
  totalApartments: number,
): Map<number, string> | { error: string } {
  const result = new Map<number, string>()
  if (!raw || !raw.trim()) return result
  const parts = raw
    .split(',')
    .map((p) => p.trim())
    .filter(Boolean)
  if (parts.length === 0) return { error: 'Entrances specification is empty.' }
  for (let idx = 0; idx < parts.length; idx += 1) {
    const m = /^(\d+)-(\d+)$/.exec(parts[idx])
    if (!m) return { error: `Invalid entrance range "${parts[idx]}". Use format "1-24,25-48".` }
    const start = Number(m[1])
    const end = Number(m[2])
    if (start < 1 || end < start || end > Math.max(1, totalApartments)) {
      return {
        error: `Entrance range "${parts[idx]}" is outside 1..${Math.max(1, totalApartments)}.`,
      }
    }
    for (let pos = start; pos <= end; pos += 1) {
      if (result.has(pos)) {
        return { error: `Position ${pos} is covered by more than one entrance.` }
      }
      result.set(pos, String(idx + 1))
    }
  }
  return result
}

function parseMetersSpec(
  raw: string | null | undefined,
): Array<{ type: ResourceType; count: number }> | { error: string } {
  if (raw === undefined || raw === null) {
    return [
      { type: 'COLD_WATER', count: 1 },
      { type: 'HOT_WATER', count: 1 },
    ]
  }
  const trimmed = String(raw).trim()
  if (!trimmed) return { error: 'Specify at least one meter type.' }
  const out: Array<{ type: ResourceType; count: number }> = []
  const seen = new Set<string>()
  for (const token of trimmed.split(',').map((t) => t.trim())) {
    if (!token) return { error: 'Empty meter token.' }
    const [typeRaw, countRaw] = token.split(':')
    const type = typeRaw.trim().toUpperCase()
    if (!VALID_RESOURCES.has(type) || seen.has(type)) {
      return { error: `Unknown or duplicate meter type "${typeRaw}".` }
    }
    const count = countRaw !== undefined ? Number(countRaw) : 1
    if (!Number.isInteger(count) || count < 1 || count > 4) {
      return { error: `Meter count for ${type} must be 1..4.` }
    }
    seen.add(type)
    out.push({ type: type as ResourceType, count })
  }
  return out
}

function buildDraftRows(
  body: DraftRequest,
): { rows: SetupRow[]; left_out: LeftOutView[] } | { status: number; code: string; reason?: string; message: string } {
  const source = body.source
  if (source !== 'COUNT' && source !== 'REGISTER') {
    return { status: 422, code: 'VALIDATION_ERROR', message: 'source must be COUNT or REGISTER.' }
  }

  let apartments: Array<{ number: string; floor?: string; area_m2?: string }> = []
  const leftOut: LeftOutView[] = []

  if (source === 'REGISTER') {
    if (!mockSetupStore.registerEnabled) {
      return { status: 404, code: 'REGISTRY_NOT_ENABLED', message: 'Register lookup is not enabled.' }
    }
    const block = serverStore.buildingRegistryState.accepted || serverStore.buildingRegistryState.proposal
    if (!block) {
      return {
        status: 422,
        code: 'SETUP_DRAFT_INVALID',
        reason: 'NO_REGISTER_BLOCK',
        message: 'Find your building in the register first.',
      }
    }
    for (const unit of block.units || []) {
      if (unit.kind === 'APARTMENT' && unit.number) {
        apartments.push({
          number: String(unit.number),
          floor: unit.entrance_floor != null ? String(unit.entrance_floor) : '',
          area_m2: unit.area_m2 ? String(unit.area_m2).replace('.', ',') : '',
        })
      } else {
        leftOut.push({ number: unit.number ?? null, reason: unit.kind || 'NON_RESIDENTIAL' })
      }
    }
    if (apartments.length === 0) {
      return {
        status: 422,
        code: 'SETUP_DRAFT_INVALID',
        reason: 'REGISTER_EMPTY',
        message: 'The register lists no apartments for this building.',
      }
    }
  } else {
    const count = Number(body.apartments)
    if (!Number.isInteger(count) || count < 1 || count > 1000) {
      return {
        status: 422,
        code: 'VALIDATION_ERROR',
        message: 'apartments must be an integer between 1 and 1000.',
      }
    }
    apartments = Array.from({ length: count }, (_, idx) => ({
      number: String(idx + 1),
    }))
  }

  const entranceMap = parseEntrancesSpec(body.entrances, apartments.length)
  if ('error' in entranceMap) {
    return {
      status: 422,
      code: 'SETUP_DRAFT_INVALID',
      reason: 'INVALID_ENTRANCES',
      message: entranceMap.error,
    }
  }

  const metersSpec = parseMetersSpec(body.meters)
  if ('error' in metersSpec) {
    return {
      status: 422,
      code: 'SETUP_DRAFT_INVALID',
      reason: 'INVALID_METERS',
      message: metersSpec.error,
    }
  }

  const parkingCount = Math.max(0, Math.min(1000, Number(body.parking ?? 0)))
  const garagesCount = Math.max(0, Math.min(1000, Number(body.garages ?? 0)))
  const includeBuildingMeters = body.building_meters !== false

  const rows: SetupRow[] = []
  let ref = 1

  apartments.forEach((apt, idx) => {
    const ent = entranceMap.get(idx + 1) || ''
    for (const m of metersSpec) {
      for (let c = 1; c <= m.count; c += 1) {
        const cells: Record<string, string> = {
          apartment: apt.number,
          resource: m.type,
        }
        if (ent) cells.entrance = ent
        if (apt.floor) cells.floor = apt.floor
        if (apt.area_m2) cells.area_m2 = apt.area_m2
        if (m.count > 1) cells.location = String(c)
        rows.push({ ref: ref++, cells })
      }
    }
  })

  for (let p = 1; p <= parkingCount; p += 1) {
    rows.push({
      ref: ref++,
      cells: { apartment: String(p), kind: 'PARKING' },
    })
  }

  for (let g = 1; g <= garagesCount; g += 1) {
    rows.push({
      ref: ref++,
      cells: { apartment: String(g), kind: 'GARAGE' },
    })
  }

  if (includeBuildingMeters) {
    for (const m of metersSpec) {
      rows.push({
        ref: ref++,
        cells: { resource: m.type },
      })
    }
  }

  return { rows, left_out: leftOut }
}

function checkRowsContract(rows: SetupRow[]): CheckResponse {
  const problems: ProblemView[] = []
  const objects = new Map<
    string,
    { ref: number; kind: string; entrance: string; floor: string; area: string }
  >()
  const meterLocs = new Map<string, number>()

  let apartmentsCount = 0
  let parkingCount = 0
  let garagesCount = 0
  let apartmentMeters = 0
  let buildingMeters = 0
  let roundedAreas = 0

  const addProblem = (
    ref: number,
    column: string,
    code: ProblemView['code'],
    message: string,
    details: Record<string, string | string[]> = {},
  ) => {
    problems.push({ ref, column, code, message, details })
  }

  for (const row of rows) {
    const c = row.cells || {}
    const apt = (c.apartment || '').trim()
    const rawKind = (c.kind || '').trim().toUpperCase()
    const kind = rawKind ? rawKind : 'APARTMENT'
    const entrance = (c.entrance || '').trim()
    const floor = (c.floor || '').trim()
    const area = (c.area_m2 || '').trim()
    const resource = (c.resource || '').trim().toUpperCase()
    const unit = (c.unit || '').trim()
    const serial = (c.serial_number || '').trim()
    const location = (c.location || '').trim() || 'Main'
    const initialValue = (c.initial_value || '').trim()
    const maxDelta = (c.max_monthly_delta || '').trim()

    // Check cell lengths & single-line & exponent
    for (const [col, val] of Object.entries(c)) {
      if (typeof val !== 'string') continue
      if (val.includes('\n') || val.includes('\r')) {
        addProblem(row.ref, col, 'NOT_ONE_LINE', 'One line of text, without line breaks')
      }
      if (val.length > MAX_SETUP_CELL_LENGTH) {
        addProblem(row.ref, col, 'TOO_LONG', 'At most 200 characters', { maximum: '200' })
      }
    }
    if (serial && /^\d+[.,]\d+[eE][+-]?\d+$/.test(serial)) {
      addProblem(row.ref, 'serial_number', 'SPREADSHEET_EXPONENT', 'Excel exponent detected')
    }

    if (!apt) {
      // Building meter row
      for (const col of ['entrance', 'floor', 'area_m2', 'kind']) {
        if ((c[col] || '').trim()) {
          addProblem(row.ref, col, 'NOT_FOR_BUILDING_METER', 'Leave empty for a building meter')
        }
      }
      if (!resource) {
        addProblem(row.ref, 'resource', 'REQUIRED', 'Required')
      } else if (!VALID_RESOURCES.has(resource)) {
        addProblem(row.ref, 'resource', 'UNKNOWN_RESOURCE', 'Unknown resource', {
          allowed: [...VALID_RESOURCES],
        })
      } else {
        buildingMeters += 1
        const resInfo = RESOURCE_MAP.get(resource as ResourceType)
        if (unit && resInfo && !(resInfo.units as string[]).includes(unit)) {
          addProblem(row.ref, 'unit', 'UNIT_NOT_ALLOWED', 'Unit not allowed', {
            allowed: resInfo.units,
          })
        }
      }
      continue
    }

    // Object row
    if (!['APARTMENT', 'PARKING', 'GARAGE'].includes(kind)) {
      addProblem(row.ref, 'kind', 'UNKNOWN_KIND', 'Unknown kind', {
        allowed: ['APARTMENT', 'PARKING', 'GARAGE'],
      })
    }

    if (kind === 'APARTMENT') {
      if (!entrance) {
        addProblem(row.ref, 'entrance', 'REQUIRED', 'Required')
      } else if (!/^-?\d+$/.test(entrance)) {
        addProblem(row.ref, 'entrance', 'NOT_WHOLE_NUMBER', 'A whole number is needed')
      } else {
        const entNum = Number(entrance)
        if (entNum < 1 || entNum > 99) {
          addProblem(row.ref, 'entrance', 'OUT_OF_RANGE', 'Must be from 1 to 99', {
            minimum: '1',
            maximum: '99',
          })
        }
      }

      if (!area) {
        addProblem(row.ref, 'area_m2', 'REQUIRED', 'Required')
      } else {
        const normArea = area.replace(',', '.')
        if (!/^-?\d+(\.\d+)?$/.test(normArea)) {
          addProblem(row.ref, 'area_m2', 'NOT_A_NUMBER', 'A number is needed')
        } else {
          const areaNum = Number(normArea)
          if (areaNum <= 0) {
            addProblem(row.ref, 'area_m2', 'NOT_POSITIVE', 'Must be greater than 0')
          } else {
            const decPart = normArea.split('.')[1]
            if (decPart && decPart.length > 2) {
              roundedAreas += 1
            }
          }
        }
      }
    } else {
      if (entrance) {
        addProblem(row.ref, 'entrance', 'ENTRANCE_NOT_ALLOWED', 'No entrance for parking/garage')
      }
      if (area) {
        const normArea = area.replace(',', '.')
        if (!/^-?\d+(\.\d+)?$/.test(normArea)) {
          addProblem(row.ref, 'area_m2', 'NOT_A_NUMBER', 'A number is needed')
        } else if (Number(normArea) <= 0) {
          addProblem(row.ref, 'area_m2', 'NOT_POSITIVE', 'Must be greater than 0')
        }
      }
    }

    if (floor) {
      if (!/^-?\d+$/.test(floor)) {
        addProblem(row.ref, 'floor', 'NOT_WHOLE_NUMBER', 'A whole number is needed')
      } else {
        const fNum = Number(floor)
        if (fNum < -5 || fNum > 200) {
          addProblem(row.ref, 'floor', 'OUT_OF_RANGE', 'Must be from -5 to 200', {
            minimum: '-5',
            maximum: '200',
          })
        }
      }
    }

    if (initialValue) {
      const norm = initialValue.replace(',', '.')
      if (!/^-?\d+(\.\d+)?$/.test(norm)) {
        addProblem(row.ref, 'initial_value', 'NOT_A_NUMBER', 'A number is needed')
      }
    }
    if (maxDelta) {
      const norm = maxDelta.replace(',', '.')
      if (!/^-?\d+(\.\d+)?$/.test(norm)) {
        addProblem(row.ref, 'max_monthly_delta', 'NOT_A_NUMBER', 'A number is needed')
      } else if (Number(norm) <= 0) {
        addProblem(row.ref, 'max_monthly_delta', 'NOT_POSITIVE', 'Must be greater than 0')
      }
    }

    const objKey = `${normalizeSetupKind(kind)}::${apt.toLowerCase()}`
    const existingObj = objects.get(objKey)
    if (!existingObj) {
      objects.set(objKey, { ref: row.ref, kind, entrance, floor, area })
      if (kind === 'APARTMENT') apartmentsCount += 1
      else if (kind === 'PARKING') parkingCount += 1
      else if (kind === 'GARAGE') garagesCount += 1
    } else if (
      existingObj.entrance !== entrance ||
      existingObj.floor !== floor ||
      existingObj.area !== area
    ) {
      addProblem(row.ref, 'area_m2', 'OBJECT_DIFFERS', 'Object cells differ from earlier row', {
        row: String(existingObj.ref),
      })
    }

    if (resource) {
      if (!VALID_RESOURCES.has(resource)) {
        addProblem(row.ref, 'resource', 'UNKNOWN_RESOURCE', 'Unknown resource', {
          allowed: [...VALID_RESOURCES],
        })
      } else {
        apartmentMeters += 1
        const resInfo = RESOURCE_MAP.get(resource as ResourceType)
        if (unit && resInfo && !(resInfo.units as string[]).includes(unit)) {
          addProblem(row.ref, 'unit', 'UNIT_NOT_ALLOWED', 'Unit not allowed', {
            allowed: resInfo.units,
          })
        }
        const locKey = `${objKey}::${resource}::${location.toLowerCase()}`
        const prevLocRef = meterLocs.get(locKey)
        if (prevLocRef !== undefined) {
          addProblem(row.ref, 'location', 'DUPLICATE_LOCATION', 'Duplicate meter location', {
            row: String(prevLocRef),
          })
        } else {
          meterLocs.set(locKey, row.ref)
        }
      }
    }
  }

  if (apartmentsCount === 0) {
    addProblem(0, 'apartment', 'NO_OBJECTS', 'Add at least one apartment')
  }

  const ok = problems.length === 0
  const counts: SetupCounts = ok
    ? {
        apartments: apartmentsCount,
        parking: parkingCount,
        garages: garagesCount,
        apartment_meters: apartmentMeters,
        building_meters: buildingMeters,
        rounded_areas: roundedAreas,
      }
    : {
        apartments: 0,
        parking: 0,
        garages: 0,
        apartment_meters: 0,
        building_meters: 0,
        rounded_areas: 0,
      }

  return { ok, problems, warnings: [], counts }
}

export async function handleSetupRoutes(ctx: RouteContext<SeedUser>): Promise<boolean> {
  const { req, res, pathname, method, user } = ctx

  if (user.building_role !== 'CHAIRMAN') {
    return sendError(res, 403, 'FORBIDDEN', 'Only the chairman can access building setup.')
  }

  if (pathname === '/api/v1/setup' && method === 'GET') {
    const hasBlock = Boolean(
      serverStore.buildingRegistryState.accepted || serverStore.buildingRegistryState.proposal,
    )
    return sendJson(res, 200, {
      state: mockSetupStore.state,
      reason: mockSetupStore.reason,
      register: {
        enabled: mockSetupStore.registerEnabled,
        has_block: hasBlock,
      },
      columns: DEFAULT_SETUP_COLUMNS,
      resources: DEFAULT_SETUP_RESOURCES,
    })
  }

  // Every POST requires state === 'OPEN'
  if (method === 'POST' && mockSetupStore.state !== 'OPEN') {
    return sendError(res, 409, 'SETUP_NOT_OPEN', 'Building setup is not open.', {
      state: mockSetupStore.state,
      reason: mockSetupStore.reason,
    })
  }

  if (pathname === '/api/v1/setup/draft' && method === 'POST') {
    const body = (await readBody(req)) as unknown as DraftRequest
    const drafted = buildDraftRows(body)
    if ('status' in drafted) {
      return sendError(
        res,
        drafted.status,
        drafted.code,
        drafted.message,
        drafted.reason ? { reason: drafted.reason } : {},
      )
    }
    return sendJson(res, 200, drafted)
  }

  if (pathname === '/api/v1/setup/draft/csv' && method === 'POST') {
    const body = (await readBody(req)) as unknown as DraftRequest
    const drafted = buildDraftRows(body)
    if ('status' in drafted) {
      return sendError(
        res,
        drafted.status,
        drafted.code,
        drafted.message,
        drafted.reason ? { reason: drafted.reason } : {},
      )
    }
    const csvText = buildSetupCsvFromRows(drafted.rows, DEFAULT_SETUP_COLUMNS)
    res.statusCode = 200
    res.setHeader('Content-Type', 'text/csv; charset=utf-8')
    res.setHeader('Content-Disposition', 'attachment; filename="building-template.csv"')
    res.end(csvText)
    return true
  }

  if (pathname === '/api/v1/setup/csv' && method === 'POST') {
    const buf = await readRawBuffer(req)
    if (buf.length > MAX_SETUP_CSV_BYTES) {
      return sendError(res, 413, 'FILE_TOO_LARGE', 'File exceeds 5 MB limit.')
    }
    let text: string
    try {
      text = new TextDecoder('utf-8', { fatal: true }).decode(buf)
    } catch {
      return sendError(res, 422, 'INVALID_FILE', 'File is not valid UTF-8.', {
        reason: 'NOT_UTF8',
        row: null,
      })
    }
    if (text.startsWith('\uFEFF')) text = text.slice(1)
    const lines = text
      .replace(/\r\n/g, '\n')
      .replace(/\r/g, '\n')
      .split('\n')
      .filter((l) => l.trim().length > 0)
    if (lines.length === 0) {
      return sendError(res, 422, 'INVALID_FILE', 'File is empty.', { reason: 'EMPTY', row: null })
    }
    const headerLine = lines[0]
    if (headerLine.includes('\t') && !headerLine.includes(';') && !headerLine.includes(',')) {
      return sendError(res, 422, 'INVALID_FILE', 'Tab separator is not supported.', {
        reason: 'TAB_SEPARATOR',
        row: 1,
      })
    }
    const sep = headerLine.includes(';') ? ';' : ','
    const headers = headerLine.split(sep).map((h) => h.trim().replace(/^"|"$/g, ''))
    for (const reqCol of ['apartment', 'entrance', 'area_m2', 'resource']) {
      if (!headers.includes(reqCol)) {
        return sendError(res, 422, 'INVALID_FILE', `Missing required column ${reqCol}.`, {
          reason: 'BAD_HEADER',
          row: 1,
        })
      }
    }
    const ignoredColumns = headers.filter((h) => h && !KNOWN_COLUMNS.has(h))
    if (sep === ',' && ignoredColumns.length > 0) {
      return sendError(res, 422, 'INVALID_FILE', 'Extra columns require semicolon separator.', {
        reason: 'EXTRA_COLUMNS',
        row: 1,
      })
    }
    if (lines.length - 1 > MAX_SETUP_ROWS) {
      return sendError(res, 422, 'INVALID_FILE', 'Too many rows.', {
        reason: 'TOO_MANY_ROWS',
        row: null,
      })
    }

    const rows: SetupRow[] = []
    for (let i = 1; i < lines.length; i += 1) {
      const cols = lines[i].split(sep).map((v) => v.trim().replace(/^"|"$/g, ''))
      if (cols.length !== headers.length) {
        return sendError(res, 422, 'INVALID_FILE', `Row ${i + 1} has wrong cell count.`, {
          reason: 'CELL_COUNT',
          row: i + 1,
        })
      }
      const cells: Record<string, string> = {}
      for (let j = 0; j < headers.length; j += 1) {
        const colName = headers[j]
        if (!KNOWN_COLUMNS.has(colName)) continue
        const val = cols[j]
        if (val.length > MAX_SETUP_CELL_LENGTH) {
          return sendError(res, 422, 'INVALID_FILE', `Row ${i + 1} cell too long.`, {
            reason: 'CELL_TOO_LONG',
            row: i + 1,
          })
        }
        if (val !== '') {
          cells[colName] = val
        }
      }
      rows.push({ ref: i + 1, cells })
    }
    return sendJson(res, 200, { rows, ignored_columns: ignoredColumns })
  }

  if (pathname === '/api/v1/setup/check' && method === 'POST') {
    const body = await readBody(req)
    const rows = Array.isArray(body.rows) ? (body.rows as SetupRow[]) : []
    return sendJson(res, 200, checkRowsContract(rows))
  }

  if (pathname === '/api/v1/setup/apply' && method === 'POST') {
    const body = await readBody(req)
    const rows = Array.isArray(body.rows) ? (body.rows as SetupRow[]) : []
    const checked = checkRowsContract(rows)
    if (!checked.ok) {
      return sendError(res, 422, 'LAYOUT_INVALID', 'Fix all table problems before starting.', {
        problems: checked.problems,
      })
    }
    mockSetupStore.state = 'FILLED'
    mockSetupStore.reason = null
    return sendJson(res, 200, { counts: checked.counts })
  }

  return false
}
