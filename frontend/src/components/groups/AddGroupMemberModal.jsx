import React, { useState, useEffect, useMemo } from 'react';
import { X, UserPlus, Search, Check, AlertCircle, Loader2 } from 'lucide-react';
import api from '../../services/api';
import Avatar from '../common/Avatar';
import SignatureEmoji from '../common/SignatureEmoji';

export default function AddGroupMemberModal({
  isOpen,
  onClose,
  groupId,
  groupName,
  existingMemberIds = [],
  contacts = [],
  onMembersAdded,
}) {
  const [searchQuery, setSearchQuery] = useState('');
  const [selectedUsers, setSelectedUsers] = useState([]); // [{ id, display_name, username, profile_picture, signature_emoji }]
  const [searchResults, setSearchResults] = useState([]);
  const [searching, setSearching] = useState(false);
  const [freshExistingIds, setFreshExistingIds] = useState(existingMemberIds);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (!isOpen) return;
    setSearchQuery('');
    setSelectedUsers([]);
    setSearchResults([]);
    setError('');
    setFreshExistingIds(existingMemberIds);

    if (groupId) {
      api
        .get(`/groups/${groupId}`)
        .then((res) => {
          if (Array.isArray(res.data?.members)) {
            setFreshExistingIds(res.data.members);
          }
        })
        .catch(() => {});
    }
  }, [isOpen, groupId]);

  // Debounced global registered user search
  useEffect(() => {
    if (!isOpen) return;
    const q = searchQuery.trim();
    if (!q) {
      setSearchResults([]);
      setSearching(false);
      return;
    }

    let cancelled = false;
    setSearching(true);
    const timer = setTimeout(async () => {
      try {
        const res = await api.get(`/users/search?q=${encodeURIComponent(q)}`);
        if (!cancelled) {
          setSearchResults(Array.isArray(res.data) ? res.data : []);
        }
      } catch {
        if (!cancelled) setSearchResults([]);
      } finally {
        if (!cancelled) setSearching(false);
      }
    }, 250);

    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [searchQuery, isOpen]);

  const existingSet = useMemo(
    () => new Set((freshExistingIds || []).map(String)),
    [freshExistingIds]
  );

  // Build available contacts list (registered & not already in group)
  const availableContacts = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return contacts
      .filter((c) => c.registration_status === 'registered' && c.registered_user_id)
      .filter((c) => !existingSet.has(String(c.registered_user_id)))
      .filter((c) => {
        if (!q) return true;
        return (
          (c.contact_name || '').toLowerCase().includes(q) ||
          (c.username || '').toLowerCase().includes(q) ||
          (c.phone_number || '').toLowerCase().includes(q)
        );
      })
      .map((c) => ({
        id: String(c.registered_user_id),
        display_name: c.contact_name || c.full_name || c.username,
        username: c.username,
        profile_picture: c.profile_picture,
        signature_emoji: c.signature_emoji,
        source: 'contact',
      }));
  }, [contacts, existingSet, searchQuery]);

  // Merge remote search results excluding existing members and already-listed contacts
  const combinedCandidates = useMemo(() => {
    const seen = new Set(availableContacts.map((c) => c.id));
    const extras = [];
    for (const u of searchResults) {
      const uid = String(u.id);
      if (existingSet.has(uid) || seen.has(uid)) continue;
      seen.add(uid);
      extras.push({
        id: uid,
        display_name: u.full_name || u.username,
        username: u.username,
        profile_picture: u.profile_picture,
        signature_emoji: u.signature_emoji,
        source: 'search',
      });
    }
    return [...availableContacts, ...extras];
  }, [availableContacts, searchResults, existingSet]);

  if (!isOpen) return null;

  const isSelected = (id) => selectedUsers.some((u) => u.id === id);

  const toggleUser = (candidate) => {
    setSelectedUsers((prev) =>
      prev.some((u) => u.id === candidate.id)
        ? prev.filter((u) => u.id !== candidate.id)
        : [...prev, candidate]
    );
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (!groupId || selectedUsers.length === 0) return;

    setError('');
    setLoading(true);
    try {
      const res = await api.post(`/groups/${groupId}/members`, {
        user_ids: selectedUsers.map((u) => u.id),
      });
      if (onMembersAdded) onMembersAdded(res.data);
      onClose();
    } catch (err) {
      setError(err.response?.data?.detail || 'Failed to add member(s) to the group.');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 backdrop-blur-sm p-4 animate-in fade-in duration-150">
      <div className="w-full max-w-md bg-[var(--bg-secondary)] border border-[var(--border-color)] rounded-3xl shadow-2xl overflow-hidden flex flex-col max-h-[85vh]">
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-[var(--border-subtle)]">
          <div className="flex items-center space-x-2.5 min-w-0">
            <div className="w-9 h-9 rounded-xl bg-[var(--accent)]/15 text-[var(--accent)] flex items-center justify-center shrink-0">
              <UserPlus size={18} />
            </div>
            <div className="min-w-0">
              <h3 className="text-base font-bold text-[var(--text-primary)] truncate">
                Add Members
              </h3>
              {groupName && (
                <p className="text-[11px] text-[var(--text-muted)] truncate">
                  to {groupName}
                </p>
              )}
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="p-1.5 rounded-xl text-[var(--text-muted)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] cursor-pointer"
          >
            <X size={18} />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-5 flex flex-col space-y-4 overflow-hidden">
          {error && (
            <div className="p-3 bg-rose-500/10 border border-rose-500/20 text-rose-400 text-xs rounded-xl flex items-center space-x-2">
              <AlertCircle size={15} className="shrink-0" />
              <span>{error}</span>
            </div>
          )}

          {/* Search Bar */}
          <div className="relative">
            <Search
              size={15}
              className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[var(--text-muted)]"
            />
            <input
              type="text"
              autoFocus
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search contacts, @username, or phone"
              className="w-full pl-9 pr-9 py-2.5 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-sm text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
            />
            {searching && (
              <Loader2
                size={15}
                className="absolute right-3.5 top-1/2 -translate-y-1/2 text-[var(--accent)] animate-spin"
              />
            )}
          </div>

          {/* Selected chips */}
          {selectedUsers.length > 0 && (
            <div className="flex flex-wrap gap-1.5 max-h-20 overflow-y-auto">
              {selectedUsers.map((u) => (
                <button
                  key={u.id}
                  type="button"
                  onClick={() => toggleUser(u)}
                  className="inline-flex items-center space-x-1.5 pl-2.5 pr-1.5 py-1 rounded-full bg-[var(--accent)]/15 border border-[var(--accent)]/30 text-[var(--accent)] text-xs font-semibold cursor-pointer hover:bg-[var(--accent)]/25 transition-colors"
                >
                  <span className="truncate max-w-[140px]">{u.display_name}</span>
                  <X size={12} />
                </button>
              ))}
            </div>
          )}

          {/* Candidates List */}
          <div className="overflow-y-auto max-h-64 space-y-1.5 border border-[var(--border-subtle)] rounded-2xl p-2 bg-[var(--bg-card)]">
            {combinedCandidates.length === 0 ? (
              <p className="text-xs text-[var(--text-muted)] py-6 px-4 text-center">
                {searchQuery.trim()
                  ? searching
                    ? 'Searching users...'
                    : 'No matching registered users available to add.'
                  : 'All your registered contacts are already in this group. Search by name, @username, or phone to add more users.'}
              </p>
            ) : (
              combinedCandidates.map((candidate) => {
                const selected = isSelected(candidate.id);
                return (
                  <button
                    key={candidate.id}
                    type="button"
                    onClick={() => toggleUser(candidate)}
                    className={`w-full flex items-center justify-between p-2 rounded-xl text-left cursor-pointer transition-colors border ${
                      selected
                        ? 'bg-[var(--accent-light)] border-[var(--accent)]'
                        : 'border-transparent hover:bg-[var(--bg-hover)]'
                    }`}
                  >
                    <div className="flex items-center space-x-3 min-w-0">
                      <Avatar
                        src={candidate.profile_picture}
                        name={candidate.display_name}
                        size="sm"
                      />
                      <div className="min-w-0">
                        <div className="flex items-center text-xs font-bold text-[var(--text-primary)] truncate">
                          <span className="truncate">{candidate.display_name}</span>
                          <SignatureEmoji emoji={candidate.signature_emoji} />
                        </div>
                        <div className="flex items-center space-x-1.5 text-[10px] text-[var(--text-muted)]">
                          <span>@{candidate.username}</span>
                          {candidate.source === 'search' && (
                            <span className="px-1.5 py-0.2 rounded bg-[var(--bg-hover)] text-[9px] font-semibold">
                              User
                            </span>
                          )}
                        </div>
                      </div>
                    </div>

                    <div
                      className={`w-5 h-5 rounded-md flex items-center justify-center border shrink-0 transition-colors ${
                        selected
                          ? 'bg-[var(--accent)] border-[var(--accent)] text-white'
                          : 'border-[var(--border-color)]'
                      }`}
                    >
                      {selected && <Check size={13} />}
                    </div>
                  </button>
                );
              })
            )}
          </div>

          {/* Actions */}
          <div className="pt-2 flex justify-end space-x-2.5 border-t border-[var(--border-subtle)]">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 rounded-xl text-sm font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] cursor-pointer"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={loading || selectedUsers.length === 0}
              className="px-5 py-2 rounded-xl text-sm font-semibold bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white shadow-md disabled:opacity-50 cursor-pointer flex items-center space-x-1.5"
            >
              {loading && <Loader2 size={14} className="animate-spin" />}
              <span>
                {loading
                  ? 'Adding...'
                  : selectedUsers.length > 1
                  ? `Add ${selectedUsers.length} Members`
                  : 'Add Member'}
              </span>
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
