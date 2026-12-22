import React from 'react';

export default function AppLogo({ className = 'w-12 h-12', alt = 'Lax360 Meetings' }) {
  return (
    <img
      src="/logo.png"
      alt={alt}
      className={`object-contain select-none pointer-events-none shrink-0 ${className}`}
      draggable={false}
    />
  );
}
