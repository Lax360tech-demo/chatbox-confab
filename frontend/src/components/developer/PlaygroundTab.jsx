import React, { useEffect, useMemo, useState } from 'react';
import { Play, Copy, Check, ShieldAlert, Clock, RotateCcw } from 'lucide-react';
import api from '../../services/api';
import {
  MANAGEMENT_PLAYGROUND_ENDPOINTS,
  V1_ENDPOINTS_CATALOG,
  getApiBaseUrl,
  getMethodBadgeClass,
  getStatusBadgeClass,
} from './devHelpers';

function extractPathParams(path) {
  const matches = path.match(/\{([^}]+)\}/g) || [];
  return matches.map((m) => m.slice(1, -1));
}

export default function PlaygroundTab() {
  const [mode, setMode] = useState('management'); // 'management' | 'v1'
  const endpoints = mode === 'management' ? MANAGEMENT_PLAYGROUND_ENDPOINTS : V1_ENDPOINTS_CATALOG;

  const [selectedIdx, setSelectedIdx] = useState(0);
  const endpoint = endpoints[selectedIdx] || endpoints[0];

  const [pathParams, setPathParams] = useState({});
  const [queryText, setQueryText] = useState('');
  const [bodyText, setBodyText] = useState('');
  // Transient API key secret held ONLY in memory (never persisted to localStorage/sessionStorage).
  const [apiKeyInput, setApiKeyInput] = useState('');

  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState(null); // { status, elapsedMs, data, error }
  const [copied, setCopied] = useState(false);

  const requiredPathParams = useMemo(() => extractPathParams(endpoint?.path || ''), [endpoint]);

  useEffect(() => {
    setSelectedIdx(0);
    setResult(null);
  }, [mode]);

  useEffect(() => {
    setPathParams({});
    setQueryText('');
    setBodyText(endpoint?.bodyExample ? JSON.stringify(endpoint.bodyExample, null, 2) : '');
    setResult(null);
  }, [endpoint]);

  // Ensure transient API key input is wiped on unmount
  useEffect(() => {
    return () => {
      setApiKeyInput('');
    };
  }, []);

  const handleExecute = async () => {
    setResult(null);
    let resolvedPath = endpoint.path;
    for (const p of requiredPathParams) {
      const val = (pathParams[p] || '').trim();
      if (!val) {
        setResult({
          status: 0,
          elapsedMs: 0,
          error: `Missing required path parameter: {${p}}`,
        });
        return;
      }
      resolvedPath = resolvedPath.replace(`{${p}}`, encodeURIComponent(val));
    }

    let parsedParams = undefined;
    if (queryText.trim()) {
      try {
        parsedParams = JSON.parse(queryText);
      } catch {
        setResult({
          status: 0,
          elapsedMs: 0,
          error: 'Query parameters must be valid JSON (e.g. {"limit": 10}).',
        });
        return;
      }
    }

    let parsedBody = undefined;
    if (['POST', 'PATCH', 'PUT', 'DELETE'].includes(endpoint.method) && bodyText.trim()) {
      try {
        parsedBody = JSON.parse(bodyText);
      } catch {
        setResult({
          status: 0,
          elapsedMs: 0,
          error: 'Request body must be valid JSON.',
        });
        return;
      }
    }

    if (mode === 'v1' && !apiKeyInput.trim()) {
      setResult({
        status: 0,
        elapsedMs: 0,
        error: 'Enter an API key in the X-Confab-API-Key field to test /api/v1 endpoints.',
      });
      return;
    }

    setLoading(true);
    const start = performance.now();
    try {
      let response;
      if (mode === 'management') {
        // Uses existing authenticated JWT Axios client targeting Confab backend only.
        response = await api.request({
          method: endpoint.method,
          url: resolvedPath,
          params: parsedParams,
          data: parsedBody,
        });
      } else {
        // Strictly targets the configured Confab API base URL — never arbitrary external URLs.
        const base = getApiBaseUrl();
        const url = new URL(`${base}${resolvedPath}`);
        if (parsedParams && typeof parsedParams === 'object') {
          Object.entries(parsedParams).forEach(([k, v]) => {
            if (v !== undefined && v !== null && v !== '') {
              url.searchParams.set(k, String(v));
            }
          });
        }
        const fetchRes = await fetch(url.toString(), {
          method: endpoint.method,
          headers: {
            'Content-Type': 'application/json',
            'X-Confab-API-Key': apiKeyInput.trim(),
          },
          body: parsedBody !== undefined ? JSON.stringify(parsedBody) : undefined,
        });
        const text = await fetchRes.text();
        let data;
        try {
          data = text ? JSON.parse(text) : {};
        } catch {
          data = text;
        }
        response = { status: fetchRes.status, data };
      }
      const elapsedMs = Math.round(performance.now() - start);
      setResult({ status: response.status, elapsedMs, data: response.data, error: '' });
    } catch (err) {
      const elapsedMs = Math.round(performance.now() - start);
      setResult({
        status: err?.response?.status || 0,
        elapsedMs,
        data: err?.response?.data || null,
        error: err?.response?.data?.detail || err?.message || 'Request failed.',
      });
    } finally {
      setLoading(false);
    }
  };

  const copyResponse = () => {
    if (!result?.data) return;
    const text = typeof result.data === 'string' ? result.data : JSON.stringify(result.data, null, 2);
    navigator.clipboard?.writeText(text);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="space-y-5">
      {/* Mode selector + security note */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h2 className="text-sm font-semibold text-[var(--text-primary)]">API Playground</h2>
            <p className="text-xs text-[var(--text-muted)] mt-0.5">
              Requests are strictly sent to your configured Confab backend (<code>{getApiBaseUrl()}</code>).
            </p>
          </div>
          <div className="flex items-center gap-1.5 bg-[var(--bg-secondary)] p-1 rounded-xl border border-[var(--border-color)]">
            <button
              onClick={() => setMode('management')}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors cursor-pointer ${
                mode === 'management'
                  ? 'bg-[var(--accent)] text-white'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              Management API (JWT)
            </button>
            <button
              onClick={() => setMode('v1')}
              className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors cursor-pointer ${
                mode === 'v1'
                  ? 'bg-[var(--accent)] text-white'
                  : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
              }`}
            >
              Confab API v1 (Key)
            </button>
          </div>
        </div>

        {mode === 'v1' && (
          <div className="p-3.5 rounded-xl border border-amber-500/30 bg-amber-500/10 space-y-2">
            <div className="flex items-start gap-2 text-xs text-amber-700 dark:text-amber-300">
              <ShieldAlert className="w-4 h-4 shrink-0 mt-0.5" />
              <span>
                Testing <code>/api/v1</code> uses a transient in-memory header only. Your key is never saved to browser storage, URLs, or logs. Prefer a development key (<code>cfb_test_</code>).
              </span>
            </div>
            <div className="flex items-center gap-2">
              <input
                type="password"
                autoComplete="off"
                value={apiKeyInput}
                onChange={(e) => setApiKeyInput(e.target.value)}
                placeholder="Paste transient X-Confab-API-Key (cfb_test_...)"
                className="flex-1 px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-xs font-mono text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
              />
              {apiKeyInput && (
                <button
                  onClick={() => setApiKeyInput('')}
                  title="Clear key from memory"
                  className="p-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-card)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  <RotateCcw className="w-4 h-4" />
                </button>
              )}
            </div>
          </div>
        )}
      </div>

      {/* Request Builder */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4">
        <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5 space-y-4">
          <div className="space-y-1.5">
            <label className="text-xs font-medium text-[var(--text-secondary)]">Select Endpoint</label>
            <select
              value={selectedIdx}
              onChange={(e) => setSelectedIdx(Number(e.target.value))}
              className="w-full px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-xs font-mono text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
            >
              {endpoints.map((ep, idx) => (
                <option key={`${ep.method}-${ep.path}`} value={idx}>
                  {ep.method} /api{ep.path}
                </option>
              ))}
            </select>
          </div>

          <div className="p-3 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)] flex items-center justify-between gap-2">
            <div className="flex items-center gap-2 min-w-0">
              <span className={`px-2 py-0.5 rounded font-mono text-[11px] font-semibold shrink-0 ${getMethodBadgeClass(endpoint.method)}`}>
                {endpoint.method}
              </span>
              <code className="text-xs font-mono text-[var(--text-primary)] truncate">
                /api{endpoint.path}
              </code>
            </div>
            {endpoint.scope && (
              <code className="text-[10px] px-2 py-0.5 rounded-full bg-[var(--accent-light)] text-[var(--text-primary)] shrink-0">
                {endpoint.scope}
              </code>
            )}
          </div>
          <p className="text-xs text-[var(--text-muted)]">{endpoint.summary}</p>

          {requiredPathParams.length > 0 && (
            <div className="space-y-2">
              <label className="text-xs font-medium text-[var(--text-secondary)]">Path Parameters</label>
              <div className="space-y-2">
                {requiredPathParams.map((p) => (
                  <input
                    key={p}
                    value={pathParams[p] || ''}
                    onChange={(e) => setPathParams((prev) => ({ ...prev, [p]: e.target.value }))}
                    placeholder={`Enter ${p}`}
                    className="w-full px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-xs font-mono text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
                  />
                ))}
              </div>
            </div>
          )}

          <div className="space-y-1.5">
            <label className="text-xs font-medium text-[var(--text-secondary)]">
              Query Parameters (JSON, optional)
            </label>
            <textarea
              rows={2}
              value={queryText}
              onChange={(e) => setQueryText(e.target.value)}
              placeholder='{"limit": 10}'
              className="w-full px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-xs font-mono text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
            />
          </div>

          {['POST', 'PATCH', 'PUT', 'DELETE'].includes(endpoint.method) && (
            <div className="space-y-1.5">
              <label className="text-xs font-medium text-[var(--text-secondary)]">
                Request Body (JSON)
              </label>
              <textarea
                rows={7}
                value={bodyText}
                onChange={(e) => setBodyText(e.target.value)}
                className="w-full px-3 py-2 rounded-xl border border-[var(--border-color)] bg-[var(--bg-input)] text-xs font-mono text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent)]"
              />
            </div>
          )}

          <button
            onClick={handleExecute}
            disabled={loading}
            className="w-full inline-flex items-center justify-center gap-2 px-4 py-2.5 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-semibold disabled:opacity-50 transition-colors cursor-pointer"
          >
            <Play className="w-4 h-4" />
            {loading ? 'Executing…' : 'Execute Request'}
          </button>
        </div>

        {/* Response Viewer */}
        <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5 flex flex-col">
          <div className="flex items-center justify-between gap-2 pb-3 border-b border-[var(--border-color)] mb-3">
            <h3 className="text-sm font-semibold text-[var(--text-primary)]">Response</h3>
            {result && (
              <div className="flex items-center gap-2">
                {result.status > 0 && (
                  <span className={`px-2 py-0.5 rounded-full border text-xs font-mono font-medium ${getStatusBadgeClass(result.status)}`}>
                    HTTP {result.status}
                  </span>
                )}
                {result.elapsedMs > 0 && (
                  <span className="inline-flex items-center gap-1 text-[11px] text-[var(--text-muted)] font-mono">
                    <Clock className="w-3 h-3" /> {result.elapsedMs}ms
                  </span>
                )}
                {result.data && (
                  <button
                    onClick={copyResponse}
                    className="p-1.5 rounded-lg border border-[var(--border-color)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
                    title="Copy JSON response"
                  >
                    {copied ? <Check className="w-3.5 h-3.5 text-emerald-500" /> : <Copy className="w-3.5 h-3.5" />}
                  </button>
                )}
              </div>
            )}
          </div>

          {!result ? (
            <div className="flex-1 flex items-center justify-center py-12 text-center">
              <p className="text-xs text-[var(--text-muted)]">
                Select an endpoint and click <strong>Execute Request</strong> to inspect the live response.
              </p>
            </div>
          ) : (
            <div className="space-y-3 flex-1">
              {result.error && (
                <div className="p-3 rounded-xl border border-red-500/30 bg-red-500/10 text-xs text-red-600 dark:text-red-400">
                  {result.error}
                </div>
              )}
              {result.data !== undefined && result.data !== null && (
                <pre className="p-4 rounded-xl bg-[var(--bg-secondary)] border border-[var(--border-color)] text-xs font-mono overflow-auto max-h-[420px] text-[var(--text-primary)] leading-relaxed">
                  {typeof result.data === 'string'
                    ? result.data
                    : JSON.stringify(result.data, null, 2)}
                </pre>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
