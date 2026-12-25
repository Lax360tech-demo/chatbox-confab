import React from 'react';
import { Activity, CheckCircle2, AlertTriangle, Gauge, Lock, Clock } from 'lucide-react';
import {
  formatDateTime,
  getMethodBadgeClass,
  getStatusBadgeClass,
} from './devHelpers';

export default function UsageTab({
  usage = null,
  usageRestricted = false,
  usageLoading = false,
  hours = 24,
  onHoursChange,
  selectedKeyId = '',
  onKeyFilterChange,
  keys = [],
}) {
  if (usageRestricted) {
    return (
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-12 text-center">
        <Lock className="w-10 h-10 mx-auto text-[var(--text-muted)] mb-3" />
        <h2 className="text-base font-semibold text-[var(--text-primary)]">Admin Access Required</h2>
        <p className="text-xs text-[var(--text-muted)] mt-1.5 max-w-md mx-auto leading-relaxed">
          <code>GET /api/developer/usage</code> is restricted to <code>tenant_admin</code> and{' '}
          <code>platform_admin</code> roles. Your current role can still manage API keys and inspect available scopes.
        </p>
      </div>
    );
  }

  const keyNameMap = {};
  for (const k of keys) {
    keyNameMap[k.key_id] = `${k.name} (${k.key_prefix}…)`;
  }

  const byStatus = Object.entries(usage?.by_status || {}).sort((a, b) => Number(a[0]) - Number(b[0]));
  const totalRequests = usage?.total_requests ?? 0;
  const byHour = usage?.by_hour || [];
  const maxHourCount = Math.max(1, ...byHour.map((h) => h.count || 0));
  const recentActivity = usage?.recent_activity || [];

  const cards = [
    {
      label: 'Total Requests',
      value: totalRequests,
      icon: Activity,
      tone: 'text-sky-500 bg-sky-500/10',
    },
    {
      label: 'Successful (2xx/3xx)',
      value: usage?.success_count ?? 0,
      icon: CheckCircle2,
      tone: 'text-emerald-500 bg-emerald-500/10',
    },
    {
      label: 'Failed (4xx/5xx)',
      value: usage?.error_count ?? 0,
      icon: AlertTriangle,
      tone: 'text-orange-500 bg-orange-500/10',
    },
    {
      label: 'Rate Limited (429)',
      value: usage?.rate_limited_count ?? 0,
      icon: Gauge,
      tone: 'text-amber-500 bg-amber-500/10',
    },
  ];

  return (
    <div className="space-y-5">
      {/* Filters */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2">
          {[
            { value: 24, label: 'Last 24h' },
            { value: 168, label: 'Last 7d' },
            { value: 720, label: 'Last 30d' },
          ].map((opt) => (
            <button
              key={opt.value}
              onClick={() => onHoursChange?.(opt.value)}
              className={`px-3 py-1.5 rounded-xl text-xs font-medium border transition-colors cursor-pointer ${
                hours === opt.value
                  ? 'bg-[var(--accent)] text-white border-[var(--accent)]'
                  : 'bg-[var(--bg-card)] text-[var(--text-secondary)] border-[var(--border-color)] hover:text-[var(--text-primary)]'
              }`}
            >
              {opt.label}
            </button>
          ))}
        </div>

        <select
          value={selectedKeyId}
          onChange={(e) => onKeyFilterChange?.(e.target.value)}
          className="px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-xs text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
        >
          <option value="">All API keys</option>
          {keys.map((k) => (
            <option key={k.key_id} value={k.key_id}>
              {k.name} ({k.key_prefix}…)
            </option>
          ))}
        </select>
      </div>

      {/* KPI Cards */}
      <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
        {cards.map((c) => {
          const Icon = c.icon;
          return (
            <div
              key={c.label}
              className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5"
            >
              <div className="flex items-center justify-between mb-2">
                <p className="text-xs font-medium text-[var(--text-muted)]">{c.label}</p>
                <div className={`w-8 h-8 rounded-lg flex items-center justify-center ${c.tone}`}>
                  <Icon className="w-4 h-4" />
                </div>
              </div>
              <p className="text-2xl font-bold text-[var(--text-primary)]">
                {usageLoading ? '…' : c.value}
              </p>
            </div>
          );
        })}
      </div>

      {/* Charts Row: Status Breakdown + Hourly Traffic */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5">
          <h3 className="text-sm font-semibold text-[var(--text-primary)] mb-4">
            HTTP Status Code Breakdown
          </h3>
          {byStatus.length === 0 ? (
            <p className="text-xs text-[var(--text-muted)] py-6 text-center">
              No status data recorded for this window.
            </p>
          ) : (
            <div className="space-y-3">
              {byStatus.map(([code, count]) => {
                const pct = totalRequests > 0 ? Math.round((count / totalRequests) * 100) : 0;
                return (
                  <div key={code} className="space-y-1">
                    <div className="flex items-center justify-between text-xs">
                      <span
                        className={`px-2 py-0.5 rounded-full border font-mono font-medium ${getStatusBadgeClass(code)}`}
                      >
                        HTTP {code}
                      </span>
                      <span className="text-[var(--text-secondary)] font-mono">
                        {count} ({pct}%)
                      </span>
                    </div>
                    <div className="h-2 rounded-full bg-[var(--bg-secondary)] overflow-hidden">
                      <div
                        className="h-full rounded-full bg-[var(--accent)] transition-all"
                        style={{ width: `${Math.max(pct, 2)}%` }}
                      />
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </div>

        <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5">
          <h3 className="text-sm font-semibold text-[var(--text-primary)] mb-4">
            Hourly Request Volume
          </h3>
          {byHour.length === 0 ? (
            <p className="text-xs text-[var(--text-muted)] py-6 text-center">
              No hourly buckets recorded for this window.
            </p>
          ) : (
            <div className="flex items-end gap-1.5 h-40 pt-4">
              {byHour.slice(-24).map((b) => {
                const heightPct = Math.max(6, Math.round((b.count / maxHourCount) * 100));
                return (
                  <div
                    key={b.hour}
                    title={`${b.hour}: ${b.count} requests`}
                    className="flex-1 flex flex-col items-center justify-end h-full group"
                  >
                    <div
                      className="w-full rounded-t bg-[var(--accent)]/80 group-hover:bg-[var(--accent)] transition-all"
                      style={{ height: `${heightPct}%` }}
                    />
                  </div>
                );
              })}
            </div>
          )}
        </div>
      </div>

      {/* Top Endpoints */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-hidden">
        <div className="px-5 py-4 border-b border-[var(--border-color)]">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">Top Endpoints</h3>
        </div>
        {(usage?.by_endpoint || []).length === 0 ? (
          <p className="text-xs text-[var(--text-muted)] p-8 text-center">
            No endpoint activity recorded in the selected window.
          </p>
        ) : (
          <div className="divide-y divide-[var(--border-subtle)]">
            {usage.by_endpoint.map((item) => {
              const parts = String(item.endpoint || '').split(' ');
              const method = parts[0] || 'GET';
              const path = parts.slice(1).join(' ') || item.endpoint;
              return (
                <div
                  key={item.endpoint}
                  className="px-5 py-3 flex items-center justify-between gap-3 text-xs"
                >
                  <div className="flex items-center gap-2.5 min-w-0">
                    <span className={`px-2 py-0.5 rounded font-mono font-semibold shrink-0 ${getMethodBadgeClass(method)}`}>
                      {method}
                    </span>
                    <span className="font-mono text-[var(--text-primary)] truncate">{path}</span>
                  </div>
                  <span className="font-mono font-semibold text-[var(--text-secondary)] shrink-0">
                    {item.count}
                  </span>
                </div>
              );
            })}
          </div>
        )}
      </div>

      {/* Recent API Activity History */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-hidden">
        <div className="px-5 py-4 border-b border-[var(--border-color)]">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">API Activity History</h3>
        </div>
        {recentActivity.length === 0 ? (
          <div className="p-8 text-center">
            <Clock className="w-8 h-8 mx-auto text-[var(--text-muted)] mb-2" />
            <p className="text-xs text-[var(--text-muted)]">
              No individual request events recorded in this time window.
            </p>
          </div>
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-left text-xs">
              <thead className="bg-[var(--bg-secondary)] border-b border-[var(--border-color)] text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
                <tr>
                  <th className="px-4 py-3 font-semibold">Method</th>
                  <th className="px-4 py-3 font-semibold">Endpoint</th>
                  <th className="px-4 py-3 font-semibold">Status</th>
                  <th className="px-4 py-3 font-semibold">API Key</th>
                  <th className="px-4 py-3 font-semibold">Timestamp</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {recentActivity.map((ev, idx) => (
                  <tr key={`${ev.timestamp}-${idx}`} className="hover:bg-[var(--bg-hover)]/40">
                    <td className="px-4 py-3">
                      <span className={`px-2 py-0.5 rounded font-mono font-semibold ${getMethodBadgeClass(ev.method)}`}>
                        {ev.method}
                      </span>
                    </td>
                    <td className="px-4 py-3 font-mono text-[var(--text-primary)]">{ev.path}</td>
                    <td className="px-4 py-3">
                      <span className={`px-2 py-0.5 rounded-full border font-mono font-medium ${getStatusBadgeClass(ev.status_code)}`}>
                        {ev.status_code}
                      </span>
                    </td>
                    <td className="px-4 py-3 text-[var(--text-secondary)]">
                      {keyNameMap[ev.key_id] || ev.key_id}
                    </td>
                    <td className="px-4 py-3 text-[var(--text-muted)] whitespace-nowrap">
                      {formatDateTime(ev.timestamp)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
    </div>
  );
}
