import React, { useEffect, useState, useCallback } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowLeft,
  KeyRound,
  Activity,
  BookOpen,
  LayoutDashboard,
  Plus,
  RotateCw,
  Trash2,
  Copy,
  Check,
  AlertCircle,
  ShieldCheck,
  Webhook,
} from 'lucide-react';
import api from '../services/api';

const TABS = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard },
  { id: 'keys', label: 'API Keys', icon: KeyRound },
  { id: 'usage', label: 'Usage', icon: Activity },
  { id: 'webhooks', label: 'Webhooks', icon: Webhook },
  { id: 'docs', label: 'Docs', icon: BookOpen },
];

const DEFAULT_SCOPES = [
  'users:read',
  'users:write',
  'conversations:read',
  'conversations:write',
  'messages:read',
  'messages:write',
  'contacts:read',
  'contacts:write',
  'realtime:token',
  'webhooks:read',
  'usage:read',
];

export default function DeveloperPortalPage() {
  const [activeTab, setActiveTab] = useState('overview');
  const [tenant, setTenant] = useState(null);
  const [keys, setKeys] = useState([]);
  const [usage, setUsage] = useState(null);
  const [webhooks, setWebhooks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  // Create key modal state (secret is kept ONLY in transient React state, never stored in browser storage)
  const [showCreate, setShowCreate] = useState(false);
  const [keyName, setKeyName] = useState('');
  const [keyDesc, setKeyDesc] = useState('');
  const [keyEnv, setKeyEnv] = useState('development');
  const [keyScopes, setKeyScopes] = useState(['users:read', 'conversations:read', 'messages:read', 'messages:write']);
  const [expiresDays, setExpiresDays] = useState(90);
  const [creating, setCreating] = useState(false);
  const [revealedSecret, setRevealedSecret] = useState(null);
  const [copied, setCopied] = useState(false);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [tenantRes, keysRes, usageRes, whRes] = await Promise.all([
        api.get('/tenants/current'),
        api.get('/developer/keys'),
        api.get('/developer/usage?hours=24'),
        api.get('/developer/webhooks'),
      ]);
      setTenant(tenantRes.data);
      setKeys(keysRes.data?.keys || []);
      setUsage(usageRes.data || null);
      setWebhooks(whRes.data?.webhooks || []);
    } catch (err) {
      const msg = err?.response?.data?.detail || 'Unable to load developer portal. Tenant administrator access is required.';
      setError(msg);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  const toggleScope = (scope) => {
    setKeyScopes((prev) => (prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope]));
  };

  const handleCreateKey = async (e) => {
    e.preventDefault();
    if (!keyName.trim() || keyScopes.length === 0) return;
    setCreating(true);
    setError('');
    try {
      const res = await api.post('/developer/keys', {
        name: keyName.trim(),
        description: keyDesc.trim(),
        environment: keyEnv,
        scopes: keyScopes,
        expires_in_days: Number(expiresDays) || 90,
      });
      setRevealedSecret({ label: res.data.name, secret: res.data.secret });
      setShowCreate(false);
      setKeyName('');
      setKeyDesc('');
      await loadData();
    } catch (err) {
      setError(err?.response?.data?.detail || 'Failed to create API key.');
    } finally {
      setCreating(false);
    }
  };

  const handleRotateKey = async (keyId) => {
    if (!window.confirm('Rotate this API key? The existing key will be revoked immediately.')) return;
    setError('');
    try {
      const res = await api.post(`/developer/keys/${keyId}/rotate`);
      setRevealedSecret({ label: `${res.data.name} (rotated)`, secret: res.data.secret });
      await loadData();
    } catch (err) {
      setError(err?.response?.data?.detail || 'Failed to rotate API key.');
    }
  };

  const handleRevokeKey = async (keyId) => {
    if (!window.confirm('Revoke this API key permanently? Integrations using it will stop working immediately.')) return;
    setError('');
    try {
      await api.delete(`/developer/keys/${keyId}`);
      await loadData();
    } catch (err) {
      setError(err?.response?.data?.detail || 'Failed to revoke API key.');
    }
  };

  const copyText = (text) => {
    navigator.clipboard?.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  const activeKeysCount = keys.filter((k) => k.status === 'active').length;

  return (
    <div className="min-h-[100dvh] bg-[var(--bg-main)] text-[var(--text-main)]">
      {/* Header */}
      <header className="border-b border-black/10 dark:border-white/10 px-6 py-4 flex items-center justify-between">
        <div className="flex items-center gap-4">
          <Link
            to="/"
            className="inline-flex items-center gap-1.5 text-sm text-[var(--text-muted)] hover:text-[var(--text-main)] transition-colors"
          >
            <ArrowLeft className="w-4 h-4" />
            Back to Confab
          </Link>
          <div className="h-5 w-px bg-black/10 dark:bg-white/10" />
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-[var(--accent)]" />
            <h1 className="font-semibold text-base tracking-tight">Confab Developer Portal</h1>
          </div>
        </div>
        {tenant && (
          <div className="text-xs px-3 py-1 rounded-full border border-black/10 dark:border-white/10 text-[var(--text-muted)]">
            Tenant: <span className="font-medium text-[var(--text-main)]">{tenant.display_name}</span> ({tenant.slug})
          </div>
        )}
      </header>

      <div className="max-w-6xl mx-auto px-6 py-6">
        {/* Tabs */}
        <nav className="flex flex-wrap gap-2 mb-6 border-b border-black/10 dark:border-white/10 pb-3">
          {TABS.map((tab) => {
            const Icon = tab.icon;
            const active = activeTab === tab.id;
            return (
              <button
                key={tab.id}
                onClick={() => setActiveTab(tab.id)}
                className={`inline-flex items-center gap-2 px-3.5 py-2 rounded-lg text-sm font-medium transition-colors ${
                  active
                    ? 'bg-[var(--accent)] text-white'
                    : 'text-[var(--text-muted)] hover:bg-black/5 dark:hover:bg-white/5'
                }`}
              >
                <Icon className="w-4 h-4" />
                {tab.label}
              </button>
            );
          })}
        </nav>

        {error && (
          <div className="mb-5 p-4 rounded-xl border border-red-500/30 bg-red-500/10 text-red-600 dark:text-red-400 text-sm flex items-start gap-2">
            <AlertCircle className="w-4 h-4 mt-0.5 shrink-0" />
            <span>{error}</span>
          </div>
        )}

        {/* One-time secret banner */}
        {revealedSecret && (
          <div className="mb-6 p-4 rounded-xl border border-amber-500/40 bg-amber-500/10">
            <p className="text-sm font-semibold mb-1">Save your API secret for &ldquo;{revealedSecret.label}&rdquo;</p>
            <p className="text-xs text-[var(--text-muted)] mb-3">
              This secret is shown only once and is never stored in plaintext. Store it securely on your server.
            </p>
            <div className="flex items-center gap-2">
              <code className="flex-1 text-xs p-2.5 rounded-lg bg-black/10 dark:bg-black/40 font-mono break-all">
                {revealedSecret.secret}
              </code>
              <button
                onClick={() => copyText(revealedSecret.secret)}
                className="px-3 py-2 rounded-lg bg-[var(--accent)] text-white text-xs font-medium inline-flex items-center gap-1.5"
              >
                {copied ? <Check className="w-3.5 h-3.5" /> : <Copy className="w-3.5 h-3.5" />}
                {copied ? 'Copied' : 'Copy'}
              </button>
              <button
                onClick={() => setRevealedSecret(null)}
                className="px-3 py-2 rounded-lg border border-black/15 dark:border-white/15 text-xs"
              >
                Dismiss
              </button>
            </div>
          </div>
        )}

        {loading ? (
          <div className="py-16 text-center text-sm text-[var(--text-muted)]">Loading developer platform...</div>
        ) : (
          <>
            {activeTab === 'overview' && (
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                <div className="p-5 rounded-xl border border-black/10 dark:border-white/10">
                  <p className="text-xs text-[var(--text-muted)] mb-1">Active API Keys</p>
                  <p className="text-2xl font-bold">{activeKeysCount}</p>
                </div>
                <div className="p-5 rounded-xl border border-black/10 dark:border-white/10">
                  <p className="text-xs text-[var(--text-muted)] mb-1">API Requests (24h)</p>
                  <p className="text-2xl font-bold">{usage?.total_requests ?? 0}</p>
                </div>
                <div className="p-5 rounded-xl border border-black/10 dark:border-white/10">
                  <p className="text-xs text-[var(--text-muted)] mb-1">Registered Webhooks</p>
                  <p className="text-2xl font-bold">{webhooks.length}</p>
                </div>
              </div>
            )}

            {activeTab === 'keys' && (
              <div>
                <div className="flex items-center justify-between mb-4">
                  <h2 className="text-lg font-semibold">API Keys</h2>
                  <button
                    onClick={() => setShowCreate((v) => !v)}
                    className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-[var(--accent)] text-white text-sm font-medium"
                  >
                    <Plus className="w-4 h-4" />
                    New API Key
                  </button>
                </div>

                {showCreate && (
                  <form
                    onSubmit={handleCreateKey}
                    className="mb-6 p-5 rounded-xl border border-black/10 dark:border-white/10 space-y-4"
                  >
                    <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                      <input
                        required
                        placeholder="Key name (e.g. Production Backend)"
                        value={keyName}
                        onChange={(e) => setKeyName(e.target.value)}
                        className="px-3 py-2 rounded-lg border border-black/15 dark:border-white/15 bg-transparent text-sm"
                      />
                      <select
                        value={keyEnv}
                        onChange={(e) => setKeyEnv(e.target.value)}
                        className="px-3 py-2 rounded-lg border border-black/15 dark:border-white/15 bg-transparent text-sm"
                      >
                        <option value="development">Development (cfb_test_)</option>
                        <option value="production">Production (cfb_live_)</option>
                      </select>
                      <input
                        type="number"
                        min={1}
                        max={365}
                        value={expiresDays}
                        onChange={(e) => setExpiresDays(e.target.value)}
                        placeholder="Expires in days"
                        className="px-3 py-2 rounded-lg border border-black/15 dark:border-white/15 bg-transparent text-sm"
                      />
                    </div>
                    <input
                      placeholder="Optional description"
                      value={keyDesc}
                      onChange={(e) => setKeyDesc(e.target.value)}
                      className="w-full px-3 py-2 rounded-lg border border-black/15 dark:border-white/15 bg-transparent text-sm"
                    />
                    <div>
                      <p className="text-xs font-medium text-[var(--text-muted)] mb-2">Scopes</p>
                      <div className="flex flex-wrap gap-2">
                        {DEFAULT_SCOPES.map((s) => (
                          <label
                            key={s}
                            className="inline-flex items-center gap-1.5 text-xs px-2.5 py-1.5 rounded-lg border border-black/10 dark:border-white/10 cursor-pointer"
                          >
                            <input
                              type="checkbox"
                              checked={keyScopes.includes(s)}
                              onChange={() => toggleScope(s)}
                            />
                            <code>{s}</code>
                          </label>
                        ))}
                      </div>
                    </div>
                    <div className="flex gap-2">
                      <button
                        type="submit"
                        disabled={creating}
                        className="px-4 py-2 rounded-lg bg-[var(--accent)] text-white text-sm font-medium disabled:opacity-50"
                      >
                        {creating ? 'Creating...' : 'Create Key'}
                      </button>
                      <button
                        type="button"
                        onClick={() => setShowCreate(false)}
                        className="px-4 py-2 rounded-lg border border-black/15 dark:border-white/15 text-sm"
                      >
                        Cancel
                      </button>
                    </div>
                  </form>
                )}

                {keys.length === 0 ? (
                  <div className="p-8 rounded-xl border border-dashed border-black/15 dark:border-white/15 text-center text-sm text-[var(--text-muted)]">
                    No API keys created yet. Create a development or production key to start integrating.
                  </div>
                ) : (
                  <div className="overflow-x-auto rounded-xl border border-black/10 dark:border-white/10">
                    <table className="w-full text-sm text-left">
                      <thead className="bg-black/5 dark:bg-white/5 text-xs uppercase text-[var(--text-muted)]">
                        <tr>
                          <th className="px-4 py-3">Name</th>
                          <th className="px-4 py-3">Prefix</th>
                          <th className="px-4 py-3">Env</th>
                          <th className="px-4 py-3">Status</th>
                          <th className="px-4 py-3">Scopes</th>
                          <th className="px-4 py-3 text-right">Actions</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-black/10 dark:divide-white/10">
                        {keys.map((k) => (
                          <tr key={k.key_id}>
                            <td className="px-4 py-3 font-medium">{k.name}</td>
                            <td className="px-4 py-3 font-mono text-xs">{k.key_prefix}…</td>
                            <td className="px-4 py-3 capitalize">{k.environment}</td>
                            <td className="px-4 py-3">
                              <span
                                className={`text-xs px-2 py-0.5 rounded-full ${
                                  k.status === 'active'
                                    ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                                    : 'bg-red-500/15 text-red-600 dark:text-red-400'
                                }`}
                              >
                                {k.status}
                              </span>
                            </td>
                            <td className="px-4 py-3 text-xs text-[var(--text-muted)]">{k.scopes.length} scopes</td>
                            <td className="px-4 py-3 text-right space-x-2">
                              {k.status === 'active' && (
                                <>
                                  <button
                                    onClick={() => handleRotateKey(k.key_id)}
                                    title="Rotate key"
                                    className="p-1.5 rounded hover:bg-black/10 dark:hover:bg-white/10"
                                  >
                                    <RotateCw className="w-4 h-4" />
                                  </button>
                                  <button
                                    onClick={() => handleRevokeKey(k.key_id)}
                                    title="Revoke key"
                                    className="p-1.5 rounded text-red-500 hover:bg-red-500/10"
                                  >
                                    <Trash2 className="w-4 h-4" />
                                  </button>
                                </>
                              )}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}
              </div>
            )}

            {activeTab === 'usage' && (
              <div className="space-y-4">
                <div className="grid grid-cols-1 md:grid-cols-4 gap-4">
                  <div className="p-4 rounded-xl border border-black/10 dark:border-white/10">
                    <p className="text-xs text-[var(--text-muted)]">Total Requests</p>
                    <p className="text-xl font-bold">{usage?.total_requests ?? 0}</p>
                  </div>
                  <div className="p-4 rounded-xl border border-black/10 dark:border-white/10">
                    <p className="text-xs text-[var(--text-muted)]">Success (2xx/3xx)</p>
                    <p className="text-xl font-bold">{usage?.success_count ?? 0}</p>
                  </div>
                  <div className="p-4 rounded-xl border border-black/10 dark:border-white/10">
                    <p className="text-xs text-[var(--text-muted)]">Errors (4xx/5xx)</p>
                    <p className="text-xl font-bold">{usage?.error_count ?? 0}</p>
                  </div>
                  <div className="p-4 rounded-xl border border-black/10 dark:border-white/10">
                    <p className="text-xs text-[var(--text-muted)]">Rate Limited (429)</p>
                    <p className="text-xl font-bold">{usage?.rate_limited_count ?? 0}</p>
                  </div>
                </div>
                <div className="p-5 rounded-xl border border-black/10 dark:border-white/10">
                  <h3 className="text-sm font-semibold mb-3">Top Endpoints (24h)</h3>
                  {(usage?.by_endpoint || []).length === 0 ? (
                    <p className="text-xs text-[var(--text-muted)]">No API requests recorded in the last 24 hours.</p>
                  ) : (
                    <ul className="space-y-2 text-sm">
                      {usage.by_endpoint.map((item) => (
                        <li key={item.endpoint} className="flex justify-between font-mono text-xs">
                          <span>{item.endpoint}</span>
                          <span className="font-semibold">{item.count}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              </div>
            )}

            {activeTab === 'webhooks' && (
              <div className="p-5 rounded-xl border border-black/10 dark:border-white/10">
                <h2 className="text-base font-semibold mb-2">Registered Webhooks</h2>
                <p className="text-xs text-[var(--text-muted)] mb-4">
                  Manage webhook endpoints via <code>POST /api/developer/webhooks</code>. Payloads are signed with HMAC-SHA256.
                </p>
                {webhooks.length === 0 ? (
                  <p className="text-sm text-[var(--text-muted)]">No webhooks configured yet.</p>
                ) : (
                  <ul className="divide-y divide-black/10 dark:divide-white/10">
                    {webhooks.map((wh) => (
                      <li key={wh.webhook_id} className="py-3 flex justify-between items-center text-sm">
                        <div>
                          <p className="font-mono text-xs">{wh.url}</p>
                          <p className="text-xs text-[var(--text-muted)]">{(wh.events || []).join(', ')}</p>
                        </div>
                        <span className="text-xs text-[var(--text-muted)]">{wh.secret_prefix}…</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}

            {activeTab === 'docs' && (
              <div className="space-y-4 text-sm">
                <div className="p-5 rounded-xl border border-black/10 dark:border-white/10">
                  <h2 className="text-base font-semibold mb-2">Quick Start</h2>
                  <p className="text-[var(--text-muted)] mb-3">
                    Authenticate server-to-server calls to <code>/api/v1/*</code> using the{' '}
                    <code>X-Confab-API-Key</code> header. Never expose API keys in browser code.
                  </p>
                  <pre className="p-3 rounded-lg bg-black/5 dark:bg-white/5 overflow-x-auto text-xs font-mono">
{`curl -H "X-Confab-API-Key: cfb_test_YOUR_KEY" \\
  https://<your-confab-host>/api/v1/users`}
                  </pre>
                </div>
                <div className="p-5 rounded-xl border border-black/10 dark:border-white/10">
                  <h3 className="font-semibold mb-2">Socket.IO Short-Lived Token</h3>
                  <p className="text-[var(--text-muted)] mb-3">
                    Mint a 5-minute end-user Socket.IO token server-side before connecting browsers to Socket.IO.
                  </p>
                  <pre className="p-3 rounded-lg bg-black/5 dark:bg-white/5 overflow-x-auto text-xs font-mono">
{`POST /api/v1/realtime/tokens
X-Confab-API-Key: cfb_live_YOUR_KEY
{ "user_id": "<user_id>", "ttl_seconds": 300 }`}
                  </pre>
                </div>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
