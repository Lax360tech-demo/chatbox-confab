import React, { useEffect, useRef, useState, useCallback } from 'react';
import {
  Mic,
  MicOff,
  Video,
  VideoOff,
  MonitorUp,
  MonitorOff,
  Hand,
  Smile,
  MessageSquare,
  Users,
  Info,
  PhoneOff,
  Copy,
  Check,
  Pin,
  PinOff,
  Lock,
  Unlock,
  LayoutGrid,
  Maximize2,
  Minimize2,
  Crown,
  VolumeX,
  UserX,
  Send,
  X,
} from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import { useSocket } from '../../context/SocketContext';
import Avatar from '../common/Avatar';
import SignatureEmoji from '../common/SignatureEmoji';
import api from '../../services/api';
import { formatTime } from '../../utils/formatters';

const ICE_SERVERS = {
  iceServers: [
    { urls: 'stun:stun.l.google.com:19302' },
    { urls: 'stun:stun1.l.google.com:19302' },
  ],
};

const REACTION_EMOJIS = ['👍', '❤️', '👏', '😂', '🎉', '😮'];

function formatElapsed(sec) {
  const hrs = Math.floor(sec / 3600);
  const mins = Math.floor((sec % 3600) / 60);
  const s = sec % 60;
  const pad = (n) => String(n).padStart(2, '0');
  return hrs > 0 ? `${hrs}:${pad(mins)}:${pad(s)}` : `${pad(mins)}:${pad(s)}`;
}

function VideoTile({
  stream,
  name,
  avatar,
  emoji,
  micOn = true,
  camOn = true,
  screenSharing = false,
  handRaised = false,
  isHost = false,
  isSelf = false,
  isPinned = false,
  canModerate = false,
  onTogglePin,
  onMutePeer,
  onRemovePeer,
  compact = false,
}) {
  const videoRef = useRef(null);

  useEffect(() => {
    if (videoRef.current && stream) {
      videoRef.current.srcObject = stream;
    }
  }, [stream, camOn, screenSharing]);

  const showVideo = Boolean(stream && (camOn || screenSharing) && stream.getVideoTracks().length > 0);

  return (
    <div
      className={`relative w-full h-full rounded-2xl overflow-hidden bg-[#14141a] border transition-all group flex items-center justify-center ${
        handRaised
          ? 'border-amber-400/80 ring-2 ring-amber-400/30'
          : screenSharing
          ? 'border-[var(--accent)]/70'
          : 'border-white/10 hover:border-white/25'
      }`}
    >
      {showVideo ? (
        <video
          ref={videoRef}
          autoPlay
          playsInline
          muted={isSelf}
          className={`w-full h-full ${screenSharing ? 'object-contain bg-black' : 'object-cover'} ${
            isSelf && !screenSharing ? '-scale-x-100' : ''
          }`}
        />
      ) : (
        <div className="flex flex-col items-center justify-center space-y-2 p-3">
          <Avatar
            src={avatar}
            name={name}
            size={compact ? 'md' : 'xl'}
            className={handRaised ? 'ring-4 ring-amber-400/50' : ''}
          />
          {!compact && (
            <span className="text-xs text-zinc-400 font-medium">
              {camOn ? 'Waiting for video...' : 'Camera off'}
            </span>
          )}
        </div>
      )}

      {/* Top Left Badges */}
      <div className="absolute top-2.5 left-2.5 flex items-center space-x-1.5 z-10">
        {screenSharing && (
          <span className="px-2 py-0.5 rounded-md bg-[var(--accent)] text-white text-[10px] font-bold flex items-center space-x-1 shadow">
            <MonitorUp size={11} />
            <span>Presenting</span>
          </span>
        )}
        {handRaised && (
          <span className="px-2 py-0.5 rounded-md bg-amber-400 text-zinc-950 text-[10px] font-bold flex items-center space-x-1 shadow animate-bounce">
            <Hand size={11} />
            <span>Raised</span>
          </span>
        )}
      </div>

      {/* Top Right Hover Actions (Pin / Host Moderate) */}
      <div className="absolute top-2.5 right-2.5 flex items-center space-x-1 opacity-0 group-hover:opacity-100 transition-opacity z-10">
        <button
          type="button"
          onClick={onTogglePin}
          className="p-1.5 rounded-lg bg-black/60 hover:bg-black/80 text-white backdrop-blur-sm cursor-pointer"
          title={isPinned ? 'Unpin tile' : 'Pin to spotlight'}
        >
          {isPinned ? <PinOff size={14} /> : <Pin size={14} />}
        </button>
        {canModerate && !isSelf && (
          <>
            {micOn && (
              <button
                type="button"
                onClick={onMutePeer}
                className="p-1.5 rounded-lg bg-black/60 hover:bg-amber-600 text-white backdrop-blur-sm cursor-pointer"
                title="Mute participant"
              >
                <VolumeX size={14} />
              </button>
            )}
            <button
              type="button"
              onClick={onRemovePeer}
              className="p-1.5 rounded-lg bg-black/60 hover:bg-rose-600 text-white backdrop-blur-sm cursor-pointer"
              title="Remove participant"
            >
              <UserX size={14} />
            </button>
          </>
        )}
      </div>

      {/* Bottom Name & Status Pill */}
      <div className="absolute bottom-2.5 left-2.5 right-2.5 flex items-center justify-between pointer-events-none z-10">
        <div className="px-2.5 py-1 rounded-lg bg-black/60 backdrop-blur-sm text-white text-xs font-medium flex items-center space-x-1.5 max-w-[85%]">
          {isHost && <Crown size={12} className="text-amber-400 shrink-0" />}
          <span className="truncate">
            {name} {isSelf ? '(You)' : ''}
          </span>
          <SignatureEmoji emoji={emoji} />
        </div>
        <span
          className={`w-6 h-6 rounded-full flex items-center justify-center backdrop-blur-sm ${
            micOn ? 'bg-black/50 text-emerald-400' : 'bg-rose-600/90 text-white'
          }`}
        >
          {micOn ? <Mic size={12} /> : <MicOff size={12} />}
        </span>
      </div>
    </div>
  );
}

