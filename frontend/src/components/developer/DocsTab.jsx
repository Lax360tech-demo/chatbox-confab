import React, { useEffect, useState } from 'react';
import { Copy, Check, BookOpen, Shield, ExternalLink } from 'lucide-react';
import {
  V1_ENDPOINTS_CATALOG,
  getApiBaseUrl,
  getApiOrigin,
  getMethodBadgeClass,
} from './devHelpers';

function CodeBlock({ code, onCopy, copiedKey, id }) {
  return (
    <div className="relative group">
      <pre className="p-4 rounded-xl bg-[var(--bg-secondary)] border border-[var(--border-color)] overflow-x-auto text-xs font-mono text-[var(--text-primary)] leading-relaxed">
        {code}
      </pre>
      <button
        type="button"
        onClick={() => onCopy(code, id)}
        className="absolute top-2.5 right-2.5 inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-[var(--border-color)] bg-[var(--bg-card)] text-[11px] font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)] cursor-pointer"
      >
        {copiedKey === id ? <Check className="w-3.5 h-3.5 text-emerald-500" /> : <Copy className="w-3.5 h-3.5" />}
        {copiedKey === id ? 'Copied' : 'Copy'}
      </button>
    </div>
  );
}

const ERROR_CODES = [
  { code: '400', title: 'Bad Request', meaning: 'Validation error, invalid scope, malformed ID, or unsupported message type.' },
  { code: '401', title: 'Unauthorized', meaning: 'Missing, invalid, revoked, or expired X-Confab-API-Key header.' },
  { code: '403', title: 'Forbidden', meaning: 'API key is missing the required scope, or tenant is suspended/disabled.' },
  { code: '404', title: 'Not Found', meaning: 'Requested user, conversation, message, or resource does not exist in this tenant.' },
  { code: '409', title: 'Conflict', meaning: 'Duplicate resource (e.g., phone number, username, or contact already exists).' },
  { code: '429', title: 'Too Many Requests', meaning: 'Per-key or per-tenant rate limit exceeded. Back off and retry.' },
  { code: '500', title: 'Server Error', meaning: 'Unexpected internal error. Retry idempotent requests with exponential backoff.' },
];

