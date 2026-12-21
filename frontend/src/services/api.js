import axios from 'axios';

// Normalize API Base URL
// Works if VITE_API_URL is undefined, "/api", "https://chatbox-confab.onrender.com", or "https://chatbox-confab.onrender.com/api"
const getBaseURL = () => {
  const envUrl = import.meta.env.VITE_API_URL;
  if (!envUrl) return '/api';
  const trimmed = envUrl.trim().replace(/\/+$/, '');
  if (trimmed.endsWith('/api')) return trimmed;
  return `${trimmed}/api`;
};

const api = axios.create({
  baseURL: getBaseURL(),
  headers: {
    'Content-Type': 'application/json',
  },
});

// Request Interceptor: Attach JWT Token
api.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('confab_access_token');
    if (token) {
      config.headers.Authorization = `Bearer ${token}`;
    }
    return config;
  },
  (error) => Promise.reject(error)
);

// Response Interceptor: Handle Token Refresh on 401
api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const originalRequest = error.config;
    if (error.response?.status === 401 && !originalRequest._retry) {
      originalRequest._retry = true;
      const refreshToken = localStorage.getItem('confab_refresh_token');
      if (refreshToken) {
        try {
          const res = await axios.post(`${getBaseURL()}/auth/refresh`, { refresh_token: refreshToken });
          const { access_token, refresh_token: newRefresh } = res.data;
          localStorage.setItem('confab_access_token', access_token);
          if (newRefresh) localStorage.setItem('confab_refresh_token', newRefresh);
          window.dispatchEvent(new CustomEvent('confab:token-refreshed', { detail: access_token }));
          originalRequest.headers.Authorization = `Bearer ${access_token}`;
          return api(originalRequest);
        } catch (refreshErr) {
          localStorage.removeItem('confab_access_token');
          localStorage.removeItem('confab_refresh_token');
          localStorage.removeItem('confab_user');
          window.location.href = '/login';
        }
      } else {
        localStorage.removeItem('confab_access_token');
        localStorage.removeItem('confab_refresh_token');
        localStorage.removeItem('confab_user');
      }
    }
    return Promise.reject(error);
  }
);

export default api;
