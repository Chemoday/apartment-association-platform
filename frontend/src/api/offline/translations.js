import {
  UNHANDLED,
  OFFLINE_MEMBERSHIPS_BY_USER,
  OFFLINE_POLLS,
  OFFLINE_POSTS,
  makeOfflineError,
  offlineStore,
} from './state.js'
import { canViewerSeePost } from '../../utils/communication.js'
import { isMockPollVisibleToUser } from '../../mocks/domains/governance.js'
import {
  canUserAccessIssues,
  isIssueVisibleToUser,
  readSettingFromStore,
} from '../../utils/issues.js'
import {
  DEFAULT_TRANSLATION_MAX_CHARS,
  evaluateMockTranslationRequest,
} from '../../utils/translations.js'

export async function handleOfflineTranslations(ctx) {
  const { pathname, method, body, user } = ctx

  if (pathname === '/translations' && method === 'GET') {
    const available = Boolean(
      readSettingFromStore(offlineStore.offlineSettings, 'translation.enabled', false),
    )
    return {
      available,
      max_chars: DEFAULT_TRANSLATION_MAX_CHARS,
    }
  }

  if (pathname === '/translations' && method === 'POST') {
    const enabled = Boolean(
      readSettingFromStore(offlineStore.offlineSettings, 'translation.enabled', false),
    )
    let reqBody = body || {}
    if (typeof body === 'string') {
      try {
        reqBody = JSON.parse(body || '{}')
      } catch {
        reqBody = {}
      }
    }
    const userMems = OFFLINE_MEMBERSHIPS_BY_USER[user.user_id] || []
    const viewerCtx = {
      viewerUserId: user.user_id,
      viewerRole: user.building_role,
      memberships: userMems,
    }

    const outcome = evaluateMockTranslationRequest({
      enabled,
      maxChars: DEFAULT_TRANSLATION_MAX_CHARS,
      payload: reqBody,
      callerUserId: user.user_id,
      findPost: (id) => {
        const post = OFFLINE_POSTS.find((p) => p.id === id)
        if (!post || !canViewerSeePost(post, viewerCtx)) return null
        return post
      },
      findComment: (id) => {
        for (const post of OFFLINE_POSTS) {
          if (!canViewerSeePost(post, viewerCtx)) continue
          const comment = (post.comments || []).find((c) => c.id === id)
          if (comment) return comment
        }
        return null
      },
      findIssue: (id) => {
        if (!canUserAccessIssues(user, userMems)) return null
        const issue = offlineStore.offlineIssues.find((item) => item.id === id)
        if (!issue || !isIssueVisibleToUser(issue, user, Date.now(), { byLink: true })) {
          return null
        }
        return issue
      },
      findPoll: (id) => {
        const poll = OFFLINE_POLLS.find((p) => p.id === id)
        if (!poll || !isMockPollVisibleToUser(poll, user, OFFLINE_MEMBERSHIPS_BY_USER)) {
          return null
        }
        return poll
      },
    })

    if (!outcome.ok) {
      throw makeOfflineError(
        outcome.status,
        outcome.errorCode,
        outcome.message,
        outcome.extra || {},
      )
    }

    return outcome.view
  }

  return UNHANDLED
}
