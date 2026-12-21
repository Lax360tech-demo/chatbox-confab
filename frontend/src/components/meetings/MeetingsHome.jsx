import React, { useState } from 'react';
import {
  Video,
  Calendar,
  Keyboard,
  ArrowRight,
  Copy,
  Check,
  Clock,
  Users,
  MonitorUp,
  Hand,
  MessageSquare,
  Sparkles,
} from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import api from '../../services/api';

function formatScheduleBadge(iso) {
  if (!iso) return 'Flexible time';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'Scheduled';
  return d.toLocaleString([], {
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

export default function MeetingsHome({
  meetings = [],
  onStartInstant,
  onOpenSchedule,
  onJoinMeeting,
  startingInstant = false,
}) {
  const { user } = useAuth();
  const [joinInput, setJoinInput] = useState('');
  const [joinError, setJoinError] = useState('');
  const [joiningCode, setJoiningCode] = useState(false);
  const [copiedCode, setCopiedCode] = useState('');

  const liveMeetings = meetings.filter((m) => m.status === 'live');
  const upcomingMeetings = meetings.filter((m) => m.status === 'scheduled').slice(0, 4);

  const handleJoinByCode = async (e) => {
    e.preventDefault();
    const raw = joinInput.trim();
    if (!raw) return;
    setJoiningCode(true);
    setJoinError('');
    try {
      let code = raw;
      if (raw.includes('/meet/')) {
        code = raw.split('/meet/')[1].split('?')[0].split('#')[0].replace(/\/+$/, '');
      }
      const res = await api.get(`/meetings/${encodeURIComponent(code)}`);
      if (res.data.status === 'ended') {
        setJoinError('This meeting has already ended.');
        return;
      }
      setJoinInput('');
      onJoinMeeting(res.data);
    } catch (err) {
      setJoinError(err.response?.data?.detail || 'Meeting not found. Check the code or link.');
    } finally {
      setJoiningCode(false);
    }
  };

  const handleCopy = (code) => {
    navigator.clipboard?.writeText(`${window.location.origin}/meet/${code}`);
    setCopiedCode(code);
    setTimeout(() => setCopiedCode(''), 2000);
  };

  return (
    <div className="flex-1 h-full overflow-y-auto p-6 sm:p-10 bg-[var(--bg-main)]">
      <div className="max-w-4xl mx-auto space-y-8">
        {/* Hero Section (Google Meet & Microsoft Teams inspired) */}
        <div className="relative overflow-hidden rounded-3xl bg-[var(--bg-secondary)] border border-[var(--border-color)] p-7 sm:p-9 shadow-sm">
          <div className="absolute -top-24 -right-24 w-72 h-72 bg-[var(--accent)]/12 rounded-full blur-3xl pointer-events-none" />

          <div className="relative z-10 max-w-2xl space-y-4">
            <div className="inline-flex items-center space-x-2 px-3 py-1 rounded-full bg-[var(--accent-light)] text-[var(--accent)] text-[11px] font-bold uppercase tracking-wider">
              <Sparkles size={13} />
              <span>Lax360 Meetings</span>
            </div>

            <h1 className="text-3xl sm:text-4xl font-black tracking-tight text-[var(--text-primary)] leading-tight">
              Video meetings built for everyone, {user?.full_name?.split(' ')[0] || 'there'}.
            </h1>

            <p className="text-sm text-[var(--text-secondary)] leading-relaxed">
              Launch instant HD rooms, schedule team syncs with invite links, share your screen, raise hands, react live, and chat in real time.
            </p>

            {/* Primary Actions Bar */}
            <div className="flex flex-col sm:flex-row items-stretch sm:items-center gap-3 pt-2">
              <button
                type="button"
                disabled={startingInstant}
                onClick={onStartInstant}
                className="px-5 py-3 rounded-2xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-sm font-bold shadow-lg shadow-[var(--accent)]/25 flex items-center justify-center space-x-2 transition-transform hover:scale-[1.02] disabled:opacity-60 cursor-pointer shrink-0"
              >
                <Video size={18} />
                <span>{startingInstant ? 'Starting...' : 'New Meeting'}</span>
              </button>

              <button
                type="button"
                onClick={onOpenSchedule}
                className="px-5 py-3 rounded-2xl bg-[var(--bg-card)] hover:bg-[var(--bg-hover)] text-[var(--text-primary)] border border-[var(--border-color)] text-sm font-semibold flex items-center justify-center space-x-2 transition-colors cursor-pointer shrink-0"
              >
                <Calendar size={18} className="text-[var(--accent)]" />
                <span>Schedule</span>
              </button>
            </div>

            {/* Join with Code or Link */}
            <form onSubmit={handleJoinByCode} className="pt-2 flex flex-col sm:flex-row gap-2.5 max-w-lg">
              <div className="relative flex-1">
                <Keyboard
                  size={16}
                  className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[var(--text-muted)]"
                />
                <input
                  type="text"
                  placeholder="Enter a meeting code or link (e.g., abc-defg-hij)"
                  value={joinInput}
                  onChange={(e) => {
                    setJoinInput(e.target.value);
                    if (joinError) setJoinError('');
                  }}
                  className="w-full pl-10 pr-4 py-2.5 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-sm text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
                />
              </div>
              <button
                type="submit"
                disabled={!joinInput.trim() || joiningCode}
                className="px-5 py-2.5 rounded-xl bg-[var(--bg-card)] hover:bg-[var(--accent)] hover:text-white text-[var(--accent)] border border-[var(--border-color)] text-sm font-bold flex items-center justify-center space-x-1.5 transition-colors disabled:opacity-40 cursor-pointer shrink-0"
              >
                <span>{joiningCode ? 'Finding...' : 'Join'}</span>
                <ArrowRight size={15} />
              </button>
            </form>
            {joinError && <p className="text-xs text-rose-400 font-medium">{joinError}</p>}
          </div>
        </div>

        {/* Live Now Section */}
        {liveMeetings.length > 0 && (
          <section className="space-y-3">
            <div className="flex items-center space-x-2">
              <span className="w-2.5 h-2.5 rounded-full bg-rose-500 animate-pulse" />
              <h2 className="text-sm font-bold text-[var(--text-primary)] uppercase tracking-wider">
                Live Now ({liveMeetings.length})
              </h2>
            </div>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {liveMeetings.map((m) => (
                <div
                  key={m.code}
                  className="p-4 rounded-2xl bg-[var(--bg-secondary)] border border-rose-500/30 flex flex-col justify-between space-y-4 shadow-sm"
                >
                  <div>
                    <div className="flex items-center justify-between gap-2">
                      <span className="inline-flex items-center space-x-1.5 px-2 py-0.5 rounded-full bg-rose-500/15 text-rose-400 text-[10px] font-bold uppercase tracking-wider">
                        <span className="w-1.5 h-1.5 rounded-full bg-rose-500 animate-pulse" />
                        <span>Live Meeting</span>
                      </span>
                      <span className="text-[11px] font-mono text-[var(--text-muted)]">{m.code}</span>
                    </div>
                    <h3 className="text-base font-bold text-[var(--text-primary)] mt-2 truncate">
                      {m.title}
                    </h3>
                    <div className="flex items-center space-x-3 mt-1 text-xs text-[var(--text-muted)]">
                      <span>Host: {m.host_name}</span>
                      <span className="flex items-center space-x-1 text-emerald-400 font-semibold">
                        <Users size={12} />
                        <span>{m.active_participants || 0} active</span>
                      </span>
                    </div>
                  </div>

                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      onClick={() => onJoinMeeting(m)}
                      className="flex-1 py-2 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-bold cursor-pointer"
                    >
                      Join Room
                    </button>
                    <button
                      type="button"
                      onClick={() => handleCopy(m.code)}
                      className="px-3 py-2 rounded-xl bg-[var(--bg-card)] hover:bg-[var(--bg-hover)] border border-[var(--border-color)] text-[var(--text-secondary)] text-xs font-semibold flex items-center space-x-1 cursor-pointer"
                    >
                      {copiedCode === m.code ? <Check size={14} className="text-emerald-400" /> : <Copy size={14} />}
                      <span>{copiedCode === m.code ? 'Copied' : 'Link'}</span>
                    </button>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Upcoming Scheduled Meetings */}
        {upcomingMeetings.length > 0 && (
          <section className="space-y-3">
            <h2 className="text-sm font-bold text-[var(--text-primary)] uppercase tracking-wider flex items-center space-x-2">
              <Calendar size={15} className="text-[var(--accent)]" />
              <span>Upcoming Meetings</span>
            </h2>
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
              {upcomingMeetings.map((m) => (
                <div
                  key={m.code}
                  className="p-4 rounded-2xl bg-[var(--bg-secondary)] border border-[var(--border-color)] flex flex-col justify-between space-y-3 hover:border-[var(--accent)]/50 transition-colors"
                >
                  <div>
                    <h3 className="text-sm font-bold text-[var(--text-primary)] truncate">{m.title}</h3>
                    <div className="flex items-center space-x-2 mt-1 text-xs text-[var(--text-muted)]">
                      <Clock size={12} />
                      <span>{formatScheduleBadge(m.scheduled_at)}</span>
                      <span>• {m.duration_minutes}m</span>
                    </div>
                    {m.description && (
                      <p className="text-[11px] text-[var(--text-secondary)] mt-2 line-clamp-2">
                        {m.description}
                      </p>
                    )}
                  </div>
                  <div className="flex items-center justify-between pt-2 border-t border-[var(--border-subtle)]">
                    <span className="font-mono text-[11px] text-[var(--text-muted)]">{m.code}</span>
                    <div className="flex items-center space-x-2">
                      <button
                        type="button"
                        onClick={() => handleCopy(m.code)}
                        className="p-1.5 rounded-lg bg-[var(--bg-card)] hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] cursor-pointer"
                        title="Copy invite link"
                      >
                        {copiedCode === m.code ? <Check size={14} className="text-emerald-400" /> : <Copy size={14} />}
                      </button>
                      <button
                        type="button"
                        onClick={() => onJoinMeeting(m)}
                        className="px-3 py-1.5 rounded-lg bg-[var(--accent)]/15 hover:bg-[var(--accent)] text-[var(--accent)] hover:text-white text-xs font-bold transition-colors cursor-pointer"
                      >
                        Start / Join
                      </button>
                    </div>
                  </div>
                </div>
              ))}
            </div>
          </section>
        )}

        {/* Feature Capabilities Cards */}
        <div className="grid grid-cols-1 sm:grid-cols-3 gap-4">
          {[
            {
              icon: MonitorUp,
              title: 'Screen Sharing',
              desc: 'Present your entire screen, window, or browser tab in real time with spotlight mode.',
            },
            {
              icon: Hand,
              title: 'Raise Hand & Reactions',
              desc: 'Signal to speak and send live floating emoji reactions across the meeting room.',
            },
            {
              icon: MessageSquare,
              title: 'In-Meeting Chat & Controls',
              desc: 'Send persisted messages, pin speakers, mute participants, and lock rooms as host.',
            },
          ].map((item, i) => {
            const Icon = item.icon;
            return (
              <div
                key={i}
                className="p-4 rounded-2xl bg-[var(--bg-secondary)] border border-[var(--border-subtle)] space-y-2"
              >
                <div className="w-9 h-9 rounded-xl bg-[var(--accent-light)] text-[var(--accent)] flex items-center justify-center">
                  <Icon size={18} />
                </div>
                <h4 className="text-xs font-bold text-[var(--text-primary)]">{item.title}</h4>
                <p className="text-[11px] text-[var(--text-muted)] leading-relaxed">{item.desc}</p>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
