import React, { useEffect, useState } from 'react';
import api from '../../services/api';

/**
 * Fetches tenant-protected media (/api/uploads/file/... or /uploads/...) using the
 * Authorization Bearer header and renders it via a revocable blob URL.
 * Never appends JWTs or API keys to URL query strings.
 */
export default function AuthenticatedImage({ src, alt = '', className = '', fallback = null }) {
  const [blobUrl, setBlobUrl] = useState(null);
  const [failed, setFailed] = useState(false);

  const isProtectedPath =
    typeof src === 'string' &&
    (src.startsWith('/api/uploads/file/') || src.startsWith('/uploads/'));

  useEffect(() => {
    if (!src) {
      setBlobUrl(null);
      setFailed(false);
      return;
    }
    if (!isProtectedPath) {
      setBlobUrl(src);
      setFailed(false);
      return;
    }

    let active = true;
    let objectUrl = null;
    setFailed(false);

    const requestPath = src.startsWith('/api/') ? src.slice(4) : src;
    api
      .get(requestPath, { responseType: 'blob' })
      .then((res) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(res.data);
        setBlobUrl(objectUrl);
      })
      .catch(() => {
        if (active) setFailed(true);
      });

    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [src, isProtectedPath]);

  if (!src || failed || !blobUrl) {
    return fallback;
  }

  return <img src={blobUrl} alt={alt} className={className} />;
}
