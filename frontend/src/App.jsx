import React from 'react';
import { BrowserRouter, Routes, Route, Navigate } from 'react-router-dom';
import { ThemeProvider } from './context/ThemeContext';
import { TenantProvider } from './context/TenantContext';
import { AuthProvider, useAuth } from './context/AuthContext';
import { SocketProvider } from './context/SocketContext';

import WelcomePage from './pages/WelcomePage';
import LoginPage from './pages/LoginPage';
import RegisterPage from './pages/RegisterPage';
import OtpVerifyPage from './pages/OtpVerifyPage';
import ForgotPasswordPage from './pages/ForgotPasswordPage';
import ChatDashboard from './pages/ChatDashboard';
import DeveloperPortalPage from './pages/DeveloperPortalPage';
import TenantAdminPage from './pages/TenantAdminPage';
import TenantBillingPage from './pages/TenantBillingPage';
import PlatformBillingPage from './pages/PlatformBillingPage';
import AppLogo from './components/common/AppLogo';

function ProtectedRoute({ children }) {
  const { isAuthenticated, loading } = useAuth();

  if (loading) {
    return (
      <div className="min-h-[100dvh] w-full flex items-center justify-center bg-[var(--bg-main)] text-[var(--text-muted)] text-sm p-4">
        <div className="flex flex-col items-center space-y-3">
          <AppLogo className="w-16 h-16 drop-shadow-lg animate-pulse" />
          <div className="w-8 h-8 border-[3px] border-[var(--accent)] border-t-transparent rounded-full animate-spin" />
          <p className="font-semibold text-xs text-[var(--accent)]">LAX360 MEETINGS</p>
        </div>
      </div>
    );
  }

  if (!isAuthenticated) {
    return <Navigate to="/welcome" replace />;
  }

  return children;
}

export default function App() {
  return (
    <ThemeProvider>
      <TenantProvider>
      <AuthProvider>
        <SocketProvider>
          <BrowserRouter>
            <Routes>
              {/* Public Pages */}
              <Route path="/welcome" element={<WelcomePage />} />
              <Route path="/login" element={<LoginPage />} />
              <Route path="/register" element={<RegisterPage />} />
              <Route path="/verify-otp" element={<OtpVerifyPage />} />
              <Route path="/forgot-password" element={<ForgotPasswordPage />} />

              {/* Protected Dashboard & Meeting Links */}
              <Route
                path="/"
                element={
                  <ProtectedRoute>
                    <ChatDashboard />
                  </ProtectedRoute>
                }
              />
              <Route
                path="/meet/:code"
                element={
                  <ProtectedRoute>
                    <ChatDashboard />
                  </ProtectedRoute>
                }
              />
              <Route
                path="/developer"
                element={
                  <ProtectedRoute>
                    <DeveloperPortalPage />
                  </ProtectedRoute>
                }
              />
              <Route
                path="/admin"
                element={
                  <ProtectedRoute>
                    <TenantAdminPage />
                  </ProtectedRoute>
                }
              />
              <Route
                path="/billing"
                element={
                  <ProtectedRoute>
                    <TenantBillingPage />
                  </ProtectedRoute>
                }
              />
              <Route
                path="/platform/billing"
                element={
                  <ProtectedRoute>
                    <PlatformBillingPage />
                  </ProtectedRoute>
                }
              />

              {/* Fallback */}
              <Route path="*" element={<Navigate to="/" replace />} />
            </Routes>
          </BrowserRouter>
        </SocketProvider>
      </AuthProvider>
      </TenantProvider>
    </ThemeProvider>
  );
}
