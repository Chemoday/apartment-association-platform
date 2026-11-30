import assert from 'node:assert/strict'
import test from 'node:test'
import { EventEmitter } from 'node:events'
import { effectScope, nextTick, reactive, ref } from 'vue'
import { createPinia, setActivePinia } from 'pinia'
import { useSessionStore } from '@/stores/session.js'
import type { TranslationView } from '@/api/schema.js'
import {
  refreshTranslationState,
  resetTranslationStateForTest,
  setTranslationApiForTest,
  startTranslationState,
  stopTranslationState,
  translationAvailable,
  translationMaxChars,
  useEntityTranslation,
} from './useTranslation.js'
import {
  buildPollContentRevision,
  computeMockContentVersion,
  detectMockSourceLocale,
  evaluateMockTranslationRequest,
  hasTranslatableText,
  indexPollQuestionTranslations,
  totalTranslatableChars,
} from '@/utils/translations.js'
import {
  disableOfflineDemo,
  enableOfflineDemo,
  resolveOfflineDemoRequest,
} from '@/api/offlineDemoData.js'
import {
  createApiMiddleware,
  resetApiMiddlewareStateForTest,
} from '@/server/apiMiddleware.js'

async function flushMicrotasks(count = 6) {
  for (let i = 0; i < count; i += 1) {
    await Promise.resolve()
    await nextTick()
  }
}

test('pure translation utils validate text, detect locales, hash versions, and index poll translations', () => {
  assert.equal(hasTranslatableText(['Hi']), false)
  assert.equal(hasTranslatableText(['123456']), false)
  assert.equal(hasTranslatableText(['Tere tulemast']), true)
  assert.equal(totalTranslatableChars(['abc', null, 'de']), 5)

  assert.equal(detectMockSourceLocale('Привет, соседи!'), 'ru')
  assert.equal(detectMockSourceLocale('Korteriühistu koosolek'), 'et')
  assert.equal(detectMockSourceLocale('Water shutoff notice'), 'en')
  assert.equal(detectMockSourceLocale('123456'), 'other')

  const v1 = computeMockContentVersion(['Title', 'Body'])
  const v2 = computeMockContentVersion(['Title', 'Body edited'])
  assert.notEqual(v1, v2)
  assert.equal(v1, computeMockContentVersion(['Title', 'Body']))

  const maps = indexPollQuestionTranslations([
    {
      question_id: 'q-1',
      text: '[ru] Question 1',
      options: [
        { option_id: 'opt-1', value: '[ru] Option A' },
        { option_id: 'opt-2', value: '[ru] Option B' },
      ],
    },
  ])
  assert.equal(maps.questionTextById.get('q-1'), '[ru] Question 1')
  assert.equal(maps.optionValueById.get('opt-1'), '[ru] Option A')
  assert.equal(maps.optionValueById.get('opt-2'), '[ru] Option B')
})

test('startTranslationState is fail-closed, fetches once per session, and refreshes on setting change', async () => {
  resetTranslationStateForTest()
  assert.equal(translationAvailable.value, false)

  let getCount = 0
  let serverAvailable = true
  setTranslationApiForTest({
    getTranslationState: async () => {
      getCount += 1
      return { available: serverAvailable, max_chars: 9000 }
    },
  })

  const session = reactive({
    authMode: 'demo',
    actingUserId: 'user-1',
    backendOffline: false,
    sessionRevision: 1,
    lang: 'en' as const,
  })

  startTranslationState(session)
  await flushMicrotasks()
  assert.equal(getCount, 1)
  assert.equal(translationAvailable.value, true)
  assert.equal(translationMaxChars.value, 9000)

  // Refresh after chairman toggles setting off
  serverAvailable = false
  await refreshTranslationState()
  assert.equal(getCount, 2)
  assert.equal(translationAvailable.value, false)

  // Session switch re-fetches
  serverAvailable = true
  session.sessionRevision = 2
  await flushMicrotasks()
  assert.equal(getCount, 3)
  assert.equal(translationAvailable.value, true)

  // Auth none -> fail-closed
  session.authMode = 'none'
  await flushMicrotasks()
  assert.equal(translationAvailable.value, false)

  stopTranslationState()
  resetTranslationStateForTest()
})

