import React, { useEffect, useState, useCallback } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft, ShieldCheck, AlertCircle } from 'lucide-react';
import api from '../services/api';

const TABS = ['overview', 'plans', 'subscriptions', 'payments', 'invoices', 'audit'];

function formatMoney(minor, currency = 'INR') {
  return `${currency} ${(Number(minor || 0) / 100).toFixed(2)}`;
}

export default function PlatformBillingPage() {
  const [tab, setTab] = useState('overview');
  const [overview, setOverview] = useState(null);
  const [plans, setPlans] = useState([]);
  const [subs, setSubs] = useState([]);
  const [payments, setPayments] = useState([]);
  const [invoices, setInvoices] = useState([]);
  const [audit, setAudit] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [ov, pl, sb, py, inv, au] = await Promise.all([
        api.get('/billing/admin/overview'),
        api.get('/billing/plans'),
        api.get('/billing/admin/subscriptions'),
        api.get('/billing/admin/payments'),
        api.get('/billing/admin/invoices'),
        api.get('/billing/admin/audit'),
      ]);
      setOverview(ov.data);
      setPlans(pl.data?.plans || []);
      setSubs(sb.data?.subscriptions || []);
      setPayments(py.data?.payments || []);
      setInvoices(inv.data?.invoices || []);
      setAudit(au.data?.events || []);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Platform administrator privileges are required.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadAll();
  }, [loadAll]);

  return (
    <div className="min-h-[100dvh] bg-[var(--bg-main)] text-[var(--text-primary)]">
      <header className="border-b border-[var(--border-color)] px-6 py-4 flex items-center gap-4">
        <Link to="/" className="inline-flex items-center gap-1.5 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)]">
          <ArrowLeft className="w-4 h-4" /> Home
        </Link>
        <div className="h-5 w-px bg-[var(--border-color)]" />
        <div className="flex items-center gap-2">
          <ShieldCheck className="w-5 h-5 text-[var(--accent)]" />
          <h1 className="font-semibold text-base">Platform Admin Billing</h1>
        </div>
      </header>

      <div className="max-w-7xl mx-auto px-6 py-6 space-y-6">
        <nav className="flex flex-wrap gap-2 border-b border-[var(--border-color)] pb-3">
          {TABS.map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              className={`px-3.5 py-1.5 rounded-lg text-sm font-medium capitalize ${
                tab === t ? 'bg-[var(--accent)] text-white' : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]'
              }`}
            >
              {t}
            </button>
          ))}
        </nav>

        {error && (
          <div className="p-4 rounded-xl border border-red-500/30 bg-red-500/10 text-red-600 dark:text-red-400 text-sm flex items-center gap-2">
            <AlertCircle className="w-4 h-4 shrink-0" /> {error}
          </div>
        )}

        {loading ? (
          <div className="py-12 text-center text-sm text-[var(--text-muted)]">Loading platform billing data...</div>
        ) : error ? null : (
          <>
            {tab === 'overview' && overview && (
              <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4">
                <div className="p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                  <p className="text-xs text-[var(--text-muted)]">Subscriptions</p>
                  <p className="text-2xl font-bold">{overview.total_subscriptions}</p>
                </div>
                <div className="p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                  <p className="text-xs text-[var(--text-muted)]">Trials</p>
                  <p className="text-2xl font-bold">{overview.trialing_subscriptions}</p>
                </div>
                <div className="p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                  <p className="text-xs text-[var(--text-muted)]">Payments</p>
                  <p className="text-2xl font-bold">{overview.total_payments}</p>
                </div>
                <div className="p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                  <p className="text-xs text-[var(--text-muted)]">Failed</p>
                  <p className="text-2xl font-bold text-red-500">{overview.failed_payments}</p>
                </div>
                <div className="p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                  <p className="text-xs text-[var(--text-muted)]">Refunds</p>
                  <p className="text-2xl font-bold">{overview.refund_records}</p>
                </div>
                <div className="p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                  <p className="text-xs text-[var(--text-muted)]">Revenue</p>
                  <p className="text-lg font-bold">{formatMoney(overview.total_revenue_minor, overview.currency)}</p>
                </div>
              </div>
            )}

            {tab === 'plans' && (
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                {plans.map((p) => (
                  <div key={p.plan_id} className="p-4 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                    <p className="font-semibold">{p.name} <span className="text-xs font-mono text-[var(--text-muted)]">({p.plan_id})</span></p>
                    <p className="text-lg font-bold mt-1">{formatMoney(p.monthly_price_minor, p.currency)}</p>
                    <p className="text-xs text-[var(--text-secondary)] mt-2">{p.description}</p>
                  </div>
                ))}
              </div>
            )}

            {tab === 'subscriptions' && (
              <div className="rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-x-auto">
                <table className="w-full text-sm text-left">
                  <thead className="bg-[var(--bg-hover)] text-xs uppercase text-[var(--text-muted)]">
                    <tr><th className="px-4 py-3">Tenant</th><th className="px-4 py-3">Plan</th><th className="px-4 py-3">Status</th></tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-color)]">
                    {subs.map((s) => (
                      <tr key={s.subscription_id}>
                        <td className="px-4 py-3 font-mono text-xs">{s.tenant_id}</td>
                        <td className="px-4 py-3">{s.plan_id}</td>
                        <td className="px-4 py-3 capitalize">{s.status}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {tab === 'payments' && (
              <div className="rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-x-auto">
                <table className="w-full text-sm text-left">
                  <thead className="bg-[var(--bg-hover)] text-xs uppercase text-[var(--text-muted)]">
                    <tr><th className="px-4 py-3">Tenant</th><th className="px-4 py-3">Order</th><th className="px-4 py-3">Amount</th><th className="px-4 py-3">Status</th><th className="px-4 py-3">Refund</th></tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-color)]">
                    {payments.map((p) => (
                      <tr key={p.payment_id}>
                        <td className="px-4 py-3 font-mono text-xs">{p.tenant_id}</td>
                        <td className="px-4 py-3 font-mono text-xs">{p.provider_order_id}</td>
                        <td className="px-4 py-3">{formatMoney(p.amount_minor, p.currency)}</td>
                        <td className="px-4 py-3 capitalize">{p.status}</td>
                        <td className="px-4 py-3 capitalize">{p.refund_status || '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {tab === 'invoices' && (
              <div className="rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-x-auto">
                <table className="w-full text-sm text-left">
                  <thead className="bg-[var(--bg-hover)] text-xs uppercase text-[var(--text-muted)]">
                    <tr><th className="px-4 py-3">Number</th><th className="px-4 py-3">Tenant</th><th className="px-4 py-3">Plan</th><th className="px-4 py-3">Amount</th><th className="px-4 py-3">Status</th></tr>
                  </thead>
                  <tbody className="divide-y divide-[var(--border-color)]">
                    {invoices.map((inv) => (
                      <tr key={inv.invoice_id}>
                        <td className="px-4 py-3 font-mono text-xs">{inv.invoice_number}</td>
                        <td className="px-4 py-3 font-mono text-xs">{inv.tenant_id}</td>
                        <td className="px-4 py-3">{inv.plan_id}</td>
                        <td className="px-4 py-3">{formatMoney(inv.amount_minor, inv.currency)}</td>
                        <td className="px-4 py-3 capitalize">{inv.status}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            {tab === 'audit' && (
              <div className="rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5">
                {audit.length === 0 ? (
                  <p className="text-xs text-[var(--text-muted)]">No billing audit events yet.</p>
                ) : (
                  <ul className="divide-y divide-[var(--border-color)] text-xs">
                    {audit.map((ev, idx) => (
                      <li key={idx} className="py-2.5 flex justify-between gap-4">
                        <span><strong>{ev.action}</strong> · {ev.tenant_id} · {ev.actor_user_id}</span>
                        <span className="font-mono text-[var(--text-muted)]">{ev.timestamp}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}