export default function MeetingRoom({
  meeting: initialMeeting,
  initialMicOn = true,
  initialCamOn = true,
  onLeave,
}) {
  const { user } = useAuth();
  const { socket } = useSocket();
  const code = initialMeeting.code;

  const [meeting, setMeeting] = useState(initialMeeting);
  const [isHost, setIsHost] = useState(String(initialMeeting.host_id) === String(user?.id));
  const [selfSid, setSelfSid] = useState(null);
  // Admission state: 'idle' | 'joining' | 'joined' | 'reconnecting' | 'rejected' | 'ended'
  const [joinState, setJoinState] = useState('idle');

  // Media States
  const [micOn, setMicOn] = useState(initialMicOn);
  const [camOn, setCamOn] = useState(initialCamOn);
  const [screenSharing, setScreenSharing] = useState(false);
  const [handRaised, setHandRaised] = useState(false);
  const [localStream, setLocalStream] = useState(null);

  // Peers state: sid -> { sid, user_id, name, avatar, emoji, mic_on, cam_on, screen_sharing, hand_raised, is_host, stream }
  const [peers, setPeers] = useState({});

  // UI state
  const [drawerTab, setDrawerTab] = useState(null); // null | 'chat' | 'people' | 'info'
  const [showReactions, setShowReactions] = useState(false);
  const [floatingReactions, setFloatingReactions] = useState([]);
  const [pinnedSid, setPinnedSid] = useState(null); // 'self' or peer sid
  const [elapsedSec, setElapsedSec] = useState(0);
  const [copied, setCopied] = useState(false);
  const [isFullscreen, setIsFullscreen] = useState(false);
  const [toast, setToast] = useState('');
  const [showLeaveMenu, setShowLeaveMenu] = useState(false);

  // Chat state
  const [chatMessages, setChatMessages] = useState([]);
  const [chatInput, setChatInput] = useState('');
  const [unreadChat, setUnreadChat] = useState(0);

  // Refs for WebRTC
  const containerRef = useRef(null);
  const localStreamRef = useRef(null);
  const cameraTrackRef = useRef(null);
  const screenTrackRef = useRef(null);
  const pcsRef = useRef({}); // peerSid -> RTCPeerConnection
  const pendingIceRef = useRef({}); // peerSid -> ICE candidates[]
  const chatEndRef = useRef(null);
  const drawerTabRef = useRef(drawerTab);
  drawerTabRef.current = drawerTab;
  const selfSidRef = useRef(null);
  const joinStateRef = useRef('idle');
  joinStateRef.current = joinState;
  const activeCodeRef = useRef(code);
  const joinGenerationRef = useRef(0);
  const historyLoadedCodeRef = useRef(null);
  const historyAbortRef = useRef(null);
  const mediaReadyRef = useRef(false);
  const micOnRef = useRef(initialMicOn);
  micOnRef.current = micOn;
  const camOnRef = useRef(initialCamOn);
  camOnRef.current = camOn;
  const screenSharingRef = useRef(false);
  screenSharingRef.current = screenSharing;

  const showToast = useCallback((msg) => {
    setToast(msg);
    setTimeout(() => {
      setToast((prev) => (prev === msg ? '' : prev));
    }, 3000);
  }, []);

  const addFloatingReaction = useCallback((emoji, name) => {
    const id = `${Date.now()}-${Math.random()}`;
    const leftPct = 15 + Math.random() * 70;
    setFloatingReactions((prev) => [...prev, { id, emoji, name, leftPct }]);
    setTimeout(() => {
      setFloatingReactions((prev) => prev.filter((r) => r.id !== id));
    }, 2800);
  }, []);

  // Meeting timer
  useEffect(() => {
    const timer = setInterval(() => setElapsedSec((s) => s + 1), 1000);
    return () => clearInterval(timer);
  }, []);

  // Reset meeting-specific admission & chat state whenever meeting code changes (L3)
  useEffect(() => {
    activeCodeRef.current = code;
    joinGenerationRef.current += 1;
    historyLoadedCodeRef.current = null;
    if (historyAbortRef.current) {
      historyAbortRef.current.abort();
      historyAbortRef.current = null;
    }
    setMeeting(initialMeeting);
    setIsHost(String(initialMeeting.host_id) === String(user?.id));
    setSelfSid(null);
    selfSidRef.current = null;
    setPeers({});
    setChatMessages([]);
    setUnreadChat(0);
    setJoinState('joining');
    return () => {
      if (historyAbortRef.current) {
        historyAbortRef.current.abort();
        historyAbortRef.current = null;
      }
    };
  }, [code]);

  const closePeerConnections = useCallback(() => {
    Object.values(pcsRef.current).forEach((pc) => pc.close());
    pcsRef.current = {};
    pendingIceRef.current = {};
  }, []);

  const loadChatHistoryOnce = useCallback((targetCode, gen) => {
    if (historyLoadedCodeRef.current === targetCode) return;
    if (activeCodeRef.current !== targetCode || joinGenerationRef.current !== gen) return;
    historyLoadedCodeRef.current = targetCode;
    if (historyAbortRef.current) {
      historyAbortRef.current.abort();
    }
    const controller = new AbortController();
    historyAbortRef.current = controller;
    api.get(`/meetings/${targetCode}/messages`, { signal: controller.signal })
      .then((res) => {
        if (
          controller.signal.aborted ||
          activeCodeRef.current !== targetCode ||
          joinGenerationRef.current !== gen
        ) {
          return;
        }
        setChatMessages(res.data || []);
      })
      .catch(() => {
        if (
          !controller.signal.aborted &&
          activeCodeRef.current === targetCode &&
          joinGenerationRef.current === gen
        ) {
          // Allow retry on subsequent confirmed join if fetch failed unexpectedly
          historyLoadedCodeRef.current = null;
        }
      });
  }, []);

  // Helper to create RTCPeerConnection for a given remote sid
  const createPeerConnection = useCallback((targetSid) => {
    if (pcsRef.current[targetSid]) return pcsRef.current[targetSid];

    const pc = new RTCPeerConnection(ICE_SERVERS);
    pcsRef.current[targetSid] = pc;

    // Add local tracks if available
    const stream = localStreamRef.current;
    if (stream) {
      stream.getTracks().forEach((track) => {
        pc.addTrack(track, stream);
      });
    }

    pc.onicecandidate = (e) => {
      if (e.candidate && socket) {
        socket.emit('meeting_signal', {
          code,
          target_sid: targetSid,
          signal: { type: 'candidate', candidate: e.candidate },
        });
      }
    };

    pc.ontrack = (e) => {
      const remoteStream = e.streams?.[0] || new MediaStream([e.track]);
      setPeers((prev) => {
        if (!prev[targetSid]) return prev;
        return {
          ...prev,
          [targetSid]: { ...prev[targetSid], stream: remoteStream },
        };
      });
    };

    pc.onconnectionstatechange = () => {
      if (['failed', 'closed'].includes(pc.connectionState)) {
        // Peer connection closed/failed; cleanup handled on peer_left
      }
    };

    return pc;
  }, [code, socket]);

  const flushPendingIce = async (targetSid, pc) => {
    const queued = pendingIceRef.current[targetSid];
    if (!queued?.length) return;
    pendingIceRef.current[targetSid] = [];
    for (const cand of queued) {
      try {
        await pc.addIceCandidate(new RTCIceCandidate(cand));
      } catch {}
    }
  };

  // Acquire local media & join Socket.IO meeting room
  useEffect(() => {
    if (!socket) return;
    let active = true;
    mediaReadyRef.current = false;
    activeCodeRef.current = code;
    const effectGen = joinGenerationRef.current + 1;
    joinGenerationRef.current = effectGen;
    setJoinState('joining');

    const emitMeetingJoin = () => {
      if (!active || activeCodeRef.current !== code || !socket.connected) return;
      const stream = localStreamRef.current;
      const hasAudio = Boolean(stream && stream.getAudioTracks().length > 0);
      const hasVideo = Boolean(stream && stream.getVideoTracks().length > 0);
      socket.emit('meeting_join', {
        code,
        mic_on: hasAudio ? micOnRef.current : false,
        cam_on: hasVideo ? camOnRef.current : false,
        screen_sharing: screenSharingRef.current,
      });
    };

    const setup = async () => {
      let stream = null;
      if (navigator.mediaDevices?.getUserMedia) {
        try {
          stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: true });
        } catch {
          try {
            stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            if (active && activeCodeRef.current === code) setCamOn(false);
          } catch {
            if (active && activeCodeRef.current === code) {
              setCamOn(false);
              setMicOn(false);
            }
          }
        }
      }

      if (!active || activeCodeRef.current !== code || joinGenerationRef.current < effectGen) {
        stream?.getTracks().forEach((t) => t.stop());
        return;
      }

      if (stream) {
        stream.getAudioTracks().forEach((t) => {
          t.enabled = initialMicOn;
        });
        stream.getVideoTracks().forEach((t) => {
          t.enabled = initialCamOn;
        });
        cameraTrackRef.current = stream.getVideoTracks()[0] || null;
        localStreamRef.current = stream;
        setLocalStream(stream);
      }

      mediaReadyRef.current = true;
      emitMeetingJoin();
    };

    const handleConnect = () => {
      if (!active || activeCodeRef.current !== code) return;
      if (joinStateRef.current === 'rejected' || joinStateRef.current === 'ended') return;
      joinGenerationRef.current += 1;
      setJoinState('joining');
      if (mediaReadyRef.current) {
        emitMeetingJoin();
      }
    };

    const handleDisconnect = () => {
      if (!active || activeCodeRef.current !== code) return;
      if (joinStateRef.current === 'rejected' || joinStateRef.current === 'ended') return;
      // Invalidate previous admission attempt & clean up stale WebRTC connections while preserving local media
      joinGenerationRef.current += 1;
      selfSidRef.current = null;
      setSelfSid(null);
      closePeerConnections();
      setPeers({});
      setPinnedSid(null);
      setJoinState('reconnecting');
    };

    const handleParticipants = async (data) => {
      if (!active || data.code !== code || activeCodeRef.current !== code) return;
      if (joinStateRef.current === 'rejected' || joinStateRef.current === 'ended') return;
      // Strict SID binding (F1.4C.4D-L4): require connected socket and exact self_sid === socket.id
      if (
        socket.connected !== true ||
        typeof data.self_sid !== 'string' ||
        data.self_sid.length === 0 ||
        data.self_sid !== socket.id
      ) {
        return;
      }
      const confirmedGen = joinGenerationRef.current;
      selfSidRef.current = data.self_sid;
      setSelfSid(data.self_sid);
      setIsHost(Boolean(data.is_host));
      setJoinState('joined');

      // Fetch chat history strictly AFTER server-side meeting_join authorization succeeds (M1, L3)
      loadChatHistoryOnce(code, confirmedGen);

      const map = {};
      for (const p of data.peers || []) {
        map[p.sid] = { ...p, stream: null };
      }
      setPeers(map);

      // Joining peer initiates offers to every existing peer
      for (const p of data.peers || []) {
        if (!active || joinGenerationRef.current !== confirmedGen) return;
        try {
          const pc = createPeerConnection(p.sid);
          const offer = await pc.createOffer({
            offerToReceiveAudio: true,
            offerToReceiveVideo: true,
          });
          if (!active || joinGenerationRef.current !== confirmedGen) {
            pc.close();
            return;
          }
          await pc.setLocalDescription(offer);
          socket.emit('meeting_signal', {
            code,
            target_sid: p.sid,
            signal: { type: 'sdp', sdp: pc.localDescription },
          });
        } catch (err) {
          console.error('Failed to create offer for peer', p.sid, err);
        }
      }
    };

    const handlePeerJoined = (data) => {
      if (data.code !== code || !data.peer) return;
      const p = data.peer;
      setPeers((prev) => ({ ...prev, [p.sid]: { ...p, stream: null } }));
      showToast(`${p.name} joined the meeting`);
    };

    const handlePeerLeft = (data) => {
      if (data.code !== code) return;
      const leftSid = data.sid;
      if (pcsRef.current[leftSid]) {
        pcsRef.current[leftSid].close();
        delete pcsRef.current[leftSid];
      }
      delete pendingIceRef.current[leftSid];
      setPinnedSid((prev) => (prev === leftSid ? null : prev));
      setPeers((prev) => {
        const next = { ...prev };
        if (next[leftSid]) {
          showToast(`${next[leftSid].name} left the meeting`);
          delete next[leftSid];
        }
        return next;
      });
    };

    const handleSignal = async (data) => {
      if (data.code !== code || !data.from_sid || !data.signal) return;
      const fromSid = data.from_sid;
      const sig = data.signal;
      const pc = createPeerConnection(fromSid);

      try {
        if (sig.type === 'sdp' && sig.sdp) {
          await pc.setRemoteDescription(new RTCSessionDescription(sig.sdp));
          await flushPendingIce(fromSid, pc);
          if (sig.sdp.type === 'offer') {
            const answer = await pc.createAnswer();
            await pc.setLocalDescription(answer);
            socket.emit('meeting_signal', {
              code,
              target_sid: fromSid,
              signal: { type: 'sdp', sdp: pc.localDescription },
            });
          }
        } else if (sig.type === 'candidate' && sig.candidate) {
          if (pc.remoteDescription) {
            await pc.addIceCandidate(new RTCIceCandidate(sig.candidate));
          } else {
            pendingIceRef.current[fromSid] = pendingIceRef.current[fromSid] || [];
            pendingIceRef.current[fromSid].push(sig.candidate);
          }
        }
      } catch (err) {
        console.error('Meeting WebRTC signal error:', err);
      }
    };

    const handleMediaState = (data) => {
      if (data.code !== code) return;
      setPeers((prev) => {
        if (!prev[data.sid]) return prev;
        return {
          ...prev,
          [data.sid]: {
            ...prev[data.sid],
            mic_on: data.mic_on,
            cam_on: data.cam_on,
            screen_sharing: data.screen_sharing,
          },
        };
      });
    };

    const handleRaiseHand = (data) => {
      if (data.code !== code) return;
      if (data.sid === selfSidRef.current) {
        setHandRaised(data.raised);
      } else {
        setPeers((prev) => {
          if (!prev[data.sid]) return prev;
          return {
            ...prev,
            [data.sid]: { ...prev[data.sid], hand_raised: data.raised },
          };
        });
        if (data.raised) {
          showToast(`${data.name} raised their hand ✋`);
        }
      }
    };

    const handleReaction = (data) => {
      if (data.code !== code) return;
      addFloatingReaction(data.emoji, data.name);
    };

    const handleChatMessage = (msg) => {
      if (msg.meeting_code !== code) return;
      setChatMessages((prev) => (prev.some((m) => m.id === msg.id) ? prev : [...prev, msg]));
      if (drawerTabRef.current !== 'chat' && String(msg.sender_id) !== String(user?.id)) {
        setUnreadChat((n) => n + 1);
      }
    };

    const handleForceMute = (data) => {
      if (data.code !== code) return;
      setMicOn(false);
      localStreamRef.current?.getAudioTracks().forEach((t) => {
        t.enabled = false;
      });
      showToast('The host muted your microphone');
    };

    const handleRemoved = (data) => {
      if (data.code !== code) return;
      setJoinState('rejected');
      if (historyAbortRef.current) {
        historyAbortRef.current.abort();
        historyAbortRef.current = null;
      }
      closePeerConnections();
      alert(data.reason || 'You were removed from the meeting by the host.');
      onLeave();
    };

    const handleEnded = (data) => {
      if (data.code !== code) return;
      setJoinState('ended');
      if (historyAbortRef.current) {
        historyAbortRef.current.abort();
        historyAbortRef.current = null;
      }
      closePeerConnections();
      alert('The host ended the meeting for everyone.');
      onLeave();
    };

    const handleMeetingUpdated = (updated) => {
      if (updated.code === code) setMeeting(updated);
    };

    const handleMeetingError = (err) => {
      if (err.code === code) {
        setJoinState('rejected');
        if (historyAbortRef.current) {
          historyAbortRef.current.abort();
          historyAbortRef.current = null;
        }
        closePeerConnections();
        alert(err.message || 'Could not join meeting.');
        onLeave();
      }
    };

    socket.on('connect', handleConnect);
    socket.on('disconnect', handleDisconnect);
    socket.on('meeting_participants', handleParticipants);
    socket.on('meeting_peer_joined', handlePeerJoined);
    socket.on('meeting_peer_left', handlePeerLeft);
    socket.on('meeting_signal', handleSignal);
    socket.on('meeting_media_state', handleMediaState);
    socket.on('meeting_raise_hand', handleRaiseHand);
    socket.on('meeting_reaction', handleReaction);
    socket.on('meeting_chat_message', handleChatMessage);
    socket.on('meeting_force_mute', handleForceMute);
    socket.on('meeting_removed', handleRemoved);
    socket.on('meeting_ended', handleEnded);
    socket.on('meeting_updated', handleMeetingUpdated);
    socket.on('meeting_error', handleMeetingError);

    setup();

    return () => {
      active = false;
      mediaReadyRef.current = false;
      socket.emit('meeting_leave', { code });
      socket.off('connect', handleConnect);
      socket.off('disconnect', handleDisconnect);
      socket.off('meeting_participants', handleParticipants);
      socket.off('meeting_peer_joined', handlePeerJoined);
      socket.off('meeting_peer_left', handlePeerLeft);
      socket.off('meeting_signal', handleSignal);
      socket.off('meeting_media_state', handleMediaState);
      socket.off('meeting_raise_hand', handleRaiseHand);
      socket.off('meeting_reaction', handleReaction);
      socket.off('meeting_chat_message', handleChatMessage);
      socket.off('meeting_force_mute', handleForceMute);
      socket.off('meeting_removed', handleRemoved);
      socket.off('meeting_ended', handleEnded);
      socket.off('meeting_updated', handleMeetingUpdated);
      socket.off('meeting_error', handleMeetingError);

      closePeerConnections();

      screenTrackRef.current?.stop();
      screenTrackRef.current = null;
      localStreamRef.current?.getTracks().forEach((t) => t.stop());
      localStreamRef.current = null;
    };
  }, [code, socket, closePeerConnections, loadChatHistoryOnce]);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [chatMessages.length, drawerTab]);

  // Controls
  const broadcastMediaState = (nextMic, nextCam, nextScreen) => {
    socket?.emit('meeting_media_state', {
      code,
      mic_on: nextMic,
      cam_on: nextCam,
      screen_sharing: nextScreen,
    });
  };

  const toggleMic = () => {
    const audioTracks = localStreamRef.current?.getAudioTracks() || [];
    if (audioTracks.length === 0) {
      showToast('No microphone detected');
      return;
    }
    const next = !micOn;
    audioTracks.forEach((t) => {
      t.enabled = next;
    });
    setMicOn(next);
    broadcastMediaState(next, camOn, screenSharing);
  };

  const toggleCam = () => {
    if (screenSharing) {
      showToast('Stop screen sharing to toggle your camera');
      return;
    }
    const videoTracks = localStreamRef.current?.getVideoTracks() || [];
    if (videoTracks.length === 0) {
      showToast('No camera detected');
      return;
    }
    const next = !camOn;
    videoTracks.forEach((t) => {
      t.enabled = next;
    });
    setCamOn(next);
    broadcastMediaState(micOn, next, screenSharing);
  };

  const stopScreenShare = useCallback(async () => {
    if (screenTrackRef.current) {
      screenTrackRef.current.stop();
      screenTrackRef.current = null;
    }
    const camTrack = cameraTrackRef.current;
    // Replace video track back to camera across all peer connections
    Object.values(pcsRef.current).forEach((pc) => {
      const sender = pc.getSenders().find((s) => s.track && s.track.kind === 'video');
      if (sender && camTrack) {
        sender.replaceTrack(camTrack).catch(() => {});
      }
    });
    if (localStreamRef.current && camTrack) {
      const newStream = new MediaStream([
        ...localStreamRef.current.getAudioTracks(),
        camTrack,
      ]);
      localStreamRef.current = newStream;
      setLocalStream(newStream);
    }
    setScreenSharing(false);
    setPinnedSid((prev) => (prev === 'self' ? null : prev));
    broadcastMediaState(micOn, camOn, false);
  }, [micOn, camOn]);

  const toggleScreenShare = async () => {
    if (!meeting.allow_screen_share && !isHost) {
      showToast('Screen sharing is disabled by the host');
      return;
    }
    if (screenSharing) {
      await stopScreenShare();
      return;
    }
    if (!navigator.mediaDevices?.getDisplayMedia) {
      showToast('Screen sharing is not supported in this browser');
      return;
    }
    try {
      const displayStream = await navigator.mediaDevices.getDisplayMedia({ video: true, audio: false });
      const screenTrack = displayStream.getVideoTracks()[0];
      screenTrackRef.current = screenTrack;

      screenTrack.onended = () => {
        stopScreenShare();
      };

      // Replace outgoing video track for all connected peers
      Object.values(pcsRef.current).forEach((pc) => {
        const sender = pc.getSenders().find((s) => s.track && s.track.kind === 'video');
        if (sender) {
          sender.replaceTrack(screenTrack).catch(() => {});
        } else if (localStreamRef.current) {
          pc.addTrack(screenTrack, localStreamRef.current);
        }
      });

      const audioTracks = localStreamRef.current?.getAudioTracks() || [];
      const previewStream = new MediaStream([...audioTracks, screenTrack]);
      localStreamRef.current = previewStream;
      setLocalStream(previewStream);
      setScreenSharing(true);
      broadcastMediaState(micOn, camOn, true);
    } catch {
      // User cancelled share dialog
    }
  };

  const toggleRaiseHand = () => {
    const next = !handRaised;
    setHandRaised(next);
    socket?.emit('meeting_raise_hand', { code, raised: next });
  };

  const sendReaction = (emoji) => {
    socket?.emit('meeting_reaction', { code, emoji });
    setShowReactions(false);
  };

  const handleToggleDrawer = (tab) => {
    setDrawerTab((prev) => (prev === tab ? null : tab));
    if (tab === 'chat') setUnreadChat(0);
  };

  const handleSendChat = async (e) => {
    e.preventDefault();
    if (joinStateRef.current !== 'joined') return;
    const content = chatInput.trim();
    if (!content) return;
    setChatInput('');
    try {
      await api.post(`/meetings/${code}/messages`, { content });
    } catch (err) {
      showToast(err.response?.data?.detail || 'Failed to send message');
    }
  };

  const handleCopyInvite = () => {
    navigator.clipboard?.writeText(`${window.location.origin}/meet/${code}`);
    setCopied(true);
    showToast('Meeting link copied!');
    setTimeout(() => setCopied(false), 2000);
  };

  const handleToggleLock = async () => {
    try {
      const res = await api.patch(`/meetings/${code}`, { is_locked: !meeting.is_locked });
      setMeeting(res.data);
      showToast(res.data.is_locked ? 'Meeting locked' : 'Meeting unlocked');
    } catch {
      showToast('Failed to update lock status');
    }
  };

  const handleMuteAll = () => {
    socket?.emit('meeting_host_action', { code, action: 'mute_all' });
    showToast('Muted all participants');
  };

  const handleMutePeer = (sid) => {
    socket?.emit('meeting_host_action', { code, action: 'mute_peer', target_sid: sid });
  };

  const handleRemovePeer = (sid) => {
    if (!window.confirm('Remove this participant from the meeting?')) return;
    socket?.emit('meeting_host_action', { code, action: 'remove_peer', target_sid: sid });
  };

  const handleLowerPeerHand = (sid) => {
    socket?.emit('meeting_host_action', { code, action: 'lower_hand', target_sid: sid });
  };

  const handleEndForAll = async () => {
    if (!window.confirm('End this meeting for everyone?')) return;
    try {
      await api.post(`/meetings/${code}/end`);
    } catch {}
    onLeave();
  };

  const toggleFullscreen = () => {
    if (!document.fullscreenElement) {
      containerRef.current?.requestFullscreen?.().catch(() => {});
      setIsFullscreen(true);
    } else {
      document.exitFullscreen?.().catch(() => {});
      setIsFullscreen(false);
    }
  };

  // Build unified tile list
  const peerList = Object.values(peers);
  const allTiles = [
    {
      sid: 'self',
      name: user?.full_name || 'You',
      avatar: user?.profile_picture,
      emoji: user?.signature_emoji,
      stream: localStream,
      micOn,
      camOn,
      screenSharing,
      handRaised,
      isHost,
      isSelf: true,
    },
    ...peerList.map((p) => ({
      sid: p.sid,
      name: p.name,
      avatar: p.avatar,
      emoji: p.emoji,
      stream: p.stream,
      micOn: p.mic_on,
      camOn: p.cam_on,
      screenSharing: p.screen_sharing,
      handRaised: p.hand_raised,
      isHost: p.is_host,
      isSelf: false,
    })),
  ];

  // Auto-spotlight any presenter if user hasn't manually pinned someone
  const presenterTile = allTiles.find((t) => t.screenSharing);
  const spotlightTile = pinnedSid
    ? allTiles.find((t) => t.sid === pinnedSid)
    : presenterTile || null;

  const totalCount = allTiles.length;
  const raisedHandsCount = allTiles.filter((t) => t.handRaised).length;

  const getGridClass = (count) => {
    if (count === 1) return 'grid-cols-1 max-w-4xl mx-auto';
    if (count === 2) return 'grid-cols-1 md:grid-cols-2';
    if (count <= 4) return 'grid-cols-1 sm:grid-cols-2';
    if (count <= 6) return 'grid-cols-2 lg:grid-cols-3';
    return 'grid-cols-2 md:grid-cols-3 lg:grid-cols-4';
  };

  return (
    <div
      ref={containerRef}
      className="fixed inset-0 z-50 bg-[#0b0b0f] text-white flex flex-col overflow-hidden select-none"
    >
      {/* Top Bar */}
      <header className="h-14 px-4 sm:px-5 bg-[#111117]/95 backdrop-blur-md border-b border-white/10 flex items-center justify-between shrink-0">
        <div className="flex items-center space-x-3 min-w-0">
          <div className="w-8 h-8 rounded-xl bg-[var(--accent)] flex items-center justify-center shrink-0">
            <Video size={16} />
          </div>
          <div className="min-w-0">
            <div className="flex items-center space-x-2">
              <h2 className="text-sm font-bold truncate">{meeting.title}</h2>
              {meeting.is_locked && (
                <span className="px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300 text-[10px] font-bold flex items-center space-x-1 shrink-0">
                  <Lock size={10} />
                  <span>Locked</span>
                </span>
              )}
            </div>
            <div className="flex items-center space-x-2 text-[11px] text-zinc-400">
              <button
                type="button"
                onClick={handleCopyInvite}
                className="font-mono hover:text-white flex items-center space-x-1 cursor-pointer"
                title="Copy meeting link"
              >
                <span>{code}</span>
                {copied ? <Check size={11} className="text-emerald-400" /> : <Copy size={11} />}
              </button>
              <span>•</span>
              <span className="inline-flex items-center space-x-1 text-rose-400 font-semibold">
                <span className="w-1.5 h-1.5 rounded-full bg-rose-500 animate-pulse" />
                <span className="font-mono">{formatElapsed(elapsedSec)}</span>
              </span>
            </div>
          </div>
        </div>

        <div className="flex items-center space-x-2">
          {spotlightTile && (
            <button
              type="button"
              onClick={() => setPinnedSid(null)}
              className="hidden sm:flex items-center space-x-1.5 px-3 py-1.5 rounded-xl bg-white/10 hover:bg-white/20 text-xs font-semibold cursor-pointer"
            >
              <LayoutGrid size={14} />
              <span>Gallery View</span>
            </button>
          )}
          <button
            type="button"
            onClick={toggleFullscreen}
            className="p-2 rounded-xl bg-white/5 hover:bg-white/15 text-zinc-300 hover:text-white cursor-pointer"
            title="Toggle fullscreen"
          >
            {isFullscreen ? <Minimize2 size={16} /> : <Maximize2 size={16} />}
          </button>
        </div>
      </header>

      {/* Main Stage + Optional Side Drawer */}
      <div className="flex-1 flex min-h-0 overflow-hidden relative">
        {/* Video Area */}
        <main className="flex-1 p-3 sm:p-4 flex flex-col min-w-0 overflow-hidden relative">
          {spotlightTile ? (
            <div className="flex-1 flex flex-col lg:flex-row gap-3 min-h-0">
              {/* Spotlight Main Stage */}
              <div className="flex-1 min-h-0">
                <VideoTile
                  {...spotlightTile}
                  isPinned={pinnedSid === spotlightTile.sid}
                  canModerate={isHost}
                  onTogglePin={() =>
                    setPinnedSid((prev) => (prev === spotlightTile.sid ? null : spotlightTile.sid))
                  }
                  onMutePeer={() => handleMutePeer(spotlightTile.sid)}
                  onRemovePeer={() => handleRemovePeer(spotlightTile.sid)}
                />
              </div>

              {/* Filmstrip */}
              {allTiles.length > 1 && (
                <div className="flex lg:flex-col gap-2.5 overflow-x-auto lg:overflow-y-auto lg:w-56 shrink-0 pb-1">
                  {allTiles
                    .filter((t) => t.sid !== spotlightTile.sid)
                    .map((tile) => (
                      <div key={tile.sid} className="w-40 h-28 lg:w-full lg:h-32 shrink-0">
                        <VideoTile
                          {...tile}
                          compact
                          isPinned={false}
                          canModerate={isHost}
                          onTogglePin={() => setPinnedSid(tile.sid)}
                          onMutePeer={() => handleMutePeer(tile.sid)}
                          onRemovePeer={() => handleRemovePeer(tile.sid)}
                        />
                      </div>
                    ))}
                </div>
              )}
            </div>
          ) : (
            <div
              className={`flex-1 grid gap-3 min-h-0 w-full auto-rows-fr ${getGridClass(totalCount)}`}
            >
              {allTiles.map((tile) => (
                <VideoTile
                  key={tile.sid}
                  {...tile}
                  isPinned={pinnedSid === tile.sid}
                  canModerate={isHost}
                  onTogglePin={() =>
                    setPinnedSid((prev) => (prev === tile.sid ? null : tile.sid))
                  }
                  onMutePeer={() => handleMutePeer(tile.sid)}
                  onRemovePeer={() => handleRemovePeer(tile.sid)}
                />
              ))}
            </div>
          )}

          {/* Floating Emoji Reactions */}
          <div className="pointer-events-none absolute inset-0 overflow-hidden z-20">
            {floatingReactions.map((r) => (
              <div
                key={r.id}
                className="absolute bottom-8 flex flex-col items-center animate-bounce"
                style={{ left: `${r.leftPct}%`, transition: 'transform 2.5s ease-out' }}
              >
                <span className="text-4xl drop-shadow-lg">{r.emoji}</span>
                <span className="text-[10px] bg-black/70 px-1.5 py-0.5 rounded-full text-white mt-0.5">
                  {r.name?.split(' ')[0]}
                </span>
              </div>
            ))}
          </div>

          {/* Toast Notification */}
          {toast && (
            <div className="absolute top-5 left-1/2 -translate-x-1/2 px-4 py-2 rounded-full bg-zinc-900/95 border border-white/15 text-xs font-medium text-white shadow-xl z-30">
              {toast}
            </div>
          )}
        </main>

        {/* Side Drawer (Chat / People / Info) */}
        {drawerTab && (
          <aside className="w-full sm:w-80 lg:w-96 bg-[#121218] border-l border-white/10 flex flex-col shrink-0 z-30 absolute sm:relative inset-0 sm:inset-auto">
            <div className="h-12 px-4 border-b border-white/10 flex items-center justify-between shrink-0">
              <div className="flex items-center space-x-1">
                {[
                  { id: 'chat', label: 'Chat', icon: MessageSquare },
                  { id: 'people', label: `People (${totalCount})`, icon: Users },
                  { id: 'info', label: 'Details', icon: Info },
                ].map((t) => {
                  const Icon = t.icon;
                  return (
                    <button
                      key={t.id}
                      type="button"
                      onClick={() => handleToggleDrawer(t.id)}
                      className={`px-2.5 py-1.5 rounded-lg text-xs font-semibold flex items-center space-x-1.5 cursor-pointer ${
                        drawerTab === t.id
                          ? 'bg-[var(--accent)] text-white'
                          : 'text-zinc-400 hover:text-white hover:bg-white/10'
                      }`}
                    >
                      <Icon size={13} />
                      <span>{t.label}</span>
                    </button>
                  );
                })}
              </div>
              <button
                type="button"
                onClick={() => setDrawerTab(null)}
                className="p-1.5 rounded-lg text-zinc-400 hover:text-white hover:bg-white/10 cursor-pointer"
              >
                <X size={16} />
              </button>
            </div>

            {/* Chat Tab */}
            {drawerTab === 'chat' && (
              <div className="flex-1 flex flex-col min-h-0">
                <div className="flex-1 overflow-y-auto p-4 space-y-3">
                  {chatMessages.length === 0 ? (
                    <div className="h-full flex flex-col items-center justify-center text-center text-zinc-500 text-xs">
                      <MessageSquare size={28} className="mb-2 opacity-40" />
                      <p>Messages sent here are visible to everyone in the meeting.</p>
                    </div>
                  ) : (
                    chatMessages.map((msg) => {
                      const isMe = String(msg.sender_id) === String(user?.id);
                      return (
                        <div key={msg.id} className="space-y-0.5">
                          <div className="flex items-center justify-between text-[11px]">
                            <span className={`font-semibold ${isMe ? 'text-[var(--accent)]' : 'text-zinc-200'}`}>
                              {isMe ? 'You' : msg.sender_name} {msg.sender_emoji}
                            </span>
                            <span className="text-zinc-500 text-[10px]">{formatTime(msg.created_at)}</span>
                          </div>
                          <p className="text-xs text-zinc-200 bg-white/5 border border-white/5 rounded-xl px-3 py-2 break-words whitespace-pre-wrap">
                            {msg.content}
                          </p>
                        </div>
                      );
                    })
                  )}
                  <div ref={chatEndRef} />
                </div>

                {meeting.allow_chat || isHost ? (
                  <form onSubmit={handleSendChat} className="p-3 border-t border-white/10 flex items-center gap-2">
                    <input
                      type="text"
                      placeholder={joinState === 'joined' ? 'Send a message to everyone' : 'Joining meeting...'}
                      value={chatInput}
                      onChange={(e) => setChatInput(e.target.value)}
                      disabled={joinState !== 'joined'}
                      className="flex-1 px-3.5 py-2.5 rounded-xl bg-white/5 border border-white/10 text-xs text-white placeholder-zinc-500 focus:outline-none focus:ring-1 focus:ring-[var(--accent)] disabled:opacity-50"
                    />
                    <button
                      type="submit"
                      disabled={joinState !== 'joined' || !chatInput.trim()}
                      className="p-2.5 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white disabled:opacity-40 cursor-pointer"
                    >
                      <Send size={15} />
                    </button>
                  </form>
                ) : (
                  <div className="p-3 border-t border-white/10 text-center text-xs text-zinc-400">
                    Chat is disabled by the host.
                  </div>
                )}
              </div>
            )}

            {/* Participants Tab */}
            {drawerTab === 'people' && (
              <div className="flex-1 overflow-y-auto p-4 space-y-4">
                <button
                  type="button"
                  onClick={handleCopyInvite}
                  className="w-full py-2.5 rounded-xl bg-white/10 hover:bg-white/15 text-xs font-semibold flex items-center justify-center space-x-2 cursor-pointer"
                >
                  {copied ? <Check size={14} className="text-emerald-400" /> : <Copy size={14} />}
                  <span>{copied ? 'Invite link copied!' : 'Copy Invite Link'}</span>
                </button>

                {isHost && (
                  <div className="grid grid-cols-2 gap-2">
                    <button
                      type="button"
                      onClick={handleMuteAll}
                      className="py-2 px-3 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-[11px] font-semibold flex items-center justify-center space-x-1.5 cursor-pointer"
                    >
                      <VolumeX size={13} />
                      <span>Mute All</span>
                    </button>
                    <button
                      type="button"
                      onClick={handleToggleLock}
                      className="py-2 px-3 rounded-xl bg-white/5 hover:bg-white/10 border border-white/10 text-[11px] font-semibold flex items-center justify-center space-x-1.5 cursor-pointer"
                    >
                      {meeting.is_locked ? <Unlock size={13} /> : <Lock size={13} />}
                      <span>{meeting.is_locked ? 'Unlock' : 'Lock Room'}</span>
                    </button>
                  </div>
                )}

                {raisedHandsCount > 0 && (
                  <div className="space-y-1.5">
                    <p className="text-[10px] font-bold uppercase tracking-wider text-amber-400">
                      Raised Hands ({raisedHandsCount})
                    </p>
                    {allTiles
                      .filter((t) => t.handRaised)
                      .map((t) => (
                        <div
                          key={`hand-${t.sid}`}
                          className="p-2 rounded-xl bg-amber-500/10 border border-amber-500/20 flex items-center justify-between text-xs"
                        >
                          <span className="font-semibold text-amber-200 flex items-center space-x-1.5">
                            <Hand size={13} />
                            <span>{t.name}</span>
                          </span>
                          {isHost && !t.isSelf && (
                            <button
                              type="button"
                              onClick={() => handleLowerPeerHand(t.sid)}
                              className="text-[10px] font-bold text-amber-300 hover:underline cursor-pointer"
                            >
                              Lower
                            </button>
                          )}
                        </div>
                      ))}
                  </div>
                )}

                <div className="space-y-2">
                  <p className="text-[10px] font-bold uppercase tracking-wider text-zinc-400">
                    In This Meeting ({totalCount})
                  </p>
                  {allTiles.map((t) => (
                    <div
                      key={t.sid}
                      className="flex items-center justify-between p-2 rounded-xl bg-white/5"
                    >
                      <div className="flex items-center space-x-2.5 min-w-0">
                        <Avatar src={t.avatar} name={t.name} size="sm" />
                        <div className="min-w-0">
                          <div className="flex items-center space-x-1 text-xs font-semibold">
                            <span className="truncate">{t.name}</span>
                            {t.isSelf && <span className="text-zinc-400">(You)</span>}
                            {t.isHost && <Crown size={11} className="text-amber-400 shrink-0" />}
                          </div>
                          <span className="text-[10px] text-zinc-400">
                            {t.screenSharing ? 'Presenting screen' : t.isHost ? 'Meeting host' : 'Participant'}
                          </span>
                        </div>
                      </div>

                      <div className="flex items-center space-x-1.5 shrink-0">
                        <span className={t.micOn ? 'text-emerald-400' : 'text-rose-400'}>
                          {t.micOn ? <Mic size={14} /> : <MicOff size={14} />}
                        </span>
                        <span className={t.camOn ? 'text-zinc-300' : 'text-zinc-600'}>
                          {t.camOn ? <Video size={14} /> : <VideoOff size={14} />}
                        </span>
                        {isHost && !t.isSelf && (
                          <button
                            type="button"
                            onClick={() => handleRemovePeer(t.sid)}
                            className="p-1 text-zinc-400 hover:text-rose-400 cursor-pointer"
                            title="Remove participant"
                          >
                            <UserX size={13} />
                          </button>
                        )}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}

            {/* Info Tab */}
            {drawerTab === 'info' && (
              <div className="flex-1 overflow-y-auto p-4 space-y-4 text-xs">
                <div>
                  <h4 className="text-sm font-bold text-white">{meeting.title}</h4>
                  {meeting.description && (
                    <p className="text-zinc-400 mt-1 leading-relaxed">{meeting.description}</p>
                  )}
                </div>

                <div className="p-3 rounded-2xl bg-white/5 border border-white/10 space-y-2">
                  <p className="text-[10px] font-bold uppercase tracking-wider text-zinc-400">
                    Joining Info
                  </p>
                  <p className="font-mono text-zinc-200 break-all">
                    {`${window.location.origin}/meet/${code}`}
                  </p>
                  <button
                    type="button"
                    onClick={handleCopyInvite}
                    className="mt-2 py-2 px-3 rounded-xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white text-xs font-bold flex items-center space-x-1.5 cursor-pointer"
                  >
                    {copied ? <Check size={14} /> : <Copy size={14} />}
                    <span>{copied ? 'Copied!' : 'Copy Joining Link'}</span>
                  </button>
                </div>

                <div className="p-3 rounded-2xl bg-white/5 border border-white/10 space-y-1.5">
                  <div className="flex justify-between">
                    <span className="text-zinc-400">Meeting code</span>
                    <span className="font-mono font-bold text-white">{code}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-zinc-400">Host</span>
                    <span className="text-white font-semibold">{meeting.host_name}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-zinc-400">Chat enabled</span>
                    <span className="text-zinc-200">{meeting.allow_chat ? 'Yes' : 'Host only'}</span>
                  </div>
                  <div className="flex justify-between">
                    <span className="text-zinc-400">Screen share</span>
                    <span className="text-zinc-200">{meeting.allow_screen_share ? 'Everyone' : 'Host only'}</span>
                  </div>
                </div>
              </div>
            )}
          </aside>
        )}
      </div>

      {/* Bottom Control Bar */}
      <footer className="h-20 px-3 sm:px-6 bg-[#111117] border-t border-white/10 flex items-center justify-between shrink-0 z-20">
        {/* Left: Meeting Info */}
        <div className="hidden md:flex items-center space-x-3 text-xs text-zinc-400 w-48 truncate">
          <span className="font-mono font-semibold text-zinc-200">{formatElapsed(elapsedSec)}</span>
          <span>|</span>
          <span className="truncate font-mono">{code}</span>
        </div>

        {/* Center Controls */}
        <div className="flex items-center justify-center space-x-2 sm:space-x-3 mx-auto">
          <button
            type="button"
            onClick={toggleMic}
            className={`w-11 h-11 sm:w-12 sm:h-12 rounded-full flex items-center justify-center transition-all cursor-pointer ${
              micOn
                ? 'bg-white/10 hover:bg-white/20 text-white'
                : 'bg-rose-600 hover:bg-rose-500 text-white'
            }`}
            title={micOn ? 'Mute microphone' : 'Unmute microphone'}
          >
            {micOn ? <Mic size={20} /> : <MicOff size={20} />}
          </button>

          <button
            type="button"
            onClick={toggleCam}
            className={`w-11 h-11 sm:w-12 sm:h-12 rounded-full flex items-center justify-center transition-all cursor-pointer ${
              camOn
                ? 'bg-white/10 hover:bg-white/20 text-white'
                : 'bg-rose-600 hover:bg-rose-500 text-white'
            }`}
            title={camOn ? 'Turn off camera' : 'Turn on camera'}
          >
            {camOn ? <Video size={20} /> : <VideoOff size={20} />}
          </button>

          <button
            type="button"
            onClick={toggleScreenShare}
            className={`w-11 h-11 sm:w-12 sm:h-12 rounded-full flex items-center justify-center transition-all cursor-pointer ${
              screenSharing
                ? 'bg-[var(--accent)] text-white shadow-lg shadow-[var(--accent)]/30'
                : 'bg-white/10 hover:bg-white/20 text-white'
            }`}
            title={screenSharing ? 'Stop presenting' : 'Present screen'}
          >
            {screenSharing ? <MonitorOff size={20} /> : <MonitorUp size={20} />}
          </button>

          <button
            type="button"
            onClick={toggleRaiseHand}
            className={`w-11 h-11 sm:w-12 sm:h-12 rounded-full flex items-center justify-center transition-all cursor-pointer ${
              handRaised
                ? 'bg-amber-400 text-zinc-950 shadow-lg shadow-amber-400/30'
                : 'bg-white/10 hover:bg-white/20 text-white'
            }`}
            title={handRaised ? 'Lower hand' : 'Raise hand'}
          >
            <Hand size={20} />
          </button>

          <div className="relative">
            <button
              type="button"
              onClick={() => setShowReactions((s) => !s)}
              className={`w-11 h-11 sm:w-12 sm:h-12 rounded-full flex items-center justify-center transition-all cursor-pointer ${
                showReactions
                  ? 'bg-white/25 text-white'
                  : 'bg-white/10 hover:bg-white/20 text-white'
              }`}
              title="Send a reaction"
            >
              <Smile size={20} />
            </button>

            {showReactions && (
              <div className="absolute bottom-full mb-3 left-1/2 -translate-x-1/2 flex items-center space-x-1 bg-[#1b1b24] border border-white/15 px-2.5 py-2 rounded-full shadow-2xl z-30">
                {REACTION_EMOJIS.map((em) => (
                  <button
                    key={em}
                    type="button"
                    onClick={() => sendReaction(em)}
                    className="text-xl p-1.5 hover:scale-125 transition-transform cursor-pointer leading-none"
                  >
                    {em}
                  </button>
                ))}
              </div>
            )}
          </div>

          {/* Leave / End button */}
          <div className="relative ml-1">
            {isHost ? (
              <>
                <button
                  type="button"
                  onClick={() => setShowLeaveMenu((s) => !s)}
                  className="px-4 sm:px-5 h-11 sm:h-12 rounded-full bg-rose-600 hover:bg-rose-500 text-white flex items-center space-x-2 font-bold text-xs cursor-pointer shadow-lg shadow-rose-600/30"
                  title="Leave or end meeting"
                >
                  <PhoneOff size={18} />
                  <span className="hidden sm:inline">Leave</span>
                </button>
                {showLeaveMenu && (
                  <div className="absolute bottom-full mb-3 right-0 w-48 bg-[#1b1b24] border border-white/15 rounded-2xl p-1.5 shadow-2xl z-30 space-y-1">
                    <button
                      type="button"
                      onClick={() => {
                        setShowLeaveMenu(false);
                        onLeave();
                      }}
                      className="w-full text-left px-3 py-2 rounded-xl hover:bg-white/10 text-xs font-semibold text-white cursor-pointer"
                    >
                      Leave Meeting
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        setShowLeaveMenu(false);
                        handleEndForAll();
                      }}
                      className="w-full text-left px-3 py-2 rounded-xl bg-rose-600/20 hover:bg-rose-600 text-xs font-bold text-rose-300 hover:text-white cursor-pointer"
                    >
                      End Meeting for All
                    </button>
                  </div>
                )}
              </>
            ) : (
              <button
                type="button"
                onClick={onLeave}
                className="px-4 sm:px-5 h-11 sm:h-12 rounded-full bg-rose-600 hover:bg-rose-500 text-white flex items-center space-x-2 font-bold text-xs cursor-pointer shadow-lg shadow-rose-600/30"
                title="Leave meeting"
              >
                <PhoneOff size={18} />
                <span className="hidden sm:inline">Leave</span>
              </button>
            )}
          </div>
        </div>

        {/* Right Drawer Toggles */}
        <div className="flex items-center justify-end space-x-1 sm:space-x-1.5 sm:w-48 ml-1">
          <button
            type="button"
            onClick={() => handleToggleDrawer('info')}
            className={`p-2.5 rounded-xl transition-colors cursor-pointer ${
              drawerTab === 'info' ? 'bg-[var(--accent)] text-white' : 'text-zinc-300 hover:bg-white/10'
            }`}
            title="Meeting details"
          >
            <Info size={18} />
          </button>

          <button
            type="button"
            onClick={() => handleToggleDrawer('people')}
            className={`relative p-2.5 rounded-xl transition-colors cursor-pointer ${
              drawerTab === 'people' ? 'bg-[var(--accent)] text-white' : 'text-zinc-300 hover:bg-white/10'
            }`}
            title="Participants"
          >
            <Users size={18} />
            <span className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 px-1 rounded-full bg-zinc-700 text-[9px] font-bold flex items-center justify-center">
              {totalCount}
            </span>
            {raisedHandsCount > 0 && (
              <span className="absolute bottom-1 right-1 w-2 h-2 rounded-full bg-amber-400" />
            )}
          </button>

          <button
            type="button"
            onClick={() => handleToggleDrawer('chat')}
            className={`relative p-2.5 rounded-xl transition-colors cursor-pointer ${
              drawerTab === 'chat' ? 'bg-[var(--accent)] text-white' : 'text-zinc-300 hover:bg-white/10'
            }`}
            title="In-meeting chat"
          >
            <MessageSquare size={18} />
            {unreadChat > 0 && (
              <span className="absolute -top-0.5 -right-0.5 min-w-[16px] h-4 px-1 rounded-full bg-rose-500 text-[9px] font-bold flex items-center justify-center">
                {unreadChat}
              </span>
            )}
          </button>
        </div>
      </footer>
    </div>
  );
}