test('useEntityTranslation caches in memory, drops on edited_at/lang change, aborts in-flight, and handles all error codes', async () => {
  setActivePinia(createPinia())
  const session = useSessionStore()
  session.lang = 'ru'
  resetTranslationStateForTest({ available: true, max_chars: 12000 })

  let postCalls = 0
  let nextResponse: (() => Promise<TranslationView>) | null = null
  const abortedSignals: boolean[] = []

  setTranslationApiForTest({
    translateEntity: async (payload, options) => {
      postCalls += 1
      if (options?.signal) {
        options.signal.addEventListener('abort', () => abortedSignals.push(true))
      }
      if (nextResponse) {
        return nextResponse()
      }
      return {
        entity_type: payload.entity_type,
        entity_id: payload.entity_id,
        target_locale: payload.target_locale,
        source_locale: 'en',
        same_language: false,
        content_version: 'abc123',
        fields: {
          title: `[${payload.target_locale}] Water shutoff`,
          body: `[${payload.target_locale}] Tomorrow at 10:00`,
          description: null,
          questions: null,
        },
      }
    },
  })

  const entityId = ref('post-1')
  const editedAt = ref<string | null>(null)
  const isMine = ref(false)
  const disabled = ref(false)

  const scope = effectScope()
  const ctrl = scope.run(() =>
    useEntityTranslation({
      entityType: 'POST',
      entityId: () => entityId.value,
      editedAt: () => editedAt.value,
      isMine: () => isMine.value,
      disabled: () => disabled.value,
    }),
  )!

  // Never allow translating own content
  isMine.value = true
  assert.equal(ctrl.canTranslate.value, false)
  isMine.value = false
  assert.equal(ctrl.canTranslate.value, true)

  // 1. First translate hits API and shows translated text
  await ctrl.translate()
  assert.equal(postCalls, 1)
  assert.equal(ctrl.showingTranslated.value, true)
  assert.equal(ctrl.translatedFields.value?.title, '[ru] Water shutoff')

  // 2. Show original and translate again -> served from memory cache (zero extra network calls)
  ctrl.showOriginal()
  assert.equal(ctrl.showingTranslated.value, false)
  assert.equal(ctrl.translatedFields.value, null)
  await ctrl.translate()
  assert.equal(postCalls, 1)
  assert.equal(ctrl.showingTranslated.value, true)

  // 3. Editing the post drops active translation and evicts cache
  editedAt.value = '2026-11-30T12:00:00Z'
  await flushMicrotasks()
  assert.equal(ctrl.showingTranslated.value, false)
  await ctrl.translate()
  assert.equal(postCalls, 2)

  // 4. Changing UI language drops active translation
  session.lang = 'et'
  await flushMicrotasks()
  assert.equal(ctrl.showingTranslated.value, false)

  // 5. same_language: true keeps original and sets sameLanguage note
  nextResponse = async () => ({
    entity_type: 'POST',
    entity_id: 'post-1',
    target_locale: 'et',
    source_locale: 'et',
    same_language: true,
    content_version: 'abc123',
    fields: {
      title: 'Veekatkestus',
      body: 'Homme kell 10',
      description: null,
      questions: null,
    },
  })
  await ctrl.translate()
  assert.equal(ctrl.sameLanguage.value, true)
  assert.equal(ctrl.showingTranslated.value, false)
  assert.equal(ctrl.translatedFields.value, null)

  // 6. Error codes: 404, 422 TEXT_TOO_LONG, 429 RATE_LIMITED (by reason), 503 AI_UNAVAILABLE
  entityId.value = 'post-err'
  await flushMicrotasks()

  nextResponse = async () => {
    throw Object.assign(new Error('not found'), { status: 404, errorCode: 'SOURCE_NOT_FOUND' })
  }
  await ctrl.translate()
  assert.equal(ctrl.errorCode.value, 'SOURCE_NOT_FOUND')
  assert.ok(ctrl.errorMessage.value.length > 0)

  nextResponse = async () => {
    throw Object.assign(new Error('too long'), { status: 422, errorCode: 'TEXT_TOO_LONG' })
  }
  await ctrl.translate()
  assert.equal(ctrl.errorCode.value, 'TEXT_TOO_LONG')
  assert.ok(ctrl.errorMessage.value.length > 0)

  nextResponse = async () => {
    throw Object.assign(new Error('rate limited'), {
      status: 429,
      errorCode: 'RATE_LIMITED',
      payload: { reason: 'USER_HOURLY', retry_after_seconds: 42 },
    })
  }
  await ctrl.translate()
  assert.equal(ctrl.errorCode.value, 'RATE_LIMITED')
  assert.ok(ctrl.errorMessage.value.includes('42'))

  nextResponse = async () => {
    throw Object.assign(new Error('unavailable'), { status: 503, errorCode: 'AI_UNAVAILABLE' })
  }
  await ctrl.translate()
  assert.equal(ctrl.errorCode.value, 'AI_UNAVAILABLE')
  assert.equal(ctrl.canRetry.value, true)

  // 7. 422 NOTHING_TO_TRANSLATE hides button for that item only
  nextResponse = async () => {
    throw Object.assign(new Error('nothing'), { status: 422, errorCode: 'NOTHING_TO_TRANSLATE' })
  }
  await ctrl.translate()
  assert.equal(ctrl.canTranslate.value, false)
  assert.equal(translationAvailable.value, true)

  // 8. 403 TRANSLATION_DISABLED hides all translation buttons globally
  entityId.value = 'post-2'
  await flushMicrotasks()
  assert.equal(ctrl.canTranslate.value, true)
  nextResponse = async () => {
    throw Object.assign(new Error('disabled'), { status: 403, errorCode: 'TRANSLATION_DISABLED' })
  }
  await ctrl.translate()
  assert.equal(translationAvailable.value, false)
  assert.equal(ctrl.canTranslate.value, false)

  // 9. In-flight request is aborted on language change
  resetTranslationStateForTest({ available: true, max_chars: 12000 })
  setTranslationApiForTest({
    translateEntity: async (_payload, options) =>
      new Promise<TranslationView>((_resolve, reject) => {
        options?.signal?.addEventListener('abort', () => {
          abortedSignals.push(true)
          reject(Object.assign(new Error('aborted'), { name: 'AbortError' }))
        })
      }),
  })
  const pending = ctrl.translate()
  session.lang = 'en'
  await flushMicrotasks()
  await pending
  assert.ok(abortedSignals.length > 0, 'Expected AbortController to abort in-flight request')

  scope.stop()
  resetTranslationStateForTest()
})

