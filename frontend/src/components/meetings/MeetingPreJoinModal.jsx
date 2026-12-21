import React, { useEffect, useRef, useState } from 'react';
import {
  X,
  Mic,
  MicOff,
  Video,
  VideoOff,
  Copy,
  Check,
  Users,
  ShieldCheck,
  AlertCircle,
} from 'lucide-react';
import { useAuth } from '../../context/AuthContext';
import Avatar from '../common/Avatar';
import SignatureEmoji from '../common/SignatureEmoji';

export default function MeetingPreJoinModal({ meeting, onClose, onJoin }) {
  const { user } = useAuth();
  const isHost = meeting && String(meeting.host_id) === String(user?.id);

  const [micOn, setMicOn] = useState(!(meeting?.mute_on_entry && !isHost));
  const [camOn, setCamOn] = useState(true);
  const [previewStream, setPreviewStream] = useState(null);
  const [deviceError, setDeviceError] = useState('');
  const [audioLevel, setAudioLevel] = useState(0);
  const [copied, setCopied] = useState(false);

  const videoRef = useRef(null);
  const streamRef = useRef(null);
  const analyserRafRef = useRef(null);
  const audioCtxRef = useRef(null);

  useEffect(() => {
    let cancelled = false;

    const initPreview = async () => {
      if (!navigator.mediaDevices?.getUserMedia) {
        setDeviceError('Camera/mic unavailable in this browser. You can still join as listen-only.');
        setCamOn(false);
        setMicOn(false);
        return;
      }

      try {
        const stream = await navigator.mediaDevices.getUserMedia({
          video: true,
          audio: true,
        });
        if (cancelled) {
          stream.getTracks().forEach((t) => t.stop());
          return;
        }
        streamRef.current = stream;
        setPreviewStream(stream);
        setDeviceError('');

        // Apply initial mute state
        stream.getAudioTracks().forEach((t) => {
          t.enabled = !(meeting?.mute_on_entry && !isHost);
        });

        // Audio level meter
        try {
          const AudioContextClass = window.AudioContext || window.webkitAudioContext;
          if (AudioContextClass) {
            const ctx = new AudioContextClass();
            audioCtxRef.current = ctx;
            const source = ctx.createMediaStreamSource(stream);
            const analyser = ctx.createAnalyser();
            analyser.fftSize = 64;
            source.connect(analyser);
            const data = new Uint8Array(analyser.frequencyBinCount);
            const tick = () => {
              analyser.getByteFrequencyData(data);
              const avg = data.reduce((sum, v) => sum + v, 0) / data.length;
              setAudioLevel(Math.min(100, Math.round((avg / 128) * 100)));
              analyserRafRef.current = requestAnimationFrame(tick);
            };
            tick();
          }
        } catch {}
      } catch {
        // Fallback: try audio-only
        try {
          const audioStream = await navigator.mediaDevices.getUserMedia({ audio: true });
          if (cancelled) {
            audioStream.getTracks().forEach((t) => t.stop());
            return;
          }
          streamRef.current = audioStream;
          setPreviewStream(audioStream);
          setCamOn(false);
          setDeviceError('Camera not detected. Joining with microphone only.');
        } catch {
          setCamOn(false);
          setMicOn(false);
          setDeviceError('No camera or microphone access. You can still join to watch & chat.');
        }
      }
    };

    initPreview();

    return () => {
      cancelled = true;
      if (analyserRafRef.current) cancelAnimationFrame(analyserRafRef.current);
      if (audioCtxRef.current) audioCtxRef.current.close().catch(() => {});
      if (streamRef.current) {
        streamRef.current.getTracks().forEach((t) => t.stop());
        streamRef.current = null;
      }
    };
  }, [meeting?.code]);

  useEffect(() => {
    if (videoRef.current && previewStream) {
      videoRef.current.srcObject = previewStream;
    }
  }, [previewStream, camOn]);

  const toggleMic = () => {
    const next = !micOn;
    setMicOn(next);
    streamRef.current?.getAudioTracks().forEach((t) => {
      t.enabled = next;
    });
  };

  const toggleCam = () => {
    const next = !camOn;
    setCamOn(next);
    streamRef.current?.getVideoTracks().forEach((t) => {
      t.enabled = next;
    });
  };

  const handleJoinClick = () => {
    // Stop preview stream so MeetingRoom cleanly opens the active stream
    if (analyserRafRef.current) cancelAnimationFrame(analyserRafRef.current);
    if (audioCtxRef.current) audioCtxRef.current.close().catch(() => {});
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    onJoin({ meeting, micOn, camOn });
  };

  const handleCopyLink = () => {
    navigator.clipboard?.writeText(`${window.location.origin}/meet/${meeting.code}`);
    setCopied(true);
    setTimeout(() => setCopied(false), 2000);
  };

  if (!meeting) return null;

  const hasVideoTrack = previewStream?.getVideoTracks()?.length > 0;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-md p-4 animate-in fade-in duration-150">
      <div className="w-full max-w-4xl bg-[var(--bg-secondary)] border border-[var(--border-color)] rounded-3xl shadow-2xl overflow-hidden flex flex-col lg:flex-row">
        {/* Left: Live Video Preview (Google Meet Green Room) */}
        <div className="flex-1 p-5 sm:p-6 flex flex-col justify-center bg-[var(--bg-sidebar)]">
          <div className="relative aspect-video w-full rounded-2xl overflow-hidden bg-[#0c0c10] border border-[var(--border-color)] flex items-center justify-center shadow-inner">
            {camOn && hasVideoTrack ? (
              <video
                ref={videoRef}
                autoPlay
                playsInline
                muted
                className="w-full h-full object-cover -scale-x-100"
              />
            ) : (
              <div className="flex flex-col items-center space-y-3 text-center">
                <Avatar src={user?.profile_picture} name={user?.full_name} size="xl" />
                <p className="text-xs text-zinc-400 font-medium">
                  {camOn ? 'Starting camera...' : 'Camera is off'}
                </p>
              </div>
            )}

            {/* Top Name Overlay */}
            <div className="absolute top-3 left-3 px-2.5 py-1 rounded-lg bg-black/60 backdrop-blur-sm text-white text-xs font-medium flex items-center space-x-1.5">
              <span>{user?.full_name}</span>
              <SignatureEmoji emoji={user?.signature_emoji} />
            </div>

            {/* Bottom Controls inside Preview */}
            <div className="absolute bottom-4 left-1/2 -translate-x-1/2 flex items-center space-x-3">
              <button
                type="button"
                onClick={toggleMic}
                className={`w-12 h-12 rounded-full flex items-center justify-center transition-all cursor-pointer shadow-lg ${
                  micOn
                    ? 'bg-zinc-800/90 hover:bg-zinc-700 text-white border border-white/15'
                    : 'bg-rose-600 hover:bg-rose-500 text-white'
                }`}
                title={micOn ? 'Turn off microphone' : 'Turn on microphone'}
              >
                {micOn ? <Mic size={20} /> : <MicOff size={20} />}
              </button>

              <button
                type="button"
                onClick={toggleCam}
                disabled={!hasVideoTrack && !camOn}
                className={`w-12 h-12 rounded-full flex items-center justify-center transition-all cursor-pointer shadow-lg disabled:opacity-40 ${
                  camOn
                    ? 'bg-zinc-800/90 hover:bg-zinc-700 text-white border border-white/15'
                    : 'bg-rose-600 hover:bg-rose-500 text-white'
                }`}
                title={camOn ? 'Turn off camera' : 'Turn on camera'}
              >
                {camOn ? <Video size={20} /> : <VideoOff size={20} />}
              </button>
            </div>

            {/* Mic Level Indicator */}
            {micOn && (
              <div className="absolute bottom-4 left-4 flex items-center space-x-0.5 bg-black/50 px-2 py-1.5 rounded-full">
                {[12, 24, 42, 60].map((threshold, i) => (
                  <span
                    key={i}
                    className={`w-1 rounded-full transition-all duration-75 ${
                      audioLevel >= threshold ? 'bg-emerald-400' : 'bg-white/25'
                    }`}
                    style={{ height: `${8 + i * 3}px` }}
                  />
                ))}
              </div>
            )}
          </div>

          {deviceError && (
            <div className="mt-3 px-3 py-2 rounded-xl bg-amber-500/10 border border-amber-500/25 text-amber-300 text-[11px] flex items-center space-x-2">
              <AlertCircle size={14} className="shrink-0" />
              <span>{deviceError}</span>
            </div>
          )}
        </div>

        {/* Right: Meeting Info & Join Button */}
        <div className="w-full lg:w-80 p-6 flex flex-col justify-between border-t lg:border-t-0 lg:border-l border-[var(--border-subtle)]">
          <div className="space-y-4">
            <div className="flex items-start justify-between">
              <div>
                <p className="text-[11px] font-bold uppercase tracking-wider text-[var(--accent)]">
                  Ready to join?
                </p>
                <h3 className="text-xl font-bold text-[var(--text-primary)] mt-1 leading-snug">
                  {meeting.title}
                </h3>
              </div>
              <button
                type="button"
                onClick={onClose}
                className="p-1.5 rounded-lg text-[var(--text-muted)] hover:bg-[var(--bg-hover)] cursor-pointer"
              >
                <X size={18} />
              </button>
            </div>

            {meeting.description && (
              <p className="text-xs text-[var(--text-secondary)] leading-relaxed">
                {meeting.description}
              </p>
            )}

            <div className="p-3 rounded-2xl bg-[var(--bg-card)] border border-[var(--border-subtle)] space-y-2 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-[var(--text-muted)]">Meeting code</span>
                <span className="font-mono font-bold text-[var(--text-primary)]">{meeting.code}</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-[var(--text-muted)]">Host</span>
                <span className="font-semibold text-[var(--text-primary)] flex items-center">
                  {meeting.host_name}
                  <SignatureEmoji emoji={meeting.host_emoji} />
                </span>
              </div>
              <div className="flex items-center justify-between">
                <span className="text-[var(--text-muted)] flex items-center space-x-1">
                  <Users size={12} />
                  <span>In meeting now</span>
                </span>
                <span className="font-bold text-emerald-400">
                  {meeting.active_participants || 0} active
                </span>
              </div>
            </div>

            {meeting.is_locked && !isHost && (
              <div className="p-2.5 rounded-xl bg-rose-500/10 border border-rose-500/30 text-rose-400 text-xs flex items-center space-x-2">
                <ShieldCheck size={15} className="shrink-0" />
                <span>This meeting is locked by the host.</span>
              </div>
            )}
          </div>

          <div className="space-y-2.5 mt-6">
            <button
              type="button"
              disabled={meeting.is_locked && !isHost}
              onClick={handleJoinClick}
              className="w-full py-3 rounded-2xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white font-bold text-sm shadow-lg shadow-[var(--accent)]/25 transition-all hover:scale-[1.01] disabled:opacity-50 cursor-pointer"
            >
              Join Now
            </button>
            <button
              type="button"
              onClick={handleCopyLink}
              className="w-full py-2.5 rounded-2xl bg-[var(--bg-card)] hover:bg-[var(--bg-hover)] text-[var(--text-secondary)] border border-[var(--border-color)] text-xs font-semibold flex items-center justify-center space-x-1.5 cursor-pointer"
            >
              {copied ? <Check size={14} className="text-emerald-400" /> : <Copy size={14} />}
              <span>{copied ? 'Invite link copied!' : 'Copy invite link'}</span>
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
