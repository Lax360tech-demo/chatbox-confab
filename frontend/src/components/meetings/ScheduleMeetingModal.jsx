import React, { useState, useMemo } from 'react';
import {
  X,
  Calendar,
  Clock,
  Users,
  Video,
  Copy,
  Check,
  Search,
  MessageSquare,
  MonitorUp,
  MicOff,
  ArrowRight,
  Bell,
} from 'lucide-react';
import Avatar from '../common/Avatar';
import SignatureEmoji from '../common/SignatureEmoji';
import api from '../../services/api';

function getDefaultDateTimeLocal() {
  const d = new Date(Date.now() + 30 * 60 * 1000);
  d.setMinutes(Math.ceil(d.getMinutes() / 15) * 15, 0, 0);
  const pad = (n) => String(n).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

export default function ScheduleMeetingModal({ isOpen, onClose, contacts = [], onMeetingCreated, onJoinNow }) {
  const [title, setTitle] = useState('');
  const [description, setDescription] = useState('');
  const [scheduledAt, setScheduledAt] = useState(getDefaultDateTimeLocal);
  const [durationMinutes, setDurationMinutes] = useState(30);
  const [invitedIds, setInvitedIds] = useState([]);
  const [notifyAllMembers, setNotifyAllMembers] = useState(true);
  const [contactSearch, setContactSearch] = useState('');
  const [allowChat, setAllowChat] = useState(true);
  const [allowScreenShare, setAllowScreenShare] = useState(true);
  const [muteOnEntry, setMuteOnEntry] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');
  const [createdMeeting, setCreatedMeeting] = useState(null);
  const [copied, setCopied] = useState(false);

  const registeredContacts = useMemo(() => {
    const q = contactSearch.trim().toLowerCase();
    return contacts.filter(
      (c) =>
        c.registration_status === 'registered' &&
        c.registered_user_id &&
        (!q ||
          c.contact_name?.toLowerCase().includes(q) ||
          c.username?.toLowerCase().includes(q))
    );
  }, [contacts, contactSearch]);

  if (!isOpen) return null;

  const resetAndClose = () => {
    setTitle('');
    setDescription('');
    setScheduledAt(getDefaultDateTimeLocal());
    setDurationMinutes(30);
    setInvitedIds([]);
    setNotifyAllMembers(true);
    setContactSearch('');
    setAllowChat(true);
    setAllowScreenShare(true);
    setMuteOnEntry(false);
    setError('');
    setCreatedMeeting(null);
    setCopied(false);
    onClose();
  };

  const toggleInvite = (userId) => {
    setInvitedIds((prev) =>
      prev.includes(userId) ? prev.filter((id) => id !== userId) : [...prev, userId]
    );
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!title.trim()) {
      setError('Please enter a meeting title.');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const isoDate = scheduledAt ? new Date(scheduledAt).toISOString() : null;
      const res = await api.post('/meetings', {
        title: title.trim(),
        description: description.trim(),
        is_instant: false,
        scheduled_at: isoDate,
        duration_minutes: Number(durationMinutes),
        invited_user_ids: invitedIds,
        notify_all_members: notifyAllMembers,
        allow_chat: allowChat,
        allow_screen_share: allowScreenShare,
        mute_on_entry: muteOnEntry,
      });
      setCreatedMeeting(res.data);
      if (onMeetingCreated) onMeetingCreated(res.data);
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to schedule meeting.');
    } finally {
      setSaving(false);
    }
  };

  const getMeetLink = (code) => `${window.location.origin}/meet/${code}`;

  const handleCopyLink = () => {
    if (!createdMeeting) return;
    navigator.clipboard?.writeText(getMeetLink(createdMeeting.code));
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4 animate-in fade-in duration-150">
      <div className="w-full max-w-lg max-h-[90vh] bg-[var(--bg-secondary)] border border-[var(--border-color)] rounded-3xl shadow-2xl overflow-hidden flex flex-col">
        {/* Header */}
        <div className="px-6 py-4 border-b border-[var(--border-subtle)] flex items-center justify-between shrink-0">
          <div className="flex items-center space-x-2.5">
            <div className="w-9 h-9 rounded-xl bg-[var(--accent)]/15 text-[var(--accent)] flex items-center justify-center">
              <Calendar size={18} />
            </div>
            <div>
              <h3 className="text-sm font-bold text-[var(--text-primary)]">
                {createdMeeting ? 'Meeting Scheduled' : 'Schedule a Meeting'}
              </h3>
              <p className="text-[11px] text-[var(--text-muted)]">
                {createdMeeting ? 'Share the invite link with participants' : 'Plan a video meeting with agenda & invites'}
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={resetAndClose}
            className="p-1.5 rounded-lg text-[var(--text-muted)] hover:bg-[var(--bg-hover)] cursor-pointer"
          >
            <X size={18} />
          </button>
        </div>

        {createdMeeting ? (
          <div className="p-6 space-y-5 overflow-y-auto">
            <div className="p-4 rounded-2xl bg-emerald-500/10 border border-emerald-500/20 text-center space-y-1">
              <div className="w-11 h-11 rounded-2xl bg-emerald-500 text-white flex items-center justify-center mx-auto mb-2 shadow-lg shadow-emerald-500/25">
                <Check size={22} />
              </div>
              <h4 className="text-base font-bold text-[var(--text-primary)]">{createdMeeting.title}</h4>
              <p className="text-xs text-[var(--text-secondary)]">
                Code: <span className="font-mono font-bold text-[var(--accent)]">{createdMeeting.code}</span>
              </p>
              {createdMeeting.scheduled_at && (
                <p className="text-[11px] text-[var(--text-muted)]">
                  {new Date(createdMeeting.scheduled_at).toLocaleString()} • {createdMeeting.duration_minutes} mins
                </p>
              )}
              <p className="inline-flex items-center space-x-1.5 mt-2 px-2.5 py-1 rounded-full bg-emerald-500/15 text-emerald-400 text-[11px] font-semibold">
                <Bell size={12} />
                <span>
                  {createdMeeting.notified_count > 0
                    ? `Notification sent to ${createdMeeting.notified_count} team member${createdMeeting.notified_count === 1 ? '' : 's'}`
                    : 'Meeting saved — share the link to invite members'}
                </span>
              </p>
            </div>

            <div className="space-y-2">
              <label className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                Meeting Link
              </label>
              <div className="flex items-center gap-2">
                <input
                  readOnly
                  value={getMeetLink(createdMeeting.code)}
                  className="flex-1 px-3.5 py-2.5 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-xs font-mono text-[var(--text-primary)] focus:outline-none"
                />
                <button
                  type="button"
                  onClick={handleCopyLink}
                  className="px-3.5 py-2.5 rounded-xl bg-[var(--bg-card)] hover:bg-[var(--bg-hover)] border border-[var(--border-color)] text-xs font-semibold text-[var(--text-primary)] flex items-center space-x-1.5 cursor-pointer shrink-0"
                >
                  {copied ? <Check size={14} className="text-emerald-400" /> : <Copy size={14} />}
                  <span>{copied ? 'Copied' : 'Copy'}</span>
                </button>
              </div>
            </div>

            <div className="flex items-center gap-3 pt-2">
              <button
                type="button"
                onClick={resetAndClose}
                className="flex-1 py-2.5 rounded-xl bg-[var(--bg-card)] hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] text-xs font-semibold border border-[var(--border-color)] cursor-pointer"
              >
                Done
              </button>
              <button
                type="button"
                onClick={() => {
                  const m = createdMeeting;
                  resetAndClose();
                  if (onJoinNow) onJoinNow(m);
                }}
                className="flex-1 py-2.5 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-bold shadow-lg shadow-[var(--accent)]/25 flex items-center justify-center space-x-1.5 cursor-pointer"
              >
                <Video size={15} />
                <span>Join Now</span>
                <ArrowRight size={14} />
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={handleSubmit} className="flex-1 overflow-y-auto p-6 space-y-4">
            {error && (
              <div className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-400 text-xs">
                {error}
              </div>
            )}

            <div>
              <label className="block text-[11px] font-semibold uppercase tracking-wider text-[var(--text-secondary)] mb-1">
                Meeting Title *
              </label>
              <input
                type="text"
                required
                placeholder="e.g., Weekly Product Sync"
                value={title}
                onChange={(e) => setTitle(e.target.value)}
                className="w-full px-3.5 py-2.5 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-sm text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
              />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-[var(--text-secondary)] mb-1">
                  Date & Time
                </label>
                <div className="relative">
                  <input
                    type="datetime-local"
                    value={scheduledAt}
                    onChange={(e) => setScheduledAt(e.target.value)}
                    className="w-full px-3 py-2.5 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-xs text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
                  />
                </div>
              </div>

              <div>
                <label className="block text-[11px] font-semibold uppercase tracking-wider text-[var(--text-secondary)] mb-1">
                  Duration
                </label>
                <div className="relative flex items-center">
                  <Clock size={14} className="absolute left-3 text-[var(--text-muted)] pointer-events-none" />
                  <select
                    value={durationMinutes}
                    onChange={(e) => setDurationMinutes(Number(e.target.value))}
                    className="w-full pl-9 pr-3 py-2.5 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-xs text-[var(--text-primary)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
                  >
                    <option value={15}>15 minutes</option>
                    <option value={30}>30 minutes</option>
                    <option value={45}>45 minutes</option>
                    <option value={60}>1 hour</option>
                    <option value={90}>1.5 hours</option>
                    <option value={120}>2 hours</option>
                  </select>
                </div>
              </div>
            </div>

            <div>
              <label className="block text-[11px] font-semibold uppercase tracking-wider text-[var(--text-secondary)] mb-1">
                Agenda / Notes
              </label>
              <textarea
                rows={2}
                placeholder="Optional meeting agenda or topics to discuss..."
                value={description}
                onChange={(e) => setDescription(e.target.value)}
                className="w-full px-3.5 py-2 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-xs text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
              />
            </div>

            {/* Notify All Team Members Toggle */}
            <label className="p-3 rounded-2xl bg-[var(--accent-light)] border border-[var(--accent)]/30 flex items-center justify-between gap-3 cursor-pointer">
              <div className="flex items-start space-x-2.5">
                <Bell size={16} className="text-[var(--accent)] mt-0.5 shrink-0" />
                <div>
                  <p className="text-xs font-bold text-[var(--text-primary)]">
                    Notify all team members
                  </p>
                  <p className="text-[11px] text-[var(--text-secondary)]">
                    {notifyAllMembers
                      ? 'Every registered team member will receive an instant notification and see this meeting in their list.'
                      : 'Only the specific contacts selected below will be notified.'}
                  </p>
                </div>
              </div>
              <input
                type="checkbox"
                checked={notifyAllMembers}
                onChange={(e) => setNotifyAllMembers(e.target.checked)}
                className="w-4 h-4 rounded shrink-0 accent-[var(--accent)] cursor-pointer"
              />
            </label>

            {/* Invite Contacts */}
            {!notifyAllMembers && (
            <div>
              <div className="flex items-center justify-between mb-1.5">
                <label className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-secondary)] flex items-center space-x-1.5">
                  <Users size={13} />
                  <span>Invite Participants ({invitedIds.length})</span>
                </label>
                {registeredContacts.length > 0 && (
                  <button
                    type="button"
                    onClick={() => {
                      const allIds = registeredContacts.map((c) => c.registered_user_id);
                      const allSelected = allIds.every((id) => invitedIds.includes(id));
                      setInvitedIds(allSelected ? [] : allIds);
                    }}
                    className="text-[11px] font-semibold text-[var(--accent)] hover:underline cursor-pointer"
                  >
                    {registeredContacts.every((c) => invitedIds.includes(c.registered_user_id))
                      ? 'Deselect all'
                      : 'Select all'}
                  </button>
                )}
              </div>
              <div className="p-2.5 rounded-2xl bg-[var(--bg-card)] border border-[var(--border-subtle)] space-y-2">
                <div className="relative">
                  <Search size={13} className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-muted)]" />
                  <input
                    type="text"
                    placeholder="Search registered contacts..."
                    value={contactSearch}
                    onChange={(e) => setContactSearch(e.target.value)}
                    className="w-full pl-8 pr-3 py-1.5 rounded-lg bg-[var(--bg-input)] border border-[var(--border-color)] text-xs text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none"
                  />
                </div>
                <div className="max-h-32 overflow-y-auto space-y-1">
                  {registeredContacts.length === 0 ? (
                    <p className="text-[11px] text-[var(--text-muted)] text-center py-2">
                      No registered contacts found. You can still share the meeting link.
                    </p>
                  ) : (
                    registeredContacts.map((c) => {
                      const isSelected = invitedIds.includes(c.registered_user_id);
                      return (
                        <button
                          key={c.id}
                          type="button"
                          onClick={() => toggleInvite(c.registered_user_id)}
                          className={`w-full flex items-center justify-between p-1.5 rounded-xl text-left transition-colors cursor-pointer ${
                            isSelected
                              ? 'bg-[var(--accent-light)] border border-[var(--accent)]/40'
                              : 'hover:bg-[var(--bg-hover)] border border-transparent'
                          }`}
                        >
                          <div className="flex items-center space-x-2 min-w-0">
                            <Avatar src={c.profile_picture} name={c.contact_name} size="xs" />
                            <span className="text-xs font-semibold text-[var(--text-primary)] truncate">
                              {c.contact_name}
                            </span>
                            <SignatureEmoji emoji={c.contact_emoji || c.signature_emoji} />
                          </div>
                          <span
                            className={`w-5 h-5 rounded-md flex items-center justify-center border text-[10px] shrink-0 ${
                              isSelected
                                ? 'bg-[var(--accent)] border-[var(--accent)] text-white'
                                : 'border-[var(--border-color)] text-transparent'
                            }`}
                          >
                            <Check size={12} />
                          </span>
                        </button>
                      );
                    })
                  )}
                </div>
              </div>
            </div>
            )}

            {/* Teams-style Meeting Options */}
            <div className="p-3 rounded-2xl bg-[var(--bg-card)] border border-[var(--border-subtle)] space-y-2.5">
              <p className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                Meeting Controls
              </p>
              {[
                { label: 'Allow in-meeting chat', icon: MessageSquare, checked: allowChat, set: setAllowChat },
                { label: 'Allow participants to share screen', icon: MonitorUp, checked: allowScreenShare, set: setAllowScreenShare },
                { label: 'Mute participants on entry', icon: MicOff, checked: muteOnEntry, set: setMuteOnEntry },
              ].map((opt, idx) => {
                const Icon = opt.icon;
                return (
                  <label key={idx} className="flex items-center justify-between text-xs cursor-pointer">
                    <span className="flex items-center space-x-2 text-[var(--text-secondary)]">
                      <Icon size={14} className="text-[var(--accent)]" />
                      <span>{opt.label}</span>
                    </span>
                    <input
                      type="checkbox"
                      checked={opt.checked}
                      onChange={(e) => opt.set(e.target.checked)}
                      className="w-4 h-4 rounded text-[var(--accent)] cursor-pointer accent-[var(--accent)]"
                    />
                  </label>
                );
              })}
            </div>

            <div className="flex items-center gap-3 pt-2">
              <button
                type="button"
                onClick={resetAndClose}
                className="flex-1 py-2.5 rounded-xl bg-[var(--bg-card)] hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] text-xs font-semibold border border-[var(--border-color)] cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={saving}
                className="flex-1 py-2.5 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-bold shadow-lg shadow-[var(--accent)]/25 disabled:opacity-50 cursor-pointer"
              >
                {saving ? 'Scheduling...' : 'Schedule Meeting'}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
}
