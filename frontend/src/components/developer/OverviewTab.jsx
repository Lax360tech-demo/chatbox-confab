import React from 'react';
import {
  KeyRound,
  ShieldCheck,
  ShieldOff,
  Activity,
  Plus,
  BookOpen,
  Play,
  ArrowUpRight,
  Lock,
  Clock,
} from 'lucide-react';
import {
  formatRelativeTime,
  getKeyEffectiveStatus,
  getMethodBadgeClass,
  getStatusBadgeClass,
} from './devHelpers';

export default function OverviewTab({
  keys = [],
  usage = null,
  usageRestricted = false,
  scopes = [],
  onNavigate,
  onOpenCreateKey,
}) {
  const totalKeys = keys.length;
  const activeKeys = keys.filter((k) => getKeyEffectiveStatus(k) === 'active').length;
  const revokedOrExpiredKeys = keys.filter((k) => {
    const st = getKeyEffectiveStatus(k);
    return st === 'revoked' || st === 'expired';
  }).length;
  const devKeys = keys.filter((k) => k.environment === 'development').length;
  const prodKeys = keys.filter((k) => k.environment === 'production').length;
  const recentActivity = usage?.recent_activity || [];

  const cards = [
    {
      label: 'Total API Keys',
      value: totalKeys,
      sub: `${devKeys} dev · ${prodKeys} prod`,
      icon: KeyRound,
      tone: 'text-sky-500 bg-sky-500/10',
    },
    {
      label: 'Active API Keys',
      value: activeKeys,
      sub: totalKeys > 0 ? `${Math.round((activeKeys / totalKeys) * 100)}% active` : 'No keys issued yet',
      icon: ShieldCheck,
      tone: 'text-emerald-500 bg-emerald-500/10',
    },
    {
      label: 'Revoked / Expired',
      value: revokedOrExpiredKeys,
      sub: 'Inactive credentials',
      icon: ShieldOff,
      tone: 'text-amber-500 bg-amber-500/10',
    },
    {
      label: 'API Requests (24h)',
      value: usageRestricted ? 'Admin Only' : usage?.total_requests ?? 0,
      sub: usageRestricted
        ? 'Requires tenant_admin role'
        : `${usage?.success_count ?? 0} ok · ${usage?.error_count ?? 0} errors`,
      icon: Activity,
      tone: 'text-violet-500 bg-violet-500/10',
    },
  ];

  return (
    <div className="space-y-6">
      {/* KPI Grid */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
        {cards.map((card) => {
          const Icon = card.icon;
          return (
            <div
              key={card.label}
              className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5 transition-all hover:border-[var(--accent)]/40"
            >
              <div className="flex items-start justify-between mb-3">
                <p className="text-xs font-medium text-[var(--text-muted)] uppercase tracking-wide">
                  {card.label}
                </p>
                <div className={`w-9 h-9 rounded-xl flex items-center justify-center ${card.tone}`}>
                  <Icon className="w-4 h-4" />
                </div>
              </div>
              <p className="text-2xl font-bold text-[var(--text-primary)]">{card.value}</p>
              <p className="text-xs text-[var(--text-secondary)] mt-1">{card.sub}</p>
            </div>
          );
        })}
      </div>

      {/* Quick Actions */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5">
        <div className="flex items-center justify-between mb-4">
          <h2 className="text-sm font-semibold text-[var(--text-primary)]">Quick Actions</h2>
          <span className="text-xs text-[var(--text-muted)]">{scopes.length} API scopes available</span>
        </div>
        <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
          <button
            onClick={onOpenCreateKey}
            className="flex items-center justify-between p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)] hover:border-[var(--accent)] transition-all text-left cursor-pointer group"
          >
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-xl bg-[var(--accent)] text-white flex items-center justify-center shrink-0">
                <Plus className="w-5 h-5" />
              </div>
              <div>
                <p className="text-sm font-semibold text-[var(--text-primary)]">Create API Key</p>
                <p className="text-xs text-[var(--text-muted)]">Generate dev or prod key</p>
              </div>
            </div>
            <ArrowUpRight className="w-4 h-4 text-[var(--text-muted)] group-hover:text-[var(--accent)] transition-colors" />
          </button>

          <button
            onClick={() => onNavigate('docs')}
            className="flex items-center justify-between p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)] hover:border-[var(--accent)] transition-all text-left cursor-pointer group"
          >
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-xl bg-sky-500/15 text-sky-600 dark:text-sky-400 flex items-center justify-center shrink-0">
                <BookOpen className="w-5 h-5" />
              </div>
              <div>
                <p className="text-sm font-semibold text-[var(--text-primary)]">View API Documentation</p>
                <p className="text-xs text-[var(--text-muted)]">Auth, scopes & examples</p>
              </div>
            </div>
            <ArrowUpRight className="w-4 h-4 text-[var(--text-muted)] group-hover:text-[var(--accent)] transition-colors" />
          </button>

          <button
            onClick={() => onNavigate('playground')}
            className="flex items-center justify-between p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)] hover:border-[var(--accent)] transition-all text-left cursor-pointer group"
          >
            <div className="flex items-center gap-3">
              <div className="w-10 h-10 rounded-xl bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 flex items-center justify-center shrink-0">
                <Play className="w-5 h-5" />
              </div>
              <div>
                <p className="text-sm font-semibold text-[var(--text-primary)]">Test API</p>
                <p className="text-xs text-[var(--text-muted)]">Run requests in playground</p>
              </div>
            </div>
            <ArrowUpRight className="w-4 h-4 text-[var(--text-muted)] group-hover:text-[var(--accent)] transition-colors" />
          </button>
        </div>
      </div>

      {/* Bottom Split: Recent API Activity + Environment Summary */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4">
        <div className="lg:col-span-2 rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-hidden">
          <div className="px-5 py-4 border-b border-[var(--border-color)] flex items-center justify-between">
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">Recent API Activity</h2>
            {!usageRestricted && (
              <button
                onClick={() => onNavigate('usage')}
                className="text-xs font-medium text-[var(--accent)] hover:underline cursor-pointer"
              >
                View all usage
              </button>
            )}
          </div>

          {usageRestricted ? (
            <div className="p-8 text-center">
              <Lock className="w-8 h-8 mx-auto text-[var(--text-muted)] mb-2" />
              <p className="text-sm font-medium text-[var(--text-primary)]">Usage analytics restricted</p>
              <p className="text-xs text-[var(--text-muted)] mt-1 max-w-sm mx-auto">
                Your current role (<code>api_key_manager</code>) can manage API keys and view scopes.
                Usage logs require <code>tenant_admin</code> or <code>platform_admin</code>.
              </p>
            </div>
          ) : recentActivity.length === 0 ? (
            <div className="p-8 text-center">
              <Clock className="w-8 h-8 mx-auto text-[var(--text-muted)] mb-2" />
              <p className="text-sm font-medium text-[var(--text-primary)]">No API activity recorded yet</p>
              <p className="text-xs text-[var(--text-muted)] mt-1">
                Requests made to <code>/api/v1/*</code> with an API key in the last 24 hours will appear here.
              </p>
            </div>
          ) : (
            <div className="divide-y divide-[var(--border-subtle)]">
              {recentActivity.slice(0, 8).map((entry, idx) => (
                <div
                  key={`${entry.timestamp}-${entry.path}-${idx}`}
                  className="px-5 py-3 flex items-center justify-between gap-3 text-xs hover:bg-[var(--bg-hover)]/50 transition-colors"
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className={`px-2 py-0.5 rounded font-mono font-semibold shrink-0 ${getMethodBadgeClass(entry.method)}`}>
                      {entry.method}
                    </span>
                    <span className="font-mono text-[var(--text-primary)] truncate">{entry.path}</span>
                  </div>
                  <div className="flex items-center gap-3 shrink-0">
                    <span className={`px-2 py-0.5 rounded-full border font-mono font-medium ${getStatusBadgeClass(entry.status_code)}`}>
                      {entry.status_code}
                    </span>
                    <span className="text-[var(--text-muted)] w-16 text-right">
                      {formatRelativeTime(entry.timestamp)}
                    </span>
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>

        <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5 space-y-4">
          <h2 className="text-sm font-semibold text-[var(--text-primary)]">Environment Breakdown</h2>
          <div className="space-y-3">
            <div className="p-3.5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)]">
              <div className="flex items-center justify-between mb-1">
                <span className="text-xs font-medium text-[var(--text-primary)]">Development</span>
                <span className="text-xs font-mono px-2 py-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-amber-400">
                  cfb_test_
                </span>
              </div>
              <p className="text-xl font-bold text-[var(--text-primary)]">{devKeys}</p>
              <p className="text-[11px] text-[var(--text-muted)] mt-0.5">
                {keys.filter((k) => k.environment === 'development' && getKeyEffectiveStatus(k) === 'active').length} active
              </p>
            </div>
            <div className="p-3.5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)]">
              <div className="flex items-center justify-between mb-1">
                <span className="text-xs font-medium text-[var(--text-primary)]">Production</span>
                <span className="text-xs font-mono px-2 py-0.5 rounded bg-emerald-500/15 text-emerald-600 dark:text-emerald-400">
                  cfb_live_
                </span>
              </div>
              <p className="text-xl font-bold text-[var(--text-primary)]">{prodKeys}</p>
              <p className="text-[11px] text-[var(--text-muted)] mt-0.5">
                {keys.filter((k) => k.environment === 'production' && getKeyEffectiveStatus(k) === 'active').length} active
              </p>
            </div>
          </div>
          <button
            onClick={() => onNavigate('keys')}
            className="w-full py-2 rounded-xl border border-[var(--border-color)] text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors cursor-pointer"
          >
            Manage All Keys
          </button>
        </div>
      </div>
    </div>
  );
}
