import React, { createContext, useContext, useState, useEffect, useCallback } from 'react';
import api from '../services/api';

const TenantContext = createContext(null);

const SAFE_HEX_RE = /^#[0-9a-fA-F]{6}$/;
const ALLOWED_FONTS = new Set(['Poppins', 'Inter', 'Roboto', 'DM Sans', 'System UI']);

function isSafeColor(val) {
  return typeof val === 'string' && SAFE_HEX_RE.test(val.trim());
}

function isSafeAssetUrl(val) {
  if (!val || typeof val !== 'string') return false;
  const trimmed = val.trim();
  if (trimmed.startsWith('/api/uploads/file/') || trimmed.startsWith('/uploads/')) {
    return !trimmed.includes('..') && !trimmed.includes('\\');
  }
  try {
    const parsed = new URL(trimmed);
    return parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

export function applyTenantBrandingTokens(tenantConfig) {
  if (!tenantConfig || typeof tenantConfig !== 'object') return;
  const root = document.documentElement;
  const branding = tenantConfig.branding || {};
  const themeCfg = tenantConfig.theme_config || {};
  const chatCfg = tenantConfig.chat_config || {};

  // Update page title safely (textContent/title only, never innerHTML)
  if (branding.app_name && typeof branding.app_name === 'string') {
    document.title = branding.app_name.slice(0, 100);
  }

  // Update favicon only for validated safe URLs
  if (isSafeAssetUrl(branding.favicon_url)) {
    let link = document.querySelector("link[rel~='icon']");
    if (!link) {
      link = document.createElement('link');
      link.rel = 'icon';
      document.head.appendChild(link);
    }
    link.href = branding.favicon_url;
  }

  // Apply validated font family token
  if (branding.font_family && ALLOWED_FONTS.has(branding.font_family)) {
    const stack =
      branding.font_family === 'System UI'
        ? '-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif'
        : `'${branding.font_family}', -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif`;
    root.style.setProperty('--tenant-font-family', stack);
  }

  // Apply safe validated hex color tokens for custom theme
  const customTokens = themeCfg.custom_tokens || {};
  const tokenMap = {
    accent: '--accent',
    accent_hover: '--accent-hover',
    bg_main: '--bg-main',
    bg_sidebar: '--bg-sidebar',
    bubble_me: '--bubble-me',
    bubble_me_text: '--bubble-me-text',
    bubble_other: '--bubble-other',
    bubble_other_text: '--bubble-other-text',
  };
  const currentTheme = root.getAttribute('data-theme');
  if (currentTheme === 'custom') {
    Object.entries(tokenMap).forEach(([key, cssVar]) => {
      if (isSafeColor(customTokens[key])) {
        root.style.setProperty(cssVar, customTokens[key]);
      }
    });
  } else {
    Object.values(tokenMap).forEach((cssVar) => root.style.removeProperty(cssVar));
  }

  // Chat layout attributes (safe allowlisted strings only)
  if (chatCfg.sidebar_layout) {
    root.setAttribute('data-sidebar-layout', String(chatCfg.sidebar_layout));
  }
  if (chatCfg.bubble_style) {
    root.setAttribute('data-bubble-style', String(chatCfg.bubble_style));
  }
}

export function TenantProvider({ children }) {
  const [tenant, setTenant] = useState(null);
  const [loading, setLoading] = useState(false);

  const loadTenantConfig = useCallback(async () => {
    setLoading(true);
    try {
      const hasToken = Boolean(localStorage.getItem('confab_access_token'));
      if (hasToken) {
        const res = await api.get('/tenants/current');
        setTenant(res.data);
        applyTenantBrandingTokens(res.data);
        return;
      }
      // Optional public slug resolution via ?tenant=<slug>
      const params = new URLSearchParams(window.location.search);
      const slug = params.get('tenant');
      if (slug && /^[a-z0-9-]{3,50}$/i.test(slug.trim())) {
        const res = await api.get(`/tenants/resolve/${encodeURIComponent(slug.trim().toLowerCase())}`);
        setTenant(res.data);
        applyTenantBrandingTokens(res.data);
      }
    } catch {
      // Fail safely to default LAX360 UI styling
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadTenantConfig();
  }, [loadTenantConfig]);

  useEffect(() => {
    const onThemeChange = () => {
      if (tenant) applyTenantBrandingTokens(tenant);
    };
    window.addEventListener('confab:theme-changed', onThemeChange);
    return () => window.removeEventListener('confab:theme-changed', onThemeChange);
  }, [tenant]);

  const isFeatureEnabled = useCallback(
    (featureKey) => {
      const features = tenant?.features;
      if (!features || typeof features !== 'object') return true;
      if (featureKey in features && features[featureKey] === false) return false;
      return true;
    },
    [tenant]
  );

  const value = {
    tenant,
    loading,
    branding: tenant?.branding || {},
    themeConfig: tenant?.theme_config || {},
    chatConfig: tenant?.chat_config || {},
    features: tenant?.features || {},
    isFeatureEnabled,
    refreshTenant: loadTenantConfig,
    setTenant,
  };

  return <TenantContext.Provider value={value}>{children}</TenantContext.Provider>;
}

export const useTenant = () => useContext(TenantContext) || {
  tenant: null,
  loading: false,
  branding: {},
  themeConfig: {},
  chatConfig: {},
  features: {},
  isFeatureEnabled: () => true,
  refreshTenant: async () => {},
  setTenant: () => {},
};
