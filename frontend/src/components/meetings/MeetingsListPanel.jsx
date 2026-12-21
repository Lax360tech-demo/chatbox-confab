import React, { useState } from 'react';
import {
  Video,
  Search,
  Plus,
  Copy,
  Check,
  Trash2,
  Clock,
  Users,
  Calendar,
} from 'lucide-react';
import { useAuth } from '../../context/AuthContext';

function formatMeetingTime(iso) {
  if (!iso) return 'Anytime';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return 'Scheduled';
  const today = new Date();
  const isToday = d.toDateString() === today.toDateString();
  const timeStr = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  if (isToday) return `Today, ${timeStr}`;
  return `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })}, ${timeStr}`;
}

export default function MeetingsListPanel({
  meetings = [],
  onOpenSchedule,
  onStartInstant,
  onJoinMeeting,
  onDeleteMeeting,
  loading = false,
}) {
  const { user } = useAuth();
  const [search, setSearch] = useState('');
  const [filter, setFilter] = useState('all'); // 'all' | 'live' | 'scheduled' | 'ended'
  const [copiedCode, setCopiedCode] = useState('');

  const filtered = meetings.filter((m) => {
    const q = search.trim().toLowerCase();
    const matchesSearch =
      !q ||
      m.title?.toLowerCase().includes(q) ||
      m.code?.toLowerCase().includes(q) ||
      m.host_name?.toLowerCase().includes(q);
    if (!matchesSearch) return false;
    if (filter === 'live') return m.status === 'live';
    if (filter === 'scheduled') return m.status === 'scheduled';
    if (filter === 'ended') return m.status === 'ended';
    return true;
  });

  const handleCopy = (e, code) => {
    e.stopPropagation();
    navigator.clipboard?.writeText(`${window.location.origin}/meet/${code}`);
    setCopiedCode(code);
    setTimeout(() => setCopiedCode(''), 1800);
  };

  return (
    <div className="w-full h-full flex flex-col bg-[var(--bg-secondary)] overflow-hidden">
      {/* Header */}
      <div className="p-4 border-b border-[var(--border-subtle)] space-y-3">
        <div className="flex items-center justify-between">
          <div className="flex items-center space-x-2">
            <Video size={22} className="text-[var(--accent)]" />
            <h2 className="text-[20px] font-bold tracking-tight text-[var(--accent)]">Meetings</h2>
          </div>
          <div className="flex items-center space-x-1.5">
            <button
              type="button"
              onClick={onOpenSchedule}
              className="p-2 rounded-xl bg-[var(--bg-card)] hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] border border-[var(--border-color)] transition-colors cursor-pointer"
              title="Schedule Meeting"
            >
              <Calendar size={16} />
            </button>
            <button
              type="button"
              onClick={onStartInstant}
              className="w-8 h-8 rounded-full bg-[var(--accent)]/15 text-[var(--accent)] hover:bg-[var(--accent)] hover:text-white flex items-center justify-center transition-all cursor-pointer"
              title="Start Instant Meeting"
            >
              <Plus size={18} strokeWidth={2.5} />
            </button>
          </div>
        </div>

        {/* Search */}
        <div className="relative">
          <Search size={15} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[var(--text-muted)]" />
          <input
            type="text"
            placeholder="Search meetings or code..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="w-full pl-9 pr-4 py-2 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-xs text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
          />
        </div>

        {/* Filter Pills */}
        <div className="flex items-center space-x-1.5 overflow-x-auto py-0.5">
          {[
            { id: 'all', label: 'All' },
            { id: 'live', label: 'Live' },
            { id: 'scheduled', label: 'Upcoming' },
            { id: 'ended', label: 'Past' },
          ].map((f) => (
            <button
              key={f.id}
              type="button"
              onClick={() => setFilter(f.id)}
              className={`px-3 py-1 rounded-full text-xs font-medium whitespace-nowrap transition-colors cursor-pointer ${
                filter === f.id
                  ? 'bg-[var(--accent)] text-white shadow-sm'
                  : 'bg-[var(--bg-card)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]'
              }`}
            >
              {f.label}
            </button>
          ))}
        </div>
      </div>

      {/* Meetings List */}
      <div className="flex-1 overflow-y-auto divide-y divide-[var(--border-subtle)]">
        {loading ? (
          <div className="p-8 text-center text-xs text-[var(--text-muted)]">Loading meetings...</div>
        ) : filtered.length === 0 ? (
          <div className="flex flex-col items-center justify-center p-8 text-center text-[var(--text-muted)]">
            <Video size={32} className="mb-2 opacity-40" />
            <p className="text-sm font-semibold text-[var(--text-secondary)]">No meetings found</p>
            <p className="text-xs mt-1">Start an instant meeting or schedule one with your contacts.</p>
          </div>
        ) : (
          filtered.map((m) => {
            const isLive = m.status === 'live';
            const isEnded = m.status === 'ended';
            const isHost = String(m.host_id) === String(user?.id);

            return (
              <div
                key={m.code}
                onClick={() => !isEnded && onJoinMeeting(m)}
                className={`p-3.5 transition-colors group ${
                  isEnded ? 'opacity-70 cursor-default' : 'hover:bg-[var(--bg-hover)] cursor-pointer'
                }`}
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <div className="flex items-center space-x-2">
                      {isLive && (
                        <span className="inline-flex items-center space-x-1 px-1.5 py-0.5 rounded-md bg-rose-500/15 text-rose-400 text-[9px] font-bold uppercase tracking-wider shrink-0">
                          <span className="w-1.5 h-1.5 rounded-full bg-rose-500 animate-pulse" />
                          <span>Live</span>
                        </span>
                      )}
                      {isEnded && (
                        <span className="px-1.5 py-0.5 rounded-md bg-[var(--bg-card)] text-[var(--text-muted)] text-[9px] font-bold uppercase tracking-wider shrink-0">
                          Ended
                        </span>
                      )}
                      <p className="text-[14px] font-semibold text-[var(--text-primary)] truncate">
                        {m.title}
                      </p>
                    </div>

                    <div className="flex items-center space-x-2 mt-1 text-[11px] text-[var(--text-muted)]">
                      <span className="flex items-center space-x-1">
                        <Clock size={11} />
                        <span>{formatMeetingTime(m.scheduled_at || m.created_at)}</span>
                      </span>
                      <span>•</span>
                      <span className="font-mono">{m.code}</span>
                    </div>

                    <div className="flex items-center space-x-3 mt-1.5 text-[11px] text-[var(--text-secondary)]">
                      <span>{isHost ? 'Hosted by you' : `Host: ${m.host_name}`}</span>
                      {m.active_participants > 0 && (
                        <span className="text-emerald-400 font-semibold flex items-center space-x-1">
                          <Users size={11} />
                          <span>{m.active_participants} in room</span>
                        </span>
                      )}
                    </div>
                  </div>

                  <div className="flex items-center space-x-1 shrink-0">
                    {!isEnded && (
                      <button
                        type="button"
                        onClick={(e) => handleCopy(e, m.code)}
                        className="p-1.5 rounded-lg text-[var(--text-muted)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-card)] cursor-pointer"
                        title="Copy invite link"
                      >
                        {copiedCode === m.code ? (
                          <Check size={14} className="text-emerald-400" />
                        ) : (
                          <Copy size={14} />
                        )}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        onDeleteMeeting(m);
                      }}
                      className="opacity-0 group-hover:opacity-100 p-1.5 rounded-lg text-[var(--text-muted)] hover:text-rose-500 hover:bg-rose-500/10 transition-all cursor-pointer"
                      title={isHost ? 'Delete meeting' : 'Remove from list'}
                    >
                      <Trash2 size={14} />
                    </button>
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
