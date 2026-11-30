import type { SeedUser } from '../state.js';
import { type RouteContext, sendJson, sendError, readBody } from '../http.js';
import {
  isPollVisibleToUser,
  membershipsByUser,
  pollsStore,
  postsStore,
  serverStore,
} from '../state.js';
import { canViewerSeePost } from '../../utils/communication.js';
import {
  canUserAccessIssues,
  isIssueVisibleToUser,
  readSettingFromStore,
} from '../../utils/issues.js';
import {
  DEFAULT_TRANSLATION_MAX_CHARS,
  evaluateMockTranslationRequest,
} from '../../utils/translations.js';

export async function handleTranslationRoutes(ctx: RouteContext<SeedUser>): Promise<boolean> {
  const { req, res, pathname, method, user } = ctx;

  if (pathname === '/api/v1/translations' && method === 'GET') {
    const available = Boolean(
      readSettingFromStore(serverStore.associationSettingsStore, 'translation.enabled', false)
    );
    return sendJson(res, 200, {
      available,
      max_chars: DEFAULT_TRANSLATION_MAX_CHARS,
    });
  }

  if (pathname === '/api/v1/translations' && method === 'POST') {
    const enabled = Boolean(
      readSettingFromStore(serverStore.associationSettingsStore, 'translation.enabled', false)
    );
    const body = await readBody(req);
    const userMems = membershipsByUser[user.user_id] || [];
    const viewerCtx = {
      viewerUserId: user.user_id,
      viewerRole: user.building_role,
      memberships: userMems,
    };

    const outcome = evaluateMockTranslationRequest({
      enabled,
      maxChars: DEFAULT_TRANSLATION_MAX_CHARS,
      payload: body,
      callerUserId: user.user_id,
      findPost: (id) => {
        const post = postsStore.find((p) => p.id === id);
        if (!post || !canViewerSeePost(post, viewerCtx)) return null;
        return post;
      },
      findComment: (id) => {
        for (const post of postsStore) {
          if (!canViewerSeePost(post, viewerCtx)) continue;
          const comment = (post.comments || []).find((c) => c.id === id);
          if (comment) return comment;
        }
        return null;
      },
      findIssue: (id) => {
        if (!canUserAccessIssues(user, userMems)) return null;
        const issue = serverStore.issuesStore.find((item) => item.id === id);
        if (!issue || !isIssueVisibleToUser(issue, user, Date.now(), { byLink: true })) {
          return null;
        }
        return issue;
      },
      findPoll: (id) => {
        const poll = pollsStore.find((p) => p.id === id);
        if (!poll || !isPollVisibleToUser(poll, user)) return null;
        return poll;
      },
    });

    if (!outcome.ok) {
      return sendError(
        res,
        outcome.status,
        outcome.errorCode,
        outcome.message,
        outcome.extra || {}
      );
    }

    return sendJson(res, 200, outcome.view);
  }

  return false;
}
