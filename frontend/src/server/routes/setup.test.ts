import test from 'node:test'
import assert from 'node:assert/strict'
import { Readable } from 'node:stream'
import type { IncomingMessage, ServerResponse } from 'node:http'
import {
  createApiMiddleware,
  resetApiMiddlewareStateForTest,
  resetMockSetupStateForTest,
  setMockSetupStateForTest,
} from '../apiMiddleware.js'
import { DEMO_USER_IDS } from '../../test/mountWithApp.js'

const middleware = createApiMiddleware()

async function callSetupApi(
  method: string,
  urlPath: string,
  options: {
    userId?: string
    body?: unknown
    rawBody?: Buffer
    headers?: Record<string, string>
  } = {},
): Promise<{ status: number; headers: Record<string, string>; json: any; text: string }> {
  const reqHeaders: Record<string, string> = { ...(options.headers || {}) }
  if (options.userId) reqHeaders['x-demo-user-id'] = options.userId

  let bodyBuf: Buffer | null = null
  if (options.rawBody) {
    bodyBuf = options.rawBody
  } else if (options.body !== undefined) {
    bodyBuf = Buffer.from(JSON.stringify(options.body), 'utf8')
    if (!reqHeaders['content-type']) reqHeaders['content-type'] = 'application/json'
  }

  const stream = new Readable({
    read() {
      if (bodyBuf) {
        this.push(bodyBuf)
        bodyBuf = null
      }
      this.push(null)
    },
  })

  const req = Object.assign(stream, {
    method,
    url: urlPath,
    headers: reqHeaders,
  }) as unknown as IncomingMessage

  let status = 200
  const resHeaders: Record<string, string> = {}
  const chunks: Buffer[] = []

  await new Promise<void>((resolve) => {
    const res = {
      get statusCode() {
        return status
      },
      set statusCode(code: number) {
        status = code
      },
      setHeader(name: string, value: string | number) {
        resHeaders[name.toLowerCase()] = String(value)
      },
      getHeader(name: string) {
        return resHeaders[name.toLowerCase()]
      },
      write(chunk: any) {
        chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk)))
        return true
      },
      end(chunk?: any) {
        if (chunk) chunks.push(Buffer.isBuffer(chunk) ? chunk : Buffer.from(String(chunk)))
        resolve()
      },
    } as unknown as ServerResponse
    middleware(req, res, () => resolve())
  })

  const text = Buffer.concat(chunks).toString('utf8')
  let json: any = null
  if (text) {
    try {
      json = JSON.parse(text)
    } catch {
      /* non-JSON response */
    }
  }
  return { status, headers: resHeaders, json, text }
}

