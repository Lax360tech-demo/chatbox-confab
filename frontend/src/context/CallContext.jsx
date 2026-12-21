import React, { createContext, useContext, useState, useEffect, useRef, useCallback } from 'react';
import { useSocket } from './SocketContext';
import { useAuth } from './AuthContext';
import api from '../services/api';

const CallContext = createContext();

function buildRtcConfig() {
  const iceServers = [];

  // Free STUN servers (overrideable via VITE_STUN_URLS comma-separated env var)
  const envStun = import.meta.env.VITE_STUN_URLS;
  if (envStun) {
    envStun
      .split(',')
      .map((u) => u.trim())
      .filter(Boolean)
      .forEach((urls) => iceServers.push({ urls }));
  } else {
    iceServers.push(
      { urls: 'stun:stun.l.google.com:19302' },
      { urls: 'stun:stun1.l.google.com:19302' }
    );
  }

  // Optional TURN relay server via environment variables
  const turnUrl = import.meta.env.VITE_TURN_URL?.trim();
  if (turnUrl) {
    const turnUrls = turnUrl.split(',').map((u) => u.trim()).filter(Boolean);
    const turnEntry = { urls: turnUrls.length === 1 ? turnUrls[0] : turnUrls };
    if (import.meta.env.VITE_TURN_USERNAME) {
      turnEntry.username = import.meta.env.VITE_TURN_USERNAME.trim();
    }
    if (import.meta.env.VITE_TURN_CREDENTIAL) {
      turnEntry.credential = import.meta.env.VITE_TURN_CREDENTIAL.trim();
    }
    iceServers.push(turnEntry);
  }

  return {
    iceServers,
    iceCandidatePoolSize: 4,
  };
}

const RTC_CONFIG = buildRtcConfig();

function serializeDescription(desc) {
  return desc ? { type: desc.type, sdp: desc.sdp } : null;
}

function getMediaErrorMessage(err, callType) {
  const mediaLabel = callType === 'video' ? 'camera and microphone' : 'microphone';
  if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
    return 'Your browser does not support camera/microphone access (or you are not on HTTPS / localhost).';
  }
  switch (err?.name) {
    case 'NotAllowedError':
    case 'PermissionDeniedError':
      return `Permission denied. Please allow ${mediaLabel} access in your browser settings and try again.`;
    case 'NotFoundError':
    case 'DevicesNotFoundError':
      return `No ${mediaLabel} device found. Please connect a device and try again.`;
    case 'NotReadableError':
    case 'TrackStartError':
      return `Your ${mediaLabel} is currently in use by another app or tab.`;
    case 'OverconstrainedError':
      return `Requested ${mediaLabel} settings are not supported by your device.`;
    default:
      return `Could not access ${mediaLabel}. Please check permissions and devices.`;
  }
}

