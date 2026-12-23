import React, { useEffect, useState, useCallback } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowLeft,
  LayoutDashboard,
  Palette,
  Sliders,
  MessageSquare,
  Users,
  HardDrive,
  Building2,
  Shield,
  ToggleLeft,
  Save,
  AlertCircle,
  CheckCircle2,
  Globe,
} from 'lucide-react';
import api from '../services/api';
import { useTenant } from '../context/TenantContext';
import { THEMES } from '../context/ThemeContext';

const SECTIONS = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard },
  { id: 'branding', label: 'Branding', icon: Palette },
  { id: 'themes', label: 'Themes', icon: Sliders },
  { id: 'features', label: 'Features', icon: ToggleLeft },
  { id: 'chat', label: 'Chat UI', icon: MessageSquare },
  { id: 'users', label: 'Users', icon: Users },
  { id: 'media', label: 'Media', icon: HardDrive },
  { id: 'profile', label: 'Tenant Profile', icon: Building2 },
  { id: 'security', label: 'Security & Audit', icon: Shield },
];

const SAFE_FONTS = ['Poppins', 'Inter', 'Roboto', 'DM Sans', 'System UI'];

export default function TenantAdminPage() {
  const { refreshTenant } = useTenant();
  const [active, setActive] = useState('overview');
  const [tenant, setTenant] = useState(null);
  const [users, setUsers] = useState([]);
  const [audit, setAudit] = useState([]);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  // Editable form states
  const [branding, setBranding] = useState({});
  const [themeCfg, setThemeCfg] = useState({ default_theme: 'bw', allow_user_override: true, custom_tokens: {} });
  const [chatCfg, setChatCfg] = useState({ sidebar_layout: 'standard', bubble_style: 'rounded', chat_background: 'default', show_online_indicators: true, empty_state_message: '', nav_labels: {} });
  const [domainInput, setDomainInput] = useState('');
  const [domainResult, setDomainResult] = useState(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const currentRes = await api.get('/tenants/current');
      const t = currentRes.data;
      setTenant(t);
      setBranding(t.branding || {});
      setThemeCfg(t.theme_config || { default_theme: 'bw', allow_user_override: true, custom_tokens: {} });
      setChatCfg(t.chat_config || { sidebar_layout: 'standard', bubble_style: 'rounded', chat_background: 'default', show_online_indicators: true, empty_state_message: '', nav_labels: {} });

      const [usersRes, auditRes] = await Promise.all([
        api.get(`/tenants/${t.tenant_id}/users`).catch(() => ({ data: { users: [] } })),
        api.get(`/tenants/${t.tenant_id}/audit`).catch(() => ({ data: { events: [] } })),
      ]);
      setUsers(usersRes.data?.users || []);
      setAudit(auditRes.data?.events || []);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Unable to load tenant admin dashboard.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  const handleSave = async (payload, label) => {
    if (!tenant) return;
    setSaving(true);
    setError('');
    setNotice('');
    try {
      const res = await api.patch(`/tenants/${tenant.tenant_id}`, payload);
      setTenant(res.data);
      setNotice(`${label} saved successfully.`);
      await refreshTenant();
      const auditRes = await api.get(`/tenants/${tenant.tenant_id}/audit`).catch(() => ({ data: { events: [] } }));
      setAudit(auditRes.data?.events || []);
    } catch (err) {
      setError(err?.response?.data?.detail || `Failed to save ${label.toLowerCase()}.`);
    } finally {
      setSaving(false);
    }
  };

  const handleRequestDomain = async (e) => {
    e.preventDefault();
    if (!tenant || !domainInput.trim()) return;
    setError('');
    setNotice('');
    try {
      const res = await api.post(`/tenants/${tenant.tenant_id}/domain`, { domain: domainInput.trim() });
      setDomainResult(res.data);
      setNotice('Custom domain registered as pending verification.');
      await loadAll();
    } catch (err) {
      setError(err?.response?.data?.detail || 'Failed to request custom domain.');
    }
  };

  return (
    <div className="min-h-[100dvh] bg-[var(--bg-main)] text-[var(--text-primary)]">
      <header className="border-b border-[var(--border-color)] px-6 py-4 flex items-center justify-between">
        <div className="flex items-center gap-4">
          <Link to="/" className="inline-flex items-center gap-1.5 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)]">
            <ArrowLeft className="w-4 h-4" />
            Back to App
          </Link>
          <div className="h-5 w-px bg-[var(--border-color)]" />
          <h1 className="font-semibold text-base">Tenant Administration</h1>
        </div>
        {tenant && (
          <div className="text-xs px-3 py-1 rounded-full border border-[var(--border-color)] text-[var(--text-secondary)]">
            {tenant.display_name} · <span className="font-mono">{tenant.slug}</span>
          </div>
        )}
      </header>

      <div className="max-w-7xl mx-auto px-6 py-6 grid grid-cols-1 lg:grid-cols-5 gap-6">
        {/* Sidebar */}
        <aside className="lg:col-span-1 space-y-1">
          {SECTIONS.map((s) => {
            const Icon = s.icon;
            const isActive = active === s.id;
            return (
              <button
                key={s.id}
                onClick={() => { setActive(s.id); setNotice(''); setError(''); }}
                className={`w-full flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm font-medium transition-colors ${
                  isActive ? 'bg-[var(--accent)] text-white' : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]'
                }`}
              >
                <Icon className="w-4 h-4 shrink-0" />
                <span>{s.label}</span>
              </button>
            );
          })}
        </aside>

        {/* Main Content */}
        <main className="lg:col-span-4 space-y-5">
          {error && (
            <div className="p-3.5 rounded-xl border border-red-500/30 bg-red-500/10 text-red-600 dark:text-red-400 text-sm flex items-center gap-2">
              <AlertCircle className="w-4 h-4 shrink-0" /> {error}
            </div>
          )}
          {notice && (
            <div className="p-3.5 rounded-xl border border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 text-sm flex items-center gap-2">
              <CheckCircle2 className="w-4 h-4 shrink-0" /> {notice}
            </div>
          )}

          {loading ? (
            <div className="py-12 text-center text-sm text-[var(--text-muted)]">Loading tenant settings...</div>
          ) : !tenant ? (
            <div className="py-12 text-center text-sm text-[var(--text-muted)]">No tenant configuration loaded.</div>
          ) : (
            <>
              {active === 'overview' && (
                <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
                  <div className="p-5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                    <p className="text-xs text-[var(--text-muted)] mb-1">Tenant Status</p>
                    <p className="text-lg font-bold capitalize">{tenant.status}</p>
                  </div>
                  <div className="p-5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                    <p className="text-xs text-[var(--text-muted)] mb-1">Tenant Users</p>
                    <p className="text-lg font-bold">{users.length}</p>
                  </div>
                  <div className="p-5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                    <p className="text-xs text-[var(--text-muted)] mb-1">Default Theme</p>
                    <p className="text-lg font-bold uppercase">{themeCfg.default_theme}</p>
                  </div>
                </div>
              )}

              {active === 'branding' && (
                <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] space-y-4">
                  <h2 className="text-base font-semibold">White-Label Branding</h2>
                  <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                    {[
                      ['app_name', 'Application Name'],
                      ['company_name', 'Company Name'],
                      ['tagline', 'Tagline'],
                      ['email_sender_name', 'Email Sender Name'],
                      ['logo_url', 'Logo URL (https:// or /api/uploads/file/...)'],
                      ['favicon_url', 'Favicon URL'],
                      ['welcome_message', 'Welcome Message'],
                      ['footer_text', 'Footer Text'],
                    ].map(([key, label]) => (
                      <label key={key} className="block text-xs">
                        <span className="text-[var(--text-secondary)] block mb-1">{label}</span>
                        <input
                          value={branding[key] || ''}
                          onChange={(e) => setBranding((b) => ({ ...b, [key]: e.target.value }))}
                          className="w-full px-3 py-2 rounded-lg border border-[var(--border-color)] bg-[var(--bg-input)] text-sm"
                        />
                      </label>
                    ))}
                    {['primary_color', 'secondary_color', 'accent_color', 'background_color'].map((key) => (
                      <label key={key} className="block text-xs">
                        <span className="text-[var(--text-secondary)] block mb-1 capitalize">{key.replace('_', ' ')}</span>
                        <input
                          value={branding[key] || ''}
                          placeholder="#111111"
                          onChange={(e) => setBranding((b) => ({ ...b, [key]: e.target.value }))}
                          className="w-full px-3 py-2 rounded-lg border border-[var(--border-color)] bg-[var(--bg-input)] text-sm font-mono"
                        />
                      </label>
                    ))}
                    <label className="block text-xs">
                      <span className="text-[var(--text-secondary)] block mb-1">Typography</span>
                      <select
                        value={branding.font_family || 'Poppins'}
                        onChange={(e) => setBranding((b) => ({ ...b, font_family: e.target.value }))}
                        className="w-full px-3 py-2 rounded-lg border border-[var(--border-color)] bg-[var(--bg-input)] text-sm"
                      >
                        {SAFE_FONTS.map((f) => <option key={f} value={f}>{f}</option>)}
                      </select>
                    </label>
                  </div>
                  <button
                    disabled={saving}
                    onClick={() => handleSave({ branding }, 'Branding')}
                    className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-[var(--accent)] text-white text-sm font-medium disabled:opacity-50"
                  >
                    <Save className="w-4 h-4" /> Save Branding
                  </button>
                </div>
              )}

              {active === 'themes' && (
                <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] space-y-4">
                  <h2 className="text-base font-semibold">Theme Engine</h2>
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                    {THEMES.map((t) => (
                      <button
                        key={t.id}
                        type="button"
                        onClick={() => setThemeCfg((prev) => ({ ...prev, default_theme: t.id }))}
                        className={`p-3 rounded-lg border text-left text-xs ${
                          themeCfg.default_theme === t.id ? 'border-[var(--accent)] ring-2 ring-[var(--accent)]/30' : 'border-[var(--border-color)]'
                        }`}
                      >
                        <div className="flex items-center gap-2 mb-1">
                          <span className="w-3 h-3 rounded-full border border-black/20" style={{ backgroundColor: t.accent }} />
                          <span className="font-medium">{t.name}</span>
                        </div>
                        <span className="text-[var(--text-muted)] font-mono">{t.id}</span>
                      </button>
                    ))}
                  </div>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={Boolean(themeCfg.allow_user_override)}
                      onChange={(e) => setThemeCfg((prev) => ({ ...prev, allow_user_override: e.target.checked }))}
                    />
                    Allow users to override tenant default theme
                  </label>
                  <button
                    disabled={saving}
                    onClick={() => handleSave({ theme_config: themeCfg }, 'Theme configuration')}
                    className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-[var(--accent)] text-white text-sm font-medium disabled:opacity-50"
                  >
                    <Save className="w-4 h-4" /> Save Theme Settings
                  </button>
                </div>
              )}

              {active === 'features' && (
                <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] space-y-3">
                  <h2 className="text-base font-semibold">Tenant Features</h2>
                  <p className="text-xs text-[var(--text-muted)]">
                    Feature entitlements are enforced server-side. Only platform administrators can modify restricted feature toggles.
                  </p>
                  <div className="grid grid-cols-1 sm:grid-cols-2 md:grid-cols-3 gap-2">
                    {Object.entries(tenant.features || {}).map(([k, v]) => (
                      <div key={k} className="flex items-center justify-between px-3 py-2 rounded-lg border border-[var(--border-color)] text-xs">
                        <span className="capitalize">{k.replace(/_/g, ' ')}</span>
                        <span className={v ? 'text-emerald-600 font-semibold' : 'text-red-500 font-semibold'}>
                          {v ? 'Enabled' : 'Disabled'}
                        </span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {active === 'chat' && (
                <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] space-y-4">
                  <h2 className="text-base font-semibold">Chat UI Configuration</h2>
                  <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                    <label className="text-xs">
                      <span className="block text-[var(--text-secondary)] mb-1">Sidebar Layout</span>
                      <select
                        value={chatCfg.sidebar_layout || 'standard'}
                        onChange={(e) => setChatCfg((c) => ({ ...c, sidebar_layout: e.target.value }))}
                        className="w-full px-3 py-2 rounded-lg border border-[var(--border-color)] bg-[var(--bg-input)] text-sm"
                      >
                        <option value="compact">Compact</option>
                        <option value="standard">Standard</option>
                        <option value="wide">Wide</option>
                      </select>
                    </label>
                    <label className="text-xs">
                      <span className="block text-[var(--text-secondary)] mb-1">Bubble Style</span>
                      <select
                        value={chatCfg.bubble_style || 'rounded'}
                        onChange={(e) => setChatCfg((c) => ({ ...c, bubble_style: e.target.value }))}
                        className="w-full px-3 py-2 rounded-lg border border-[var(--border-color)] bg-[var(--bg-input)] text-sm"
                      >
                        <option value="rounded">Rounded</option>
                        <option value="sharp">Sharp</option>
                        <option value="minimal">Minimal</option>
                      </select>
                    </label>
                    <label className="text-xs">
                      <span className="block text-[var(--text-secondary)] mb-1">Chat Background (hex or &ldquo;default&rdquo;)</span>
                      <input
                        value={chatCfg.chat_background || 'default'}
                        onChange={(e) => setChatCfg((c) => ({ ...c, chat_background: e.target.value }))}
                        className="w-full px-3 py-2 rounded-lg border border-[var(--border-color)] bg-[var(--bg-input)] text-sm font-mono"
                      />
                    </label>
                  </div>
                  <label className="text-xs block">
                    <span className="block text-[var(--text-secondary)] mb-1">Empty State Message</span>
                    <input
                      value={chatCfg.empty_state_message || ''}
                      onChange={(e) => setChatCfg((c) => ({ ...c, empty_state_message: e.target.value }))}
                      className="w-full px-3 py-2 rounded-lg border border-[var(--border-color)] bg-[var(--bg-input)] text-sm"
                    />
                  </label>
                  <label className="flex items-center gap-2 text-sm">
                    <input
                      type="checkbox"
                      checked={Boolean(chatCfg.show_online_indicators)}
                      onChange={(e) => setChatCfg((c) => ({ ...c, show_online_indicators: e.target.checked }))}
                    />
                    Show online status indicators
                  </label>
                  <button
                    disabled={saving}
                    onClick={() => handleSave({ chat_config: chatCfg }, 'Chat UI configuration')}
                    className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-[var(--accent)] text-white text-sm font-medium disabled:opacity-50"
                  >
                    <Save className="w-4 h-4" /> Save Chat Settings
                  </button>
                </div>
              )}

              {active === 'users' && (
                <div className="rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-hidden">
                  <div className="px-5 py-4 border-b border-[var(--border-color)] flex justify-between items-center">
                    <h2 className="text-base font-semibold">Tenant Users ({users.length})</h2>
                  </div>
                  <div className="overflow-x-auto">
                    <table className="w-full text-sm text-left">
                      <thead className="bg-[var(--bg-hover)] text-xs uppercase text-[var(--text-muted)]">
                        <tr>
                          <th className="px-4 py-3">Name</th>
                          <th className="px-4 py-3">Username</th>
                          <th className="px-4 py-3">Role</th>
                          <th className="px-4 py-3">Status</th>
                        </tr>
                      </thead>
                      <tbody className="divide-y divide-[var(--border-color)]">
                        {users.map((u) => (
                          <tr key={u.id}>
                            <td className="px-4 py-3 font-medium">{u.full_name}</td>
                            <td className="px-4 py-3 font-mono text-xs">@{u.username}</td>
                            <td className="px-4 py-3 text-xs capitalize">{u.role}</td>
                            <td className="px-4 py-3 text-xs">{u.online_status ? 'Online' : 'Offline'}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                </div>
              )}

              {active === 'media' && (
                <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] space-y-3">
                  <h2 className="text-base font-semibold">Upload &amp; Media Settings</h2>
                  <p className="text-xs text-[var(--text-muted)]">
                    All media downloads require authenticated tenant verification via <code>/api/uploads/file/&#123;category&#125;/&#123;filename&#125;</code>. Quotas are managed by platform administrators.
                  </p>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-4 pt-2">
                    <div className="p-4 rounded-lg border border-[var(--border-color)]">
                      <p className="text-xs text-[var(--text-muted)]">Storage Limit</p>
                      <p className="text-lg font-bold">{tenant.settings?.storage_limit_mb ?? 0} MB</p>
                    </div>
                    <div className="p-4 rounded-lg border border-[var(--border-color)]">
                      <p className="text-xs text-[var(--text-muted)]">Max Upload Size</p>
                      <p className="text-lg font-bold">{tenant.settings?.max_upload_size_mb ?? 50} MB</p>
                    </div>
                  </div>
                </div>
              )}

              {active === 'profile' && (
                <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] space-y-5">
                  <div>
                    <h2 className="text-base font-semibold mb-1">Tenant Profile</h2>
                    <p className="text-xs text-[var(--text-muted)]">Slug: <code>{tenant.slug}</code> (immutable)</p>
                  </div>
                  <form onSubmit={handleRequestDomain} className="space-y-3 pt-2 border-t border-[var(--border-color)]">
                    <h3 className="text-sm font-semibold flex items-center gap-2">
                      <Globe className="w-4 h-4" /> Custom Domain Verification
                    </h3>
                    <div className="flex gap-2">
                      <input
                        value={domainInput}
                        onChange={(e) => setDomainInput(e.target.value)}
                        placeholder="chat.yourcompany.com"
                        className="flex-1 px-3 py-2 rounded-lg border border-[var(--border-color)] bg-[var(--bg-input)] text-sm font-mono"
                      />
                      <button type="submit" className="px-4 py-2 rounded-lg bg-[var(--accent)] text-white text-sm font-medium">
                        Request Domain
                      </button>
                    </div>
                    {domainResult?.dns_txt_record && (
                      <div className="p-3 rounded-lg bg-[var(--bg-hover)] text-xs font-mono space-y-1">
                        <p>Add DNS TXT record to verify ownership:</p>
                        <p>Name: {domainResult.dns_txt_record.name}</p>
                        <p>Value: {domainResult.dns_txt_record.value}</p>
                      </div>
                    )}
                  </form>
                </div>
              )}

              {active === 'security' && (
                <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] space-y-4">
                  <h2 className="text-base font-semibold">Security &amp; Configuration Audit Log</h2>
                  {audit.length === 0 ? (
                    <p className="text-xs text-[var(--text-muted)]">No configuration audit events recorded yet.</p>
                  ) : (
                    <ul className="divide-y divide-[var(--border-color)] text-xs">
                      {audit.map((ev, i) => (
                        <li key={i} className="py-2.5 flex justify-between gap-4">
                          <div>
                            <span className="font-semibold">{ev.action}</span>
                            <span className="text-[var(--text-muted)] ml-2">by {ev.actor_user_id}</span>
                          </div>
                          <span className="text-[var(--text-muted)] font-mono">{ev.timestamp}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </>
          )}
        </main>
      </div>
    </div>
  );
}