test('Mock /api/v1/setup enforces chairman-only RBAC and full draft -> check -> csv -> apply lifecycle (#076)', async () => {
  resetApiMiddlewareStateForTest()
  resetMockSetupStateForTest()

  try {
    // 1. Non-chairman gets 403 FORBIDDEN
    const resUser = await callSetupApi('GET', '/api/v1/setup', { userId: DEMO_USER_IDS.USER })
    assert.equal(resUser.status, 403)
    const resBoard = await callSetupApi('GET', '/api/v1/setup', { userId: DEMO_USER_IDS.BOARD })
    assert.equal(resBoard.status, 403)

    // 2. Default demo mode returns NOT_AVAILABLE (DEMO_INSTALLATION)
    const resDemo = await callSetupApi('GET', '/api/v1/setup', { userId: DEMO_USER_IDS.CHAIRMAN })
    assert.equal(resDemo.status, 200)
    assert.equal(resDemo.json.state, 'NOT_AVAILABLE')
    assert.equal(resDemo.json.reason, 'DEMO_INSTALLATION')

    // POST while not OPEN returns 409 SETUP_NOT_OPEN
    const blockedDraft = await callSetupApi('POST', '/api/v1/setup/draft', {
      userId: DEMO_USER_IDS.CHAIRMAN,
      body: { source: 'COUNT', apartments: 4 },
    })
    assert.equal(blockedDraft.status, 409)
    assert.equal(blockedDraft.json.error_code, 'SETUP_NOT_OPEN')

    // 3. Switch to OPEN -> draft by COUNT with 2 entrances, 1 parking, 1 garage, 2 meter types
    setMockSetupStateForTest('OPEN')
    const resOpen = await callSetupApi('GET', '/api/v1/setup', { userId: DEMO_USER_IDS.CHAIRMAN })
    assert.equal(resOpen.status, 200)
    assert.equal(resOpen.json.state, 'OPEN')
    assert.ok(Array.isArray(resOpen.json.columns) && resOpen.json.columns.length === 11)
    assert.ok(Array.isArray(resOpen.json.resources) && resOpen.json.resources.length === 5)

    const draftRes = await callSetupApi('POST', '/api/v1/setup/draft', {
      userId: DEMO_USER_IDS.CHAIRMAN,
      body: {
        source: 'COUNT',
        apartments: 4,
        entrances: '1-2,3-4',
        parking: 1,
        garages: 1,
        meters: 'COLD_WATER,HOT_WATER',
        building_meters: true,
      },
    })
    assert.equal(draftRes.status, 200)
    // 4 apts * 2 meters + 1 parking + 1 garage + 2 building meters = 12 rows
    assert.equal(draftRes.json.rows.length, 12)

    // 4. Draft CSV download
    const csvDownload = await callSetupApi('POST', '/api/v1/setup/draft/csv', {
      userId: DEMO_USER_IDS.CHAIRMAN,
      body: { source: 'COUNT', apartments: 2 },
    })
    assert.equal(csvDownload.status, 200)
    assert.ok(csvDownload.headers['content-type']?.includes('text/csv'))
    assert.ok(csvDownload.text.includes('apartment;entrance;floor;area_m2;'))

    // 5. Upload CSV (with an extra column -> ignored_columns)
    const uploadedCsv =
      'apartment;entrance;floor;area_m2;resource;Notes\r\n1;1;2;45,36;COLD_WATER;hello\r\n'
    const csvUpload = await callSetupApi('POST', '/api/v1/setup/csv', {
      userId: DEMO_USER_IDS.CHAIRMAN,
      rawBody: Buffer.from(uploadedCsv, 'utf8'),
      headers: { 'content-type': 'text/csv' },
    })
    assert.equal(csvUpload.status, 200)
    assert.equal(csvUpload.json.rows.length, 1)
    assert.equal(csvUpload.json.rows[0].ref, 2)
    assert.equal(csvUpload.json.rows[0].cells.area_m2, '45,36')
    assert.deepEqual(csvUpload.json.ignored_columns, ['Notes'])

    // 6. Check catches missing area_m2 and NOT_A_NUMBER
    const badCheck = await callSetupApi('POST', '/api/v1/setup/check', {
      userId: DEMO_USER_IDS.CHAIRMAN,
      body: {
        rows: [
          { ref: 1, cells: { apartment: '1', entrance: '1', area_m2: 'abc', resource: 'COLD_WATER' } },
          { ref: 2, cells: { apartment: '2', entrance: '', area_m2: '', resource: 'COLD_WATER' } },
        ],
      },
    })
    assert.equal(badCheck.status, 200)
    assert.equal(badCheck.json.ok, false)
    assert.ok(badCheck.json.problems.some((p: any) => p.ref === 1 && p.code === 'NOT_A_NUMBER'))
    assert.ok(badCheck.json.problems.some((p: any) => p.ref === 2 && p.code === 'REQUIRED'))

    // Apply with problems -> 422 LAYOUT_INVALID
    const badApply = await callSetupApi('POST', '/api/v1/setup/apply', {
      userId: DEMO_USER_IDS.CHAIRMAN,
      body: {
        rows: [{ ref: 1, cells: { apartment: '1', entrance: '1', area_m2: 'abc', resource: 'COLD_WATER' } }],
      },
    })
    assert.equal(badApply.status, 422)
    assert.equal(badApply.json.error_code, 'LAYOUT_INVALID')

    // 7. Fill areas on drafted rows -> check ok -> apply -> FILLED -> second apply 409
    const filledRows = draftRes.json.rows.map((r: any) =>
      r.cells.apartment && !r.cells.kind
        ? { ...r, cells: { ...r.cells, area_m2: '45,36' } }
        : r,
    )
    const okCheck = await callSetupApi('POST', '/api/v1/setup/check', {
      userId: DEMO_USER_IDS.CHAIRMAN,
      body: { rows: filledRows },
    })
    assert.equal(okCheck.status, 200)
    assert.equal(okCheck.json.ok, true)
    assert.equal(okCheck.json.counts.apartments, 4)
    assert.equal(okCheck.json.counts.parking, 1)
    assert.equal(okCheck.json.counts.garages, 1)
    assert.equal(okCheck.json.counts.apartment_meters, 8)
    assert.equal(okCheck.json.counts.building_meters, 2)

    const applyRes = await callSetupApi('POST', '/api/v1/setup/apply', {
      userId: DEMO_USER_IDS.CHAIRMAN,
      body: { rows: filledRows },
    })
    assert.equal(applyRes.status, 200)
    assert.equal(applyRes.json.counts.apartments, 4)

    const afterState = await callSetupApi('GET', '/api/v1/setup', { userId: DEMO_USER_IDS.CHAIRMAN })
    assert.equal(afterState.json.state, 'FILLED')

    const secondApply = await callSetupApi('POST', '/api/v1/setup/apply', {
      userId: DEMO_USER_IDS.CHAIRMAN,
      body: { rows: filledRows },
    })
    assert.equal(secondApply.status, 409)
    assert.equal(secondApply.json.error_code, 'SETUP_NOT_OPEN')
  } finally {
    resetMockSetupStateForTest()
  }
})
