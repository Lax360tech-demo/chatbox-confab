import React from 'react';
import { ShieldCheck, Building2, Globe, CheckCircle2, Lock } from 'lucide-react';
import { getApiBaseUrl, getApiOrigin, isAdminRole } from './devHelpers';

export default function SettingsTab({ tenant, user }) {
  const role = String(user?.role || 'member').toLowerCase();
  const isAdmin = isAdminRole(role);
  const apiBaseUrl = getApiBaseUrl();
  const openApiUrl = `${getApiOrigin()}/openapi.json`;

  const permissions = [
    { label: 'View API scopes & descriptions', endpoint: 'GET /api/developer/scopes', allowed: true },
    { label: 'List & inspect API key metadata', endpoint: 'GET /api/developer/keys', allowed: true },
    { label: 'Create, rotate & revoke API keys', endpoint: 'POST/DELETE /api/developer/keys', allowed: true },
    { label: 'View API usage & activity logs', endpoint: 'GET /api/developer/usage', allowed: isAdmin },
    { label: 'View API key lifecycle audit logs', endpoint: 'GET /api/developer/keys/{id}/audit', allowed: isAdmin },
    { label: 'Manage tenant webhooks', endpoint: '/api/developer/webhooks', allowed: isAdmin },
  ];

  return (
    <div className="space-y-5">
      {/* Workspace Info */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5">
        <div className="flex items-center gap-2 mb-4">
          <Building2 className="w-4 h-4 text-[var(--accent)]" />
          <h2 className="text-sm font-semibold text-[var(--text-primary)]">Workspace & API Environment</h2>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-2 gap-4 text-sm">
          <div className="p-3.5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)]">
            <p className="text-xs text-[var(--text-muted)]">Tenant Name</p>
            <p className="font-semibold text-[var(--text-primary)] mt-0.5">{tenant?.display_name || '—'}</p>
          </div>
          <div className="p-3.5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)]">
            <p className="text-xs text-[var(--text-muted)]">Tenant Slug / ID</p>
            <p className="font-mono text-xs text-[var(--text-primary)] mt-1">{tenant?.slug || tenant?.tenant_id || '—'}</p>
          </div>
          <div className="p-3.5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)]">
            <p className="text-xs text-[var(--text-muted)] flex items-center gap-1.5">
              <Globe className="w-3.5 h-3.5" /> API Base URL
            </p>
            <p className="font-mono text-xs text-[var(--text-primary)] mt-1 break-all">{apiBaseUrl}</p>
          </div>
          <div className="p-3.5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)]">
            <p className="text-xs text-[var(--text-muted)]">OpenAPI Schema</p>
            <p className="font-mono text-xs text-[var(--text-primary)] mt-1 break-all">{openApiUrl}</p>
          </div>
        </div>
      </div>

      {/* Role Permissions Matrix */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-hidden">
        <div className="px-5 py-4 border-b border-[var(--border-color)] flex items-center justify-between">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-4 h-4 text-[var(--accent)]" />
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">Your Access Level</h2>
          </div>
          <span className="text-xs font-mono px-2.5 py-1 rounded-full bg-[var(--accent-light)] text-[var(--text-primary)] font-semibold">
            {role}
          </span>
        </div>
        <div className="divide-y divide-[var(--border-subtle)]">
          {permissions.map((perm) => (
            <div key={perm.label} className="px-5 py-3 flex items-center justify-between gap-4 text-xs">
              <div>
                <p className="font-medium text-[var(--text-primary)]">{perm.label}</p>
                <p className="font-mono text-[var(--text-muted)] mt-0.5">{perm.endpoint}</p>
              </div>
              {perm.allowed ? (
                <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 font-medium shrink-0">
                  <CheckCircle2 className="w-3.5 h-3.5" /> Allowed
                </span>
              ) : (
                <span className="inline-flex items-center gap-1 px-2.5 py-1 rounded-full bg-[var(--bg-hover)] text-[var(--text-muted)] font-medium shrink-0">
                  <Lock className="w-3.5 h-3.5" /> Admin only
                </span>
              )}
            </div>
          ))}
        </div>
      </div>

      {/* Security Checklist */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5">
        <h2 className="text-sm font-semibold text-[var(--text-primary)] mb-3">API Security Checklist</h2>
        <ul className="space-y-2 text-xs text-[var(--text-secondary)] list-disc list-inside">
          <li>Keep API keys strictly on your backend servers. Never embed <code>cfb_live_</code> or <code>cfb_test_</code> keys in browser apps or mobile bundles.</li>
          <li>Apply least-privilege scopes when issuing credentials and separate development and production keys.</li>
          <li>Rotate credentials immediately if you suspect exposure, and revoke unused keys.</li>
          <li>Plaintext secrets are displayed only once at creation or rotation and are stored server-side solely as SHA-256 hashes.</li>
          <li>Use <code>POST /api/v1/realtime/tokens</code> from your backend to issue short-lived Socket.IO tokens for browser clients.</li>
        </ul>
      </div>
    </div>
  );
}
