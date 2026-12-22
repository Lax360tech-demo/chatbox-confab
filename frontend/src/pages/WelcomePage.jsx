import React from 'react';
import { Link } from 'react-router-dom';
import { MessageSquare, Video, Calendar, Smile, ArrowRight } from 'lucide-react';
import AppLogo from '../components/common/AppLogo';

export default function WelcomePage() {
  return (
    <div className="min-h-[100dvh] w-full bg-[var(--bg-main)] flex flex-col justify-between p-4 sm:p-8 lg:p-12 relative overflow-x-hidden overflow-y-auto select-none">
      {/* Background glow effects */}
      <div className="absolute top-1/4 left-1/2 -translate-x-1/2 w-72 sm:w-96 h-72 sm:h-96 bg-[var(--accent)]/10 rounded-full blur-3xl pointer-events-none" />

      {/* Header */}
      <header className="relative z-10 flex flex-wrap items-center justify-between gap-3 max-w-6xl mx-auto w-full">
        <div className="flex items-center space-x-2.5 sm:space-x-3">
          <AppLogo className="w-10 h-10 sm:w-12 sm:h-12 drop-shadow-md" />
          <div>
            <h1 className="text-base sm:text-xl font-black tracking-tight text-[var(--text-primary)] leading-tight">LAX360 MEETINGS</h1>
            <p className="text-[9px] sm:text-[10px] text-[var(--accent)] font-bold tracking-wider uppercase">
              Connect Beyond Conversations
            </p>
          </div>
        </div>

        <div className="flex items-center space-x-2 sm:space-x-3">
          <Link
            to="/login"
            className="px-3.5 sm:px-4 py-2 rounded-xl text-xs sm:text-sm font-semibold text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-hover)] transition-colors"
          >
            Sign In
          </Link>
          <Link
            to="/register"
            className="px-4 sm:px-5 py-2 rounded-xl text-xs sm:text-sm font-semibold bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white shadow-md transition-all hover:scale-105"
          >
            Get Started
          </Link>
        </div>
      </header>

      {/* Hero Content */}
      <main className="relative z-10 max-w-4xl mx-auto w-full text-center my-auto py-8 sm:py-12 flex flex-col items-center">
        <div className="inline-flex items-center space-x-2 px-3 py-1.5 rounded-full bg-[var(--accent-light)] border border-[var(--accent)]/25 text-[var(--accent)] text-[11px] sm:text-xs font-semibold mb-5 sm:mb-6">
          <MessageSquare size={14} className="shrink-0" />
          <span>Real-time Messaging • HD Meetings • Screen Sharing</span>
        </div>

        <h2 className="text-3xl sm:text-5xl lg:text-6xl font-black text-[var(--text-primary)] tracking-tight leading-tight">
          Connect Beyond <br className="hidden sm:inline" />
          <span className="bg-gradient-to-r from-[var(--accent)] via-neutral-600 to-neutral-900 bg-clip-text text-transparent">
            Conversations.
          </span>
        </h2>

        <p className="mt-6 text-sm sm:text-lg text-[var(--text-secondary)] max-w-2xl leading-relaxed">
          Experience ultra-responsive real-time chat, Google Meet & Teams style video meetings with screen sharing, scheduling, polls, and rich signature emojis wrapped in an elegant interface.
        </p>

        {/* Feature Highlights Grid */}
        <div className="grid grid-cols-2 sm:grid-cols-4 gap-4 mt-12 w-full max-w-3xl">
          {[
            { title: 'Real-Time Chat', desc: 'Instant WebSocket delivery', icon: MessageSquare },
            { title: 'Video Meetings', desc: 'HD rooms & screen sharing', icon: Video },
            { title: 'Scheduling', desc: 'Plan & share meeting links', icon: Calendar },
            { title: 'Signature Emojis', desc: 'Unique profile branding', icon: Smile },
          ].map((f, i) => {
            const Icon = f.icon;
            return (
              <div
                key={i}
                className="p-4 rounded-2xl bg-[var(--bg-secondary)] border border-[var(--border-color)] text-left shadow-sm hover:border-[var(--accent)] transition-colors"
              >
                <div className="w-8 h-8 rounded-xl bg-[var(--accent-light)] text-[var(--accent)] flex items-center justify-center mb-2">
                  <Icon size={18} />
                </div>
                <h4 className="text-xs font-bold text-[var(--text-primary)]">{f.title}</h4>
                <p className="text-[11px] text-[var(--text-muted)] mt-0.5">{f.desc}</p>
              </div>
            );
          })}
        </div>

        <div className="mt-10 flex flex-col sm:flex-row items-center space-y-3 sm:space-y-0 sm:space-x-4">
          <Link
            to="/register"
            className="w-full sm:w-auto px-8 py-3.5 rounded-2xl bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white font-bold text-sm shadow-xl shadow-[var(--accent)]/25 flex items-center justify-center space-x-2 transition-transform hover:scale-105"
          >
            <span>Create Your Account</span>
            <ArrowRight size={18} />
          </Link>
          <Link
            to="/login"
            className="w-full sm:w-auto px-8 py-3.5 rounded-2xl bg-[var(--bg-secondary)] hover:bg-[var(--bg-hover)] text-[var(--text-primary)] border border-[var(--border-color)] font-bold text-sm transition-colors"
          >
            I already have an account
          </Link>
        </div>
      </main>

      {/* Footer */}
      <footer className="relative z-10 max-w-6xl mx-auto w-full text-center text-xs text-[var(--text-muted)] pt-6 border-t border-[var(--border-subtle)]">
        © 2026 LAX360 MEETINGS. Built with Python FastAPI, MongoDB Atlas, React & WebSockets.
      </footer>
    </div>
  );
}
