import React, { useEffect, useState, useCallback } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft, CreditCard, AlertCircle, CheckCircle2, FileText, Gauge } from 'lucide-react';
import api from '../services/api';

function formatMoney(minor, currency = 'INR') {
  const val = (Number(minor || 0) / 100).toFixed(2);
  return `${currency} ${val}`;
}

export default function TenantBillingPage() {
  const [subInfo, setSubInfo] = useState(null);
  const [usage, setUsage] = useState(null);
  const [plans, setPlans] = useState([]);
  const [invoices, setInvoices] = useState([]);
  const [payments, setPayments] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const loadBilling = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const [subRes, usageRes, plansRes, invRes, payRes] = await Promise.all([
        api.get('/billing/tenant/subscription'),
        api.get('/billing/tenant/usage'),
        api.get('/billing/plans'),
        api.get('/billing/tenant/invoices'),
        api.get('/billing/tenant/payments'),
      ]);
      setSubInfo(subRes.data);
      setUsage(usageRes.data);
      setPlans(plansRes.data?.plans || []);
      setInvoices(invRes.data?.invoices || []);
      setPayments(payRes.data?.payments || []);
    } catch (err) {
      setError(err?.response?.data?.detail || 'Unable to load billing. Tenant administrator access is required.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadBilling();
  }, [loadBilling]);

  const handleCheckout = async (planId) => {
    setError('');
    setNotice('');
    try {
      const res = await api.post('/billing/tenant/checkout', { plan_id: planId, provider: 'razorpay' });
      const mode = res.data?.order?.mode;
      setNotice(
        mode === 'test_mode'
          ? `Test-mode order ${res.data.order.order_id} created. Live Razorpay credentials are not configured, so no charge was made.`
          : `Order ${res.data.order.order_id} created. Complete Razorpay checkout and verify signature server-side.`
      );
      await loadBilling();
    } catch (err) {
      setError(err?.response?.data?.detail || 'Failed to initiate checkout.');
    }
  };

  const handleCancel = async () => {
    if (!window.confirm('Cancel your subscription? Your data will NOT be deleted, and a 7-day grace period applies.')) return;
    setError('');
    setNotice('');
    try {
      await api.post('/billing/tenant/cancel');
      setNotice('Subscription canceled. Your data remains safely preserved.');
      await loadBilling();
    } catch (err) {
      setError(err?.response?.data?.detail || 'Failed to cancel subscription.');
    }
  };

  return (
    <div className="min-h-[100dvh] bg-[var(--bg-main)] text-[var(--text-primary)]">
      <header className="border-b border-[var(--border-color)] px-6 py-4 flex items-center gap-4">
        <Link to="/admin" className="inline-flex items-center gap-1.5 text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)]">
          <ArrowLeft className="w-4 h-4" /> Tenant Admin
        </Link>
        <div className="h-5 w-px bg-[var(--border-color)]" />
        <div className="flex items-center gap-2">
          <CreditCard className="w-5 h-5 text-[var(--accent)]" />
          <h1 className="font-semibold text-base">Tenant Billing &amp; Usage</h1>
        </div>
      </header>

      <div className="max-w-6xl mx-auto px-6 py-6 space-y-6">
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
          <div className="py-12 text-center text-sm text-[var(--text-muted)]">Loading billing details...</div>
        ) : (
          <>
            {/* Current Plan */}
            {subInfo && (
              <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] flex flex-col md:flex-row md:items-center md:justify-between gap-4">
                <div>
                  <p className="text-xs text-[var(--text-muted)] uppercase">Current Plan</p>
                  <h2 className="text-2xl font-bold">{subInfo.plan?.name}</h2>
                  <p className="text-sm text-[var(--text-secondary)]">
                    Status: <span className="font-semibold capitalize">{subInfo.effective_status}</span>
                    {subInfo.subscription?.trial_ends_at && ` · Trial ends ${subInfo.subscription.trial_ends_at.slice(0, 10)}`}
                  </p>
                  <p className="text-xs text-[var(--text-muted)] mt-2">{subInfo.expiration_policy}</p>
                </div>
                {subInfo.subscription && subInfo.effective_status !== 'canceled' && (
                  <button
                    onClick={handleCancel}
                    className="px-4 py-2 rounded-lg border border-red-500/40 text-red-600 dark:text-red-400 text-sm font-medium hover:bg-red-500/10"
                  >
                    Cancel Subscription
                  </button>
                )}
              </div>
            )}

            {/* Quota Usage */}
            {usage?.metrics && (
              <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                <h3 className="text-base font-semibold mb-4 flex items-center gap-2">
                  <Gauge className="w-4 h-4" /> Usage &amp; Quotas
                </h3>
                <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                  {Object.entries(usage.metrics).map(([key, m]) => (
                    <div key={key} className="p-4 rounded-lg border border-[var(--border-color)]">
                      <p className="text-xs text-[var(--text-muted)] capitalize mb-1">{key.replace(/_/g, ' ')}</p>
                      <p className="text-lg font-bold">
                        {m.used} <span className="text-xs font-normal text-[var(--text-muted)]">/ {m.limit}</span>
                      </p>
                      <div className="w-full h-2 rounded-full bg-[var(--bg-hover)] mt-2 overflow-hidden">
                        <div
                          className={`h-full rounded-full ${m.exceeded ? 'bg-red-500' : m.warning ? 'bg-amber-500' : 'bg-[var(--accent)]'}`}
                          style={{ width: `${Math.min(100, m.percent)}%` }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Available Plans */}
            <div className="p-6 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
              <h3 className="text-base font-semibold mb-4">Upgrade Plans</h3>
              <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                {plans.map((p) => {
                  const isCurrent = subInfo?.plan?.plan_id === p.plan_id;
                  return (
                    <div key={p.plan_id} className="p-4 rounded-xl border border-[var(--border-color)] flex flex-col justify-between">
                      <div>
                        <p className="font-semibold text-base">{p.name}</p>
                        <p className="text-xl font-bold mt-1">{formatMoney(p.monthly_price_minor, p.currency)}<span className="text-xs font-normal text-[var(--text-muted)]">/mo</span></p>
                        <p className="text-xs text-[var(--text-secondary)] mt-2">{p.description}</p>
                      </div>
                      <button
                        disabled={isCurrent}
                        onClick={() => handleCheckout(p.plan_id)}
                        className="mt-4 w-full py-2 rounded-lg text-sm font-medium bg-[var(--accent)] text-white disabled:opacity-40"
                      >
                        {isCurrent ? 'Current Plan' : 'Select Plan'}
                      </button>
                    </div>
                  );
                })}
              </div>
            </div>

            {/* Invoices & Payments */}
            <div className="grid grid-cols-1 md:grid-cols-2 gap-6">
              <div className="p-5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                <h3 className="text-sm font-semibold mb-3 flex items-center gap-2">
                  <FileText className="w-4 h-4" /> Invoices ({invoices.length})
                </h3>
                {invoices.length === 0 ? (
                  <p className="text-xs text-[var(--text-muted)]">No invoices issued yet.</p>
                ) : (
                  <ul className="divide-y divide-[var(--border-color)] text-xs">
                    {invoices.map((inv) => (
                      <li key={inv.invoice_id} className="py-2.5 flex justify-between">
                        <div>
                          <p className="font-mono font-semibold">{inv.invoice_number}</p>
                          <p className="text-[var(--text-muted)]">{inv.plan_id} · {inv.status}</p>
                        </div>
                        <span className="font-semibold">{formatMoney(inv.amount_minor, inv.currency)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>

              <div className="p-5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)]">
                <h3 className="text-sm font-semibold mb-3">Payment History ({payments.length})</h3>
                {payments.length === 0 ? (
                  <p className="text-xs text-[var(--text-muted)]">No payments recorded yet.</p>
                ) : (
                  <ul className="divide-y divide-[var(--border-color)] text-xs">
                    {payments.map((pay) => (
                      <li key={pay.payment_id} className="py-2.5 flex justify-between">
                        <div>
                          <p className="font-mono">{pay.provider_order_id}</p>
                          <p className="text-[var(--text-muted)]">{pay.status} · {pay.mode}</p>
                        </div>
                        <span className="font-semibold">{formatMoney(pay.amount_minor, pay.currency)}</span>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
