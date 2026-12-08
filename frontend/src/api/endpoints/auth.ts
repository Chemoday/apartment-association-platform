import { apiRequest } from '../client.js'
import type {
  AcceptResponse,
  BuildingRole,
  CorrectionStatus,
  CorrectionView,
  CorrectionsResponse,
  EndReason,
  EndRequestStatus,
  EndRequestView,
  EndRequestsResponse,
  MagicLinkAccepted,
  MembershipLogResponse,
  ObjectMembersResponse,
  OwnEndReason,
  OwnEndResponse,
  PasswordLoginRequest,
  PasswordRemove,
  PasswordStatus,
  PasswordUpdate,
  PeopleResponse,
  RegistrationRequest,
  RestoreResponse,
  RoleUpdate,
  RoleUpdateResponse,
  SessionResponse,
  SessionView,
  SignInResponse,
  UndoResponse,
} from '../schema.js'

/**
 * Request a magic sign-in link via e-mail (always 202).
 */
export function requestMagicLink(email: string): Promise<MagicLinkAccepted> {
  return apiRequest<MagicLinkAccepted>('/auth/magic-link', { method: 'POST', body: { email } })
}

/**
 * Redeem a magic link token from the URL fragment.
 */
export function redeemLink(token: string): Promise<SignInResponse> {
  return apiRequest<SignInResponse>('/auth/magic-link/redeem', { method: 'POST', body: { token } })
}

/**
 * End the current session and clear the refresh cookie (204).
 */
export function logout(): Promise<null> {
  return apiRequest<null>('/auth/logout', { method: 'POST' })
}

/**
 * List the caller's active sessions, newest first.
 */
export function listSessions(options: { signal?: AbortSignal } = {}): Promise<SessionView[]> {
  return apiRequest<SessionView[]>(
    '/auth/sessions',
    options.signal ? { signal: options.signal } : {},
  )
}

/**
 * End a specific session by session_id.
 */
export function endSession(sessionId: string): Promise<null> {
  return apiRequest<null>(`/auth/sessions/${encodeURIComponent(sessionId)}`, { method: 'DELETE' })
}

/**
 * End all sessions everywhere for the current user.
 */
export function endAllSessions(): Promise<null> {
  return apiRequest<null>('/auth/sessions', { method: 'DELETE' })
}

export interface BuildRegistrationPayloadInput {
  registrationToken: string
  fullName: string
  phone?: string | null
  locale: RegistrationRequest['locale']
  invitationKind?: string | null
  privacyDisplayMode?: RegistrationRequest['privacy_display_mode'] | null
}

/**
 * Build a contract-compliant RegistrationRequest body (#074).
 * For STAFF invitations `privacy_display_mode` is omitted (never sent as `null`,
 * because OpenAPI defines it as optional non-nullable DisplayMode).
 */
export function buildRegistrationPayload(
  input: BuildRegistrationPayloadInput,
): RegistrationRequest {
  const payload: RegistrationRequest = {
    registration_token: input.registrationToken,
    full_name: input.fullName.trim(),
    phone: input.phone?.trim() || null,
    locale: input.locale,
  }
  if (input.invitationKind !== 'STAFF' && input.privacyDisplayMode) {
    payload.privacy_display_mode = input.privacyDisplayMode
  }
  return payload
}

/**
 * Complete account registration from an invitation link (Section 7, A4).
 */
export function completeRegistration(payload: RegistrationRequest): Promise<SignInResponse> {
  return apiRequest<SignInResponse>('/auth/registration', { method: 'POST', body: payload })
}

/**
 * Accept an invitation for an already-registered user (Section 7, A4).
 */
export function acceptInvitation(token: string): Promise<AcceptResponse> {
  return apiRequest<AcceptResponse>('/auth/invitations/accept', { method: 'POST', body: { token } })
}

/**
 * Sign in with email + password (POST /api/v1/auth/password/login).
 */
export function passwordLogin(
  emailOrPayload: string | PasswordLoginRequest,
  passwordArg?: string,
): Promise<SessionResponse> {
  const email =
    typeof emailOrPayload === 'object' && emailOrPayload !== null
      ? emailOrPayload.email
      : emailOrPayload
  const password =
    typeof emailOrPayload === 'object' && emailOrPayload !== null
      ? emailOrPayload.password
      : passwordArg || ''
  return apiRequest<SessionResponse>('/auth/password/login', {
    method: 'POST',
    body: { email, password },
  })
}

