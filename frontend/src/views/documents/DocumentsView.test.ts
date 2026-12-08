import assert from 'node:assert/strict'
import test from 'node:test'
import { defineComponent, h } from 'vue'
import { createPinia } from 'pinia'
import { createMemoryHistory, createRouter } from 'vue-router'
import {
  createClientVueViteServer,
  createFakeDomHarness,
  createWindowSpy,
  DEMO_USER_IDS,
  type VTestNode,
} from '../../test/mountWithApp.js'

const Dummy = { template: '<div />' }

function setInputValue(node: VTestNode, value: string) {
  node.value = value
  if (typeof node.props['onUpdate:modelValue'] === 'function') {
    node.props['onUpdate:modelValue'](value)
  }
  if (typeof node.props.onInput === 'function') {
    node.props.onInput({ target: { value } })
  }
  node.dispatchEvent?.({ type: 'input', target: { value } })
}

test('DocumentsView supports Master-Detail Split, Compact Table expand/download, search/category filters, notices, and 403 fail-closed', async () => {
  const vite = await createClientVueViteServer()
  const {
    createApp,
    bodyNode,
    collectText,
    findAll,
    findByTestId,
    flushUpdates,
  } = createFakeDomHarness()
  const originalFetch = globalThis.fetch
  const originalWindow = (globalThis as any).window
  const originalDocument = (globalThis as any).document
  const originalDocumentCtor = (globalThis as any).Document
  const originalShadowRoot = (globalThis as any).ShadowRoot
  const originalCreateObjectURL = URL.createObjectURL
  const originalRevokeObjectURL = URL.revokeObjectURL
  const { windowObj } = createWindowSpy()
  ;(globalThis as any).window = windowObj
  ;(globalThis as any).Document = class FakeDocument {}
  ;(globalThis as any).ShadowRoot = class FakeShadowRoot {}

  const downloadedFiles: Array<{ href: string; download: string }> = []
  const fakeDownloadDocument = {
    createElement(tag: string) {
      const el: any = {
        tagName: tag.toUpperCase(),
        href: '',
        download: '',
        rel: '',
        style: {},
        parentNode: null,
        click() {
          downloadedFiles.push({ href: el.href, download: el.download })
        },
      }
      return el
    },
    body: {
      appendChild(el: any) {
        el.parentNode = this
        return el
      },
      removeChild(el: any) {
        el.parentNode = null
        return el
      },
    },
  }
  URL.createObjectURL = () => 'blob:mock-pdf-url'
  URL.revokeObjectURL = () => {}

  try {
    const { setDemoUser } = await vite.ssrLoadModule('/src/api/client.js')
    const { useSessionStore } = await vite.ssrLoadModule('/src/stores/session.js')
    const { default: DocumentsView } = await vite.ssrLoadModule(
      '/src/views/documents/DocumentsView.vue',
    )

    const docs = [
      {
        id: 'doc-1',
        title: 'General Meeting Minutes 2026',
        category: 'GENERAL_MEETING_MINUTES',
        audience: 'EVERYONE',
        document_date: '2026-05-20',
        size_bytes: 482133,
        created_at: '2026-11-13T10:00:00Z',
        updated_at: '2026-11-13T10:00:00Z',
        mine: false,
        can_edit: false,
        can_delete: false,
        uploaded_by: null,
      },
      {
        id: 'doc-2',
        title: 'House Rules & Courtyard Parking',
        category: 'HOUSE_RULES',
        audience: 'EVERYONE',
        document_date: '2026-01-15',
        size_bytes: 128400,
        created_at: '2026-10-01T08:30:00Z',
        updated_at: '2026-10-01T08:30:00Z',
        mine: false,
        can_edit: false,
        can_delete: false,
        uploaded_by: null,
      },
    ]

    const notices = [
      {
        id: 'post-1',
        post_type: 'OFFICIAL_NOTICE',
        title: 'Courtyard Winter Snow Clearing Schedule',
        body: 'Please move cars from the south side on Tuesday morning.',
        created_at: '2026-11-20T09:00:00Z',
        edited_at: null,
        author_badge: { label: 'Board', role: 'BOARD' },
        is_mine: false,
        origin: 'MANUAL',
      },
    ]

    const requestedUrls: string[] = []
    let forceForbidden = false

    globalThis.fetch = async (url: string | URL | Request) => {
      const urlStr = String(url)
      requestedUrls.push(urlStr)

      if (urlStr.includes('/api/v1/documents/upload-options')) {
        return new Response(
          JSON.stringify({
            can_upload: false,
            audiences: [],
            categories: ['GENERAL_MEETING_MINUTES', 'HOUSE_RULES', 'OTHER'],
            max_bytes: 20_000_000,
          }),
          { status: 200, headers: { 'content-type': 'application/json' } },
        )
      }

      if (/\/api\/v1\/documents\/([^/]+)\/file$/.test(urlStr)) {
        return new Response('%PDF-1.4 mock', {
          status: 200,
          headers: {
            'content-type': 'application/pdf',
            'content-disposition': 'attachment; filename="Association-Doc.pdf"',
          },
        })
      }

      if (urlStr.includes('/api/v1/documents')) {
        if (forceForbidden) {
          return new Response(JSON.stringify({ error_code: 'FORBIDDEN' }), {
            status: 403,
            headers: { 'content-type': 'application/json' },
          })
        }
        const filtered = urlStr.includes('category=HOUSE_RULES')
          ? docs.filter((d) => d.category === 'HOUSE_RULES')
          : docs
        return new Response(JSON.stringify(filtered), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.includes('/api/v1/communication/posts')) {
        return new Response(JSON.stringify(notices), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      if (urlStr.includes('/api/v1/meters/periods')) {
        return new Response(JSON.stringify({ periods: [] }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        })
      }

      return new Response(JSON.stringify({}), {
        status: 404,
        headers: { 'content-type': 'application/json' },
      })
    }

    setDemoUser(DEMO_USER_IDS.USER)
    const pinia = createPinia()
    const router = createRouter({
      history: createMemoryHistory(),
      routes: [
        { path: '/', name: 'dashboard', component: Dummy },
        { path: '/documents', name: 'documents', component: DocumentsView },
        { path: '/forum/:postId', name: 'forum-detail', component: Dummy },
      ],
    })
    await router.push('/documents')
    await router.isReady()

    const session = useSessionStore(pinia)
    session.me = {
      user_id: DEMO_USER_IDS.USER,
      building_role: 'USER',
      shared_access: true,
      apartments: [],
    } as any

    const app = createApp(defineComponent({ render: () => h(DocumentsView) }))
    app.use(pinia)
    app.use(router)
    app.mount(bodyNode)
    await flushUpdates()
    await flushUpdates()

    // 1. Default Master-Detail Split renders switcher, 2 rows, live inspector, and notices
    assert.ok(findByTestId(bodyNode, 'documents-view-mode-switcher'))
    assert.ok(findByTestId(bodyNode, 'documents-mode-split'))
    const splitRows = findAll(bodyNode, (n) => n.props['data-testid'] === 'documents-split-row')
    assert.equal(splitRows.length, 2)

    const inspector = findByTestId(bodyNode, 'document-inline-inspector')
    assert.ok(inspector)
    assert.match(collectText(inspector), /General Meeting Minutes 2026/)
    assert.match(collectText(bodyNode), /Courtyard Winter Snow Clearing Schedule/)

    // Download PDF from inspector
    const inspectorDownloadBtn = findByTestId(bodyNode, 'inspector-download-btn')
    assert.ok(inspectorDownloadBtn)
    ;(globalThis as any).document = fakeDownloadDocument
    await inspectorDownloadBtn.props.onClick()
    await flushUpdates()
    await flushUpdates()
    ;(globalThis as any).document = originalDocument
    assert.equal(downloadedFiles.length, 1)
    assert.equal(downloadedFiles[0].download, 'Association-Doc.pdf')

    // 2. Switch to Compact Table mode, expand second document, and trigger quick download
    const tableModeBtn = findByTestId(bodyNode, 'documents-mode-table')
    assert.ok(tableModeBtn)
    await tableModeBtn.props.onClick()
    await flushUpdates()

    assert.ok(findByTestId(bodyNode, 'documents-compact-table'))
    const expandBtn = findByTestId(bodyNode, 'table-doc-expand-doc-2')
    assert.ok(expandBtn)
    await expandBtn.props.onClick()
    await flushUpdates()
    const expandedInspector = findByTestId(bodyNode, 'document-inline-inspector')
    assert.ok(expandedInspector)
    assert.match(collectText(expandedInspector), /House Rules & Courtyard Parking/)

    const tableDownloadBtn = findByTestId(bodyNode, 'table-doc-download-doc-1')
    assert.ok(tableDownloadBtn)
    ;(globalThis as any).document = fakeDownloadDocument
    await tableDownloadBtn.props.onClick()
    await flushUpdates()
    await flushUpdates()
    ;(globalThis as any).document = originalDocument
    assert.equal(downloadedFiles.length, 2)

    // 3. Client-side search zero results -> empty state + reset filters
    const searchInput = findByTestId(bodyNode, 'documents-search-input')
    assert.ok(searchInput)
    setInputValue(searchInput, 'no-such-pdf-xyz')
    await flushUpdates()
    assert.ok(findByTestId(bodyNode, 'documents-empty-state'))

    const resetBtn = findByTestId(bodyNode, 'documents-reset-filters-btn')
    assert.ok(resetBtn)
    await resetBtn.props.onClick()
    await flushUpdates()
    assert.equal(findByTestId(bodyNode, 'documents-empty-state'), null)

    // Category select triggers backend query
    const categorySelect = findByTestId(bodyNode, 'documents-category-select')
    assert.ok(categorySelect)
    await categorySelect.props.onChange({ target: { value: 'HOUSE_RULES' } })
    await flushUpdates()
    await flushUpdates()
    assert.ok(requestedUrls.some((u) => u.includes('/api/v1/documents?category=HOUSE_RULES')))

    // 4. 403 FORBIDDEN renders ForbiddenView (fail-closed)
    forceForbidden = true
    session.sessionRevision += 1
    await flushUpdates()
    await flushUpdates()
    assert.equal(findByTestId(bodyNode, 'documents-view-mode-switcher'), null)

    app.unmount()
  } finally {
    globalThis.fetch = originalFetch
    ;(globalThis as any).window = originalWindow
    ;(globalThis as any).document = originalDocument
    ;(globalThis as any).Document = originalDocumentCtor
    ;(globalThis as any).ShadowRoot = originalShadowRoot
    URL.createObjectURL = originalCreateObjectURL
    URL.revokeObjectURL = originalRevokeObjectURL
    await vite.close()
  }
})