test('offline demo supports GET/POST /translations for POST, COMMENT, ISSUE, and POLL with RBAC and errors', async () => {
  enableOfflineDemo()
  const chairmanId = '018f0000-0000-7000-8000-000000000101'
  const apt14OwnerId = '018f0000-0000-7000-8000-000000000102'

  try {
    // 1. Off by default -> GET available: false, POST -> 403 TRANSLATION_DISABLED
    const initialState = await resolveOfflineDemoRequest('/translations', {
      actingUserId: apt14OwnerId,
    })
    assert.equal(initialState.available, false)
    assert.equal(initialState.max_chars, 12000)

    await assert.rejects(
      () =>
        resolveOfflineDemoRequest('/translations', {
          method: 'POST',
          actingUserId: apt14OwnerId,
          body: { entity_type: 'POST', entity_id: 'any', target_locale: 'ru' },
        }),
      (err: any) => err?.status === 403 && err?.errorCode === 'TRANSLATION_DISABLED',
    )

    // 2. Chairman enables translation.enabled
    await resolveOfflineDemoRequest('/settings', {
      method: 'PUT',
      actingUserId: chairmanId,
      body: { values: { 'translation.enabled': true } },
    })

    const enabledState = await resolveOfflineDemoRequest('/translations', {
      actingUserId: apt14OwnerId,
    })
    assert.equal(enabledState.available, true)

    // 3. Translate a post authored by someone else into ru
    const postsRes = await resolveOfflineDemoRequest('/communication/posts?limit=50', {
      actingUserId: apt14OwnerId,
    })
    const postItems = Array.isArray(postsRes) ? postsRes : postsRes.items || postsRes.posts || []
    const otherPost = postItems.find((p: any) => !p.is_mine && !p.hidden_at)
    assert.ok(otherPost, 'Expected at least one post not authored by Apt 14 owner')

    const translatedPost = await resolveOfflineDemoRequest('/translations', {
      method: 'POST',
      actingUserId: apt14OwnerId,
      body: { entity_type: 'POST', entity_id: otherPost.id, target_locale: 'ru' },
    })
    assert.equal(translatedPost.entity_type, 'POST')
    assert.equal(translatedPost.same_language, false)
    assert.ok(translatedPost.fields.title.startsWith('[ru] '))
    assert.ok(translatedPost.fields.body.startsWith('[ru] '))
    assert.equal(translatedPost.fields.description, null)
    assert.equal(translatedPost.fields.questions, null)

    // 4. Same language (English text -> en) returns same_language: true with original text
    const sameLangPost = await resolveOfflineDemoRequest('/translations', {
      method: 'POST',
      actingUserId: apt14OwnerId,
      body: { entity_type: 'POST', entity_id: otherPost.id, target_locale: 'en' },
    })
    assert.equal(sameLangPost.same_language, true)
    assert.equal(sameLangPost.fields.title, otherPost.title)

    // 5. Own post -> 403 OWN_CONTENT
    const ownPost = postItems.find((p: any) => p.is_mine)
    if (ownPost) {
      await assert.rejects(
        () =>
          resolveOfflineDemoRequest('/translations', {
            method: 'POST',
            actingUserId: apt14OwnerId,
            body: { entity_type: 'POST', entity_id: ownPost.id, target_locale: 'ru' },
          }),
        (err: any) => err?.status === 403 && err?.errorCode === 'OWN_CONTENT',
      )
    }

    // 5b. Board-only BOARD_TOPIC is invisible to Apt 14 owner -> 404 SOURCE_NOT_FOUND
    const boardPostsRes = await resolveOfflineDemoRequest('/communication/posts?post_type=BOARD_TOPIC', {
      actingUserId: chairmanId,
    })
    const boardTopic = (
      Array.isArray(boardPostsRes) ? boardPostsRes : boardPostsRes.items || boardPostsRes.posts || []
    )[0]
    if (boardTopic) {
      await assert.rejects(
        () =>
          resolveOfflineDemoRequest('/translations', {
            method: 'POST',
            actingUserId: apt14OwnerId,
            body: { entity_type: 'POST', entity_id: boardTopic.id, target_locale: 'ru' },
          }),
        (err: any) => err?.status === 404 && err?.errorCode === 'SOURCE_NOT_FOUND',
      )
    }

    // 6. Issue translation (#071) & OWN_CONTENT check
    const issuesRes = await resolveOfflineDemoRequest('/issues?include_old=true', {
      actingUserId: chairmanId,
    })
    const issueItems = Array.isArray(issuesRes) ? issuesRes : issuesRes.issues || issuesRes.items || []
    const otherIssue = issueItems.find((i: any) => !i.i_reported)
    assert.ok(otherIssue, 'Expected at least one issue not reported by chairman')
    const translatedIssue = await resolveOfflineDemoRequest('/translations', {
      method: 'POST',
      actingUserId: chairmanId,
      body: { entity_type: 'ISSUE', entity_id: otherIssue.id, target_locale: 'et' },
    })
    assert.equal(translatedIssue.entity_type, 'ISSUE')
    assert.ok(translatedIssue.fields.title.startsWith('[et] '))
    assert.ok(translatedIssue.fields.description.startsWith('[et] '))
    assert.equal(translatedIssue.fields.body, null)

    // Own issue -> 403 OWN_CONTENT
    const ownIssue = issueItems.find((i: any) => i.i_reported)
    if (ownIssue) {
      await assert.rejects(
        () =>
          resolveOfflineDemoRequest('/translations', {
            method: 'POST',
            actingUserId: chairmanId,
            body: { entity_type: 'ISSUE', entity_id: ownIssue.id, target_locale: 'et' },
          }),
        (err: any) => err?.status === 403 && err?.errorCode === 'OWN_CONTENT',
      )
    }

    // 7. Poll translation (#071) preserves question_id and option_id
    const pollsRes = await resolveOfflineDemoRequest('/governance/polls', {
      actingUserId: apt14OwnerId,
    })
    const pollItems = Array.isArray(pollsRes) ? pollsRes : pollsRes.polls || pollsRes.items || []
    const openPoll = pollItems[0]
    assert.ok(openPoll, 'Expected at least one poll')
    const pollDetail = await resolveOfflineDemoRequest(`/governance/polls/${openPoll.id}`, {
      actingUserId: apt14OwnerId,
    })
    const translatedPoll = await resolveOfflineDemoRequest('/translations', {
      method: 'POST',
      actingUserId: apt14OwnerId,
      body: { entity_type: 'POLL', entity_id: openPoll.id, target_locale: 'ru' },
    })
    assert.equal(translatedPoll.entity_type, 'POLL')
    assert.ok(translatedPoll.fields.title.startsWith('[ru] '))
    assert.equal(translatedPoll.fields.questions.length, pollDetail.questions.length)
    assert.equal(
      translatedPoll.fields.questions[0].question_id,
      pollDetail.questions[0].id,
    )
    if (pollDetail.questions[0].options.length > 0) {
      assert.equal(
        translatedPoll.fields.questions[0].options[0].option_id,
        pollDetail.questions[0].options[0].id,
      )
    }

    // 8. Pure evaluator checks 422 TEXT_TOO_LONG
    const longOutcome = evaluateMockTranslationRequest({
      enabled: true,
      maxChars: 10,
      payload: { entity_type: 'COMMENT', entity_id: 'c-1', target_locale: 'ru' },
      callerUserId: 'u-1',
      findPost: () => null,
      findComment: () => ({
        id: 'c-1',
        body: 'This comment is definitely longer than ten chars',
        author_user_id: 'u-2',
      }),
      findIssue: () => null,
      findPoll: () => null,
    })
    assert.equal(longOutcome.ok, false)
    if (!longOutcome.ok) {
      assert.equal(longOutcome.status, 422)
      assert.equal(longOutcome.errorCode, 'TEXT_TOO_LONG')
    }
  } finally {
    disableOfflineDemo()
  }
})

