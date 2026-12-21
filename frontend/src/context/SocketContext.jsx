import React, { createContext, useContext, useEffect, useState, useRef, useCallback } from 'react';
import { io } from 'socket.io-client';
import { useAuth } from './AuthContext';

const SocketContext = createContext();

export function SocketProvider({ children }) {
  const { token, user } = useAuth();
  const [socket, setSocket] = useState(null);
  const [connected, setConnected] = useState(false);
  const [onlineUsers, setOnlineUsers] = useState(new Set());
  const socketRef = useRef(null);
  const activeConversationIdRef = useRef(null);
  const joinedConversationIdRef = useRef(null);

  useEffect(() => {
    if (!token || !user?.id) {
      if (socketRef.current) {
        socketRef.current.disconnect();
        socketRef.current = null;
        setSocket(null);
        setConnected(false);
      }
      return;
    }

    // Connect to Socket.IO backend
    const getSocketUrl = () => {
      if (import.meta.env.VITE_SOCKET_URL) {
        return import.meta.env.VITE_SOCKET_URL.trim().replace(/\/+$/, '');
      }
      if (import.meta.env.VITE_API_URL) {
        return import.meta.env.VITE_API_URL.trim().replace(/\/api\/?$/, '').replace(/\/+$/, '');
      }
      // Vercel rewrites do not support WebSocket upgrades; connect directly to the backend host
      if (typeof window !== 'undefined' && window.location.hostname.endsWith('vercel.app')) {
        return 'https://chatbox-confab.onrender.com';
      }
      return window.location.origin;
    };

    const socketUrl = getSocketUrl();
    const s = io(socketUrl, {
      auth: (cb) => {
        cb({ token: localStorage.getItem('confab_access_token') || token });
      },
      path: '/socket.io',
      transports: ['polling', 'websocket'],
      upgrade: true,
      reconnection: true,
      reconnectionAttempts: Infinity,
      reconnectionDelay: 1000,
      reconnectionDelayMax: 5000,
    });

    s.on('connect', () => {
      console.log('[Socket] Connected:', s.id, 'user:', user.id);
      setConnected(true);
      joinedConversationIdRef.current = null;
      if (activeConversationIdRef.current) {
        const convId = String(activeConversationIdRef.current);
        console.log('[Socket] Joining active conversation:', convId);
        joinedConversationIdRef.current = convId;
        s.emit('join_conversation', { conversation_id: convId });
      }
    });

    s.on('connect_error', (err) => {
      console.error('[Socket] Connection error:', err.message);
      setConnected(false);
    });

    s.io.on('reconnect_attempt', (attempt) => {
      console.log('[Socket] Reconnect attempt:', attempt);
    });

    s.io.on('reconnect_error', (err) => {
      console.error('[Socket] Reconnect error:', err.message);
    });

    s.on('disconnect', (reason) => {
      console.log('[Socket] Disconnected:', reason);
      joinedConversationIdRef.current = null;
      setConnected(false);
    });

    s.on('user_status', (data) => {
      setOnlineUsers((prev) => {
        const next = new Set(prev);
        if (data.online) {
          next.add(data.user_id);
        } else {
          next.delete(data.user_id);
        }
        return next;
      });
    });

    socketRef.current = s;
    setSocket(s);

    return () => {
      s.disconnect();
      if (socketRef.current === s) {
        socketRef.current = null;
        setSocket(null);
        setConnected(false);
      }
    };
  }, [token, user?.id]);

  const joinConversation = useCallback((conversationId) => {
    if (!conversationId) return;
    const convId = String(conversationId);
    activeConversationIdRef.current = convId;
    if (socketRef.current?.connected && joinedConversationIdRef.current !== convId) {
      joinedConversationIdRef.current = convId;
      console.log('[Socket] Joining conversation:', convId);
      socketRef.current.emit('join_conversation', { conversation_id: convId });
    }
  }, []);

  const leaveConversation = useCallback((conversationId) => {
    if (!conversationId) return;
    const convId = String(conversationId);
    if (activeConversationIdRef.current === convId) {
      activeConversationIdRef.current = null;
    }
    if (socketRef.current?.connected && joinedConversationIdRef.current === convId) {
      joinedConversationIdRef.current = null;
      console.log('[Socket] Leaving conversation:', convId);
      socketRef.current.emit('leave_conversation', { conversation_id: convId });
    } else if (joinedConversationIdRef.current === convId) {
      joinedConversationIdRef.current = null;
    }
  }, []);

  const emitTyping = useCallback((conversationId, isTyping) => {
    if (socketRef.current && user) {
      const eventName = isTyping ? 'typing_start' : 'typing_stop';
      socketRef.current.emit(eventName, {
        conversation_id: conversationId,
        user_name: user.full_name,
      });
    }
  }, [user]);

  return (
    <SocketContext.Provider
      value={{
        socket,
        connected,
        onlineUsers,
        joinConversation,
        leaveConversation,
        emitTyping,
      }}
    >
      {children}
    </SocketContext.Provider>
  );
}

export const useSocket = () => useContext(SocketContext);
