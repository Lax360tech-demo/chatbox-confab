import React, { useState, useRef } from 'react';
import { X, Image, Video, Type, Upload, Sparkles, Smile, Loader2, AlertCircle, RefreshCw } from 'lucide-react';
import api from '../../services/api';
import EmojiPickerModal from '../common/EmojiPickerModal';

const BG_GRADIENTS = [
  '#1e1b4b',
  '#31103f',
  '#064e3b',
  '#701a75',
  '#1e293b',
  'linear-gradient(135deg, #667eea 0%, #764ba2 100%)',
  'linear-gradient(135deg, #f093fb 0%, #f5576c 100%)',
  'linear-gradient(135deg, #4facfe 0%, #00f2fe 100%)',
  'linear-gradient(135deg, #43e97b 0%, #38f9d7 100%)',
  'linear-gradient(135deg, #fa709a 0%, #fee140 100%)',
];

export default function CreateStoryModal({ isOpen, onClose, onStoryCreated }) {
  const [mode, setMode] = useState('text'); // "text", "media"
  const [textContent, setTextContent] = useState('');
  const [bgStyle, setBgStyle] = useState(BG_GRADIENTS[5]);
  const [mediaUrl, setMediaUrl] = useState('');
  const [mediaType, setMediaType] = useState('image');
  const [caption, setCaption] = useState('');
  const [loading, setLoading] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState('');
  const [showEmojiPicker, setShowEmojiPicker] = useState(false);
  const fileInputRef = useRef(null);

  if (!isOpen) return null;

  const handleClose = () => {
    setTextContent('');
    setMediaUrl('');
    setMediaType('image');
    setCaption('');
    setError('');
    setLoading(false);
    setUploading(false);
    setMode('text');
    onClose();
  };

  const handleFileUpload = async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;

    setError('');
    setUploading(true);

    const isVid = file.type.startsWith('video/') || /\.(mp4|webm|mov|mkv)$/i.test(file.name);
    const formData = new FormData();
    formData.append('file', file);

    try {
      // Do not hardcode Content-Type so Axios/browser attaches the multipart boundary automatically
      const res = await api.post('/uploads/media', formData, {
        headers: { 'Content-Type': undefined },
      });
      setMediaUrl(res.data.url);
      setMediaType(res.data.media_type || (isVid ? 'video' : 'image'));
      setMode('media');
    } catch (err) {
      console.error('Failed to upload media:', err);
      const msg =
        err.response?.data?.detail ||
        (err.code === 'ERR_NETWORK'
          ? 'Network error: Server is unreachable. Please verify backend status.'
          : err.message || 'Failed to upload media');
      setError(msg);
    } finally {
      setUploading(false);
      // Reset input value so re-selecting the same file fires onChange
      if (fileInputRef.current) {
        fileInputRef.current.value = '';
      }
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    if (uploading || loading) return;

    setError('');
    setLoading(true);

    try {
      const payload = {
        media_url: mode === 'text' ? 'text_mode' : mediaUrl,
        media_type: mode === 'text' ? 'text' : mediaType,
        caption: mode === 'text' ? textContent.trim() : caption.trim(),
        background_color: bgStyle,
        visibility: 'contacts',
      };

      const res = await api.post('/stories', payload);
      if (onStoryCreated) onStoryCreated(res.data);
      handleClose();
    } catch (err) {
      console.error('Failed to publish chronicle:', err);
      const msg =
        err.response?.data?.detail ||
        (err.code === 'ERR_NETWORK'
          ? 'Unable to reach Confab server. Please check your connection or server status.'
          : err.message || 'Failed to publish chronicle');
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-md p-4 animate-in fade-in duration-150">
      <div className="w-full max-w-md bg-[var(--bg-secondary)] border border-[var(--border-color)] rounded-3xl shadow-2xl overflow-hidden flex flex-col">
        {/* Header */}
        <div className="flex items-center justify-between px-6 py-4 border-b border-[var(--border-subtle)]">
          <div className="flex items-center space-x-2">
            <Sparkles size={20} className="text-[var(--accent)]" />
            <h3 className="text-lg font-bold text-[var(--text-primary)]">Add to Chronicle</h3>
          </div>
          <button
            onClick={handleClose}
            className="p-1.5 rounded-xl text-[var(--text-muted)] hover:bg-[var(--bg-hover)] cursor-pointer"
          >
            <X size={20} />
          </button>
        </div>

        {/* Mode Switcher */}
        <div className="flex border-b border-[var(--border-subtle)] bg-[var(--bg-card)]">
          <button
            type="button"
            onClick={() => {
              setMode('text');
              setError('');
            }}
            className={`flex-1 py-3 text-xs font-semibold flex items-center justify-center space-x-2 border-b-2 transition-colors cursor-pointer ${
              mode === 'text'
                ? 'border-[var(--accent)] text-[var(--accent)]'
                : 'border-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            <Type size={16} />
            <span>Text Chronicle</span>
          </button>
          <button
            type="button"
            onClick={() => {
              setMode('media');
              setError('');
            }}
            className={`flex-1 py-3 text-xs font-semibold flex items-center justify-center space-x-2 border-b-2 transition-colors cursor-pointer ${
              mode === 'media'
                ? 'border-[var(--accent)] text-[var(--accent)]'
                : 'border-transparent text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
            }`}
          >
            <Image size={16} />
            <span>Photo / Video</span>
          </button>
        </div>

        {/* Error notification banner */}
        {error && (
          <div className="mx-6 mt-4 p-3 rounded-2xl bg-rose-500/10 border border-rose-500/30 text-rose-400 text-xs flex items-start space-x-2 animate-in fade-in">
            <AlertCircle size={16} className="shrink-0 mt-0.5" />
            <span className="flex-1 leading-relaxed">{error}</span>
            <button
              onClick={() => setError('')}
              className="text-rose-400 hover:text-white cursor-pointer"
            >
              <X size={14} />
            </button>
          </div>
        )}

        {/* Hidden file input */}
        <input
          ref={fileInputRef}
          type="file"
          accept="image/*,video/*"
          onChange={handleFileUpload}
          className="hidden"
        />

        {/* Content Preview */}
        <div className="p-6 space-y-4">
          {mode === 'text' ? (
            <div
              className="w-full h-64 rounded-2xl p-6 flex items-center justify-center text-center shadow-inner relative overflow-hidden transition-all"
              style={{ background: bgStyle }}
            >
              <textarea
                rows={4}
                maxLength={200}
                placeholder="Type your chronicle here..."
                value={textContent}
                onChange={(e) => setTextContent(e.target.value)}
                className="w-full bg-transparent text-white placeholder-white/60 text-lg font-semibold text-center focus:outline-none resize-none"
              />
              <span className="absolute bottom-3 right-4 text-[10px] text-white/70">
                {textContent.length}/200
              </span>
            </div>
          ) : (
            <div className="w-full h-64 rounded-2xl bg-black overflow-hidden relative flex items-center justify-center">
              {uploading ? (
                <div className="flex flex-col items-center justify-center text-white space-y-2">
                  <Loader2 size={32} className="animate-spin text-[var(--accent)]" />
                  <span className="text-xs font-medium">Uploading media...</span>
                </div>
              ) : mediaUrl ? (
                <div className="relative w-full h-full group flex items-center justify-center">
                  {mediaType === 'video' ? (
                    <video src={mediaUrl} controls className="w-full h-full object-contain" />
                  ) : (
                    <img src={mediaUrl} alt="Preview" className="w-full h-full object-contain" />
                  )}
                  <button
                    type="button"
                    onClick={() => fileInputRef.current?.click()}
                    className="absolute top-3 right-3 p-2 rounded-xl bg-black/60 hover:bg-black/80 text-white text-xs flex items-center space-x-1 cursor-pointer transition-all shadow-md backdrop-blur-sm"
                    title="Change media"
                  >
                    <RefreshCw size={14} />
                    <span>Change</span>
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  className="w-full h-full flex flex-col items-center justify-center text-[var(--text-muted)] hover:text-white hover:bg-white/5 cursor-pointer transition-all"
                >
                  <Upload size={36} className="mb-2 text-[var(--accent)]" />
                  <span className="text-xs font-semibold text-[var(--text-primary)]">
                    Click to select photo or video
                  </span>
                  <span className="text-[11px] text-[var(--text-muted)] mt-1">
                    JPG, PNG, GIF, MP4, WebM (up to 50MB)
                  </span>
                </button>
              )}
            </div>
          )}

          {/* Color palette for text mode */}
          {mode === 'text' && (
            <div className="flex items-center justify-between relative">
              <div className="flex-1 min-w-0 mr-3">
                <p className="text-[11px] font-semibold text-[var(--text-secondary)] uppercase tracking-wider mb-2">
                  Background Theme
                </p>
                <div className="flex items-center space-x-2 overflow-x-auto py-1 no-scrollbar">
                  {BG_GRADIENTS.map((bg, idx) => (
                    <button
                      key={idx}
                      type="button"
                      onClick={() => setBgStyle(bg)}
                      style={{ background: bg }}
                      className={`w-7 h-7 rounded-full shrink-0 ring-2 cursor-pointer transition-transform hover:scale-110 ${
                        bgStyle === bg ? 'ring-[var(--accent)] ring-offset-2' : 'ring-transparent'
                      }`}
                    />
                  ))}
                </div>
              </div>
              <div className="shrink-0 pt-4">
                <button
                  type="button"
                  onClick={() => setShowEmojiPicker((prev) => !prev)}
                  className="p-2.5 rounded-xl bg-[var(--bg-card)] border border-[var(--border-color)] hover:border-[var(--accent)] text-[var(--text-primary)] transition-all cursor-pointer flex items-center space-x-1"
                  title="Insert Emoji"
                >
                  <Smile size={18} className="text-[var(--accent)]" />
                  <span className="text-xs font-medium">Emoji</span>
                </button>
              </div>
              <EmojiPickerModal
                isOpen={showEmojiPicker}
                onClose={() => setShowEmojiPicker(false)}
                onSelect={(emoji) => {
                  setTextContent((prev) => (prev.length + emoji.length <= 200 ? prev + emoji : prev));
                  setShowEmojiPicker(false);
                }}
                className="bottom-14 right-0"
              />
            </div>
          )}

          {/* Caption for media mode */}
          {mode === 'media' && (
            <div className="flex space-x-2 relative">
              <input
                type="text"
                placeholder="Add a caption..."
                value={caption}
                onChange={(e) => setCaption(e.target.value)}
                className="flex-1 px-4 py-2.5 rounded-xl bg-[var(--bg-input)] border border-[var(--border-color)] text-[var(--text-primary)] text-sm focus:outline-none focus:ring-2 focus:ring-[var(--accent)]"
              />
              <button
                type="button"
                onClick={() => setShowEmojiPicker((prev) => !prev)}
                className="p-2.5 rounded-xl bg-[var(--bg-card)] border border-[var(--border-color)] hover:border-[var(--accent)] text-[var(--text-primary)] transition-all cursor-pointer flex items-center justify-center shrink-0"
                title="Insert Emoji"
              >
                <Smile size={18} className="text-[var(--accent)]" />
              </button>
              <EmojiPickerModal
                isOpen={showEmojiPicker}
                onClose={() => setShowEmojiPicker(false)}
                onSelect={(emoji) => {
                  setCaption((prev) => prev + emoji);
                  setShowEmojiPicker(false);
                }}
                className="bottom-14 right-0"
              />
            </div>
          )}

          <div className="pt-2 flex items-center justify-between">
            <span className="text-[11px] text-[var(--text-muted)]">
              Expires automatically in 24 hours
            </span>
            <div className="flex space-x-2">
              <button
                type="button"
                onClick={handleClose}
                className="px-4 py-2 rounded-xl text-sm font-medium text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] cursor-pointer"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={handleSubmit}
                disabled={
                  loading ||
                  uploading ||
                  (mode === 'text' && !textContent.trim()) ||
                  (mode === 'media' && !mediaUrl)
                }
                className="px-5 py-2 rounded-xl text-sm font-semibold bg-[var(--accent)] hover:bg-[var(--accent-hover)] text-white shadow-md disabled:opacity-50 cursor-pointer flex items-center space-x-2"
              >
                {loading ? (
                  <>
                    <Loader2 size={16} className="animate-spin" />
                    <span>Publishing...</span>
                  </>
                ) : uploading ? (
                  <>
                    <Loader2 size={16} className="animate-spin" />
                    <span>Uploading...</span>
                  </>
                ) : (
                  <span>Share Chronicle</span>
                )}
              </button>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
