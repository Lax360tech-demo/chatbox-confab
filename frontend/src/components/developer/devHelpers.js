export const DEVELOPER_ROLES = new Set(['api_key_manager', 'tenant_admin', 'platform_admin']);
export const ADMIN_ROLES = new Set(['tenant_admin', 'platform_admin']);

export function canAccessDeveloperPortal(role) {
  return DEVELOPER_ROLES.has(String(role || '').toLowerCase());
}

export function isAdminRole(role) {
  return ADMIN_ROLES.has(String(role || '').toLowerCase());
}

export function getApiBaseUrl() {
  const envUrl = import.meta.env.VITE_API_URL;
  if (!envUrl) {
    if (typeof window !== 'undefined' && window.location?.origin) {
      return `${window.location.origin}/api`;
    }
    return '/api';
  }
  const trimmed = envUrl.trim().replace(/\/+$/, '');
  return trimmed.endsWith('/api') ? trimmed : `${trimmed}/api`;
}

export function getApiOrigin() {
  const base = getApiBaseUrl();
  return base.replace(/\/api$/, '');
}

export function getKeyEffectiveStatus(key) {
  if (!key) return 'unknown';
  if (key.status !== 'active') return key.status || 'revoked';
  if (key.expires_at) {
    const exp = new Date(key.expires_at).getTime();
    if (!Number.isNaN(exp) && exp <= Date.now()) return 'expired';
  }
  return 'active';
}

export function formatDateTime(iso) {
  if (!iso) return 'Never';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export function formatShortDate(iso) {
  if (!iso) return 'Never';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  return d.toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  });
}

export function formatRelativeTime(iso) {
  if (!iso) return 'Never';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'Unknown';
  const diffSec = Math.floor((Date.now() - d.getTime()) / 1000);
  if (diffSec < 60) return `${Math.max(diffSec, 1)}s ago`;
  const diffMin = Math.floor(diffSec / 60);
  if (diffMin < 60) return `${diffMin}m ago`;
  const diffHr = Math.floor(diffMin / 60);
  if (diffHr < 24) return `${diffHr}h ago`;
  const diffDays = Math.floor(diffHr / 24);
  if (diffDays < 30) return `${diffDays}d ago`;
  return formatShortDate(iso);
}

export function getStatusBadgeClass(code) {
  const n = Number(code);
  if (n >= 200 && n < 300) {
    return 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border-emerald-500/25';
  }
  if (n >= 300 && n < 400) {
    return 'bg-sky-500/15 text-sky-600 dark:text-sky-400 border-sky-500/25';
  }
  if (n === 429) {
    return 'bg-amber-500/15 text-amber-600 dark:text-amber-400 border-amber-500/25';
  }
  if (n >= 400 && n < 500) {
    return 'bg-orange-500/15 text-orange-600 dark:text-orange-400 border-orange-500/25';
  }
  if (n >= 500) {
    return 'bg-red-500/15 text-red-600 dark:text-red-400 border-red-500/25';
  }
  return 'bg-[var(--bg-hover)] text-[var(--text-secondary)] border-[var(--border-color)]';
}

export function getMethodBadgeClass(method) {
  switch (String(method || '').toUpperCase()) {
    case 'GET':
      return 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400';
    case 'POST':
      return 'bg-sky-500/15 text-sky-600 dark:text-sky-400';
    case 'PATCH':
    case 'PUT':
      return 'bg-amber-500/15 text-amber-600 dark:text-amber-400';
    case 'DELETE':
      return 'bg-red-500/15 text-red-600 dark:text-red-400';
    default:
      return 'bg-[var(--bg-hover)] text-[var(--text-secondary)]';
  }
}