/**
 * Get current user's password status (GET /api/v1/auth/password).
 */
export function getPasswordStatus(options: { signal?: AbortSignal } = {}): Promise<PasswordStatus> {
  return apiRequest<PasswordStatus>(
    '/auth/password',
    options.signal ? { signal: options.signal } : {},
  )
}

/**
 * Set or change the current user's password (PUT /api/v1/auth/password).
 */
export function setPassword(
  newPasswordOrPayload: string | PasswordUpdate,
  currentPasswordArg?: string | null,
): Promise<null> {
  const new_password =
    typeof newPasswordOrPayload === 'object' && newPasswordOrPayload !== null
      ? newPasswordOrPayload.new_password
      : newPasswordOrPayload
  const current_password =
    typeof newPasswordOrPayload === 'object' && newPasswordOrPayload !== null
      ? newPasswordOrPayload.current_password
      : currentPasswordArg
  const body: PasswordUpdate = { new_password }
  if (current_password) {
    body.current_password = current_password
  }
  return apiRequest<null>('/auth/password', {
    method: 'PUT',
    body,
  })
}

/**
 * Remove the current user's password (DELETE /api/v1/auth/password).
 */
export function removePassword(currentPasswordOrPayload?: string | PasswordRemove | null): Promise<null> {
  const current_password =
    typeof currentPasswordOrPayload === 'object' && currentPasswordOrPayload !== null
      ? currentPasswordOrPayload.current_password
      : currentPasswordOrPayload
  const options: { method: string; body?: PasswordRemove } = { method: 'DELETE' }
  if (current_password) {
    options.body = { current_password }
  }
  return apiRequest<null>('/auth/password', options)
}

/**
 * List all building people for Chairman administration (A4).
 */
export function listPeople(): Promise<PeopleResponse> {
  return apiRequest<PeopleResponse>('/auth/users')
}

/**
 * Change a person's building role (A4).
 */
export function setRole(
  userId: string,
  roleOrPayload: BuildingRole | RoleUpdate,
): Promise<RoleUpdateResponse> {
  const building_role =
    typeof roleOrPayload === 'object' && roleOrPayload !== null
      ? roleOrPayload.building_role
      : roleOrPayload
  return apiRequest<RoleUpdateResponse>(`/auth/users/${encodeURIComponent(userId)}/role`, {
    method: 'PUT',
    body: { building_role },
  })
}

/**
 * End an apartment membership for a user (A4).
 */
export function endMembership(userId: string, membershipId: string): Promise<null> {
  return apiRequest<null>(
    `/auth/users/${encodeURIComponent(userId)}/memberships/${encodeURIComponent(membershipId)}`,
    {
      method: 'DELETE',
    },
  )
}

/**
 * Close a user's account immediately (A4).
 */
export function closeAccount(userId: string): Promise<null> {
  return apiRequest<null>(`/auth/users/${encodeURIComponent(userId)}`, {
    method: 'DELETE',
  })
}

/**
 * List active memberships of an object for proposing ending owner access (E16).
 */
export function listApartmentMemberships(
  apartmentId: string,
  options?: { signal?: AbortSignal },
): Promise<ObjectMembersResponse> {
  return apiRequest<ObjectMembersResponse>(
    `/auth/apartments/${encodeURIComponent(apartmentId)}/memberships`,
    { signal: options?.signal },
  )
}

/**
 * Propose ending an owner's membership (E16 four eyes).
 */
export function proposeEndRequest(
  membershipId: string,
  reasonCode: EndReason,
): Promise<EndRequestView> {
  return apiRequest<EndRequestView>(
    `/auth/memberships/${encodeURIComponent(membershipId)}/end-requests`,
    {
      method: 'POST',
      body: { reason_code: reasonCode },
    },
  )
}

/**
 * List board end-access requests (E16).
 */
export function listEndRequests(params?: {
  status?: EndRequestStatus
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<EndRequestsResponse> {
  const qs = new URLSearchParams()
  if (params?.status) qs.set('status', params.status)
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit))
  if (typeof params?.offset === 'number') qs.set('offset', String(params.offset))
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  return apiRequest<EndRequestsResponse>(`/auth/end-requests${suffix}`, {
    signal: params?.signal,
  })
}

/**
 * Confirm a pending end-access request (E16).
 */
