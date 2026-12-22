import React, { useState, useEffect, useRef, useCallback } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import {
  MessageSquare,
  Search,
  Plus,
  Pin,
  VolumeX,
  MoreVertical,
  Trash2,
  Video,
  X,
  UserPlus,
  Users,
} from 'lucide-react';
import { useAuth } from '../context/AuthContext';
import { useSocket } from '../context/SocketContext';
import api from '../services/api';
import Sidebar from '../components/layout/Sidebar';
import RightPanel from '../components/layout/RightPanel';
import ChatArea from '../components/chat/ChatArea';
import ContactList from '../components/contacts/ContactList';
import MeetingsListPanel from '../components/meetings/MeetingsListPanel';
import MeetingsHome from '../components/meetings/MeetingsHome';
import ScheduleMeetingModal from '../components/meetings/ScheduleMeetingModal';
import MeetingPreJoinModal from '../components/meetings/MeetingPreJoinModal';
import MeetingRoom from '../components/meetings/MeetingRoom';
import NotificationsPanel from '../components/notifications/NotificationsPanel';
import AddContactModal from '../components/contacts/AddContactModal';
import EditContactModal from '../components/contacts/EditContactModal';
import CreateGroupModal from '../components/groups/CreateGroupModal';
import AddGroupMemberModal from '../components/groups/AddGroupMemberModal';
import SettingsModal from '../components/settings/SettingsModal';
import AppLogo from '../components/common/AppLogo';
import Avatar from '../components/common/Avatar';
import SignatureEmoji from '../components/common/SignatureEmoji';
import { formatTime } from '../utils/formatters';
import {
  playMeetingNotificationSound,
  playMessageNotificationSound,
  showSystemNotification,
} from '../utils/notificationSound';

