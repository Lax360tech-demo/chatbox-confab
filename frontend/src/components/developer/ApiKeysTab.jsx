import React, { useMemo, useState } from 'react';
import {
  Plus,
  Search,
  RotateCw,
  Trash2,
  KeyRound,
  History,
  X,
  AlertTriangle,
  Shield,
  Clock,
} from 'lucide-react';
import api from '../../services/api';
import {
  formatDateTime,
  formatShortDate,
  getKeyEffectiveStatus,
} from './devHelpers';

export default function ApiKeysTab({
  keys = [],
  scopes = [],
  isAdmin = false,
  onKeysChanged,
  onSecretRevealed,
  onToast,
  showCreateModal,
  setShowCreateModal,
}) {
  const [envFilter, setEnvFilter] = useState('all'); // all | development | production
  const [statusFilter, setStatusFilter] = useState('all'); // all | active | revoked | expired
  const [search, setSearch] = useState('');

  // Create form state
  const [name, setName] = useState('');
  const [description, setDescription] = useState('');
  const [environment, setEnvironment] = useState('development');
  const [selectedScopes, setSelectedScopes] = useState([]);
  const [expiresInDays, setExpiresInDays] = useState(90);
  const [rateLimit, setRateLimit] = useState(120);
  const [formError, setFormError] = useState('');
  const [submitting, setSubmitting] = useState(false);

  // Confirm modal state
  const [confirmAction, setConfirmAction] = useState(null); // { type: 'revoke' | 'rotate', key }
  const [actionLoading, setActionLoading] = useState(false);

  // Audit drawer/modal state
  const [auditState, setAuditState] = useState(null); // { key, loading, events, error }

  const filteredKeys = useMemo(() => {
    const q = search.trim().toLowerCase();
    return keys.filter((k) => {
      if (envFilter !== 'all' && k.environment !== envFilter) return false;
      const effStatus = getKeyEffectiveStatus(k);
      if (statusFilter !== 'all' && effStatus !== statusFilter) return false;
      if (!q) return true;
      return (
        String(k.name || '').toLowerCase().includes(q) ||
        String(k.key_prefix || '').toLowerCase().includes(q) ||
        String(k.description || '').toLowerCase().includes(q) ||
        (k.scopes || []).some((s) => s.toLowerCase().includes(q))
      );
    });
  }, [keys, envFilter, statusFilter, search]);

  const counts = useMemo(() => {
    return {
      all: keys.length,
      development: keys.filter((k) => k.environment === 'development').length,
      production: keys.filter((k) => k.environment === 'production').length,
    };
  }, [keys]);

  const toggleScope = (scope) => {
    setSelectedScopes((prev) =>
      prev.includes(scope) ? prev.filter((s) => s !== scope) : [...prev, scope]
    );
  };

  const resetCreateForm = () => {
    setName('');
    setDescription('');
    setEnvironment('development');
    setSelectedScopes([]);
    setExpiresInDays(90);
    setRateLimit(120);
    setFormError('');
  };

  const handleCloseCreate = () => {
    setShowCreateModal(false);
    setFormError('');
  };

  const handleCreateSubmit = async (e) => {
    e.preventDefault();
    setFormError('');
    const trimmedName = name.trim();
    if (trimmedName.length < 2 || trimmedName.length > 80) {
      setFormError('Key name must be between 2 and 80 characters.');
      return;
    }
    if (selectedScopes.length === 0) {
      setFormError('Select at least one API scope (apply least privilege).');
      return;
    }
    const exp = Number(expiresInDays);
    if (!Number.isInteger(exp) || exp < 1 || exp > 365) {
      setFormError('Expiry must be a whole number between 1 and 365 days.');
      return;
    }
    const rl = Number(rateLimit);
    if (!Number.isInteger(rl) || rl < 1 || rl > 10000) {
      setFormError('Rate limit must be a whole number between 1 and 10,000 requests/minute.');
      return;
    }

    setSubmitting(true);
    try {
      const res = await api.post('/developer/keys', {
        name: trimmedName,
        description: description.trim(),
        environment,
        scopes: selectedScopes,
        expires_in_days: exp,
        rate_limit_per_minute: rl,
      });
      onSecretRevealed({
        label: res.data.name,
        environment: res.data.environment,
        keyPrefix: res.data.key_prefix,
        secret: res.data.secret,
        action: 'created',
      });
      resetCreateForm();
      setShowCreateModal(false);
      onToast?.('API key created. Copy the secret now — it will not be shown again.', 'success');
      await onKeysChanged?.();
    } catch (err) {
      setFormError(err?.response?.data?.detail || 'Failed to create API key.');
    } finally {
      setSubmitting(false);
    }
  };

  const executeConfirmAction = async () => {
    if (!confirmAction) return;
    setActionLoading(true);
    try {
      if (confirmAction.type === 'revoke') {
        await api.delete(`/developer/keys/${confirmAction.key.key_id}`);
        onToast?.(`Revoked "${confirmAction.key.name}".`, 'success');
      } else if (confirmAction.type === 'rotate') {
        const res = await api.post(`/developer/keys/${confirmAction.key.key_id}/rotate`);
        onSecretRevealed({
          label: `${res.data.name} (rotated)`,
          environment: res.data.environment,
          keyPrefix: res.data.key_prefix,
          secret: res.data.secret,
          action: 'rotated',
        });
        onToast?.(`Rotated "${confirmAction.key.name}". Copy the new secret now.`, 'success');
      }
      setConfirmAction(null);
      await onKeysChanged?.();
    } catch (err) {
      onToast?.(
        err?.response?.data?.detail || `Failed to ${confirmAction.type} API key.`,
        'error'
      );
    } finally {
      setActionLoading(false);
    }
  };

  const openAudit = async (key) => {
    setAuditState({ key, loading: true, events: [], error: '' });
    try {
      const res = await api.get(`/developer/keys/${key.key_id}/audit`);
      setAuditState({ key, loading: false, events: res.data?.events || [], error: '' });
    } catch (err) {
      setAuditState({
        key,
        loading: false,
        events: [],
        error: err?.response?.data?.detail || 'Unable to load audit log.',
      });
    }
  };

  return (
    <div className="space-y-5">
      {/* Toolbar */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2">
          {[
            { id: 'all', label: `All (${counts.all})` },
            { id: 'development', label: `Development (${counts.development})` },
            { id: 'production', label: `Production (${counts.production})` },
          ].map((tab) => (
            <button
              key={tab.id}
              onClick={() => setEnvFilter(tab.id)}
              className={`px-3 py-1.5 rounded-xl text-xs font-medium border transition-colors cursor-pointer ${
                envFilter === tab.id
                  ? 'bg-[var(--accent)] text-white border-[var(--accent)]'
                  : 'bg-[var(--bg-card)] text-[var(--text-secondary)] border-[var(--border-color)] hover:text-[var(--text-primary)]'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 sm:flex-none sm:w-60">
            <Search className="w-4 h-4 text-[var(--text-muted)] absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search name, prefix, scope..."
              className="w-full pl-9 pr-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none focus:border-[var(--accent)]"
            />
          </div>
          <select
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value)}
            className="px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-xs text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
          >
            <option value="all">All statuses</option>
            <option value="active">Active</option>
            <option value="revoked">Revoked</option>
            <option value="expired">Expired</option>
          </select>
          <button
            onClick={() => setShowCreateModal(true)}
            className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-semibold transition-colors cursor-pointer"
          >
            <Plus className="w-4 h-4" />
            Create API Key
          </button>
        </div>
      </div>

      {/* Keys Table */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-hidden">
        {filteredKeys.length === 0 ? (
          <div className="p-12 text-center">
            <KeyRound className="w-9 h-9 mx-auto text-[var(--text-muted)] mb-3" />
            <p className="text-sm font-semibold text-[var(--text-primary)]">
              {keys.length === 0 ? 'No API keys created yet' : 'No matching API keys'}
            </p>
            <p className="text-xs text-[var(--text-muted)] mt-1 max-w-sm mx-auto">
              {keys.length === 0
                ? 'Issue a development or production key to authenticate server-side calls to /api/v1.'
                : 'Try adjusting your environment, status filter, or search query.'}
            </p>
            {keys.length === 0 && (
              <button
                onClick={() => setShowCreateModal(true)}
                className="mt-4 inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[var(--accent)] text-white text-xs font-semibold cursor-pointer"
              >
                <Plus className="w-4 h-4" />
                Create your first key
              </button>
            )}
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[var(--bg-secondary)] border-b border-[var(--border-color)] text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
                <tr>
                  <th className="px-4 py-3 font-semibold">Key Name</th>
                  <th className="px-4 py-3 font-semibold">Prefix</th>
                  <th className="px-4 py-3 font-semibold">Environment</th>
                  <th className="px-4 py-3 font-semibold">Scopes</th>
                  <th className="px-4 py-3 font-semibold">Status</th>
                  <th className="px-4 py-3 font-semibold">Rate Limit</th>
                  <th className="px-4 py-3 font-semibold">Created</th>
                  <th className="px-4 py-3 font-semibold">Expires</th>
                  <th className="px-4 py-3 font-semibold text-right">Actions</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {filteredKeys.map((k) => {
                  const effStatus = getKeyEffectiveStatus(k);
                  const canMutate = effStatus === 'active';
                  const displayedScopes = (k.scopes || []).slice(0, 2);
                  const extraScopes = (k.scopes || []).length - displayedScopes.length;
                  return (
                    <tr key={k.key_id} className="hover:bg-[var(--bg-hover)]/40 transition-colors">
                      <td className="px-4 py-3.5 align-top">
                        <p className="font-semibold text-[var(--text-primary)]">{k.name}</p>
                        {k.description && (
                          <p className="text-[11px] text-[var(--text-muted)] mt-0.5 max-w-[200px] truncate">
                            {k.description}
                          </p>
                        )}
                      </td>
                      <td className="px-4 py-3.5 align-top font-mono text-[var(--text-secondary)] whitespace-nowrap">
                        {k.key_prefix}…
                      </td>
                      <td className="px-4 py-3.5 align-top">
                        <span
                          className={`inline-flex px-2 py-0.5 rounded-full text-[11px] font-medium capitalize ${
                            k.environment === 'production'
                              ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                              : 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                          }`}
                        >
                          {k.environment}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 align-top">
                        <div className="flex flex-wrap gap-1 max-w-[220px]">
                          {displayedScopes.map((s) => (
                            <code
                              key={s}
                              className="px-1.5 py-0.5 rounded bg-[var(--bg-secondary)] border border-[var(--border-color)] text-[10px] text-[var(--text-secondary)]"
                            >
                              {s}
                            </code>
                          ))}
                          {extraScopes > 0 && (
                            <span
                              title={(k.scopes || []).join(', ')}
                              className="px-1.5 py-0.5 rounded bg-[var(--accent-light)] text-[10px] font-medium text-[var(--text-primary)]"
                            >
                              +{extraScopes}
                            </span>
                          )}
                        </div>
                      </td>
                      <td className="px-4 py-3.5 align-top">
                        <span
                          className={`inline-flex px-2 py-0.5 rounded-full text-[11px] font-medium capitalize ${
                            effStatus === 'active'
                              ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                              : effStatus === 'expired'
                              ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                              : 'bg-red-500/15 text-red-600 dark:text-red-400'
                          }`}
                        >
                          {effStatus}
                        </span>
                      </td>
                      <td className="px-4 py-3.5 align-top whitespace-nowrap text-[var(--text-secondary)]">
                        {k.rate_limit_per_minute}/min
                      </td>
                      <td className="px-4 py-3.5 align-top whitespace-nowrap text-[var(--text-secondary)]">
                        {formatShortDate(k.created_at)}
                      </td>
                      <td className="px-4 py-3.5 align-top whitespace-nowrap text-[var(--text-secondary)]">
                        {k.expires_at ? formatShortDate(k.expires_at) : 'No expiry'}
                      </td>
                      <td className="px-4 py-3.5 align-top text-right whitespace-nowrap">
                        <div className="inline-flex items-center gap-1">
                          {isAdmin && (
                            <button
                              onClick={() => openAudit(k)}
                              title="View lifecycle audit log"
                              className="p-1.5 rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                            >
                              <History className="w-4 h-4" />
                            </button>
                          )}
                          {canMutate && (
                            <>
                              <button
                                onClick={() => setConfirmAction({ type: 'rotate', key: k })}
                                title="Rotate API key"
                                className="p-1.5 rounded-lg text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
                              >
                                <RotateCw className="w-4 h-4" />
                              </button>
                              <button
                                onClick={() => setConfirmAction({ type: 'revoke', key: k })}
                                title="Revoke API key"
                                className="p-1.5 rounded-lg text-red-500 hover:bg-red-500/10 cursor-pointer"
                              >
                                <Trash2 className="w-4 h-4" />
                              </button>
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>

      {/* Create API Key Modal */}
      {showCreateModal && (
        <div className="fixed inset-0 z-50 bg-black/50 backdrop-blur-xs flex items-center justify-center p-4">
          <div className="w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] shadow-2xl">
            <div className="px-6 py-4 border-b border-[var(--border-color)] flex items-center justify-between sticky top-0 bg-[var(--bg-card)] z-10">
              <div className="flex items-center gap-2">
                <Shield className="w-5 h-5 text-[var(--accent)]" />
                <h3 className="text-base font-semibold text-[var(--text-primary)]">Create API Key</h3>
              </div>
              <button
                onClick={handleCloseCreate}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)] text-[var(--text-muted)] cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            <form onSubmit={handleCreateSubmit} className="p-6 space-y-4">
              {formError && (
                <div className="p-3 rounded-xl border border-red-500/30 bg-red-500/10 text-red-600 dark:text-red-400 text-xs">
                  {formError}
                </div>
              )}

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-medium text-[var(--text-secondary)] mb-1.5">
                    Key Name <span className="text-red-500">*</span>
                  </label>
                  <input
                    required
                    minLength={2}
                    maxLength={80}
                    value={name}
                    onChange={(e) => setName(e.target.value)}
                    placeholder="e.g. CRM Backend Integration"
                    className="w-full px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-sm text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-[var(--text-secondary)] mb-1.5">
                    Environment <span className="text-red-500">*</span>
                  </label>
                  <select
                    value={environment}
                    onChange={(e) => setEnvironment(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-sm text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
                  >
                    <option value="development">Development (cfb_test_)</option>
                    <option value="production">Production (cfb_live_)</option>
                  </select>
                </div>
              </div>

              <div>
                <label className="block text-xs font-medium text-[var(--text-secondary)] mb-1.5">
                  Description
                </label>
                <input
                  maxLength={240}
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                  placeholder="Optional note on which service uses this key"
                  className="w-full px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-sm text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
                />
              </div>

              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div>
                  <label className="block text-xs font-medium text-[var(--text-secondary)] mb-1.5">
                    Expiry (days, 1–365)
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={365}
                    value={expiresInDays}
                    onChange={(e) => setExpiresInDays(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-sm text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
                  />
                </div>
                <div>
                  <label className="block text-xs font-medium text-[var(--text-secondary)] mb-1.5">
                    Rate Limit (requests / minute)
                  </label>
                  <input
                    type="number"
                    min={1}
                    max={10000}
                    value={rateLimit}
                    onChange={(e) => setRateLimit(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-sm text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
                  />
                </div>
              </div>

              {/* Scopes Selector */}
              <div>
                <div className="flex items-center justify-between mb-2">
                  <label className="text-xs font-medium text-[var(--text-secondary)]">
                    Permissions / Scopes <span className="text-red-500">*</span> ({selectedScopes.length} selected)
                  </label>
                  <div className="flex items-center gap-2 text-[11px]">
                    <button
                      type="button"
                      onClick={() =>
                        setSelectedScopes(
                          scopes.filter((s) => s.scope.endsWith(':read')).map((s) => s.scope)
                        )
                      }
                      className="text-[var(--accent)] hover:underline cursor-pointer"
                    >
                      Read-only
                    </button>
                    <span className="text-[var(--text-muted)]">·</span>
                    <button
                      type="button"
                      onClick={() => setSelectedScopes([])}
                      className="text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                    >
                      Clear
                    </button>
                  </div>
                </div>
                <p className="text-[11px] text-[var(--text-muted)] mb-2.5">
                  Follow least privilege: grant only the scopes your integration strictly requires.
                </p>
                {scopes.length === 0 ? (
                  <div className="p-4 rounded-xl border border-dashed border-[var(--border-color)] text-xs text-[var(--text-muted)] text-center">
                    No scopes loaded from backend.
                  </div>
                ) : (
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-h-60 overflow-y-auto pr-1">
                    {scopes.map((item) => {
                      const checked = selectedScopes.includes(item.scope);
                      return (
                        <label
                          key={item.scope}
                          className={`flex items-start gap-2.5 p-2.5 rounded-xl border cursor-pointer transition-colors ${
                            checked
                              ? 'border-[var(--accent)] bg-[var(--accent-light)]'
                              : 'border-[var(--border-color)] bg-[var(--bg-main)] hover:bg-[var(--bg-hover)]/50'
                          }`}
                        >
                          <input
                            type="checkbox"
                            checked={checked}
                            onChange={() => toggleScope(item.scope)}
                            className="mt-0.5 accent-[var(--accent)]"
                          />
                          <div className="min-w-0">
                            <code className="text-xs font-semibold text-[var(--text-primary)]">
                              {item.scope}
                            </code>
                            <p className="text-[11px] text-[var(--text-muted)] leading-snug mt-0.5">
                              {item.description}
                            </p>
                          </div>
                        </label>
                      );
                    })}
                  </div>
                )}
              </div>

              <div className="pt-3 border-t border-[var(--border-color)] flex items-center justify-end gap-2">
                <button
                  type="button"
                  onClick={handleCloseCreate}
                  className="px-4 py-2 rounded-xl border border-[var(--border-color)] text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] cursor-pointer"
                >
                  Cancel
                </button>
                <button
                  type="submit"
                  disabled={submitting}
                  className="px-4 py-2 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-semibold disabled:opacity-50 cursor-pointer"
                >
                  {submitting ? 'Creating…' : 'Create API Key'}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      {/* Confirmation Modal */}
      {confirmAction && (
        <div className="fixed inset-0 z-50 bg-black/50 backdrop-blur-xs flex items-center justify-center p-4">
          <div className="w-full max-w-md rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-6 shadow-2xl">
            <div className="flex items-start gap-3 mb-4">
              <div
                className={`w-10 h-10 rounded-xl flex items-center justify-center shrink-0 ${
                  confirmAction.type === 'revoke'
                    ? 'bg-red-500/15 text-red-500'
                    : 'bg-amber-500/15 text-amber-500'
                }`}
              >
                <AlertTriangle className="w-5 h-5" />
              </div>
              <div>
                <h3 className="text-sm font-semibold text-[var(--text-primary)] capitalize">
                  {confirmAction.type} API key?
                </h3>
                <p className="text-xs text-[var(--text-secondary)] mt-1 leading-relaxed">
                  {confirmAction.type === 'revoke' ? (
                    <>
                      <strong>{confirmAction.key.name}</strong> (<code>{confirmAction.key.key_prefix}…</code>) will be permanently revoked and stop authenticating immediately.
                    </>
                  ) : (
                    <>
                      <strong>{confirmAction.key.name}</strong> will be revoked immediately and replaced with a new key carrying the same scopes and environment.
                    </>
                  )}
                </p>
              </div>
            </div>
            <div className="flex justify-end gap-2">
              <button
                onClick={() => setConfirmAction(null)}
                disabled={actionLoading}
                className="px-4 py-2 rounded-xl border border-[var(--border-color)] text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] cursor-pointer"
              >
                Cancel
              </button>
              <button
                onClick={executeConfirmAction}
                disabled={actionLoading}
                className={`px-4 py-2 rounded-xl text-white text-xs font-semibold disabled:opacity-50 cursor-pointer ${
                  confirmAction.type === 'revoke'
                    ? 'bg-red-600 hover:bg-red-700'
                    : 'bg-amber-600 hover:bg-amber-700'
                }`}
              >
                {actionLoading
                  ? 'Working…'
                  : confirmAction.type === 'revoke'
                  ? 'Revoke Permanently'
                  : 'Rotate Key'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Audit Log Modal */}
      {auditState && (
        <div className="fixed inset-0 z-50 bg-black/50 backdrop-blur-xs flex items-center justify-center p-4">
          <div className="w-full max-w-lg max-h-[80vh] overflow-y-auto rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] shadow-2xl">
            <div className="px-5 py-4 border-b border-[var(--border-color)] flex items-center justify-between sticky top-0 bg-[var(--bg-card)]">
              <div>
                <h3 className="text-sm font-semibold text-[var(--text-primary)]">Key Lifecycle Audit</h3>
                <p className="text-xs text-[var(--text-muted)] font-mono">
                  {auditState.key.name} · {auditState.key.key_prefix}…
                </p>
              </div>
              <button
                onClick={() => setAuditState(null)}
                className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)] text-[var(--text-muted)] cursor-pointer"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-5">
              {auditState.loading ? (
                <p className="text-xs text-[var(--text-muted)] py-6 text-center">Loading audit events…</p>
              ) : auditState.error ? (
                <p className="text-xs text-red-500 py-4 text-center">{auditState.error}</p>
              ) : auditState.events.length === 0 ? (
                <div className="py-6 text-center">
                  <Clock className="w-7 h-7 mx-auto text-[var(--text-muted)] mb-2" />
                  <p className="text-xs text-[var(--text-muted)]">No audit events recorded for this key.</p>
                </div>
              ) : (
                <ul className="space-y-2.5">
                  {auditState.events.map((ev, idx) => (
                    <li
                      key={`${ev.timestamp}-${idx}`}
                      className="p-3 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)] text-xs"
                    >
                      <div className="flex items-center justify-between mb-1">
                        <span className="font-semibold capitalize text-[var(--text-primary)]">
                          {ev.action}
                        </span>
                        <span className="text-[11px] text-[var(--text-muted)]">
                          {formatDateTime(ev.timestamp)}
                        </span>
                      </div>
                      <p className="text-[11px] text-[var(--text-muted)] font-mono">
                        Actor: {ev.actor_user_id}
                      </p>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