export const V1_ENDPOINTS_CATALOG = [
  {
    group: 'Users',
    method: 'GET',
    path: '/v1/users',
    scope: 'users:read',
    summary: 'List or search users within the authenticated tenant.',
    queryParams: [{ name: 'q', placeholder: 'Search username or name' }, { name: 'limit', placeholder: '25' }],
    responseExample: { users: [{ id: '65f...', full_name: 'Alice Dev', username: 'alice', about: 'Hey there!' }], count: 1 },
  },
  {
    group: 'Users',
    method: 'POST',
    path: '/v1/users',
    scope: 'users:write',
    summary: 'Provision a new user within the tenant.',
    bodyExample: {
      full_name: 'Jane Doe',
      username: 'janedoe',
      phone_number: '+919876543210',
      about: 'Hey there! I am using Confab.',
    },
    responseExample: { id: '65f...', full_name: 'Jane Doe', username: 'janedoe', signature_emoji: '🚀' },
  },
  {
    group: 'Users',
    method: 'GET',
    path: '/v1/users/{user_id}',
    scope: 'users:read',
    summary: 'Fetch a single tenant user profile by ID.',
    responseExample: { id: '65f...', full_name: 'Jane Doe', username: 'janedoe' },
  },
  {
    group: 'Users',
    method: 'PATCH',
    path: '/v1/users/{user_id}',
    scope: 'users:write',
    summary: 'Update permitted profile fields for a tenant user.',
    bodyExample: { full_name: 'Jane Updated', about: 'Engineering Lead' },
    responseExample: { id: '65f...', full_name: 'Jane Updated', about: 'Engineering Lead' },
  },
  {
    group: 'Conversations',
    method: 'GET',
    path: '/v1/conversations',
    scope: 'conversations:read',
    summary: 'List conversations in the tenant, optionally filtered by participant.',
    queryParams: [{ name: 'participant_id', placeholder: 'Optional user ID' }, { name: 'limit', placeholder: '25' }],
    responseExample: { conversations: [{ id: '660...', type: 'private', participants: ['u1', 'u2'] }], count: 1 },
  },
  {
    group: 'Conversations',
    method: 'POST',
    path: '/v1/conversations',
    scope: 'conversations:write',
    summary: 'Create (or return existing) private conversation between two tenant users.',
    bodyExample: { participant_ids: ['<user_id_1>', '<user_id_2>'] },
    responseExample: { id: '660...', type: 'private', participants: ['<user_id_1>', '<user_id_2>'] },
  },
  {
    group: 'Conversations',
    method: 'GET',
    path: '/v1/conversations/{conversation_id}',
    scope: 'conversations:read',
    summary: 'Retrieve metadata for a single conversation.',
    responseExample: { id: '660...', type: 'private', participants: ['u1', 'u2'] },
  },
  {
    group: 'Messages',
    method: 'GET',
    path: '/v1/conversations/{conversation_id}/messages',
    scope: 'messages:read',
    summary: 'Read paginated message history in a tenant conversation.',
    queryParams: [{ name: 'limit', placeholder: '50' }, { name: 'before', placeholder: 'ISO-8601 timestamp' }, { name: 'q', placeholder: 'Search text' }],
    responseExample: { messages: [{ id: 'm1', conversation_id: '660...', sender_id: 'u1', content: 'Hello!', message_type: 'text' }], count: 1 },
  },
  {
    group: 'Messages',
    method: 'POST',
    path: '/v1/conversations/{conversation_id}/messages',
    scope: 'messages:write',
    summary: 'Send a message on behalf of a verified conversation member.',
    bodyExample: { sender_id: '<user_id>', content: 'Hello from Confab API v1!', message_type: 'text' },
    responseExample: { id: 'm1', conversation_id: '660...', sender_id: '<user_id>', content: 'Hello from Confab API v1!', status: 'sent' },
  },
  {
    group: 'Messages',
    method: 'PATCH',
    path: '/v1/conversations/{conversation_id}/messages/{message_id}',
    scope: 'messages:write',
    summary: 'Edit a message as its original sender.',
    bodyExample: { sender_id: '<user_id>', content: 'Updated message text' },
    responseExample: { id: 'm1', content: 'Updated message text', status: 'sent' },
  },
  {
    group: 'Messages',
    method: 'DELETE',
    path: '/v1/conversations/{conversation_id}/messages/{message_id}',
    scope: 'messages:write',
    summary: 'Delete a message for everyone as its original sender.',
    bodyExample: { sender_id: '<user_id>' },
    responseExample: { success: true, id: 'm1', deleted_for_everyone: true },
  },
  {
    group: 'Groups',
    method: 'GET',
    path: '/v1/groups',
    scope: 'conversations:read',
    summary: 'List groups within the tenant.',
    queryParams: [{ name: 'limit', placeholder: '25' }],
    responseExample: { groups: [{ id: 'g1', group_name: 'Engineering', members: ['u1', 'u2'] }], count: 1 },
  },
  {
    group: 'Groups',
    method: 'POST',
    path: '/v1/groups',
    scope: 'conversations:write',
    summary: 'Create a group and corresponding group conversation.',
    bodyExample: { group_name: 'Engineering', creator_id: '<user_id>', member_ids: ['<member_id>'], description: 'Team chat' },
    responseExample: { id: 'g1', conversation_id: 'c1', group_name: 'Engineering', members: ['u1', 'u2'] },
  },
  {
    group: 'Meetings',
    method: 'POST',
    path: '/v1/meetings',
    scope: 'conversations:write',
    summary: 'Create a tenant-scoped meeting room.',
    bodyExample: { host_id: '<user_id>', title: 'Sprint Sync', invited_user_ids: [] },
    responseExample: { code: 'abc-defg-hij', title: 'Sprint Sync', host_id: '<user_id>', status: 'active' },
  },
  {
    group: 'Meetings',
    method: 'GET',
    path: '/v1/meetings/{code}',
    scope: 'conversations:read',
    summary: 'Fetch meeting room details by code.',
    responseExample: { code: 'abc-defg-hij', title: 'Sprint Sync', status: 'active', participants: [] },
  },
  {
    group: 'Contacts',
    method: 'GET',
    path: '/v1/users/{user_id}/contacts',
    scope: 'contacts:read',
    summary: 'List contacts owned by a tenant user.',
    responseExample: { contacts: [{ id: 'ct1', contact_name: 'Bob', phone_number: '+919999999999' }], count: 1 },
  },
  {
    group: 'Contacts',
    method: 'POST',
    path: '/v1/users/{user_id}/contacts',
    scope: 'contacts:write',
    summary: 'Add a contact for a tenant user.',
    bodyExample: { contact_name: 'Bob', country_code: '+91', mobile_number: '9999999999' },
    responseExample: { id: 'ct1', owner_id: '<user_id>', contact_name: 'Bob', registration_status: 'registered' },
  },
  {
    group: 'Realtime',
    method: 'POST',
    path: '/v1/realtime/tokens',
    scope: 'realtime:token',
    summary: 'Mint a short-lived end-user Socket.IO JWT (60–900 seconds).',
    bodyExample: { user_id: '<user_id>', ttl_seconds: 300 },
    responseExample: { socket_token: '<short_lived_jwt>', token_type: 'bearer', expires_in_seconds: 300 },
  },
  {
    group: 'Usage & Webhooks',
    method: 'GET',
    path: '/v1/webhooks/events',
    scope: 'webhooks:read',
    summary: 'List supported webhook event types.',
    responseExample: { events: ['contact.created', 'conversation.created', 'message.created', 'user.created'] },
  },
  {
    group: 'Usage & Webhooks',
    method: 'GET',
    path: '/v1/usage',
    scope: 'usage:read',
    summary: 'Read aggregated API usage statistics for the tenant.',
    queryParams: [{ name: 'hours', placeholder: '24' }],
    responseExample: { tenant_id: 'lax360', window_hours: 24, total_requests: 0, success_count: 0, error_count: 0 },
  },
];

export const MANAGEMENT_PLAYGROUND_ENDPOINTS = [
  { method: 'GET', path: '/developer/keys', summary: 'List API keys (metadata only)' },
  { method: 'GET', path: '/developer/scopes', summary: 'List supported API scopes' },
  { method: 'GET', path: '/developer/usage', summary: 'Get aggregated API usage (admin only)', queryParams: [{ name: 'hours', placeholder: '24' }] },
  { method: 'GET', path: '/developer/webhooks', summary: 'List webhooks (admin only)' },
  { method: 'GET', path: '/developer/keys/{key_id}', summary: 'Get one API key metadata' },
  { method: 'GET', path: '/developer/keys/{key_id}/audit', summary: 'Get API key audit log (admin only)' },
  { method: 'GET', path: '/tenants/current', summary: 'Get current tenant configuration' },
];
