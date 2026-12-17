import React, { useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  Eye,
  File as FileIcon,
  Lock,
  Trash2,
  UploadCloud,
  XCircle,
} from 'lucide-react';
import { ApiError, type UploadControllerHandle, uploadDocumentsCancelable } from '../../api';
import type { KioskConfig, PrintJob } from '../../types';
import { Button, Card, Modal, ProgressBar, ToastBanner } from '../ui/Primitives';

interface UploadScreenProps {
  config: KioskConfig;
  sessionId: string;
  isMobile?: boolean;
  onBack?: () => void;
  onProcessingStarted: () => void;
  onJobReady: (job: PrintJob) => void;
  onFatalError: (message: string) => void;
}

export const UploadScreen: React.FC<UploadScreenProps> = ({
  config,
  sessionId,
  isMobile = false,
  onBack,
  onProcessingStarted,
  onJobReady,
  onFatalError,
}) => {
  const inputRef = useRef<HTMLInputElement | null>(null);
  const uploadHandleRef = useRef<UploadControllerHandle | null>(null);

  const [files, setFiles] = useState<File[]>([]);
  const [dragActive, setDragActive] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [progress, setProgress] = useState(0);

  const [pwPromptFile, setPwPromptFile] = useState<string | null>(null);
  const [pwInput, setPwInput] = useState('');
  const [pwError, setPwError] = useState<string | null>(null);
  const [passwordsMap, setPasswordsMap] = useState<Record<string, string>>({});
  const [localPreviews, setLocalPreviews] = useState<Record<string, string>>({});
  const [inspectedFile, setInspectedFile] = useState<{ name: string; url: string; ext: string } | null>(null);

  useEffect(() => {
    const next: Record<string, string> = {};
    const created: string[] = [];
    for (const f of files) {
      const ext = f.name.split('.').pop()?.toLowerCase() || '';
      if (['jpg', 'jpeg', 'png', 'pdf'].includes(ext)) {
        const key = `${f.name}_${f.size}`;
        const url = URL.createObjectURL(f);
        next[key] = url;
        created.push(url);
      }
    }
    setLocalPreviews(next);
    return () => {
      created.forEach((u) => URL.revokeObjectURL(u));
    };
  }, [files]);

  const allowedSet = new Set(config.allowed_extensions.map((e) => e.toLowerCase()));
  const maxBytes = config.max_upload_size_mb * 1024 * 1024;

  const formatSize = (bytes: number) => {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  };

  const addCandidateFiles = (incoming: FileList | null) => {
    if (!incoming) return;
    setErrorMsg(null);
    const next = [...files];

    for (const file of Array.from(incoming)) {
      const ext = file.name.split('.').pop()?.toLowerCase() || '';
      if (!allowedSet.has(ext)) {
        setErrorMsg(
          `'${file.name}' (.${ext}) is unsupported. Allowed: ${config.allowed_extensions
            .map((e) => e.toUpperCase())
            .join(', ')}.`,
        );
        continue;
      }
      if (file.size === 0) {
        setErrorMsg(`'${file.name}' is an empty file.`);
        continue;
      }
      const totalNext = next.reduce((acc, f) => acc + f.size, 0) + file.size;
      if (totalNext > maxBytes) {
        setErrorMsg(`Total upload size cannot exceed ${config.max_upload_size_mb} MB.`);
        continue;
      }
      if (!next.some((f) => f.name === file.name && f.size === file.size)) {
        next.push(file);
      }
    }
    setFiles(next);
  };

  const removeFile = (idx: number) => {
    const target = files[idx];
    setFiles((prev) => prev.filter((_, i) => i !== idx));
    if (target) {
      setPasswordsMap((prev) => {
        const copy = { ...prev };
        delete copy[target.name];
        return copy;
      });
    }
    setErrorMsg(null);
  };

  const cancelOngoingUpload = () => {
    uploadHandleRef.current?.abort();
    uploadHandleRef.current = null;
    setUploading(false);
    setProgress(0);
    setErrorMsg('Upload cancelled.');
  };

  const startUpload = async (overridePasswords?: Record<string, string>) => {
    if (files.length === 0) {
      setErrorMsg('Please select at least one document.');
      return;
    }
    setErrorMsg(null);
    setUploading(true);
    setProgress(5);
    const activeMap = overridePasswords || passwordsMap;

    const handle = uploadDocumentsCancelable(sessionId, files, activeMap, (pct) => {
      setProgress(pct);
      if (pct >= 100) {
        onProcessingStarted();
      }
    });
    uploadHandleRef.current = handle;

    try {
      const job = await handle.promise;
      uploadHandleRef.current = null;
      setPwInput('');
      setPasswordsMap({});
      setPwPromptFile(null);
      onJobReady(job);
    } catch (err) {
      uploadHandleRef.current = null;
      setUploading(false);
      setProgress(0);
      if (err instanceof ApiError) {
        if (err.code === 'UPLOAD_CANCELLED') {
          setErrorMsg('Upload cancelled. You can edit your files and try again.');
          return;
        }
        if (err.code === 'PASSWORD_REQUIRED' || err.code === 'INVALID_PASSWORD') {
          const targetName = err.filename || files[0].name;
          setPwPromptFile(targetName);
          setPwError(err.code === 'INVALID_PASSWORD' ? err.message : null);
          return;
        }
        if (err.status >= 500) {
          onFatalError(err.message);
          return;
        }
        setErrorMsg(err.message);
      } else {
        setErrorMsg('Upload failed. Please check the file and try again.');
      }
    }
  };

  const submitPasswordModal = (e: React.FormEvent) => {
    e.preventDefault();
    if (!pwPromptFile || !pwInput.trim()) return;
    const updatedMap = { ...passwordsMap, [pwPromptFile]: pwInput };
    setPasswordsMap(updatedMap);
    const entered = pwInput;
    setPwInput('');
    setPwPromptFile(null);
    void startUpload({ ...updatedMap, [pwPromptFile]: entered });
  };

  return (
    <div className="mx-auto max-w-3xl space-y-5 pb-24 sm:pb-6 animate-fade-slide">
      <div className="flex items-center justify-between gap-2">
        {onBack ? (
          <Button variant="outline" size={isMobile ? 'sm' : 'md'} onClick={onBack} disabled={uploading}>
            <ArrowLeft className="h-4 w-4" />
            <span>Back</span>
          </Button>
        ) : (
          <div />
        )}
        <h2 className="text-lg font-extrabold text-slate-900 sm:text-xl">Upload Documents</h2>
        <div className="w-16" />
      </div>

      {/* Drop / Tap Upload Card */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragActive(true);
        }}
        onDragLeave={() => setDragActive(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragActive(false);
          addCandidateFiles(e.dataTransfer.files);
        }}
        onClick={() => !uploading && inputRef.current?.click()}
        className={`flex cursor-pointer flex-col items-center justify-center rounded-2xl border-2 border-dashed p-7 text-center transition sm:p-10 ${
          dragActive
            ? 'border-blue-600 bg-blue-50'
            : 'border-slate-300 bg-white hover:border-blue-400 hover:bg-slate-50/50'
        }`}
      >
        <div className="mb-3 flex h-14 w-14 items-center justify-center rounded-2xl bg-blue-50 text-blue-600">
          <UploadCloud className="h-8 w-8" />
        </div>
        <p className="text-base font-bold text-slate-900 sm:text-lg">
          {isMobile ? 'Tap to select files from your phone' : 'Drag & drop or tap to select files'}
        </p>
        <p className="mt-1 text-xs text-slate-500 sm:text-sm">
          {config.allowed_extensions.map((e) => e.toUpperCase()).join(', ')} • Max {config.max_upload_size_mb} MB • Up to {config.max_page_count} pages
        </p>
        <input
          ref={inputRef}
          type="file"
          multiple
          accept={config.allowed_extensions.map((e) => `.${e}`).join(',')}
          className="hidden"
          onChange={(e) => {
            addCandidateFiles(e.target.files);
            e.target.value = '';
          }}
        />
        <Button
          type="button"
          variant="primary"
          size="md"
          disabled={uploading}
          className="mt-4"
          onClick={(e) => {
            e.stopPropagation();
            inputRef.current?.click();
          }}
        >
          Choose Files
        </Button>
      </div>

      {errorMsg && <ToastBanner type="error" message={errorMsg} onDismiss={() => setErrorMsg(null)} />}

      {/* Selected File List */}
      {files.length > 0 && (
        <Card padding="md" className="space-y-4">
          <div className="flex items-center justify-between">
            <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500">
              Selected Documents ({files.length})
            </h3>
            <span className="text-xs font-semibold tabular-nums text-slate-500">
              Total: {formatSize(files.reduce((a, f) => a + f.size, 0))}
            </span>
          </div>

          <ul className="divide-y divide-slate-100">
            {files.map((file, idx) => {
              const ext = file.name.split('.').pop()?.toLowerCase() || '';
              const previewUrl = localPreviews[`${file.name}_${file.size}`];
              const isRaster = ['jpg', 'jpeg', 'png'].includes(ext);
              return (
                <li key={`${file.name}-${idx}`} className="flex items-center justify-between gap-3 py-3">
                  <div className="flex min-w-0 items-center gap-3">
                    {isRaster && previewUrl ? (
                      <img
                        src={previewUrl}
                        alt={file.name}
                        className="h-12 w-12 shrink-0 rounded-xl border border-slate-200 object-cover bg-slate-50"
                      />
                    ) : (
                      <div className="flex h-12 w-12 shrink-0 items-center justify-center rounded-xl bg-blue-50 text-blue-600">
                        <FileIcon className="h-5 w-5" />
                      </div>
                    )}
                    <div className="min-w-0">
                      <p className="truncate text-sm font-bold text-slate-900">{file.name}</p>
                      <p className="text-xs tabular-nums text-slate-500">
                        {ext.toUpperCase()} • {formatSize(file.size)}
                      </p>
                    </div>
                  </div>
                  <div className="flex items-center gap-1.5">
                    {previewUrl && (
                      <button
                        type="button"
                        onClick={() => setInspectedFile({ name: file.name, url: previewUrl, ext })}
                        className="inline-flex items-center gap-1 rounded-xl border border-slate-200 px-2.5 py-1.5 text-xs font-bold text-slate-600 hover:bg-slate-50"
                      >
                        <Eye className="h-3.5 w-3.5" />
                        <span className="hidden sm:inline">Preview</span>
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={uploading}
                      onClick={() => removeFile(idx)}
                      className="rounded-xl p-2 text-slate-400 hover:bg-rose-50 hover:text-rose-600 disabled:opacity-40"
                      aria-label="Remove file"
                    >
                      <Trash2 className="h-5 w-5" />
                    </button>
                  </div>
                </li>
              );
            })}
          </ul>

          {uploading && (
            <div className="space-y-2 pt-1">
              <div className="flex items-center justify-between text-xs font-semibold text-blue-700">
                <span>{progress < 100 ? 'Uploading securely...' : 'Aligning geometry & generating previews...'}</span>
                <span className="tabular-nums">{progress}%</span>
              </div>
              <ProgressBar value={progress} />
              {progress < 100 && (
                <div className="flex justify-end">
                  <Button type="button" variant="danger" size="sm" onClick={cancelOngoingUpload}>
                    <XCircle className="h-4 w-4" />
                    <span>Cancel Upload</span>
                  </Button>
                </div>
              )}
            </div>
          )}

          {/* Desktop / Non-sticky CTA */}
          <div className="hidden justify-end pt-2 sm:flex">
            <Button
              type="button"
              variant="primary"
              size="lg"
              disabled={uploading}
              onClick={() => void startUpload()}
            >
              {uploading ? 'Uploading & Aligning...' : 'Upload & Preview →'}
            </Button>
          </div>
        </Card>
      )}

      {/* Mobile Sticky Bottom CTA */}
      {files.length > 0 && (
        <div className="fixed inset-x-0 bottom-0 z-30 border-t border-slate-200 bg-white/95 p-3 backdrop-blur-md sm:hidden">
          <Button
            type="button"
            variant="primary"
            size="touch"
            className="w-full"
            disabled={uploading}
            onClick={() => void startUpload()}
          >
            {uploading ? `Uploading (${progress}%)...` : `Upload & Continue (${files.length})`}
          </Button>
        </div>
      )}

      {/* Password Modal */}
      <Modal
        open={Boolean(pwPromptFile)}
        onClose={() => {
          setPwPromptFile(null);
          setPwInput('');
          setPwError(null);
        }}
        title="PDF Password Required"
      >
        <form onSubmit={submitPasswordModal} className="space-y-4">
          <div className="flex items-center gap-2 text-xs text-slate-500">
            <Lock className="h-4 w-4 text-blue-600" />
            <span className="truncate font-semibold text-slate-700">{pwPromptFile}</span>
          </div>
          <p className="text-sm text-slate-600">
            Enter the password to unlock this PDF for printing. Passwords are never saved.
          </p>
          {pwError && <ToastBanner type="error" message={pwError} />}
          <input
            type="password"
            autoFocus
            value={pwInput}
            onChange={(e) => setPwInput(e.target.value)}
            placeholder="Enter PDF password"
            className="w-full rounded-xl border border-slate-300 px-4 py-3 text-base focus:border-blue-600 focus:outline-none"
          />
          <div className="flex justify-end gap-2">
            <Button
              type="button"
              variant="outline"
              onClick={() => {
                setPwPromptFile(null);
                setPwInput('');
                setPwError(null);
              }}
            >
              Cancel
            </Button>
            <Button type="submit">Unlock & Process</Button>
          </div>
        </form>
      </Modal>

      {/* Original File Preview Modal */}
      <Modal
        open={Boolean(inspectedFile)}
        onClose={() => setInspectedFile(null)}
        title={inspectedFile ? `Original File Preview — ${inspectedFile.name}` : 'Original Preview'}
        maxWidth="max-w-3xl"
      >
        {inspectedFile &&
          (inspectedFile.ext === 'pdf' ? (
            <iframe
              src={inspectedFile.url}
              title={inspectedFile.name}
              className="h-[62vh] w-full rounded-xl border border-slate-200 bg-white"
            />
          ) : (
            <div className="flex justify-center rounded-xl bg-slate-100 p-3">
              <img
                src={inspectedFile.url}
                alt={inspectedFile.name}
                className="max-h-[62vh] w-auto rounded-lg border border-slate-200 bg-white object-contain"
              />
            </div>
          ))}
      </Modal>
    </div>
  );
};