export function confirmEndRequest(requestId: string): Promise<EndRequestView> {
  return apiRequest<EndRequestView>(
    `/auth/end-requests/${encodeURIComponent(requestId)}/confirm`,
    { method: 'POST' },
  )
}

/**
 * Reject a pending end-access request (E16).
 */
export function rejectEndRequest(requestId: string): Promise<EndRequestView> {
  return apiRequest<EndRequestView>(
    `/auth/end-requests/${encodeURIComponent(requestId)}/reject`,
    { method: 'POST' },
  )
}

/**
 * Cancel a pending end-access request (proposer only, E16).
 */
export function cancelEndRequest(requestId: string): Promise<EndRequestView> {
  return apiRequest<EndRequestView>(
    `/auth/end-requests/${encodeURIComponent(requestId)}/cancel`,
    { method: 'POST' },
  )
}

/**
 * List append-only membership log entries (board/chairman, E16 #078).
 */
export function listMembershipLog(params?: {
  apartment_id?: string
  limit?: number
  offset?: number
  signal?: AbortSignal
}): Promise<MembershipLogResponse> {
  const qs = new URLSearchParams()
  if (params?.apartment_id) qs.set('apartment_id', params.apartment_id)
  if (typeof params?.limit === 'number') qs.set('limit', String(params.limit))
  if (typeof params?.offset === 'number') qs.set('offset', String(params.offset))
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  return apiRequest<MembershipLogResponse>(`/auth/membership-log${suffix}`, {
    signal: params?.signal,
  })
}

/**
 * Restore a membership ended by someone else within 14 days (E16 #078).
 */
export function restoreMembership(membershipId: string): Promise<RestoreResponse> {
  return apiRequest<RestoreResponse>(
    `/auth/memberships/${encodeURIComponent(membershipId)}/restore`,
    { method: 'POST' },
  )
}

/**
 * Correct the end reason of a membership log entry (E16 #078).
 * Returns status CONFIRMED (200) or PENDING (202, after account erasure).
 */
export function createLogCorrection(
  logId: string,
  reasonCode: EndReason,
): Promise<CorrectionView> {
  return apiRequest<CorrectionView>(
    `/auth/membership-log/${encodeURIComponent(logId)}/corrections`,
    {
      method: 'POST',
      body: { reason_code: reasonCode },
    },
  )
}

/**
 * List membership-log reason corrections awaiting second board confirmation (E16 #078).
 */
export function listPendingCorrections(params?: {
  status?: CorrectionStatus
  signal?: AbortSignal
}): Promise<CorrectionsResponse> {
  const qs = new URLSearchParams()
  if (params?.status) qs.set('status', params.status)
  const suffix = qs.toString() ? `?${qs.toString()}` : ''
  return apiRequest<CorrectionsResponse>(`/auth/membership-log/corrections${suffix}`, {
    signal: params?.signal,
  })
}

/**
 * Confirm a pending log correction (another board member, E16 #078).
 */
export function confirmLogCorrection(correctionId: string): Promise<CorrectionView> {
  return apiRequest<CorrectionView>(
    `/auth/membership-log/corrections/${encodeURIComponent(correctionId)}/confirm`,
    { method: 'POST' },
  )
}

/**
 * Reject a pending log correction (another board member, E16 #078).
 */
export function rejectLogCorrection(correctionId: string): Promise<CorrectionView> {
  return apiRequest<CorrectionView>(
    `/auth/membership-log/corrections/${encodeURIComponent(correctionId)}/reject`,
    { method: 'POST' },
  )
}

/**
 * Undo a mistaken invitation within 72 hours (inviting chairman only, E16 #078).
 */
export function undoInvitationMembership(membershipId: string): Promise<UndoResponse> {
  return apiRequest<UndoResponse>(
    `/auth/memberships/${encodeURIComponent(membershipId)}/undo-invitation`,
    { method: 'POST' },
  )
}

/**
 * End one's own membership of an object ("I no longer have this object", E16 #079).
 */
export function endOwnMembership(
  membershipId: string,
  reasonCode: OwnEndReason,
): Promise<OwnEndResponse> {
  return apiRequest<OwnEndResponse>(
    `/auth/me/memberships/${encodeURIComponent(membershipId)}/end`,
    {
      method: 'POST',
      body: { reason_code: reasonCode },
    },
  )
}



