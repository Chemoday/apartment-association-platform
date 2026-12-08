import { ref } from 'vue'
import type { RouteMeta } from 'vue-router'

const ROUTE_NAME_TITLE_KEYS: Record<string, string> = {
  dashboard: 'nav.dashboard',
  building: 'nav.building',
  readings: 'nav.readings',
  forum: 'nav.forum',
  'forum-detail': 'nav.forum',
  messages: 'nav.messages',
  'message-thread': 'nav.messages',
  chat: 'nav.chat',
  polls: 'nav.polls',
  'poll-new': 'nav.polls',
  'poll-edit': 'nav.polls',
  'poll-detail': 'nav.polls',
  'poll-results': 'nav.polls',
  issues: 'nav.issues',
  'issue-detail': 'nav.issues',
  documents: 'nav.documents',
  accounting: 'nav.accounting',
  apartments: 'nav.apartments',
  'apartment-card': 'nav.apartments',
  'board-room': 'nav.boardRoom',
  'board-room-detail': 'nav.boardRoom',
  people: 'nav.people',
  maintenance: 'nav.maintenance',
  'maintenance-new': 'nav.maintenance',
  'maintenance-edit': 'nav.maintenance',
  'maintenance-log': 'nav.maintenanceLog',
  'maintenance-detail': 'nav.maintenance',
  'settings-association': 'nav.associationSettings',
  setup: 'pageTitles.setup',
  welcome: 'pageTitles.welcome',
  login: 'pageTitles.login',
  'login-link': 'pageTitles.loginLink',
  unsubscribe: 'pageTitles.unsubscribe',
  notifications: 'pageTitles.notifications',
  'settings-profile': 'pageTitles.profile',
  'settings-notifications': 'pageTitles.notificationSettings',
  'settings-security': 'pageTitles.security',
  'theme-lab': 'pageTitles.themeLab',
  forbidden: 'pageTitles.forbidden',
  'not-found': 'pageTitles.notFound',
}

/** Reactive polite live-region announcement updated on every SPA route transition. */
export const routeAnnouncement = ref<string>('')

export interface RouteTitleTarget {
  name?: string | symbol | null
  meta?: Partial<RouteMeta> | null
}

const DEFAULT_PLATFORM_NAME = 'Apartment Association Platform'

/**
 * Resolve localized page title and full document.title (`<Page Title> — <Building Name>`).
 * Uses a neutral platform name before sign-in (when `buildingName` is empty) and avoids
 * flashing "Dashboard" while the initial route is still resolving.
 */
export function resolveRoutePageTitle(
  route?: RouteTitleTarget | null,
  t?: ((key: string, params?: Record<string, unknown>) => string) | null,
  buildingName: string = '',
): { pageTitle: string; documentTitle: string } {
  const name = typeof route?.name === 'string' ? route.name : ''
  const titleKey =
    (route?.meta?.titleKey as string | undefined) ||
    (route?.meta?.navKey ? `nav.${String(route.meta.navKey)}` : '') ||
    (name ? ROUTE_NAME_TITLE_KEYS[name] || '' : '')

  const translatedPlatform = typeof t === 'function' ? t('dashboard.portalBadge') : ''
  const platformName =
    translatedPlatform && translatedPlatform !== 'dashboard.portalBadge'
      ? translatedPlatform
      : DEFAULT_PLATFORM_NAME
  const siteName = buildingName.trim() || platformName

  const translated = titleKey && typeof t === 'function' ? t(titleKey) : ''
  const pageTitle = translated && translated !== titleKey ? translated : ''
  const documentTitle =
    pageTitle && siteName && pageTitle !== siteName
      ? `${pageTitle} — ${siteName}`
      : siteName || pageTitle

  return { pageTitle: pageTitle || siteName, documentTitle }
}

/**
 * Apply document.title and update aria-live route announcement.
 */
export function applyRouteA11yMetadata(
  route: RouteTitleTarget,
  session?: {
    t?: (k: string, p?: Record<string, unknown>) => string
    buildingName?: string
  } | null,
  options: { announce?: boolean } = {},
): { pageTitle: string; documentTitle: string } {
  const { announce = false } = options
  const buildingName = route?.meta?.public ? '' : session?.buildingName || ''
  const { pageTitle, documentTitle } = resolveRoutePageTitle(route, session?.t, buildingName)

  if (typeof document !== 'undefined') {
    document.title = documentTitle
  }

  if (announce && typeof session?.t === 'function') {
    routeAnnouncement.value = session.t('a11y.navigatedTo', { page: pageTitle })
  }

  return { pageTitle, documentTitle }
}