export default function ChatDashboard() {
  const { user } = useAuth();
  const { socket, onlineUsers } = useSocket();
  const { code: routeMeetingCode } = useParams();
  const navigate = useNavigate();

  // Navigation state
  const [activeTab, setActiveTab] = useState(routeMeetingCode ? 'meetings' : 'chats'); // 'chats', 'contacts', 'meetings'
  const [conversations, setConversations] = useState([]);
  const conversationsRef = useRef([]);
  conversationsRef.current = conversations;
  const [selectedConversation, setSelectedConversation] = useState(null);
  const selectedConversationRef = useRef(null);
  selectedConversationRef.current = selectedConversation;
  const [contacts, setContacts] = useState([]);
  const [categories, setCategories] = useState([]);
  const [showRightPanel, setShowRightPanel] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const [chatFilter, setChatFilter] = useState('all'); // 'all', 'unread', 'groups'

  // Meetings state
  const [meetings, setMeetings] = useState([]);
  const [meetingsLoading, setMeetingsLoading] = useState(false);
  const [showScheduleMeeting, setShowScheduleMeeting] = useState(false);
  const [startingInstant, setStartingInstant] = useState(false);
  const [preJoinMeeting, setPreJoinMeeting] = useState(null);
  const [activeMeetingSession, setActiveMeetingSession] = useState(null); // { meeting, micOn, camOn }
  const [inviteToast, setInviteToast] = useState(null);

  // Notifications state
  const [notifications, setNotifications] = useState([]);
  const [unreadNotifications, setUnreadNotifications] = useState(0);

  // Modal triggers
  const [showAddContact, setShowAddContact] = useState(false);
  const [showEditContact, setShowEditContact] = useState(false);
  const [editingContact, setEditingContact] = useState(null);
  const [showCreateGroup, setShowCreateGroup] = useState(false);
  const [showAddGroupMembers, setShowAddGroupMembers] = useState(false);
  const [addMemberGroupSnapshot, setAddMemberGroupSnapshot] = useState(null);
  const [showSettings, setShowSettings] = useState(false);
  const [showPlusMenu, setShowPlusMenu] = useState(false);
  const plusMenuRef = useRef(null);
  const recentMeetingAlertsRef = useRef(new Map());
  const originalTitleRef = useRef(typeof document !== 'undefined' ? document.title : 'Lax360 Meetings');

  useEffect(() => {
    const handleVisibilityChange = () => {
      if (!document.hidden) {
        document.title = originalTitleRef.current || 'Lax360 Meetings';
      }
    };
    const handleServiceWorkerMessage = (event) => {
      if (event.data?.type === 'OPEN_MEETING' && event.data?.code) {
        handleOpenMeetingByCode(event.data.code);
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
      navigator.serviceWorker.addEventListener('message', handleServiceWorkerMessage);
    }
    return () => {
      document.removeEventListener('visibilitychange', handleVisibilityChange);
      if (typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
        navigator.serviceWorker.removeEventListener('message', handleServiceWorkerMessage);
      }
    };
  }, []);

  useEffect(() => {
    if (!showPlusMenu) return;
    const handleClickOutside = (e) => {
      if (plusMenuRef.current && !plusMenuRef.current.contains(e.target)) {
        setShowPlusMenu(false);
      }
    };
    const handleKeyDown = (e) => {
      if (e.key === 'Escape') setShowPlusMenu(false);
    };
    document.addEventListener('mousedown', handleClickOutside);
    document.addEventListener('keydown', handleKeyDown);
    return () => {
      document.removeEventListener('mousedown', handleClickOutside);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [showPlusMenu]);

  // Fetch conversations
  const fetchConversations = useCallback(async () => {
    try {
      const res = await api.get('/conversations');
      setConversations(res.data);
      setSelectedConversation((prev) => {
        if (!prev) return prev;
        const fresh = res.data.find((c) => String(c.id) === String(prev.id));
        return fresh ? { ...prev, ...fresh } : prev;
      });
    } catch (err) {
      console.error('Failed to load conversations:', err);
    }
  }, []);

  // Fetch contacts
  const fetchContacts = async () => {
    try {
      const res = await api.get('/contacts');
      setContacts(res.data);
    } catch (err) {
      console.error('Failed to load contacts:', err);
    }
  };

  // Fetch categories
  const fetchCategories = async () => {
    try {
      const res = await api.get('/contacts/categories/all');
      setCategories(res.data);
    } catch (err) {
      console.error('Failed to load categories:', err);
    }
  };

  // Fetch meetings
  const fetchMeetings = useCallback(async () => {
    setMeetingsLoading(true);
    try {
      const res = await api.get('/meetings');
      setMeetings(res.data || []);
    } catch (err) {
      console.error('Failed to load meetings:', err);
    } finally {
      setMeetingsLoading(false);
    }
  }, []);

  // Fetch notifications
  const fetchNotifications = useCallback(async () => {
    try {
      const res = await api.get('/notifications');
      setNotifications(res.data?.notifications || []);
      setUnreadNotifications(res.data?.unread_count || 0);
    } catch (err) {
      console.error('Failed to load notifications:', err);
    }
  }, []);

  useEffect(() => {
    fetchConversations();
    fetchContacts();
    fetchCategories();
    fetchMeetings();
    fetchNotifications();
  }, []);

  // Handle direct /meet/:code URL links
  useEffect(() => {
    if (!routeMeetingCode) return;
    setActiveTab('meetings');
    api.get(`/meetings/${encodeURIComponent(routeMeetingCode)}`)
      .then((res) => {
        if (res.data.status === 'ended') {
          alert('This meeting has already ended.');
          navigate('/', { replace: true });
          return;
        }
        setPreJoinMeeting(res.data);
      })
      .catch(() => {
        alert('Meeting not found. Please check the invite link.');
        navigate('/', { replace: true });
      });
  }, [routeMeetingCode, navigate]);

  // Socket events for conversation list, contacts, and meeting invitations
  useEffect(() => {
    if (!socket) return;

    const handleUpdate = () => {
      fetchConversations();
    };

    const handleReceiveMessage = (newMsg) => {
      if (!newMsg?.conversation_id) return;
      const convId = String(newMsg.conversation_id);
      const isActive = String(selectedConversationRef.current?.id) === convId;

      if (String(newMsg.sender_id) !== String(user?.id) && newMsg.id) {
        socket.emit('mark_delivered', {
          message_id: newMsg.id,
          conversation_id: convId,
        });
        if (document.hidden || !isActive) {
          playMessageNotificationSound();
        }
        if (document.hidden) {
          document.title = `New message from ${newMsg.sender_name || 'Chat'} • Lax360`;
          showSystemNotification({
            title: newMsg.sender_name || 'New message',
            body: newMsg.message_type === 'text' ? newMsg.content : `Sent a ${newMsg.message_type}`,
            tag: `msg-${convId}`,
          });
        }
      }

      const summary = {
        id: newMsg.id,
        sender_id: newMsg.sender_id,
        sender_name: newMsg.sender_name,
        content: newMsg.message_type === 'text'
          ? newMsg.content
          : `[${(newMsg.message_type || 'media').charAt(0).toUpperCase() + (newMsg.message_type || 'media').slice(1)}] ${newMsg.content || ''}`.trim(),
        message_type: newMsg.message_type,
        created_at: newMsg.created_at,
      };

      const exists = conversationsRef.current.some((c) => String(c.id) === convId);
      if (!exists) {
        fetchConversations();
        return;
      }

      setConversations((prev) => {
        const updated = prev.map((c) => {
          if (String(c.id) !== convId) return c;
          const alreadyApplied = c.last_message?.id === newMsg.id;
          const shouldIncrement = !isActive && newMsg.sender_id !== user?.id && !alreadyApplied;
          return {
            ...c,
            last_message: summary,
            updated_at: newMsg.created_at || c.updated_at,
            unread_count: isActive ? 0 : (c.unread_count || 0) + (shouldIncrement ? 1 : 0),
          };
        });
        return [...updated].sort((a, b) => new Date(b.updated_at || 0) - new Date(a.updated_at || 0));
      });
    };

    const handleConversationUpdate = (data) => {
      if (!data?.conversation_id) return;
      const convId = String(data.conversation_id);
      const isActive = String(selectedConversationRef.current?.id) === convId;
      const exists = conversationsRef.current.some((c) => String(c.id) === convId);
      if (!exists) {
        fetchConversations();
        return;
      }

      setConversations((prev) => {
        const updated = prev.map((c) => {
          if (String(c.id) !== convId) return c;
          const incomingId = data.last_message?.id;
          const alreadyApplied = incomingId && c.last_message?.id === incomingId;
          const shouldIncrement = Boolean(data.unread_increment) && !isActive && !alreadyApplied;
          return {
            ...c,
            last_message: data.last_message || c.last_message,
            updated_at: data.last_message?.created_at || c.updated_at,
            unread_count: isActive ? 0 : (c.unread_count || 0) + (shouldIncrement ? 1 : 0),
          };
        });
        return [...updated].sort((a, b) => new Date(b.updated_at || 0) - new Date(a.updated_at || 0));
      });
    };

    const handleContactUpdated = (updatedContact) => {
      setContacts((prev) => {
        const idx = prev.findIndex((c) => c.id === updatedContact.id);
        if (idx !== -1) {
          return prev.map((c) => (c.id === updatedContact.id ? updatedContact : c));
        }
        return [...prev, updatedContact];
      });
      fetchConversations();
    };

    const handleContactDeleted = ({ contact_id }) => {
      setContacts((prev) => prev.filter((c) => c.id !== contact_id));
      fetchConversations();
    };

    const handleConversationDeleted = ({ conversation_id }) => {
      setConversations((prev) => prev.filter((c) => c.id !== conversation_id));
      if (selectedConversation?.id === conversation_id) {
        setSelectedConversation(null);
      }
    };

    const handleUserProfileUpdated = (updatedUser) => {
      if (!updatedUser?.id) return;
      const updatedId = String(updatedUser.id);
      const mergeParticipant = (p) =>
        String(p.id) === updatedId
          ? {
              ...p,
              full_name: updatedUser.full_name ?? p.full_name,
              display_name: p.contact_name || updatedUser.full_name || p.display_name,
              profile_picture: updatedUser.profile_picture ?? p.profile_picture,
              username: updatedUser.username ?? p.username,
              about: updatedUser.about ?? p.about,
              signature_emoji: p.contact_emoji || updatedUser.signature_emoji || p.signature_emoji,
              display_emoji: p.contact_emoji || updatedUser.signature_emoji || p.display_emoji,
            }
          : p;

      setContacts((prev) =>
        prev.map((c) =>
          String(c.registered_user_id) === updatedId
            ? {
                ...c,
                full_name: updatedUser.full_name ?? c.full_name,
                profile_picture: updatedUser.profile_picture ?? c.profile_picture,
                username: updatedUser.username ?? c.username,
                about: updatedUser.about ?? c.about,
                signature_emoji: updatedUser.signature_emoji ?? c.signature_emoji,
              }
            : c
        )
      );
      setConversations((prev) =>
        prev.map((conv) => ({
          ...conv,
          participant_details: conv.participant_details?.map(mergeParticipant),
        }))
      );
      setSelectedConversation((prev) => {
        if (!prev?.participant_details?.some((p) => String(p.id) === updatedId)) {
          return prev;
        }
        return {
          ...prev,
          participant_details: prev.participant_details.map(mergeParticipant),
        };
      });
    };

    const handleMessageRead = ({ conversation_id, read_by_user_id }) => {
      if (read_by_user_id === user?.id) {
        setConversations((prev) =>
          prev.map((c) => (c.id === conversation_id ? { ...c, unread_count: 0 } : c))
        );
      }
    };

    const triggerMeetingAlert = ({ code, title, body, hostName }) => {
      const key = String(code || title || 'meeting');
      const now = Date.now();
      const last = recentMeetingAlertsRef.current.get(key) || 0;
      if (now - last < 5000) return;
      recentMeetingAlertsRef.current.set(key, now);

      playMeetingNotificationSound();

      if (document.hidden) {
        document.title = `🔔 ${title || 'Meeting started!'} • Lax360`;
      }

      showSystemNotification({
        title: title || 'Lax360 Meetings',
        body: body || `Hosted by ${hostName || 'a team member'}. Click to join!`,
        tag: `meeting-${key}`,
        meetingCode: code || '',
        requireInteraction: true,
        onClick: () => {
          if (code) handleOpenMeetingByCode(code);
        },
      });
    };

    const handleMeetingInvited = (meeting) => {
      setMeetings((prev) => {
        const filtered = prev.filter((m) => m.code !== meeting.code);
        return [meeting, ...filtered];
      });
      setInviteToast(meeting);
      triggerMeetingAlert({
        code: meeting.code,
        title: `${meeting.host_name || 'Someone'} started a meeting`,
        body: `"${meeting.title || 'Lax360 Meeting'}" — click to join now.`,
        hostName: meeting.host_name,
      });
    };

    const handleNotificationNew = (notif) => {
      if (!notif?.id) return;
      setNotifications((prev) => {
        if (prev.some((n) => n.id === notif.id)) return prev;
        return [notif, ...prev];
      });
      setUnreadNotifications((c) => c + 1);

      if (notif.meeting_code) {
        triggerMeetingAlert({
          code: notif.meeting_code,
          title: notif.title || 'Lax360 Meetings',
          body: notif.message || '',
          hostName: notif.host_name,
        });

        // Show floating in-app toast for meeting notifications
        setInviteToast({
          code: notif.meeting_code,
          title: notif.meeting_title || notif.title,
          host_name: notif.host_name || 'Host',
          host_emoji: notif.host_emoji || '🚀',
          scheduled_at: notif.scheduled_at,
          isNotification: true,
        });
      } else {
        playMessageNotificationSound();
        showSystemNotification({
          title: notif.title || 'Lax360 Meetings Notification',
          body: notif.message || '',
          tag: `notif-${notif.id}`,
        });
      }
    };

    socket.on('conversation_update', handleConversationUpdate);
    socket.on('receive_message', handleReceiveMessage);
    socket.on('group_created', handleUpdate);
    socket.on('group_updated', handleUpdate);
    socket.on('contact_updated', handleContactUpdated);
    socket.on('contact_deleted', handleContactDeleted);
    socket.on('conversation_deleted', handleConversationDeleted);
    socket.on('user_profile_updated', handleUserProfileUpdated);
    socket.on('message_read', handleMessageRead);
    socket.on('meeting_invited', handleMeetingInvited);
    socket.on('notification_new', handleNotificationNew);

    return () => {
      socket.off('conversation_update', handleConversationUpdate);
      socket.off('receive_message', handleReceiveMessage);
      socket.off('group_created', handleUpdate);
      socket.off('group_updated', handleUpdate);
      socket.off('contact_updated', handleContactUpdated);
      socket.off('contact_deleted', handleContactDeleted);
      socket.off('conversation_deleted', handleConversationDeleted);
      socket.off('user_profile_updated', handleUserProfileUpdated);
      socket.off('message_read', handleMessageRead);
      socket.off('meeting_invited', handleMeetingInvited);
      socket.off('notification_new', handleNotificationNew);
    };
  }, [socket, user?.id, fetchConversations]);

  // Delete recent conversation
  const handleDeleteConversation = async (conversationId, title) => {
    if (!window.confirm(`Delete conversation with ${title || 'this contact'}? This will remove it from your recent chats.`)) return;
    try {
      await api.delete(`/conversations/${conversationId}`);
      if (selectedConversation?.id === conversationId) {
        setSelectedConversation(null);
      }
      setConversations((prev) => prev.filter((c) => c.id !== conversationId));
    } catch (err) {
      alert(err.response?.data?.detail || 'Failed to delete conversation');
    }
  };

  // Start a 1-to-1 conversation from contact list
  const handleStartChatWithUser = async (targetUserId) => {
    try {
      const res = await api.post('/conversations', {
        recipient_id: targetUserId,
        type: 'private',
      });
      setSelectedConversation(res.data);
      setActiveTab('chats');
      fetchConversations();
    } catch {
      alert('Failed to start chat');
    }
  };

  // Meetings handlers
  const handleStartInstantMeeting = async () => {
    setStartingInstant(true);
    try {
      const firstName = user?.full_name?.split(' ')[0] || 'Lax360';
      const res = await api.post('/meetings', {
        title: `${firstName}'s Instant Meeting`,
        description: '',
        is_instant: true,
        notify_all_members: true,
        duration_minutes: 60,
        allow_chat: true,
        allow_screen_share: true,
        mute_on_entry: false,
      });
      setMeetings((prev) => [res.data, ...prev.filter((m) => m.code !== res.data.code)]);
      setPreJoinMeeting(res.data);
    } catch (err) {
      alert(err.response?.data?.detail || 'Failed to start instant meeting');
    } finally {
      setStartingInstant(false);
    }
  };

  const handleOpenPreJoin = (meeting) => {
    setPreJoinMeeting(meeting);
    setInviteToast(null);
  };

  const handleOpenMeetingByCode = async (code) => {
    try {
      const res = await api.get(`/meetings/${encodeURIComponent(code)}`);
      if (res.data.status === 'ended') {
        alert('This meeting has already ended.');
        return;
      }
      setActiveTab('meetings');
      setPreJoinMeeting(res.data);
      setInviteToast(null);
    } catch {
      alert('Meeting not found or may have been deleted.');
    }
  };

  const handleMarkNotificationRead = async (notificationId) => {
    try {
      await api.post(`/notifications/${notificationId}/read`);
      setNotifications((prev) =>
        prev.map((n) => (n.id === notificationId ? { ...n, is_read: true } : n))
      );
      setUnreadNotifications((c) => Math.max(0, c - 1));
    } catch {}
  };

  const handleMarkAllNotificationsRead = async () => {
    try {
      await api.post('/notifications/read-all');
      setNotifications((prev) => prev.map((n) => ({ ...n, is_read: true })));
      setUnreadNotifications(0);
    } catch {}
  };

  const handleDeleteNotification = async (notificationId) => {
    try {
      const target = notifications.find((n) => n.id === notificationId);
      await api.delete(`/notifications/${notificationId}`);
      setNotifications((prev) => prev.filter((n) => n.id !== notificationId));
      if (target && !target.is_read) {
        setUnreadNotifications((c) => Math.max(0, c - 1));
      }
    } catch {}
  };

  const handleClearNotifications = async () => {
    if (!window.confirm('Clear all notifications?')) return;
    try {
      await api.delete('/notifications');
      setNotifications([]);
      setUnreadNotifications(0);
    } catch {}
  };

  const handleDeleteMeeting = async (meeting) => {
    const isHost = String(meeting.host_id) === String(user?.id);
    const msg = isHost
      ? `Delete meeting "${meeting.title}"?`
      : `Remove "${meeting.title}" from your meetings list?`;
    if (!window.confirm(msg)) return;
    try {
      await api.delete(`/meetings/${meeting.code}`);
      setMeetings((prev) => prev.filter((m) => m.code !== meeting.code));
    } catch (err) {
      alert(err.response?.data?.detail || 'Failed to delete meeting');
    }
  };

  const handleLeaveMeetingRoom = () => {
    setActiveMeetingSession(null);
    if (routeMeetingCode) {
      navigate('/', { replace: true });
    }
    fetchMeetings();
  };

  // Calculate total unread messages
  const totalUnread = conversations.reduce((acc, curr) => acc + (curr.unread_count || 0), 0);

  // Filter conversations
  const filteredConversations = conversations.filter((c) => {
    const isGroup = c.type === 'group';
    const otherPart = !isGroup
      ? c.participant_details?.find((p) => p.id !== user?.id)
      : null;
    const contactMatch = !isGroup && otherPart
      ? contacts.find((ct) => ct.registered_user_id === otherPart.id || (ct.phone_number && ct.phone_number === otherPart.phone_number))
      : null;

    const name = isGroup
      ? c.group_details?.group_name
      : (contactMatch?.contact_name || otherPart?.display_name || otherPart?.full_name);
    const matchesSearch = name?.toLowerCase().includes(searchQuery.toLowerCase());

    if (chatFilter === 'unread') return matchesSearch && c.unread_count > 0;
    if (chatFilter === 'groups') return matchesSearch && isGroup;
    return matchesSearch;
  });

  return (
    <div className="flex h-[100dvh] w-full overflow-hidden bg-[var(--bg-main)] text-[var(--text-primary)]">
      {/* 1. Left Sidebar Navigation */}
      <Sidebar
        activeTab={activeTab}
        setActiveTab={(tab) => {
          if (tab === 'settings' || tab === 'profile') {
            setShowSettings(true);
          } else {
            setActiveTab(tab);
            if (tab === 'meetings') fetchMeetings();
            if (tab === 'notifications') fetchNotifications();
          }
        }}
        unreadTotal={totalUnread}
        unreadNotifications={unreadNotifications}
      />

      {/* 2. Middle Panel: Conversations List OR Contacts OR Meetings List */}
      <div
        className={`${
          (selectedConversation && activeTab === 'chats') ? 'hidden md:flex' : 'flex'
        } ${activeTab === 'meetings' ? 'hidden lg:flex' : ''} flex-1 min-w-0 md:flex-none md:w-80 lg:w-96 h-full flex-col bg-[var(--bg-secondary)] border-r border-[var(--border-color)] shrink-0 overflow-hidden select-none`}
      >
        {activeTab === 'chats' ? (
          <>
            {/* Chats List Header */}
            <div className="p-4 border-b border-[var(--border-subtle)] space-y-3">
              <div className="flex items-center justify-between">
                <h2 className="text-[20px] font-bold tracking-tight text-[var(--accent)] select-none">
                  Lax360 Meetings
                </h2>

                <div className="flex items-center space-x-1.5">
                  <div className="relative" ref={plusMenuRef}>
                    <button
                      type="button"
                      onClick={() => setShowPlusMenu((prev) => !prev)}
                      className={`w-8 h-8 rounded-full flex items-center justify-center transition-all cursor-pointer ${
                        showPlusMenu
                          ? 'bg-[var(--accent)] text-white'
                          : 'bg-[var(--accent)]/15 text-[var(--accent)] hover:bg-[var(--accent)] hover:text-white'
                      }`}
                      title="Add Contact or Create Group"
                      aria-haspopup="menu"
                      aria-expanded={showPlusMenu}
                    >
                      <Plus
                        size={18}
                        strokeWidth={2.5}
                        className={`transition-transform duration-150 ${showPlusMenu ? 'rotate-45' : ''}`}
                      />
                    </button>

                    {showPlusMenu && (
                      <div
                        role="menu"
                        className="absolute right-0 top-full mt-2 w-48 py-1.5 rounded-2xl bg-[var(--bg-secondary)] border border-[var(--border-color)] shadow-xl z-30"
                      >
                        <button
                          type="button"
                          role="menuitem"
                          onClick={() => {
                            setShowPlusMenu(false);
                            setShowAddContact(true);
                          }}
                          className="w-full px-3.5 py-2.5 flex items-center space-x-3 text-left text-sm font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors cursor-pointer"
                        >
                          <span className="w-7 h-7 rounded-xl bg-[var(--accent)]/15 text-[var(--accent)] flex items-center justify-center shrink-0">
                            <UserPlus size={15} />
                          </span>
                          <span>Add Contact</span>
                        </button>
                        <button
                          type="button"
                          role="menuitem"
                          onClick={() => {
                            setShowPlusMenu(false);
                            setShowCreateGroup(true);
                          }}
                          className="w-full px-3.5 py-2.5 flex items-center space-x-3 text-left text-sm font-medium text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors cursor-pointer"
                        >
                          <span className="w-7 h-7 rounded-xl bg-[var(--accent)]/15 text-[var(--accent)] flex items-center justify-center shrink-0">
                            <Users size={15} />
                          </span>
                          <span>Create Group</span>
                        </button>
                      </div>
                    )}
                  </div>
                  <button
                    onClick={() => setShowSettings(true)}
                    className="p-1.5 rounded-xl text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] hover:text-[var(--text-primary)] transition-colors cursor-pointer"
                    title="Menu"
                  >
                    <MoreVertical size={18} />
                  </button>
                </div>
              </div>

              {/* Search Bar */}
              <div className="relative">
                <Search
                  size={16}
                  className="absolute left-3.5 top-1/2 -translate-y-1/2 text-[var(--text-muted)]"
                />
                <input
                  type="text"
                  placeholder="Search or start a new chat"
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  className="w-full pl-10 pr-4 py-2 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-[14px] text-[var(--text-primary)] placeholder-[var(--text-muted)] focus:outline-none focus:ring-1 focus:ring-[var(--accent)]"
                />
              </div>

              {/* Filter Pills */}
              <div className="flex items-center space-x-2">
                {[
                  { id: 'all', label: 'All' },
                  { id: 'unread', label: totalUnread > 0 ? `Unread ${totalUnread}` : 'Unread' },
                  { id: 'groups', label: 'Groups' },
                ].map((f) => (
                  <button
                    key={f.id}
                    onClick={() => setChatFilter(f.id)}
                    className={`px-3.5 py-1.5 rounded-full text-[13px] font-medium transition-colors cursor-pointer ${
                      chatFilter === f.id
                        ? 'bg-[var(--accent)] text-white shadow-sm'
                        : 'bg-[var(--bg-card)] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)]'
                    }`}
                  >
                    {f.label}
                  </button>
                ))}
              </div>
            </div>

            {/* Conversation Items List */}
            <div className="flex-1 overflow-y-auto divide-y divide-[var(--border-subtle)]">
              {filteredConversations.length === 0 ? (
                <div className="flex flex-col items-center justify-center p-8 text-center text-[var(--text-muted)]">
                  <MessageSquare size={32} className="mb-2 opacity-50" />
                  <p className="text-[14px] font-semibold text-[var(--text-secondary)]">No conversations</p>
                  <p className="text-[12px] mt-1">Start a conversation from your contacts.</p>
                </div>
              ) : (
                filteredConversations.map((conv) => {
                  const isGroup = conv.type === 'group';
                  const otherPart = !isGroup
                    ? conv.participant_details?.find((p) => p.id !== user?.id)
                    : null;
                  const contactMatch = !isGroup && otherPart
                    ? contacts.find((ct) => ct.registered_user_id === otherPart.id || (ct.phone_number && ct.phone_number === otherPart.phone_number))
                    : null;

                  const title = isGroup
                    ? conv.group_details?.group_name
                    : (contactMatch?.contact_name || otherPart?.display_name || otherPart?.full_name);
                  const avatar = isGroup ? conv.group_details?.group_picture : otherPart?.profile_picture;
                  const emoji = isGroup
                    ? '👥'
                    : (contactMatch?.contact_emoji || otherPart?.display_emoji || otherPart?.signature_emoji);
                  const isOnline = !isGroup && (onlineUsers.has(otherPart?.id) || otherPart?.online_status);
                  const isSelected = selectedConversation?.id === conv.id;

                  return (
                    <div
                      key={conv.id}
                      onClick={() => setSelectedConversation(conv)}
                      className={`p-3 sm:px-3.5 sm:py-3 flex items-center space-x-3 transition-colors cursor-pointer group relative ${
                        isSelected
                          ? 'bg-[var(--accent-light)] border-l-4 border-[var(--accent)]'
                          : 'hover:bg-[var(--bg-hover)]'
                      }`}
                    >
                      <Avatar
                        src={avatar}
                        name={title}
                        size="md"
                        isOnline={isOnline}
                      />

                      <div className="flex-1 min-w-0">
                        <div className="flex items-center justify-between mb-0.5">
                          <div className="flex items-center space-x-1 min-w-0">
                            <span className="text-[16px] font-semibold text-[var(--text-primary)] truncate">
                              {title}
                            </span>
                            <SignatureEmoji emoji={emoji} />
                          </div>
                          <span className="text-[12px] text-[var(--text-muted)] font-normal shrink-0 ml-1">
                            {formatTime(conv.last_message?.created_at || conv.updated_at)}
                          </span>
                        </div>

                        <div className="flex items-center justify-between">
                          <p className="text-[14px] text-[var(--text-muted)] truncate max-w-[190px] leading-snug">
                            {conv.last_message?.content || 'No messages yet'}
                          </p>

                          <div className="flex items-center space-x-1 shrink-0 ml-2">
                            {conv.is_pinned && <Pin size={13} className="text-amber-400" />}
                            {conv.is_muted && <VolumeX size={13} className="text-[var(--text-muted)]" />}
                            {conv.unread_count > 0 && (
                              <span className="min-w-[20px] h-5 px-1.5 rounded-full bg-[var(--accent)] text-white text-[11px] font-bold flex items-center justify-center">
                                {conv.unread_count}
                              </span>
                            )}
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                handleDeleteConversation(conv.id, title);
                              }}
                              className="opacity-0 group-hover:opacity-100 p-1 rounded-lg text-[var(--text-muted)] hover:text-rose-500 hover:bg-rose-500/10 transition-all cursor-pointer"
                              title="Delete conversation"
                            >
                              <Trash2 size={13} />
                            </button>
                          </div>
                        </div>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </>
        ) : activeTab === 'contacts' ? (
          <ContactList
            contacts={contacts}
            categories={categories}
            onAddContact={() => setShowAddContact(true)}
            onEditContact={(contact) => {
              setEditingContact(contact);
              setShowEditContact(true);
            }}
            onContactDeleted={() => {
              fetchContacts();
              fetchConversations();
            }}
            onStartChat={handleStartChatWithUser}
            onManageCategories={() => {}}
          />
        ) : activeTab === 'meetings' ? (
          <MeetingsListPanel
            meetings={meetings}
            loading={meetingsLoading}
            onOpenSchedule={() => setShowScheduleMeeting(true)}
            onStartInstant={handleStartInstantMeeting}
            onJoinMeeting={handleOpenPreJoin}
            onDeleteMeeting={handleDeleteMeeting}
          />
        ) : activeTab === 'notifications' ? (
          <NotificationsPanel
            notifications={notifications}
            unreadCount={unreadNotifications}
            onClose={() => setActiveTab('chats')}
            onMarkRead={handleMarkNotificationRead}
            onMarkAllRead={handleMarkAllNotificationsRead}
            onDelete={handleDeleteNotification}
            onClearAll={handleClearNotifications}
            onOpenMeeting={handleOpenMeetingByCode}
          />
        ) : null}
      </div>

      {/* 3. Main Workspace Window */}
      <div
        className={`${
          (selectedConversation && activeTab === 'chats') || activeTab === 'meetings'
            ? 'flex'
            : 'hidden md:flex'
        } flex-1 min-w-0 h-full overflow-hidden flex-col bg-[var(--bg-main)]`}
      >
        {activeTab === 'meetings' ? (
          <MeetingsHome
            meetings={meetings}
            startingInstant={startingInstant}
            onStartInstant={handleStartInstantMeeting}
            onOpenSchedule={() => setShowScheduleMeeting(true)}
            onJoinMeeting={handleOpenPreJoin}
          />
        ) : selectedConversation ? (
          <ChatArea
            conversation={selectedConversation}
            contacts={contacts}
            onBack={() => setSelectedConversation(null)}
            onOpenDetails={() => setShowRightPanel(!showRightPanel)}
            onAddMembers={() => {
              setAddMemberGroupSnapshot(null);
              setShowAddGroupMembers(true);
            }}
            onDeleteConversation={() => {
              const otherPart = selectedConversation.participant_details?.find((p) => p.id !== user?.id);
              const contactMatch = contacts.find((ct) => ct.registered_user_id === otherPart?.id || ct.phone_number === otherPart?.phone_number);
              const title = selectedConversation.type === 'group'
                ? selectedConversation.group_details?.group_name
                : (contactMatch?.contact_name || otherPart?.display_name || otherPart?.full_name);
              handleDeleteConversation(selectedConversation.id, title);
            }}
          />
        ) : (
          <div className="flex-1 flex flex-col items-center justify-center p-8 text-center select-none">
            <AppLogo className="w-24 h-24 drop-shadow-xl mb-4" />
            <h3 className="text-2xl font-black text-[var(--text-primary)]">LAX360 MEETINGS</h3>
            <p className="text-xs font-semibold text-[var(--accent)] uppercase tracking-widest mt-1">
              Connect Beyond Conversations
            </p>
            <p className="text-xs text-[var(--text-muted)] max-w-sm mt-3 leading-relaxed">
              Select a conversation to start messaging, or open the Meetings tab to launch a video room like Google Meet & Teams.
            </p>
            <button
              type="button"
              onClick={() => setActiveTab('meetings')}
              className="mt-6 py-2.5 px-5 rounded-2xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-bold shadow-lg shadow-[var(--accent)]/25 flex items-center space-x-2 transition-all hover:scale-105 cursor-pointer"
            >
              <Video size={16} />
              <span>Open Meetings</span>
            </button>
          </div>
        )}
      </div>

      {/* 4. Optional Right Panel (Contact or Group Details) */}
      {showRightPanel && selectedConversation && activeTab === 'chats' && (
        <RightPanel
          conversation={selectedConversation}
          onClose={() => setShowRightPanel(false)}
          onGroupUpdated={fetchConversations}
          onAddMembers={(grp) => {
            setAddMemberGroupSnapshot(grp || null);
            setShowAddGroupMembers(true);
          }}
        />
      )}

      {/* 5. Meeting Invite Real-Time Toast */}
      {inviteToast && !activeMeetingSession && (
        <div className="fixed bottom-5 right-5 z-50 w-80 p-4 rounded-2xl bg-[var(--bg-secondary)] border border-[var(--accent)]/40 shadow-2xl space-y-3 animate-in slide-in-from-bottom-4">
          <div className="flex items-start justify-between gap-2">
            <div className="flex items-center space-x-2.5 min-w-0">
              <div className="w-9 h-9 rounded-xl bg-[var(--accent)]/15 text-[var(--accent)] flex items-center justify-center shrink-0">
                <Video size={18} />
              </div>
              <div className="min-w-0">
                <p className="text-[10px] font-bold uppercase tracking-wider text-[var(--accent)]">
                  Meeting Invite
                </p>
                <p className="text-xs font-bold text-[var(--text-primary)] truncate">
                  {inviteToast.title}
                </p>
                <p className="text-[11px] text-[var(--text-muted)] truncate">
                  From {inviteToast.host_name}
                </p>
              </div>
            </div>
            <button
              type="button"
              onClick={() => setInviteToast(null)}
              className="p-1 text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
            >
              <X size={14} />
            </button>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => setInviteToast(null)}
              className="flex-1 py-1.5 rounded-xl bg-[var(--bg-card)] text-[var(--text-secondary)] text-xs font-semibold cursor-pointer"
            >
              Dismiss
            </button>
            <button
              type="button"
              onClick={() =>
                inviteToast.isNotification
                  ? handleOpenMeetingByCode(inviteToast.code)
                  : handleOpenPreJoin(inviteToast)
              }
              className="flex-1 py-1.5 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-bold cursor-pointer"
            >
              {inviteToast.isNotification ? 'View / Join' : 'Join'}
            </button>
          </div>
        </div>
      )}

      {/* 6. Modals */}
      <SettingsModal
        isOpen={showSettings}
        onClose={() => setShowSettings(false)}
      />

      <AddContactModal
        isOpen={showAddContact}
        onClose={() => setShowAddContact(false)}
        onContactAdded={() => {
          fetchContacts();
          fetchConversations();
        }}
        onStartChat={handleStartChatWithUser}
      />

      <EditContactModal
        contact={editingContact}
        isOpen={showEditContact}
        onClose={() => setShowEditContact(false)}
        onContactUpdated={() => {
          fetchContacts();
          fetchConversations();
        }}
        onContactDeleted={() => {
          fetchContacts();
          fetchConversations();
        }}
      />

      <CreateGroupModal
        isOpen={showCreateGroup}
        onClose={() => setShowCreateGroup(false)}
        contacts={contacts}
        onGroupCreated={() => {
          fetchConversations();
        }}
      />

      <AddGroupMemberModal
        isOpen={showAddGroupMembers && selectedConversation?.type === 'group'}
        onClose={() => setShowAddGroupMembers(false)}
        groupId={selectedConversation?.group_id}
        groupName={
          addMemberGroupSnapshot?.group_name ||
          selectedConversation?.group_details?.group_name
        }
        existingMemberIds={
          addMemberGroupSnapshot?.members ||
          selectedConversation?.participants ||
          []
        }
        contacts={contacts}
        onMembersAdded={() => {
          fetchConversations();
        }}
      />

      <ScheduleMeetingModal
        isOpen={showScheduleMeeting}
        onClose={() => setShowScheduleMeeting(false)}
        contacts={contacts}
        onMeetingCreated={(m) => {
          setMeetings((prev) => [m, ...prev.filter((item) => item.code !== m.code)]);
        }}
        onJoinNow={(m) => setPreJoinMeeting(m)}
      />

      {preJoinMeeting && (
        <MeetingPreJoinModal
          meeting={preJoinMeeting}
          onClose={() => {
            setPreJoinMeeting(null);
            if (routeMeetingCode) navigate('/', { replace: true });
          }}
          onJoin={({ meeting, micOn, camOn }) => {
            setPreJoinMeeting(null);
            setActiveMeetingSession({ meeting, micOn, camOn });
          }}
        />
      )}

      {activeMeetingSession && (
        <MeetingRoom
          meeting={activeMeetingSession.meeting}
          initialMicOn={activeMeetingSession.micOn}
          initialCamOn={activeMeetingSession.camOn}
          onLeave={handleLeaveMeetingRoom}
        />
      )}
    </div>
  );
}