test('CTO audit regressions: P1-1 session switch/disabled reset, P1-2 poll draft revision, P2-1 fail-closed switch, OWN_CONTENT, and all 3 RATE_LIMITED reasons', async () => {
  setActivePinia(createPinia())
  const session = useSessionStore()
  session.lang = 'ru'
  resetTranslationStateForTest()

  // P2-1: startTranslationState drops available to false immediately on session switch while GET is pending
  let resolveSecondGet!: (v: { available: boolean; max_chars: number }) => void
  let getCall = 0
  setTranslationApiForTest({
    getTranslationState: () => {
      getCall += 1
      if (getCall === 1) return Promise.resolve({ available: true, max_chars: 12000 })
      return new Promise((resolve) => {
        resolveSecondGet = resolve
      })
    },
  })
  const fakeSession = reactive({
    authMode: 'demo',
    actingUserId: 'u-1',
    backendOffline: false,
    sessionRevision: 1,
    lang: 'ru' as const,
  })
  startTranslationState(fakeSession)
  await flushMicrotasks()
  assert.equal(translationAvailable.value, true)

  fakeSession.sessionRevision = 2
  await flushMicrotasks()
  assert.equal(translationAvailable.value, false, 'Must fail closed while re-fetching on session switch')
  resolveSecondGet({ available: true, max_chars: 12000 })
  await flushMicrotasks()
  assert.equal(translationAvailable.value, true)
  stopTranslationState()

  // P1-1: disabled/isMine flipping to true reverts showingTranslated to original
  resetTranslationStateForTest({ available: true, max_chars: 12000 })
  let nextErr: any = null
  setTranslationApiForTest({
    translateEntity: async (payload) => {
      if (nextErr) throw nextErr
      return {
        entity_type: payload.entity_type,
        entity_id: payload.entity_id,
        target_locale: payload.target_locale,
        source_locale: 'en',
        same_language: false,
        content_version: 'v1',
        fields: { title: '[ru] T', body: '[ru] B', description: null, questions: null },
      }
    },
  })

  const disabled = ref(false)
  const pollObj = ref({
    id: 'poll-1',
    title: 'Draft title',
    description: '',
    questions: [{ id: 'q1', text: 'Q1', options: [{ id: 'o1', value: 'Yes' }] }],
  })
  const scope = effectScope()
  const ctrl = scope.run(() =>
    useEntityTranslation({
      entityType: 'POLL',
      entityId: () => pollObj.value.id,
      editedAt: () => buildPollContentRevision(pollObj.value),
      disabled: () => disabled.value,
    }),
  )!

  await ctrl.translate()
  assert.equal(ctrl.showingTranslated.value, true)

  // Hiding/blocking the item immediately reverts translated state
  disabled.value = true
  await flushMicrotasks()
  assert.equal(ctrl.showingTranslated.value, false)
  assert.equal(ctrl.translatedFields.value, null)
  disabled.value = false
  await flushMicrotasks()

  // P1-2: Editing a draft poll changes buildPollContentRevision and invalidates translation
  await ctrl.translate()
  assert.equal(ctrl.showingTranslated.value, true)
  const revBefore = buildPollContentRevision(pollObj.value)
  pollObj.value = {
    ...pollObj.value,
    title: 'Draft title edited',
  }
  assert.notEqual(buildPollContentRevision(pollObj.value), revBefore)
  await flushMicrotasks()
  assert.equal(ctrl.showingTranslated.value, false)

  // All 3 RATE_LIMITED reasons produce localized messages
  for (const reason of ['USER_HOURLY', 'USER_DAILY', 'INSTALLATION_MONTHLY'] as const) {
    nextErr = Object.assign(new Error('rl'), {
      status: 429,
      errorCode: 'RATE_LIMITED',
      payload: { reason, retry_after_seconds: 30 },
    })
    await ctrl.translate()
    assert.equal(ctrl.errorCode.value, 'RATE_LIMITED')
    assert.ok(ctrl.errorMessage.value.length > 0)
  }

  // 403 OWN_CONTENT hides button for current user, then session switch resets hiddenForItem
  nextErr = Object.assign(new Error('own'), { status: 403, errorCode: 'OWN_CONTENT' })
  await ctrl.translate()
  assert.equal(ctrl.canTranslate.value, false)

  session.sessionRevision += 1
  await flushMicrotasks()
  assert.equal(ctrl.canTranslate.value, true, 'hiddenForItem must reset on session switch')

  scope.stop()
  resetTranslationStateForTest()
})

