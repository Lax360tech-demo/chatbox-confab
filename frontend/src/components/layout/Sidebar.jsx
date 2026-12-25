import React from 'react';
import { useNavigate } from 'react-router-dom';
import {
  MessageSquare,
  Users,
  Video,
  Bell,
  Settings,
  TerminalSquare,
} from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import Avatar from '../common/Avatar';
import AppLogo from '../common/AppLogo';
import SignatureEmoji from '../common/SignatureEmoji';

const DEVELOPER_ROLES = new Set(['api_key_manager', 'tenant_admin', 'platform_admin']);

export default function Sidebar({
  activeTab,
  setActiveTab,
  unreadTotal = 0,
  unreadNotifications = 0,
}) {
  const { user, logout } = useAuth();
  const navigate = useNavigate();
  const canAccessDeveloper = DEVELOPER_ROLES.has(String(user?.role || '').toLowerCase());

  const navItems = [
    { id: 'chats', label: 'Chats', icon: MessageSquare, badge: unreadTotal > 0 ? unreadTotal : null },
    { id: 'contacts', label: 'Contacts', icon: Users },
    { id: 'meetings', label: 'Meetings', icon: Video },
  ];

  return (
    <aside className="w-14 sm:w-16 md:w-20 h-full bg-[var(--bg-sidebar)] border-r border-[var(--border-color)] flex flex-col items-center justify-between py-3 sm:py-4 select-none shrink-0 z-20">
      {/* Top Logo */}
      <div className="flex flex-col items-center space-y-3 sm:space-y-4">
        <button
          onClick={() => setActiveTab('chats')}
          className="w-10 h-10 sm:w-12 sm:h-12 rounded-2xl flex items-center justify-center transition-transform hover:scale-105 cursor-pointer relative group"
          title="Lax360 Meetings - Connect Beyond Conversations"
        >
          <AppLogo className="w-9 h-9 sm:w-11 sm:h-11 drop-shadow-md group-hover:scale-105 transition-transform" />
          <div className="absolute -bottom-0.5 -right-0.5 w-2.5 h-2.5 sm:w-3 sm:h-3 bg-emerald-400 rounded-full border-2 border-[var(--bg-sidebar)]" />
        </button>

        {/* Navigation Items */}
        <nav className="flex flex-col items-center space-y-1.5 sm:space-y-2 mt-2 sm:mt-4">
          {navItems.map((item) => {
            const Icon = item.icon;
            const isActive = activeTab === item.id;
            return (
              <button
                key={item.id}
                onClick={() => setActiveTab(item.id)}
                className={`relative w-10 h-10 sm:w-12 sm:h-12 rounded-2xl flex items-center justify-center transition-all cursor-pointer group ${
                  isActive
                    ? 'bg-[var(--accent)] text-white shadow-md shadow-[var(--accent)]/30'
                    : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
                }`}
                title={item.label}
              >
                <Icon size={22} className={`${isActive ? 'scale-110' : 'group-hover:scale-110'} transition-transform`} />
                {item.badge && (
                  <span className="absolute -top-1 -right-1 min-w-[20px] h-5 px-1 bg-rose-500 text-white text-[11px] font-bold rounded-full flex items-center justify-center ring-2 ring-[var(--bg-sidebar)]">
                    {item.badge}
                  </span>
                )}
                {/* Active indicator bar */}
                {isActive && (
                  <span className="absolute -left-2 top-3 bottom-3 w-1 bg-white rounded-r-full" />
                )}
              </button>
            );
          })}
        </nav>
      </div>

      {/* Bottom Notifications, Profile & Settings */}
      <div className="flex flex-col items-center space-y-2">
        {/* Notifications Bell */}
        <button
          onClick={() => setActiveTab('notifications')}
          className={`relative w-12 h-12 rounded-2xl flex items-center justify-center transition-all cursor-pointer ${
            activeTab === 'notifications'
              ? 'bg-[var(--accent)] text-white shadow-md shadow-[var(--accent)]/30'
              : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
          }`}
          title="Notifications"
        >
          <Bell size={22} />
          {unreadNotifications > 0 && (
            <span className="absolute -top-1 -right-1 min-w-[20px] h-5 px-1 bg-rose-500 text-white text-[11px] font-bold rounded-full flex items-center justify-center ring-2 ring-[var(--bg-sidebar)]">
              {unreadNotifications > 99 ? '99+' : unreadNotifications}
            </span>
          )}
        </button>

        {/* Settings button */}
        <button
          onClick={() => setActiveTab('settings')}
          className={`w-12 h-12 rounded-2xl flex items-center justify-center transition-all cursor-pointer ${
            activeTab === 'settings'
              ? 'bg-[var(--accent)] text-white shadow-md'
              : 'text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]'
          }`}
          title="Settings"
        >
          <Settings size={22} />
        </button>

        {/* Developer Dashboard (authorized roles only) */}
        {canAccessDeveloper && (
          <button
            onClick={() => navigate('/developer')}
            className="w-12 h-12 rounded-2xl flex items-center justify-center transition-all cursor-pointer text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)]"
            title="Developer Dashboard"
            aria-label="Developer Dashboard"
          >
            <TerminalSquare size={22} />
          </button>
        )}

        {/* User Profile Avatar */}
        <button
          onClick={() => setActiveTab('profile')}
          className={`relative p-0.5 rounded-full transition-transform hover:scale-105 cursor-pointer ${
            activeTab === 'profile' ? 'ring-2 ring-[var(--accent)]' : ''
          }`}
          title={`${user?.full_name || 'My Profile'} ${user?.signature_emoji || ''}`}
        >
          <Avatar
            src={user?.profile_picture}
            name={user?.full_name}
            size="sm"
            isOnline={true}
          />
        </button>
      </div>
    </aside>
  );
}
