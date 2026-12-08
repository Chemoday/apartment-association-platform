import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { createPinia, setActivePinia } from 'pinia'
import { useSessionStore } from './session.js'
import { formatPollDateTime, formatPollValue } from '../utils/pollValidation.js'

function collectVueFiles(dir: string): string[] {
  const results: string[] = []
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) {
      results.push(...collectVueFiles(full))
    } else if (entry.isFile() && entry.name.endsWith('.vue')) {
      results.push(full)
    }
  }
  return results
}

test('useSessionStore exposes synchronized lang/locale, actingUserId/activeUserId, buildingRole, and notificationLocale', async () => {
  setActivePinia(createPinia())
  const session = useSessionStore() as Record<string, any>

  // Initial state & supportedLocales structure
  assert.equal(Array.isArray(session.supportedLocales), true)
  assert.equal(session.supportedLocales.length, 3)
  for (const loc of session.supportedLocales) {
    assert.equal(typeof loc.code, 'string')
    assert.equal(typeof loc.label, 'string')
  }

  // Switching language with string code and object updates both lang and locale
  session.setLang('ru')
  assert.equal(session.lang, 'ru')
  assert.equal(session.locale, 'ru')

  session.setLang({ code: 'et', label: 'ET' })
  assert.equal(session.lang, 'et')
  assert.equal(session.locale, 'et')

  // Poll value and date formatting respect session.lang
  const numEt = formatPollValue('12.5', 'NUMBER', session.lang)
  assert.equal(numEt, '12,5')
  const dateEt = formatPollDateTime('2026-11-15T18:00:00Z', session.lang)
  assert.ok(dateEt.length > 0)

  session.setLang('en')
  assert.equal(formatPollValue('12.5', 'NUMBER', session.lang), '12.5')

  // Stub fetch for demo users, /property/me, /property/building, and /property/me/locale
  const originalFetch = globalThis.fetch
  const chairmanId = '018f0000-0000-7000-8000-000000000101'
  const residentId = '018f0000-0000-7000-8000-000000000102'
  let currentLocale: string | null = 'et'

  globalThis.fetch = async (url: any, init?: any) => {
    const u = String(url)
    const headers = (init?.headers || {}) as Record<string, string>
    const actingId = headers['X-Demo-User-Id'] || residentId
    if (u.includes('/demo/users')) {
      return new Response(
        JSON.stringify([
          { user_id: residentId, label: 'Apt 14', building_role: 'USER', apartment_number: '14', relation_type: 'OWNER' },
          { user_id: chairmanId, label: 'Chairman', building_role: 'CHAIRMAN', apartment_number: '1', relation_type: 'OWNER' },
        ]),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (u.includes('/property/me/locale')) {
      const body = init?.body ? JSON.parse(String(init.body)) : {}
      currentLocale = body.locale ?? null
      return new Response(JSON.stringify({ locale: currentLocale }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    }
    if (u.includes('/property/me')) {
      return new Response(
        JSON.stringify({
          user_id: actingId,
          building_role: actingId === chairmanId ? 'CHAIRMAN' : 'USER',
          locale: currentLocale,
          memberships: [],
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    if (u.includes('/property/building')) {
      return new Response(
        JSON.stringify({ building_id: 'b1', name: 'KÜ Sõpruse 12', address: 'Sõpruse pst 12', registry_facts: null }),
        { status: 200, headers: { 'Content-Type': 'application/json' } },
      )
    }
    return new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }

  try {
    await session.initializeSession()
    assert.ok(session.actingUserId.length > 0)
    assert.equal(session.activeUserId, session.actingUserId)
    assert.equal(session.buildingRole, session.me?.building_role || 'USER')
    assert.equal(session.notificationLocale, session.me?.locale ?? null)

    // Switch demo user to Chairman and verify reactive contract properties
    const chairman = (session.demoUsers as any[]).find((u: any) => u.building_role === 'CHAIRMAN')
    assert.ok(chairman, 'Expected Chairman demo user')
    await session.switchUser(chairman.user_id)
    assert.equal(session.actingUserId, chairman.user_id)
    assert.equal(session.activeUserId, chairman.user_id)
    assert.equal(session.buildingRole, 'CHAIRMAN')

    // Change notification locale and verify notificationLocale updates
    await session.changeNotificationLocale('ru')
    assert.equal(session.notificationLocale, 'ru')
    await session.changeNotificationLocale(null)
    assert.equal(session.notificationLocale, null)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('every session.<prop> referenced in Vue templates and scripts exists on useSessionStore()', () => {
  setActivePinia(createPinia())
  const session = useSessionStore() as Record<string, any>
  const vueFiles = collectVueFiles(path.resolve(process.cwd(), 'src'))
  const propPattern = /(?<![/'"\w])session\.([a-zA-Z_$][a-zA-Z0-9_$]*)/g

  for (const file of vueFiles) {
    const content = fs.readFileSync(file, 'utf8')
    let match: RegExpExecArray | null
    while ((match = propPattern.exec(content)) !== null) {
      const propName = match[1]
      assert.equal(
        propName in session,
        true,
        `Missing property session.${propName} referenced in ${path.relative(process.cwd(), file)}`,
      )
    }
  }
})

test('session store clears building on failure/user switch and reloads via refreshBuilding()', async () => {
  const originalFetch = globalThis.fetch
  let failBuilding = false

  try {
    const { setDemoUser } = await import('../api/client.js')
    setActivePinia(createPinia())
    const s2 = useSessionStore() as Record<string, any>
    setDemoUser('018f0000-0000-7000-8000-000000000102')

    globalThis.fetch = async (url: any) => {
      const u = String(url)
      if (u.includes('/property/me')) {
        return new Response(
          JSON.stringify({ user_id: '018f0000-0000-7000-8000-000000000102', building_role: 'USER', memberships: [] }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (u.includes('/property/building')) {
        if (failBuilding) {
          return new Response(
            JSON.stringify({ error: 'INTERNAL_SERVER_ERROR', message: 'boom' }),
            { status: 500, headers: { 'Content-Type': 'application/json' } },
          )
        }
        return new Response(
          JSON.stringify({
            building_id: 'b1',
            name: 'KÜ Sõpruse 12',
            address: 'Sõpruse pst 12, Tallinn',
            registry_facts: null,
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }

    await s2.loadMe()
    assert.equal(s2.building?.address, 'Sõpruse pst 12, Tallinn')
    assert.equal(s2.buildingError, null)

    // Subsequent user switch where getBuilding fails must clear stale building and expose buildingError
    failBuilding = true
    await s2.switchUser('018f0000-0000-7000-8000-000000000101')
    assert.equal(s2.building, null)
    assert.ok(s2.buildingError)

    // Retry via refreshBuilding recovers building state
    failBuilding = false
    await s2.refreshBuilding()
    assert.equal((s2.building as any)?.address, 'Sõpruse pst 12, Tallinn')
    assert.equal(s2.buildingError, null)
  } finally {
    globalThis.fetch = originalFetch
  }
})

test('initializeSession distinguishes demo-on, demo-off (404 and []), and backend-unavailable (#073)', async () => {
  const originalFetch = globalThis.fetch
  const { setDemoUser, activeDemoUserId } = await import('../api/client.js')

  try {
    // 1. Demo on: non-empty /demo/users list -> backendOffline false, authMode 'demo'
    setDemoUser('')
    setActivePinia(createPinia())
    const sDemo = useSessionStore()
    globalThis.fetch = async (url: any) => {
      const u = String(url)
      if (u.includes('/demo/users')) {
        return new Response(
          JSON.stringify([
            { user_id: 'u-14', label: 'Apt 14', building_role: 'USER', apartment_number: '14', relation_type: 'OWNER' },
          ]),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      if (u.includes('/property/me')) {
        return new Response(
          JSON.stringify({ user_id: 'u-14', building_role: 'USER', memberships: [] }),
          { status: 200, headers: { 'Content-Type': 'application/json' } },
        )
      }
      return new Response(JSON.stringify({}), { status: 200, headers: { 'Content-Type': 'application/json' } })
    }
    await sDemo.initializeSession()
    assert.equal(sDemo.backendOffline, false)
    assert.equal(sDemo.demoUsers.length, 1)
    assert.equal(sDemo.authMode, 'demo')

    // 2a. Real installation: 404 from /demo/users -> NOT backendOffline, clears stale demo user
    setDemoUser('stale-demo-user')
    setActivePinia(createPinia())
    const sReal404 = useSessionStore()
    globalThis.fetch = async (url: any) => {
      if (String(url).includes('/demo/users')) {
        return new Response(
          JSON.stringify({ error_code: 'NOT_FOUND', message: 'Demo mode disabled' }),
          { status: 404, headers: { 'Content-Type': 'application/json' } },
        )
      }
      throw new Error(`Unexpected fetch: ${url}`)
    }
    await sReal404.initializeSession()
    assert.equal(sReal404.backendOffline, false)
    assert.equal(sReal404.demoUsersLoaded, true)
    assert.equal(sReal404.demoUsers.length, 0)
    assert.equal(sReal404.authMode, 'none')
    assert.equal(activeDemoUserId.value, '')
    sReal404.stopReconnectLoop()

    // 2b. Instance without demo data: [] from /demo/users -> NOT backendOffline
    setActivePinia(createPinia())
    const sRealEmpty = useSessionStore()
    globalThis.fetch = async (url: any) => {
      if (String(url).includes('/demo/users')) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      }
      throw new Error(`Unexpected fetch: ${url}`)
    }
    await sRealEmpty.initializeSession()
    assert.equal(sRealEmpty.backendOffline, false)
    assert.equal(sRealEmpty.demoUsersLoaded, true)
    assert.equal(sRealEmpty.demoUsers.length, 0)
    assert.equal(sRealEmpty.authMode, 'none')
    sRealEmpty.stopReconnectLoop()

    // 3. Real failure: 503 / network error / HTML -> backendOffline true, and retry recovers on 404
    setActivePinia(createPinia())
    const sOffline = useSessionStore()
    let recoverWith404 = false
    globalThis.fetch = async () => {
      if (!recoverWith404) {
        return new Response('Bad Gateway', { status: 503 })
      }
      return new Response(
        JSON.stringify({ error_code: 'NOT_FOUND', message: 'Demo mode disabled' }),
        { status: 404, headers: { 'Content-Type': 'application/json' } },
      )
    }
    await sOffline.initializeSession()
    assert.equal(sOffline.backendOffline, true)

    recoverWith404 = true
    const recovered = await sOffline.retryBackendNow()
    assert.equal(recovered, true)
    assert.equal(sOffline.backendOffline, false)
    sOffline.stopReconnectLoop()
  } finally {
    setDemoUser('')
    globalThis.fetch = originalFetch
  }
})

test('session store never invents building fallbacks and preserves 0 apartment_count (#075)', () => {
  setActivePinia(createPinia())
  const session = useSessionStore()

  // Before building loads: neutral empty values, no Sõpruse 12 or 80123456
  assert.equal(session.buildingName, '')
  assert.equal(session.buildingRegistryCode, '')
  assert.equal(session.buildingAddress, '')
  assert.equal(session.knownBuildingApartmentsCount, null)
  assert.equal(session.buildingApartmentsCount, 0)
  assert.equal(session.buildingEntrancesCount, null)
  assert.equal(session.buildingHeatedArea, '')

  // Real empty association (e.g. KÜ Test 5 with 0 apartments and null registry_code)
  session.building = {
    building_id: 'b-real',
    name: 'KÜ Test 5',
    registry_code: null,
    address: 'Testi 5, Tallinn',
    apartment_count: 0,
    entrance_count: 0,
    heated_area_m2: null,
    registry_facts: null,
  } as any

  assert.equal(session.buildingName, 'KÜ Test 5')
  assert.equal(session.buildingRegistryCode, '')
  assert.equal(session.buildingAddress, 'Testi 5, Tallinn')
  assert.equal(session.knownBuildingApartmentsCount, 0)
  assert.equal(session.buildingApartmentsCount, 0)
  assert.equal(session.buildingEntrancesCount, 0)
  assert.equal(session.buildingHeatedArea, '')
})
