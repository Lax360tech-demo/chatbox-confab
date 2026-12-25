import React, { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import {
  ArrowLeft,
  LayoutDashboard,
  KeyRound,
  Activity,
  BookOpen,
  Play,
  Settings,
  ShieldAlert,
  RefreshCw,
  Copy,
  Check,
  X,
  Menu,
  Sun,
  Moon,
  AlertCircle,
  CheckCircle2,
  ShieldCheck,
} from 'lucide-react';
import api from '../services/api';
import { useAuth } from '../context/AuthContext';
import { useTheme } from '../context/ThemeContext';
import AppLogo from '../components/common/AppLogo';
import OverviewTab from '../components/developer/OverviewTab';
import ApiKeysTab from '../components/developer/ApiKeysTab';
import UsageTab from '../components/developer/UsageTab';
import DocsTab from '../components/developer/DocsTab';
import PlaygroundTab from '../components/developer/PlaygroundTab';
import SettingsTab from '../components/developer/SettingsTab';
import {
  canAccessDeveloperPortal,
  isAdminRole,
} from '../components/developer/devHelpers';

const NAV_ITEMS = [
  { id: 'overview', label: 'Overview', icon: LayoutDashboard },
  { id: 'keys', label: 'API Keys', icon: KeyRound },
  { id: 'usage', label: 'API Usage', icon: Activity },
  { id: 'docs', label: 'API Documentation', icon: BookOpen },
  { id: 'playground', label: 'API Playground', icon: Play },
  { id: 'settings', label: 'Settings', icon: Settings },
];

export default function DeveloperPortalPage() {
  const { user } = useAuth();
  const { theme, switchTheme } = useTheme();
  const userRole = String(user?.role || 'member').toLowerCase();
  const hasFrontendAccess = canAccessDeveloperPortal(userRole);
  const isAdmin = isAdminRole(userRole);

  const [activeTab, setActiveTab] = useState('overview');
  const [mobileNavOpen, setMobileNavOpen] = useState(false);

  const [tenant, setTenant] = useState(null);
  const [keys, setKeys] = useState([]);
  const [scopes, setScopes] = useState([]);
  const [usage, setUsage] = useState(null);
  const [usageHours, setUsageHours] = useState(24);
  const [usageKeyFilter, setUsageKeyFilter] = useState('');
  const [usageRestricted, setUsageRestricted] = useState(false);
  const [usageLoading, setUsageLoading] = useState(false);

  const [loading, setLoading] = useState(true);
  const [accessDenied, setAccessDenied] = useState(false);
  const [error, setError] = useState('');

  // Transient create modal + one-time secret reveal (NEVER persisted to browser storage)
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [revealedSecret, setRevealedSecret] = useState(null);
  const [secretCopied, setSecretCopied] = useState(false);

  // Toast notifications
  const [toast, setToast] = useState(null);

  const showToast = useCallback((message, type = 'success') => {
    setToast({ message, type, id: Date.now() });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), 4000);
    return () => clearTimeout(t);
  }, [toast]);

  // Wipe any transient revealed secret on unmount
  useEffect(() => {
    return () => {
      setRevealedSecret(null);
    };
  }, []);

  const loadUsage = useCallback(
    async (hoursValue = usageHours, keyIdValue = usageKeyFilter) => {
      if (!isAdmin) {
        setUsageRestricted(true);
        setUsage(null);
        return;
      }
      setUsageLoading(true);
      try {
        const params = { hours: hoursValue };
        if (keyIdValue) params.key_id = keyIdValue;
        const res = await api.get('/developer/usage', { params });
        setUsage(res.data || null);
        setUsageRestricted(false);
      } catch (err) {
        if (err?.response?.status === 403) {
          setUsageRestricted(true);
          setUsage(null);
        }
      } finally {
        setUsageLoading(false);
      }
    },
    [isAdmin, usageHours, usageKeyFilter]
  );

  const loadPortalData = useCallback(async () => {
    if (!hasFrontendAccess) {
      setAccessDenied(true);
      setLoading(false);
      return;
    }

    setLoading(true);
    setError('');
    setAccessDenied(false);

    try {
      const [tenantRes, keysRes, scopesRes] = await Promise.all([
        api.get('/tenants/current'),
        api.get('/developer/keys'),
        api.get('/developer/scopes'),
      ]);
      setTenant(tenantRes.data || null);
      setKeys(keysRes.data?.keys || []);
      setScopes(scopesRes.data?.scopes || []);

      // Load usage separately so api_key_manager never fails the whole dashboard on 403
      await loadUsage(usageHours, usageKeyFilter);
    } catch (err) {
      const statusCode = err?.response?.status;
      if (statusCode === 403) {
        setAccessDenied(true);
      } else {
        setError(
          err?.response?.data?.detail ||
            'Unable to load Developer Dashboard. Please check your connection and try again.'
        );
      }
    } finally {
      setLoading(false);
    }
  }, [hasFrontendAccess, loadUsage, usageHours, usageKeyFilter]);

  useEffect(() => {
    loadPortalData();
  }, [loadPortalData]);

  const handleHoursChange = async (newHours) => {
    setUsageHours(newHours);
    await loadUsage(newHours, usageKeyFilter);
  };

  const handleKeyFilterChange = async (newKeyId) => {
    setUsageKeyFilter(newKeyId);
    await loadUsage(usageHours, newKeyId);
  };

  const handleNavigate = (tabId) => {
    setActiveTab(tabId);
    setMobileNavOpen(false);
  };

  const handleOpenCreateKey = () => {
    setActiveTab('keys');
    setShowCreateModal(true);
    setMobileNavOpen(false);
  };

  const handleCopySecret = () => {
    if (!revealedSecret?.secret) return;
    navigator.clipboard?.writeText(revealedSecret.secret);
    setSecretCopied(true);
    setTimeout(() => setSecretCopied(false), 2000);
  };

  const isDarkTheme = ['night', 'ocean', 'lavender', 'forest'].includes(theme);
  const toggleLightDark = () => {
    switchTheme(isDarkTheme ? 'bw' : 'night');
  };

  // Explicit Access Denied Screen
  if (!loading && accessDenied) {
    return (
      <div className="min-h-[100dvh] bg-[var(--bg-main)] text-[var(--text-primary)] flex items-center justify-center p-6">
        <div className="max-w-md w-full rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-8 text-center shadow-lg">
          <div className="w-14 h-14 rounded-2xl bg-red-500/15 text-red-500 flex items-center justify-center mx-auto mb-4">
            <ShieldAlert className="w-7 h-7" />
          </div>
          <h1 className="text-lg font-semibold mb-2">Access Denied</h1>
          <p className="text-xs text-[var(--text-secondary)] leading-relaxed mb-6">
            The Confab Developer Dashboard is restricted to users with the{' '}
            <code>api_key_manager</code>, <code>tenant_admin</code>, or <code>platform_admin</code> role.
            Your current role is <code>{userRole}</code>.
          </p>
          <Link
            to="/"
            className="inline-flex items-center justify-center gap-2 px-5 py-2.5 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-semibold transition-colors"
          >
            <ArrowLeft className="w-4 h-4" />
            Return to Confab
          </Link>
        </div>
      </div>
    );
  }

  const currentNav = NAV_ITEMS.find((item) => item.id === activeTab) || NAV_ITEMS[0];

  const sidebarContent = (
    <div className="flex flex-col h-full">
      {/* Brand */}
      <div className="px-5 py-5 border-b border-[var(--border-color)] flex items-center justify-between">
        <div className="flex items-center gap-3 min-w-0">
          <AppLogo className="w-9 h-9 shrink-0" />
          <div className="min-w-0">
            <p className="text-sm font-bold text-[var(--text-primary)] truncate">Confab Dev</p>
            <p className="text-[11px] text-[var(--text-muted)] truncate">Lax360 Meetings</p>
          </div>
        </div>
        <button
          onClick={() => setMobileNavOpen(false)}
          className="lg:hidden p-1.5 rounded-lg hover:bg-[var(--bg-hover)] text-[var(--text-muted)]"
        >
          <X className="w-4 h-4" />
        </button>
      </div>

      {/* Nav */}
      <nav className="flex-1 p-3 space-y-1 overflow-y-auto">
        {NAV_ITEMS.map((item) => {
          const Icon = item.icon;
          const active = activeTab === item.id;
          return (
            <button
              key={item.id}
              onClick={() => handleNavigate(item.id)}
              className={`w-full flex items-center gap-3 px-3.5 py-2.5 rounded-xl text-xs font-medium transition-colors cursor-pointer ${
                active
                  ? 'bg-[var(--accent)] text-white shadow-xs'
                  : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
              }`}
            >
              <Icon className="w-4 h-4 shrink-0" />
              <span className="truncate">{item.label}</span>
            </button>
          );
        })}
      </nav>

      {/* Bottom */}
      <div className="p-3 border-t border-[var(--border-color)] space-y-2">
        <div className="px-3 py-2 rounded-xl bg-[var(--bg-main)] border border-[var(--border-color)] text-[11px]">
          <p className="text-[var(--text-muted)]">Signed in as</p>
          <p className="font-semibold text-[var(--text-primary)] truncate mt-0.5">
            {user?.full_name || user?.username || 'Developer'}
          </p>
          <div className="flex items-center gap-1.5 mt-1">
            <ShieldCheck className="w-3.5 h-3.5 text-emerald-500 shrink-0" />
            <code className="text-[10px] text-[var(--text-secondary)] truncate">{userRole}</code>
          </div>
        </div>
        <Link
          to="/"
          className="w-full flex items-center gap-2 px-3.5 py-2 rounded-xl text-xs font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors"
        >
          <ArrowLeft className="w-4 h-4" />
          Back to Confab
        </Link>
      </div>
    </div>
  );

  return (
    <div className="min-h-[100dvh] bg-[var(--bg-main)] text-[var(--text-primary)] flex">
      {/* Desktop Sidebar */}
      <aside className="hidden lg:flex w-64 shrink-0 flex-col bg-[var(--bg-sidebar)] border-r border-[var(--border-color)] sticky top-0 h-[100dvh]">
        {sidebarContent}
      </aside>

      {/* Mobile Drawer */}
      {mobileNavOpen && (
        <div className="fixed inset-0 z-50 lg:hidden flex">
          <div
            className="fixed inset-0 bg-black/50 backdrop-blur-xs"
            onClick={() => setMobileNavOpen(false)}
          />
          <aside className="relative w-64 max-w-[82vw] bg-[var(--bg-sidebar)] border-r border-[var(--border-color)] h-full shadow-2xl">
            {sidebarContent}
          </aside>
        </div>
      )}

      {/* Main Content */}
      <div className="flex-1 min-w-0 flex flex-col">
        {/* Top Header */}
        <header className="sticky top-0 z-20 bg-[var(--bg-main)]/90 backdrop-blur-md border-b border-[var(--border-color)] px-4 sm:px-6 py-3.5 flex items-center justify-between gap-3">
          <div className="flex items-center gap-3 min-w-0">
            <button
              onClick={() => setMobileNavOpen(true)}
              className="lg:hidden p-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] text-[var(--text-primary)]"
              aria-label="Open navigation"
            >
              <Menu className="w-4 h-4" />
            </button>
            <div className="min-w-0">
              <h1 className="text-base font-semibold text-[var(--text-primary)] truncate">
                {currentNav.label}
              </h1>
              {tenant && (
                <p className="text-[11px] text-[var(--text-muted)] truncate">
                  {tenant.display_name} · <span className="font-mono">{tenant.slug}</span>
                </p>
              )}
            </div>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <button
              onClick={loadPortalData}
              disabled={loading}
              title="Refresh data"
              className="p-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors cursor-pointer disabled:opacity-50"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button
              onClick={toggleLightDark}
              title="Toggle light/dark theme"
              className="p-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors cursor-pointer"
            >
              {isDarkTheme ? <Sun className="w-4 h-4" /> : <Moon className="w-4 h-4" />}
            </button>
          </div>
        </header>

        {/* Body */}
        <main className="flex-1 px-4 sm:px-6 py-6 max-w-7xl w-full mx-auto space-y-5">
          {error && (
            <div className="p-4 rounded-2xl border border-red-500/30 bg-red-500/10 text-red-600 dark:text-red-400 text-xs flex items-start gap-2.5">
              <AlertCircle className="w-4 h-4 shrink-0 mt-0.5" />
              <span>{error}</span>
            </div>
          )}

          {/* One-time Secret Display Modal */}
          {revealedSecret && (
            <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-xs flex items-center justify-center p-4">
              <div className="w-full max-w-lg rounded-2xl border border-amber-500/40 bg-[var(--bg-card)] p-6 shadow-2xl space-y-4">
                <div className="flex items-start gap-3">
                  <div className="w-10 h-10 rounded-xl bg-amber-500/15 text-amber-500 flex items-center justify-center shrink-0">
                    <KeyRound className="w-5 h-5" />
                  </div>
                  <div>
                    <h2 className="text-sm font-semibold text-[var(--text-primary)]">
                      Save your API secret — shown only once
                    </h2>
                    <p className="text-xs text-[var(--text-secondary)] mt-1 leading-relaxed">
                      Key <strong>{revealedSecret.label}</strong> ({revealedSecret.environment}) was{' '}
                      {revealedSecret.action}. Copy and store this secret securely on your server.
                      It is never stored in browser storage and cannot be retrieved again.
                    </p>
                  </div>
                </div>

                <div className="flex items-center gap-2">
                  <code className="flex-1 p-3 rounded-xl bg-[var(--bg-secondary)] border border-[var(--border-color)] text-xs font-mono break-all text-[var(--text-primary)] select-all">
                    {revealedSecret.secret}
                  </code>
                  <button
                    onClick={handleCopySecret}
                    className="px-3.5 py-3 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-semibold inline-flex items-center gap-1.5 shrink-0 cursor-pointer"
                  >
                    {secretCopied ? <Check className="w-4 h-4" /> : <Copy className="w-4 h-4" />}
                    {secretCopied ? 'Copied' : 'Copy'}
                  </button>
                </div>

                <div className="flex justify-end pt-2 border-t border-[var(--border-color)]">
                  <button
                    onClick={() => {
                      setRevealedSecret(null);
                      setSecretCopied(false);
                    }}
                    className="px-4 py-2 rounded-xl border border-[var(--border-color)] text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] cursor-pointer"
                  >
                    I have saved this secret
                  </button>
                </div>
              </div>
            </div>
          )}

          {loading ? (
            <div className="py-20 flex flex-col items-center justify-center gap-3 text-center">
              <div className="w-8 h-8 border-[3px] border-[var(--accent)] border-t-transparent rounded-full animate-spin" />
              <p className="text-xs text-[var(--text-muted)]">Loading Developer Dashboard…</p>
            </div>
          ) : (
            <>
              {activeTab === 'overview' && (
                <OverviewTab
                  keys={keys}
                  usage={usage}
                  usageRestricted={usageRestricted}
                  scopes={scopes}
                  onNavigate={handleNavigate}
                  onOpenCreateKey={handleOpenCreateKey}
                />
              )}
              {activeTab === 'keys' && (
                <ApiKeysTab
                  keys={keys}
                  scopes={scopes}
                  isAdmin={isAdmin}
                  onKeysChanged={loadPortalData}
                  onSecretRevealed={setRevealedSecret}
                  onToast={showToast}
                  showCreateModal={showCreateModal}
                  setShowCreateModal={setShowCreateModal}
                />
              )}
              {activeTab === 'usage' && (
                <UsageTab
                  usage={usage}
                  usageRestricted={usageRestricted}
                  usageLoading={usageLoading}
                  hours={usageHours}
                  onHoursChange={handleHoursChange}
                  selectedKeyId={usageKeyFilter}
                  onKeyFilterChange={handleKeyFilterChange}
                  keys={keys}
                />
              )}
              {activeTab === 'docs' && <DocsTab scopes={scopes} />}
              {activeTab === 'playground' && <PlaygroundTab />}
              {activeTab === 'settings' && <SettingsTab tenant={tenant} user={user} />}
            </>
          )}
        </main>
      </div>

      {/* Toast Notification */}
      {toast && (
        <div
          className={`fixed bottom-5 right-5 z-50 max-w-sm px-4 py-3 rounded-xl border shadow-lg text-xs font-medium flex items-center gap-2 ${
            toast.type === 'error'
              ? 'bg-red-600 text-white border-red-500'
              : 'bg-[var(--bg-card)] text-[var(--text-primary)] border-[var(--border-color)]'
          }`}
        >
          {toast.type === 'error' ? (
            <AlertCircle className="w-4 h-4 shrink-0" />
          ) : (
            <CheckCircle2 className="w-4 h-4 text-emerald-500 shrink-0" />
          )}
          <span>{toast.message}</span>
        </div>
      )}
    </div>
  );
}