export default function DocsTab({ scopes = [] }) {
  const apiBaseUrl = getApiBaseUrl();
  const openApiUrl = `${getApiOrigin()}/openapi.json`;
  const [copiedKey, setCopiedKey] = useState('');
  const [openApiStatus, setOpenApiStatus] = useState('checking'); // checking | live | fallback
  const [liveV1Count, setLiveV1Count] = useState(0);
  const [lang, setLang] = useState('node');

  useEffect(() => {
    let active = true;
    const loadOpenApi = async () => {
      try {
        const res = await fetch('/openapi.json');
        if (!res.ok) throw new Error('OpenAPI unavailable');
        const spec = await res.json();
        const paths = Object.keys(spec?.paths || {}).filter((p) => p.startsWith('/api/v1/'));
        if (active && paths.length > 0) {
          setLiveV1Count(paths.length);
          setOpenApiStatus('live');
          return;
        }
      } catch {
        // Fallback to bundled catalog derived from backend/app/api/v1.py
      }
      if (active) setOpenApiStatus('fallback');
    };
    loadOpenApi();
    return () => {
      active = false;
    };
  }, []);

  const handleCopy = (text, id) => {
    navigator.clipboard?.writeText(text);
    setCopiedKey(id);
    setTimeout(() => setCopiedKey((prev) => (prev === id ? '' : prev)), 2000);
  };

  const groups = Array.from(new Set(V1_ENDPOINTS_CATALOG.map((e) => e.group)));

  const nodeExample = `const BASE_URL = "${apiBaseUrl}";
const API_KEY = process.env.CONFAB_API_KEY; // cfb_test_YOUR_API_KEY (server-side only)

async function listUsers() {
  const res = await fetch(\`\${BASE_URL}/v1/users?limit=10\`, {
    headers: {
      "X-Confab-API-Key": API_KEY,
      "Content-Type": "application/json",
    },
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(\`Confab API error \${res.status}: \${err.detail || res.statusText}\`);
  }
  return res.json();
}

listUsers().then(console.log).catch(console.error);`;

  const pythonExample = `import os
import requests

BASE_URL = "${apiBaseUrl}"
API_KEY = os.environ["CONFAB_API_KEY"]  # cfb_test_YOUR_API_KEY (server-side only)

def list_users(limit=10):
    resp = requests.get(
        f"{BASE_URL}/v1/users",
        params={"limit": limit},
        headers={"X-Confab-API-Key": API_KEY},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()

if __name__ == "__main__":
    print(list_users())`;

  const curlExample = `curl -sS -H "X-Confab-API-Key: cfb_test_YOUR_API_KEY" \\
  "${apiBaseUrl}/v1/users?limit=10"`;

  return (
    <div className="space-y-6">
      {/* Header Banner */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-6">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex items-center gap-2">
              <BookOpen className="w-5 h-5 text-[var(--accent)]" />
              <h2 className="text-base font-semibold text-[var(--text-primary)]">Confab API v1 Reference</h2>
              <span
                className={`text-[10px] font-medium px-2 py-0.5 rounded-full ${
                  openApiStatus === 'live'
                    ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400'
                    : 'bg-[var(--bg-hover)] text-[var(--text-muted)]'
                }`}
              >
                {openApiStatus === 'live'
                  ? `OpenAPI Live (${liveV1Count} v1 paths)`
                  : 'Built-in Reference'}
              </span>
            </div>
            <p className="text-xs text-[var(--text-secondary)] max-w-2xl leading-relaxed">
              Authenticate server-to-server calls to <code>/api/v1/*</code> using the{' '}
              <code>X-Confab-API-Key</code> header. All data is strictly scoped to the tenant that owns the API key.
            </p>
          </div>
          <a
            href={openApiUrl}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)] text-xs font-medium text-[var(--text-primary)] hover:border-[var(--accent)] transition-colors"
          >
            OpenAPI JSON <ExternalLink className="w-3.5 h-3.5" />
          </a>
        </div>

        <div className="mt-4 grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
          <div className="p-3.5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)] flex items-center justify-between gap-2">
            <div className="min-w-0">
              <p className="text-[11px] text-[var(--text-muted)]">Base URL</p>
              <code className="font-mono text-[var(--text-primary)] break-all">{apiBaseUrl}</code>
            </div>
            <button
              onClick={() => handleCopy(apiBaseUrl, 'base-url')}
              className="p-1.5 rounded-lg hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] cursor-pointer shrink-0"
              title="Copy Base URL"
            >
              {copiedKey === 'base-url' ? <Check className="w-4 h-4 text-emerald-500" /> : <Copy className="w-4 h-4" />}
            </button>
          </div>
          <div className="p-3.5 rounded-xl border border-[var(--border-color)] bg-[var(--bg-main)] flex items-center gap-2.5">
            <Shield className="w-4 h-4 text-amber-500 shrink-0" />
            <div>
              <p className="text-[11px] text-[var(--text-muted)]">Authentication Header</p>
              <code className="font-mono text-[var(--text-primary)]">X-Confab-API-Key: cfb_live_... | cfb_test_...</code>
            </div>
          </div>
        </div>
      </div>

      {/* Code Examples */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] p-5 space-y-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">Quick Start Examples</h3>
          <div className="flex items-center gap-1.5">
            {[
              { id: 'node', label: 'Node.js' },
              { id: 'python', label: 'Python' },
              { id: 'curl', label: 'cURL' },
            ].map((tab) => (
              <button
                key={tab.id}
                onClick={() => setLang(tab.id)}
                className={`px-3 py-1 rounded-lg text-xs font-medium transition-colors cursor-pointer ${
                  lang === tab.id
                    ? 'bg-[var(--accent)] text-white'
                    : 'bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                }`}
              >
                {tab.label}
              </button>
            ))}
          </div>
        </div>
        <CodeBlock
          id={`code-${lang}`}
          copiedKey={copiedKey}
          onCopy={handleCopy}
          code={lang === 'node' ? nodeExample : lang === 'python' ? pythonExample : curlExample}
        />
      </div>

      {/* Scopes Reference */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-hidden">
        <div className="px-5 py-4 border-b border-[var(--border-color)] flex items-center justify-between">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">Available API Scopes</h3>
          <span className="text-xs text-[var(--text-muted)]">Live from GET /api/developer/scopes</span>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[var(--bg-secondary)] border-b border-[var(--border-color)] text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
              <tr>
                <th className="px-5 py-3 font-semibold">Scope</th>
                <th className="px-5 py-3 font-semibold">Description</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {scopes.map((s) => (
                <tr key={s.scope}>
                  <td className="px-5 py-3 font-mono font-semibold text-[var(--text-primary)] whitespace-nowrap">
                    {s.scope}
                  </td>
                  <td className="px-5 py-3 text-[var(--text-secondary)]">{s.description}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Endpoints Reference */}
      <div className="space-y-4">
        <h3 className="text-sm font-semibold text-[var(--text-primary)]">API Endpoints</h3>
        {groups.map((group) => (
          <div key={group} className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-hidden">
            <div className="px-5 py-3 bg-[var(--bg-secondary)] border-b border-[var(--border-color)] text-xs font-semibold text-[var(--text-primary)]">
              {group}
            </div>
            <div className="divide-y divide-[var(--border-subtle)]">
              {V1_ENDPOINTS_CATALOG.filter((e) => e.group === group).map((ep) => (
                <div key={`${ep.method}-${ep.path}`} className="p-5 space-y-3">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2.5">
                      <span className={`px-2 py-0.5 rounded font-mono text-[11px] font-semibold ${getMethodBadgeClass(ep.method)}`}>
                        {ep.method}
                      </span>
                      <code className="text-xs font-mono font-semibold text-[var(--text-primary)]">
                        /api{ep.path}
                      </code>
                    </div>
                    <code className="text-[11px] px-2 py-0.5 rounded-full bg-[var(--accent-light)] text-[var(--text-primary)]">
                      scope: {ep.scope}
                    </code>
                  </div>
                  <p className="text-xs text-[var(--text-secondary)]">{ep.summary}</p>
                  <div className="grid grid-cols-1 lg:grid-cols-2 gap-3">
                    {ep.bodyExample && (
                      <div>
                        <p className="text-[10px] uppercase tracking-wider font-semibold text-[var(--text-muted)] mb-1">
                          Request Body Example
                        </p>
                        <pre className="p-3 rounded-xl bg-[var(--bg-secondary)] border border-[var(--border-color)] text-[11px] font-mono overflow-x-auto text-[var(--text-primary)]">
                          {JSON.stringify(ep.bodyExample, null, 2)}
                        </pre>
                      </div>
                    )}
                    {ep.responseExample && (
                      <div className={ep.bodyExample ? '' : 'lg:col-span-2'}>
                        <p className="text-[10px] uppercase tracking-wider font-semibold text-[var(--text-muted)] mb-1">
                          Response Example
                        </p>
                        <pre className="p-3 rounded-xl bg-[var(--bg-secondary)] border border-[var(--border-color)] text-[11px] font-mono overflow-x-auto text-[var(--text-primary)]">
                          {JSON.stringify(ep.responseExample, null, 2)}
                        </pre>
                      </div>
                    )}
                  </div>
                </div>
              ))}
            </div>
          </div>
        ))}
      </div>

      {/* Error Handling */}
      <div className="rounded-2xl border border-[var(--border-color)] bg-[var(--bg-card)] overflow-hidden">
        <div className="px-5 py-4 border-b border-[var(--border-color)]">
          <h3 className="text-sm font-semibold text-[var(--text-primary)]">Error Handling</h3>
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-xs">
            <thead className="bg-[var(--bg-secondary)] border-b border-[var(--border-color)] text-[11px] uppercase tracking-wider text-[var(--text-muted)]">
              <tr>
                <th className="px-5 py-3 font-semibold">HTTP Status</th>
                <th className="px-5 py-3 font-semibold">Title</th>
                <th className="px-5 py-3 font-semibold">Description</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-[var(--border-subtle)]">
              {ERROR_CODES.map((err) => (
                <tr key={err.code}>
                  <td className="px-5 py-3 font-mono font-semibold text-[var(--text-primary)]">{err.code}</td>
                  <td className="px-5 py-3 font-medium text-[var(--text-primary)] whitespace-nowrap">{err.title}</td>
                  <td className="px-5 py-3 text-[var(--text-secondary)]">{err.meaning}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>
    </div>
  );
}
