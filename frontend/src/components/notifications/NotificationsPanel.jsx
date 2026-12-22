import React, { useState } from 'react';
import {
  Bell,
  BellRing,
  Calendar,
  Video,
  CheckCheck,
  Trash2,
  X,
  Clock,
  ArrowRight,
  Volume2,
  VolumeX,
} from 'lucide-react';
import Avatar from '../common/Avatar';
import SignatureEmoji from '../common/SignatureEmoji';
import { formatTime } from '../../utils/formatters';
import {
  isNotificationSoundEnabled,
  setNotificationSoundEnabled,
  playMeetingNotificationSound,
} from '../../utils/notificationSound';

function formatScheduledLabel(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d.toLocaleString([], {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export default function NotificationsPanel({
  notifications = [],
  unreadCount = 0,
  onClose,
  onMarkRead,
  onMarkAllRead,
  onDelete,
  onClearAll,
  onOpenMeeting,
}) {
  const [browserPerm, setBrowserPerm] = useState(
    typeof window !== 'undefined' && 'Notification' in window
      ? Notification.permission
      : 'unsupported'
  );
  const [soundOn, setSoundOn] = useState(() => isNotificationSoundEnabled());

  const handleEnableBrowserAlerts = async () => {
    if (typeof window === 'undefined' || !('Notification' in window)) return;
    try {
      const result = await Notification.requestPermission();
      setBrowserPerm(result);
      if (result === 'granted') {
        playMeetingNotificationSound({ force: true });
      }
    } catch {}
  };

  const handleToggleSound = () => {
    const next = !soundOn;
    setSoundOn(next);
    setNotificationSoundEnabled(next);
    if (next) playMeetingNotificationSound({ force: true });
  };

  return (
    <div className="w-full h-full flex flex-col bg-[var(--bg-secondary)] overflow-hidden">
      {/* Header */}
      <div className="p-4 border-b border-[var(--border-subtle)] space-y-3 shrink-0">
        <div className="flex items-center justify-between">
          <div className="flex items-center space-x-2">
            <Bell size={20} className="text-[var(--accent)]" />
            <h2 className="text-[20px] font-bold tracking-tight text-[var(--accent)]">
              Notifications
            </h2>
            {unreadCount > 0 && (
              <span className="min-w-[20px] h-5 px-1.5 rounded-full bg-rose-500 text-white text-[10px] font-bold flex items-center justify-center">
                {unreadCount}
              </span>
            )}
          </div>
          {onClose && (
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-xl text-[var(--text-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
              title="Close"
            >
              <X size={18} />
            </button>
          )}
        </div>

        {/* Actions row */}
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center space-x-3">
            <button
              type="button"
              disabled={unreadCount === 0}
              onClick={onMarkAllRead}
              className="text-[11px] font-semibold text-[var(--accent)] hover:underline disabled:opacity-40 flex items-center space-x-1 cursor-pointer"
            >
              <CheckCheck size={14} />
              <span>Mark all read</span>
            </button>

            <button
              type="button"
              onClick={handleToggleSound}
              className="text-[11px] font-semibold text-[var(--text-secondary)] hover:text-[var(--accent)] flex items-center space-x-1 cursor-pointer"
              title={soundOn ? 'Mute notification sound' : 'Unmute notification sound'}
            >
              {soundOn ? <Volume2 size={14} /> : <VolumeX size={14} className="text-rose-400" />}
              <span>{soundOn ? 'Sound On' : 'Muted'}</span>
            </button>
          </div>

          {notifications.length > 0 && (
            <button
              type="button"
              onClick={onClearAll}
              className="text-[11px] font-semibold text-rose-400 hover:underline flex items-center space-x-1 cursor-pointer"
            >
              <Trash2 size={13} />
              <span>Clear all</span>
            </button>
          )}
        </div>

        {/* Optional browser desktop alert toggle */}
        {browserPerm === 'default' && (
          <button
            type="button"
            onClick={handleEnableBrowserAlerts}
            className="w-full py-2 px-3 rounded-xl bg-[var(--accent-light)] border border-[var(--accent)]/30 text-[var(--accent)] text-[11px] font-semibold flex items-center justify-center space-x-1.5 hover:bg-[var(--accent)] hover:text-white transition-colors cursor-pointer"
          >
            <BellRing size={14} />
            <span>Enable desktop meeting alerts</span>
          </button>
        )}
      </div>

      {/* Notification List */}
      <div className="flex-1 overflow-y-auto divide-y divide-[var(--border-subtle)]">
        {notifications.length === 0 ? (
          <div className="flex flex-col items-center justify-center p-10 text-center text-[var(--text-muted)]">
            <Bell size={34} className="mb-2 opacity-40" />
            <p className="text-sm font-semibold text-[var(--text-secondary)]">You're all caught up</p>
            <p className="text-xs mt-1">
              Scheduled meetings and team alerts will appear here in real time.
            </p>
          </div>
        ) : (
          notifications.map((n) => {
            const isMeeting = n.type?.startsWith('meeting_');
            const isLive = n.type === 'meeting_started';
            const schedLabel = formatScheduledLabel(n.scheduled_at);

            return (
              <div
                key={n.id}
                onClick={() => !n.is_read && onMarkRead(n.id)}
                className={`p-3.5 transition-colors relative group ${
                  n.is_read
                    ? 'hover:bg-[var(--bg-hover)]'
                    : 'bg-[var(--accent-light)]/60 hover:bg-[var(--accent-light)] border-l-4 border-[var(--accent)]'
                }`}
              >
                <div className="flex items-start gap-3">
                  <div className="relative shrink-0 mt-0.5">
                    {n.host_avatar ? (
                      <Avatar src={n.host_avatar} name={n.host_name} size="sm" />
                    ) : (
                      <div
                        className={`w-9 h-9 rounded-xl flex items-center justify-center ${
                          isLive
                            ? 'bg-rose-500/15 text-rose-400'
                            : 'bg-[var(--accent)]/15 text-[var(--accent)]'
                        }`}
                      >
                        {isLive ? <Video size={18} /> : <Calendar size={18} />}
                      </div>
                    )}
                    {!n.is_read && (
                      <span className="absolute -top-0.5 -right-0.5 w-2.5 h-2.5 rounded-full bg-rose-500 ring-2 ring-[var(--bg-secondary)]" />
                    )}
                  </div>

                  <div className="flex-1 min-w-0 space-y-1">
                    <div className="flex items-start justify-between gap-2">
                      <p className="text-xs font-bold text-[var(--text-primary)] leading-snug">
                        {n.title}{' '}
                        {n.host_emoji && <SignatureEmoji emoji={n.host_emoji} />}
                      </p>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onDelete(n.id);
                        }}
                        className="opacity-0 group-hover:opacity-100 p-1 rounded-lg text-[var(--text-muted)] hover:text-rose-400 hover:bg-rose-500/10 transition-all cursor-pointer shrink-0"
                        title="Delete notification"
                      >
                        <Trash2 size={12} />
                      </button>
                    </div>

                    {n.meeting_title && (
                      <p className="text-xs font-semibold text-[var(--accent)] truncate">
                        {n.meeting_title}
                      </p>
                    )}

                    <p className="text-[11px] text-[var(--text-secondary)] leading-relaxed break-words">
                      {n.message}
                    </p>

                    {schedLabel && (
                      <div className="flex items-center space-x-1.5 text-[10px] text-[var(--text-muted)] pt-0.5">
                        <Clock size={11} />
                        <span>{schedLabel}</span>
                        {n.duration_minutes ? <span>• {n.duration_minutes}m</span> : null}
                      </div>
                    )}

                    <div className="flex items-center justify-between pt-1.5">
                      <span className="text-[10px] text-[var(--text-muted)]">
                        {formatTime(n.created_at)}
                      </span>
                      {isMeeting && n.meeting_code && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            if (!n.is_read) onMarkRead(n.id);
                            onOpenMeeting(n.meeting_code);
                          }}
                          className="px-2.5 py-1 rounded-lg bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-[10px] font-bold flex items-center space-x-1 cursor-pointer transition-colors"
                        >
                          <span>{isLive ? 'Join Now' : 'View / Join'}</span>
                          <ArrowRight size={11} />
                        </button>
                      )}
                    </div>
                  </div>
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
}