export function CallProvider({ children }) {
  const { socket } = useSocket();
  const { user } = useAuth();

  const [callState, setCallState] = useState(null); // { callId, targetId, targetName, targetAvatar, targetEmoji, callType, direction, status }
  const [localStream, setLocalStream] = useState(null);
  const [remoteStream, setRemoteStream] = useState(null);
  const [isAudioMuted, setIsAudioMuted] = useState(false);
  const [isVideoDisabled, setIsVideoDisabled] = useState(false);
  const [callDuration, setCallDuration] = useState(0);
  const [connectionState, setConnectionState] = useState('new'); // 'new' | 'connecting' | 'connected' | 'reconnecting' | 'failed'
  const [callError, setCallError] = useState('');

  const pcRef = useRef(null);
  const timerRef = useRef(null);
  const localStreamRef = useRef(null);
  const remoteStreamRef = useRef(null);
  const callStateRef = useRef(null);
  const pendingCandidatesRef = useRef([]);
  const pendingRemoteOfferRef = useRef(null);
  const iceRestartAttemptedRef = useRef(false);

  callStateRef.current = callState;

  // Clean up streams & peer connection
  const cleanupCall = useCallback((errorMsg = '') => {
    if (timerRef.current) {
      clearInterval(timerRef.current);
      timerRef.current = null;
    }
    if (localStreamRef.current) {
      localStreamRef.current.getTracks().forEach((track) => track.stop());
      localStreamRef.current = null;
    }
    if (remoteStreamRef.current) {
      remoteStreamRef.current.getTracks().forEach((track) => track.stop());
      remoteStreamRef.current = null;
    }
    if (pcRef.current) {
      pcRef.current.onicecandidate = null;
      pcRef.current.ontrack = null;
      pcRef.current.oniceconnectionstatechange = null;
      pcRef.current.onconnectionstatechange = null;
      pcRef.current.close();
      pcRef.current = null;
    }
    pendingCandidatesRef.current = [];
    pendingRemoteOfferRef.current = null;
    iceRestartAttemptedRef.current = false;
    setLocalStream(null);
    setRemoteStream(null);
    setCallState(null);
    setCallDuration(0);
    setIsAudioMuted(false);
    setIsVideoDisabled(false);
    setConnectionState('new');
    if (errorMsg) {
      setCallError(errorMsg);
    }
  }, []);

  const drainPendingCandidates = useCallback(async (pc) => {
    while (pendingCandidatesRef.current.length > 0) {
      const cand = pendingCandidatesRef.current.shift();
      try {
        await pc.addIceCandidate(new RTCIceCandidate(cand));
      } catch (e) {
        console.warn('Candidate queue add error:', e);
      }
    }
  }, []);

  useEffect(() => {
    if (!socket) return;

    const handleIncomingCall = (data) => {
      console.log('Incoming call received:', data);
      const current = callStateRef.current;
      // Ignore duplicate incoming_call event for the same call_id
      if (current && String(current.callId) === String(data.call_id)) {
        return;
      }
      setCallError('');
      setCallState({
        callId: data.call_id,
        targetId: data.caller_id,
        targetName: data.caller_name || data.caller_info?.name || 'Confab User',
        targetAvatar: data.caller_avatar || data.caller_info?.avatar || '',
        targetEmoji: data.caller_emoji || data.caller_info?.emoji || '🚀',
        callType: data.call_type || 'audio',
        direction: 'incoming',
        status: 'ringing',
        conversationId: data.conversation_id,
      });
    };

    const handleCallAnswered = async (data) => {
      const current = callStateRef.current;
      if (!current || (data?.call_id && String(current.callId) !== String(data.call_id))) {
        return;
      }
      if (!data.accepted) {
        cleanupCall('Call was declined.');
        return;
      }
      setCallState((prev) => (prev ? { ...prev, status: 'connected' } : null));
      startTimer();
    };

    const handleWebRtcSignal = async ({ sender_id, signal }) => {
      try {
        if (!signal) return;
        if (signal.sdp) {
          if (!pcRef.current) {
            if (signal.sdp.type === 'offer') {
              pendingRemoteOfferRef.current = signal.sdp;
            }
            return;
          }

          const pc = pcRef.current;
          await pc.setRemoteDescription(new RTCSessionDescription(signal.sdp));
          await drainPendingCandidates(pc);

          if (signal.sdp.type === 'offer') {
            const answer = await pc.createAnswer();
            await pc.setLocalDescription(answer);
            socket.emit('webrtc_signal', {
              target_id: sender_id,
              signal: { sdp: serializeDescription(pc.localDescription) },
            });
          }
        } else if (signal.candidate) {
          if (pcRef.current && pcRef.current.remoteDescription) {
            await pcRef.current.addIceCandidate(new RTCIceCandidate(signal.candidate));
          } else {
            pendingCandidatesRef.current.push(signal.candidate);
          }
        }
      } catch (err) {
        console.error('WebRTC signal handling error:', err);
      }
    };

    const handleCallEnded = (data) => {
      const current = callStateRef.current;
      if (data?.call_id && current && String(current.callId) !== String(data.call_id)) {
        return;
      }
      cleanupCall();
    };

    const handleCallRejected = (data) => {
      const current = callStateRef.current;
      if (data?.call_id && current && String(current.callId) !== String(data.call_id)) {
        return;
      }
      cleanupCall('Call was declined.');
    };

    socket.on('incoming_call', handleIncomingCall);
    socket.on('call_answered', handleCallAnswered);
    socket.on('webrtc_signal', handleWebRtcSignal);
    socket.on('call_ended', handleCallEnded);
    socket.on('call_rejected', handleCallRejected);

    return () => {
      socket.off('incoming_call', handleIncomingCall);
      socket.off('call_answered', handleCallAnswered);
      socket.off('webrtc_signal', handleWebRtcSignal);
      socket.off('call_ended', handleCallEnded);
      socket.off('call_rejected', handleCallRejected);
    };
  }, [socket, cleanupCall, drainPendingCandidates]);

  const startTimer = () => {
    if (timerRef.current) clearInterval(timerRef.current);
    timerRef.current = setInterval(() => {
      setCallDuration((prev) => prev + 1);
    }, 1000);
  };

  const setupPeerConnection = (targetUserId, direction) => {
    if (pcRef.current) {
      pcRef.current.close();
      pcRef.current = null;
    }

    const pc = new RTCPeerConnection(RTC_CONFIG);
    pcRef.current = pc;
    remoteStreamRef.current = new MediaStream();
    setConnectionState('connecting');

    pc.onicecandidate = (event) => {
      if (event.candidate && socket) {
        socket.emit('webrtc_signal', {
          target_id: targetUserId,
          signal: { candidate: event.candidate.toJSON ? event.candidate.toJSON() : event.candidate },
        });
      }
    };

    pc.ontrack = (event) => {
      console.log('WebRTC remote track received:', event.track.kind, 'streams:', event.streams?.length);
      if (event.streams && event.streams[0]) {
        event.streams[0].getTracks().forEach((track) => {
          if (!remoteStreamRef.current.getTracks().some((t) => t.id === track.id)) {
            remoteStreamRef.current.addTrack(track);
          }
        });
      } else if (event.track) {
        if (!remoteStreamRef.current.getTracks().some((t) => t.id === event.track.id)) {
          remoteStreamRef.current.addTrack(event.track);
        }
      }
      // Clone MediaStream reference so React reliably re-renders and re-binds <video>.srcObject
      setRemoteStream(new MediaStream(remoteStreamRef.current.getTracks()));
    };

    const handleStateChange = async () => {
      const state = pc.connectionState || pc.iceConnectionState;
      console.log('WebRTC connection state:', pc.connectionState, 'ICE state:', pc.iceConnectionState);

      if (state === 'connected' || state === 'completed') {
        iceRestartAttemptedRef.current = false;
        setConnectionState('connected');
      } else if (state === 'disconnected') {
        setConnectionState('reconnecting');
        if (direction === 'outgoing' && !iceRestartAttemptedRef.current && socket) {
          iceRestartAttemptedRef.current = true;
          try {
            const offer = await pc.createOffer({ iceRestart: true });
            await pc.setLocalDescription(offer);
            socket.emit('webrtc_signal', {
              target_id: targetUserId,
              signal: { sdp: serializeDescription(pc.localDescription) },
            });
          } catch (e) {
            console.warn('ICE restart failed:', e);
          }
        }
      } else if (state === 'failed') {
        setConnectionState('failed');
        setCallError('Connection lost. Check your network or configure a TURN server.');
      } else if (state === 'closed') {
        setConnectionState('new');
      }
    };

    pc.onconnectionstatechange = handleStateChange;
    pc.oniceconnectionstatechange = handleStateChange;

    return pc;
  };

  const startCall = async ({ receiverId, receiverName, receiverAvatar, receiverEmoji, conversationId, callType }) => {
    setCallError('');
    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        throw new Error('Media devices unavailable');
      }

      // 1. Request camera/microphone permissions BEFORE ringing the receiver
      const constraints = {
        audio: true,
        video: callType === 'video' ? { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: 'user' } : false,
      };
      const stream = await navigator.mediaDevices.getUserMedia(constraints);
      localStreamRef.current = stream;
      setLocalStream(stream);

      // 2. Log call to backend API (also emits incoming_call)
      const res = await api.post('/calls', {
        receiver_ids: [receiverId],
        conversation_id: conversationId,
        call_type: callType,
      });
      const callData = res.data;

      // 3. Setup WebRTC peer connection and attach local tracks
      const pc = setupPeerConnection(receiverId, 'outgoing');
      stream.getTracks().forEach((track) => pc.addTrack(track, stream));

      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);

      // 4. Update UI state
      setCallState({
        callId: callData.id,
        targetId: receiverId,
        targetName: receiverName,
        targetAvatar: receiverAvatar,
        targetEmoji: receiverEmoji,
        callType,
        direction: 'outgoing',
        status: 'calling',
        conversationId,
      });

      // 5. Emit signaling events (offer SDP + fallback call_user)
      if (socket) {
        socket.emit('call_user', {
          receiver_id: receiverId,
          call_id: callData.id,
          call_type: callType,
          conversation_id: conversationId,
          caller_name: user?.full_name || 'Confab User',
          caller_avatar: user?.profile_picture || '',
          caller_emoji: user?.signature_emoji || '🚀',
          caller_info: {
            name: user?.full_name || 'Confab User',
            avatar: user?.profile_picture || '',
            emoji: user?.signature_emoji || '🚀',
          },
        });

        socket.emit('webrtc_signal', {
          target_id: receiverId,
          signal: { sdp: serializeDescription(pc.localDescription) },
        });
      }
    } catch (err) {
      console.error('Failed to start call:', err);
      const msg = getMediaErrorMessage(err, callType);
      cleanupCall(msg);
      alert(msg);
    }
  };

  const acceptCall = async () => {
    if (!callState) return;
    setCallError('');
    try {
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        throw new Error('Media devices unavailable');
      }

      // 1. Request camera/microphone permissions
      const constraints = {
        audio: true,
        video: callState.callType === 'video' ? { width: { ideal: 1280 }, height: { ideal: 720 }, facingMode: 'user' } : false,
      };
      const stream = await navigator.mediaDevices.getUserMedia(constraints);
      localStreamRef.current = stream;
      setLocalStream(stream);

      // 2. Setup WebRTC peer connection and attach local tracks
      const pc = setupPeerConnection(callState.targetId, 'incoming');
      stream.getTracks().forEach((track) => pc.addTrack(track, stream));

      // 3. Apply buffered offer SDP (if already received) and send answer
      if (pendingRemoteOfferRef.current) {
        await pc.setRemoteDescription(new RTCSessionDescription(pendingRemoteOfferRef.current));
        pendingRemoteOfferRef.current = null;
        await drainPendingCandidates(pc);

        const answer = await pc.createAnswer();
        await pc.setLocalDescription(answer);

        if (socket) {
          socket.emit('webrtc_signal', {
            target_id: callState.targetId,
            signal: { sdp: serializeDescription(pc.localDescription) },
          });
        }
      }

      // 4. Notify backend
      await api.post(`/calls/${callState.callId}/action`, { action: 'accept' });

      // 5. Update status & timer
      setCallState((prev) => (prev ? { ...prev, status: 'connected' } : null));
      startTimer();

      // 6. Emit call_answer to caller
      if (socket) {
        socket.emit('call_answer', {
          call_id: callState.callId,
          caller_id: callState.targetId,
          accepted: true,
        });
      }
    } catch (err) {
      console.error('Failed to accept call:', err);
      const msg = getMediaErrorMessage(err, callState.callType);
      alert(msg);
      await rejectCall();
    }
  };

  const rejectCall = async () => {
    const current = callStateRef.current;
    if (!current) return;
    try {
      await api.post(`/calls/${current.callId}/action`, { action: 'reject' });
    } catch {}
    if (socket) {
      socket.emit('call_answer', {
        call_id: current.callId,
        caller_id: current.targetId,
        accepted: false,
      });
    }
    cleanupCall();
  };

  const endCall = async () => {
    const current = callStateRef.current;
    if (!current) return;
    try {
      await api.post(`/calls/${current.callId}/action`, {
        action: 'end',
        duration: callDuration,
      });
    } catch {}
    if (socket) {
      socket.emit('call_end', {
        call_id: current.callId,
        target_id: current.targetId,
      });
    }
    cleanupCall();
  };

  const toggleAudio = () => {
    if (localStreamRef.current) {
      localStreamRef.current.getAudioTracks().forEach((track) => {
        track.enabled = !track.enabled;
        setIsAudioMuted(!track.enabled);
      });
    }
  };

  const toggleVideo = () => {
    if (localStreamRef.current) {
      localStreamRef.current.getVideoTracks().forEach((track) => {
        track.enabled = !track.enabled;
        setIsVideoDisabled(!track.enabled);
      });
    }
  };

  return (
    <CallContext.Provider
      value={{
        callState,
        localStream,
        remoteStream,
        isAudioMuted,
        isVideoDisabled,
        callDuration,
        connectionState,
        callError,
        clearCallError: () => setCallError(''),
        startCall,
        acceptCall,
        rejectCall,
        endCall,
        toggleAudio,
        toggleVideo,
      }}
    >
      {children}
    </CallContext.Provider>
  );
}

export const useCall = () => useContext(CallContext);
