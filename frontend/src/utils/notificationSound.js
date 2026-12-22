// Web Audio API notification sounds & cross-platform OS notification helper

const SOUND_PREF_KEY = 'confab_notif_sound';
let sharedAudioCtx = null;
let audioUnlocked = false;

export function isNotificationSoundEnabled() {
  try {
    return localStorage.getItem(SOUND_PREF_KEY) !== 'off';
  } catch {
    return true;
  }
}

export function setNotificationSoundEnabled(enabled) {
  try {
    localStorage.setItem(SOUND_PREF_KEY, enabled ? 'on' : 'off');
  } catch {}
}

function getAudioContext() {
  if (typeof window === 'undefined') return null;
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  if (!AudioCtx) return null;
  if (!sharedAudioCtx) {
    sharedAudioCtx = new AudioCtx();
  }
  return sharedAudioCtx;
}

export function initNotificationAudio() {
  if (typeof window === 'undefined' || audioUnlocked) return;
  const unlock = () => {
    const ctx = getAudioContext();
    if (ctx && ctx.state === 'suspended') {
      ctx.resume().catch(() => {});
    }
    audioUnlocked = true;
    window.removeEventListener('pointerdown', unlock);
    window.removeEventListener('keydown', unlock);
  };
  window.addEventListener('pointerdown', unlock, { passive: true });
  window.addEventListener('keydown', unlock, { passive: true });
}

function playToneSequence(notes, volume = 0.16) {
  const ctx = getAudioContext();
  if (!ctx) return;

  const trigger = () => {
    const now = ctx.currentTime;
    for (const note of notes) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = note.type || 'sine';
      osc.frequency.setValueAtTime(note.freq, now + note.start);

      gain.gain.setValueAtTime(0.0001, now + note.start);
      gain.gain.exponentialRampToValueAtTime(volume * (note.gain ?? 1), now + note.start + 0.02);
      gain.gain.exponentialRampToValueAtTime(0.0001, now + note.start + note.duration);

      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(now + note.start);
      osc.stop(now + note.start + note.duration + 0.02);
    }
  };

  if (ctx.state === 'suspended') {
    ctx.resume().then(trigger).catch(() => {});
  } else {
    trigger();
  }
}

export function playMeetingNotificationSound({ force = false } = {}) {
  if (!force && !isNotificationSoundEnabled()) return;
  try {
    // Pleasant ascending double chime for meeting alerts
    playToneSequence(
      [
        { freq: 523.25, start: 0.0, duration: 0.22, type: 'triangle', gain: 0.9 }, // C5
        { freq: 659.25, start: 0.12, duration: 0.24, type: 'triangle', gain: 0.95 }, // E5
        { freq: 783.99, start: 0.24, duration: 0.36, type: 'sine', gain: 1.0 }, // G5
        { freq: 659.25, start: 0.62, duration: 0.2, type: 'triangle', gain: 0.85 }, // E5
        { freq: 1046.5, start: 0.74, duration: 0.45, type: 'sine', gain: 1.0 }, // C6
      ],
      0.18
    );
  } catch {}
}

export function playMessageNotificationSound({ force = false } = {}) {
  if (!force && !isNotificationSoundEnabled()) return;
  try {
    // Soft subtle ping for chat messages / general notifications
    playToneSequence(
      [
        { freq: 698.46, start: 0.0, duration: 0.16, type: 'sine', gain: 0.7 }, // F5
        { freq: 987.77, start: 0.08, duration: 0.22, type: 'sine', gain: 0.55 }, // B5
      ],
      0.12
    );
  } catch {}
}

export async function registerNotificationServiceWorker() {
  if (typeof window === 'undefined' || !('serviceWorker' in navigator)) return null;
  try {
    return await navigator.serviceWorker.register('/sw.js');
  } catch {
    return null;
  }
}

export async function showSystemNotification({
  title,
  body,
  tag,
  meetingCode = '',
  requireInteraction = false,
  onClick,
}) {
  if (typeof window === 'undefined' || !('Notification' in window)) return;
  if (Notification.permission !== 'granted') return;

  const options = {
    body: body || '',
    icon: '/logo.png',
    badge: '/favicon.png',
    tag: tag || undefined,
    renotify: Boolean(tag),
    requireInteraction,
    data: { meetingCode },
  };

  // Prefer Service Worker registration so alerts also work on Android Chrome & minimized tabs
  if ('serviceWorker' in navigator) {
    try {
      const reg = await navigator.serviceWorker.getRegistration('/sw.js');
      if (reg && typeof reg.showNotification === 'function') {
        await reg.showNotification(title, options);
        return;
      }
    } catch {}
  }

  // Fallback to standard desktop Notification API
  try {
    const notif = new Notification(title, options);
    notif.onclick = () => {
      try {
        window.focus();
      } catch {}
      notif.close();
      if (onClick) onClick();
    };
  } catch {}
}