test('server apiMiddleware handles GET/POST /api/v1/translations (POST, ISSUE, POLL, 403, 404, same_language)', async () => {
  resetApiMiddlewareStateForTest()
  const middleware = createApiMiddleware()
  const chairmanId = '018f0000-0000-7000-8000-000000000101'
  const apt14OwnerId = '018f0000-0000-7000-8000-000000000102'

  async function callApi(
    method: string,
    url: string,
    userId: string,
    bodyObj?: unknown,
  ): Promise<{ status: number; json: any }> {
    const req = new EventEmitter() as any
    req.method = method
    req.url = url
    req.headers = { 'x-demo-user-id': userId, 'content-type': 'application/json' }
    let raw = ''
    let resolveDone!: () => void
    const done = new Promise<void>((r) => {
      resolveDone = r
    })
    const res: any = {
      statusCode: 200,
      setHeader() {},
      end(chunk?: string) {
        if (chunk) raw += chunk
        resolveDone()
      },
    }
    const p = middleware(req, res, () => resolveDone())
    if (bodyObj !== undefined) {
      req.emit('data', Buffer.from(JSON.stringify(bodyObj)))
    }
    req.emit('end')
    await Promise.all([p, done])
    return { status: res.statusCode, json: raw ? JSON.parse(raw) : null }
  }

  // 1. Default off
  const s0 = await callApi('GET', '/api/v1/translations', apt14OwnerId)
  assert.equal(s0.status, 200)
  assert.equal(s0.json.available, false)

  const disabledPost = await callApi('POST', '/api/v1/translations', apt14OwnerId, {
    entity_type: 'POST',
    entity_id: '00000000-0000-0000-0000-000000000000',
    target_locale: 'ru',
  })
  assert.equal(disabledPost.status, 403)
  assert.equal(disabledPost.json.error_code, 'TRANSLATION_DISABLED')

  // 2. Chairman enables translation.enabled
  const putRes = await callApi('PUT', '/api/v1/settings', chairmanId, {
    values: { 'translation.enabled': true },
  })
  assert.equal(putRes.status, 200)

  const s1 = await callApi('GET', '/api/v1/translations', apt14OwnerId)
  assert.equal(s1.json.available, true)

  // 3. Translate non-own post + same_language check
  const postsRes = await callApi('GET', '/api/v1/communication/posts?limit=50', apt14OwnerId)
  const otherPost = postsRes.json.find((p: any) => !p.is_mine && !p.hidden_at)
  assert.ok(otherPost)

  const trPost = await callApi('POST', '/api/v1/translations', apt14OwnerId, {
    entity_type: 'POST',
    entity_id: otherPost.id,
    target_locale: 'ru',
  })
  assert.equal(trPost.status, 200)
  assert.equal(trPost.json.same_language, false)
  assert.ok(trPost.json.fields.title.startsWith('[ru] '))

  const samePost = await callApi('POST', '/api/v1/translations', apt14OwnerId, {
    entity_type: 'POST',
    entity_id: otherPost.id,
    target_locale: 'en',
  })
  assert.equal(samePost.status, 200)
  assert.equal(samePost.json.same_language, true)

  // 4. Unknown entity -> 404 SOURCE_NOT_FOUND
  const missing = await callApi('POST', '/api/v1/translations', apt14OwnerId, {
    entity_type: 'POST',
    entity_id: '00000000-0000-0000-0000-000000000999',
    target_locale: 'ru',
  })
  assert.equal(missing.status, 404)
  assert.equal(missing.json.error_code, 'SOURCE_NOT_FOUND')

  // 5. Poll translation preserves question_id & option_id
  const pollsRes = await callApi('GET', '/api/v1/governance/polls', apt14OwnerId)
  const poll = pollsRes.json[0]
  assert.ok(poll)
  const trPoll = await callApi('POST', '/api/v1/translations', apt14OwnerId, {
    entity_type: 'POLL',
    entity_id: poll.id,
    target_locale: 'et',
  })
  assert.equal(trPoll.status, 200)
  assert.ok(trPoll.json.fields.title.startsWith('[et] '))
  assert.ok(Array.isArray(trPoll.json.fields.questions) && trPoll.json.fields.questions.length > 0)
  assert.ok(trPoll.json.fields.questions[0].question_id)

  resetApiMiddlewareStateForTest()
})

