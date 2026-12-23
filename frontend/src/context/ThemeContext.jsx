import React, { createContext, useContext, useState, useEffect } from 'react';
import api from '../services/api';

const ThemeContext = createContext();

export const THEMES = [
  { id: 'bw', name: 'Black & White', color: '#ffffff', accent: '#111111' },
  { id: 'light', name: 'Premium Light', color: '#ffffff', accent: '#059669' },
  { id: 'night', name: 'Night Mode', color: '#09090b', accent: '#10b981' },
  { id: 'ocean', name: 'Ocean Blue', color: '#081220', accent: '#0284c7' },
  { id: 'lavender', name: 'Lavender', color: '#130e1e', accent: '#9333ea' },
  { id: 'forest', name: 'Forest Green', color: '#0a1510', accent: '#059669' },
  { id: 'system', name: 'System Default', color: '#e4e4e7', accent: '#52525b' },
  { id: 'custom', name: 'Tenant Custom', color: '#f4f4f5', accent: '#111111' },
];

function resolveEffectiveTheme(selectedTheme) {
  if (selectedTheme !== 'system') return selectedTheme;
  if (typeof window !== 'undefined' && window.matchMedia?.('(prefers-color-scheme: dark)').matches) {
    return 'night';
  }
  return 'light';
}

export function ThemeProvider({ children }) {
  const [theme, setTheme] = useState(() => {
    const hasToken = localStorage.getItem('confab_access_token');
    if (!hasToken) return 'bw';
    return localStorage.getItem('confab_theme') || 'bw';
  });

  useEffect(() => {
    const effective = resolveEffectiveTheme(theme);
    document.documentElement.setAttribute('data-theme', effective);
    localStorage.setItem('confab_theme', theme);
    window.dispatchEvent(new CustomEvent('confab:theme-changed', { detail: effective }));
  }, [theme]);

  useEffect(() => {
    if (theme !== 'system' || !window.matchMedia) return;
    const mq = window.matchMedia('(prefers-color-scheme: dark)');
    const handler = () => {
      document.documentElement.setAttribute('data-theme', mq.matches ? 'night' : 'light');
    };
    mq.addEventListener?.('change', handler);
    return () => mq.removeEventListener?.('change', handler);
  }, [theme]);

  useEffect(() => {
    const handleExternalTheme = (e) => {
      if (e.detail && e.detail !== theme) {
        setTheme(e.detail);
      }
    };
    window.addEventListener('confab:theme-changed-external', handleExternalTheme);
    return () => window.removeEventListener('confab:theme-changed-external', handleExternalTheme);
  }, [theme]);

  const switchTheme = async (newTheme) => {
    setTheme(newTheme);
    const effective = resolveEffectiveTheme(newTheme);
    document.documentElement.setAttribute('data-theme', effective);
    localStorage.setItem('confab_theme', newTheme);
    try {
      if (localStorage.getItem('confab_access_token')) {
        await api.put('/users/theme', { theme: newTheme });
      }
    } catch {
      // ignore
    }
  };

  return (
    <ThemeContext.Provider value={{ theme, switchTheme, THEMES }}>
      {children}
    </ThemeContext.Provider>
  );
}

export const useTheme = () => useContext(ThemeContext);
