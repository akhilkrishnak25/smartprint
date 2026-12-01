import React, { useEffect, useState } from 'react';
import {
  ArrowLeft,
  CheckSquare,
  FileText,
  Folder,
  HardDrive,
  Lock,
  RefreshCw,
  Square,
  Usb,
} from 'lucide-react';
import {
  ApiError,
  browseUsbDirectory,
  ejectUsbDrive,
  importUsbFiles,
  listUsbDrives,
} from '../../api';
import type { KioskConfig, PrintJob, UsbDrive, UsbFileEntry } from '../../types';
import { Button, Card, EmptyState, Modal, ToastBanner } from '../ui/Primitives';

interface UsbBrowserScreenProps {
  config: KioskConfig;
  sessionId: string;
  onBack: () => void;
  onProcessingStarted: () => void;
  onJobReady: (job: PrintJob) => void;
}

export const UsbBrowserScreen: React.FC<UsbBrowserScreenProps> = ({
  config,
  sessionId,
  onBack,
  onProcessingStarted,
  onJobReady,
}) => {
  const [drives, setDrives] = useState<UsbDrive[]>([]);
  const [selectedDrive, setSelectedDrive] = useState<UsbDrive | null>(null);
  const [currentPath, setCurrentPath] = useState('');
  const [entries, setEntries] = useState<UsbFileEntry[]>([]);
  const [selectedPaths, setSelectedPaths] = useState<string[]>([]);
  const [loading, setLoading] = useState(true);
  const [importing, setImporting] = useState(false);
  const [notice, setNotice] = useState<{ type: 'info' | 'error' | 'success'; msg: string } | null>(null);

  const [pwPromptFile, setPwPromptFile] = useState<string | null>(null);
  const [pwInput, setPwInput] = useState('');
  const [pwMap, setPwMap] = useState<Record<string, string>>({});

  const refreshDrives = async () => {
    setLoading(true);
    setNotice(null);
    try {
      const list = await listUsbDrives(sessionId);
      setDrives(list);
      if (list.length > 0) {
        const target = selectedDrive && list.some((d) => d.drive_id === selectedDrive.drive_id)
          ? selectedDrive
          : list[0];
        setSelectedDrive(target);
        const browse = await browseUsbDirectory(sessionId, target.drive_id, '');
        setCurrentPath(browse.current_path);
        setEntries(browse.entries);
      } else {
        setSelectedDrive(null);
        setEntries([]);
      }
    } catch (err) {
      setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Unable to scan USB drives.' });
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void refreshDrives();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId]);

  const openFolder = async (driveId: string, relPath: string) => {
    setLoading(true);
    setNotice(null);
    try {
      const browse = await browseUsbDirectory(sessionId, driveId, relPath);
      setCurrentPath(browse.current_path);
      setEntries(browse.entries);
    } catch (err) {
      setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Unable to open folder.' });
    } finally {
      setLoading(false);
    }
  };

  const toggleSelectFile = (relPath: string) => {
    setSelectedPaths((prev) =>
      prev.includes(relPath) ? prev.filter((p) => p !== relPath) : [...prev, relPath],
    );
  };

  const handleImport = async (overridePasswords?: Record<string, string>) => {
    if (!selectedDrive || selectedPaths.length === 0) return;
    setImporting(true);
    setNotice(null);
    onProcessingStarted();
    try {
      const job = await importUsbFiles(
        sessionId,
        selectedDrive.drive_id,
        selectedPaths,
        overridePasswords || pwMap,
      );
      setPwInput('');
      setPwMap({});
      onJobReady(job);
    } catch (err) {
      setImporting(false);
      if (err instanceof ApiError && (err.code === 'PASSWORD_REQUIRED' || err.code === 'INVALID_PASSWORD')) {
        setPwPromptFile(err.filename || selectedPaths[0]);
        setNotice({ type: 'error', msg: err.message });
      } else {
        setNotice({ type: 'error', msg: err instanceof Error ? err.message : 'Unable to import selected USB files.' });
      }
    }
  };

  const handleSafeEject = async () => {
    if (!selectedDrive) return;
    const res = await ejectUsbDrive(sessionId, selectedDrive.drive_id);
    setNotice({ type: res.ejected ? 'success' : 'info', msg: res.message });
    if (res.ejected) {
      setSelectedPaths([]);
      await refreshDrives();
    }
  };

  const formatSize = (bytes: number) => {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  };

  const goUpFolder = () => {
    if (!selectedDrive || !currentPath) return;
    const parts = currentPath.split('/').filter(Boolean);
    parts.pop();
    void openFolder(selectedDrive.drive_id, parts.join('/'));
  };

  return (
    <div className="mx-auto max-w-5xl space-y-5 animate-fade-slide">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Button variant="outline" size="lg" onClick={onBack} disabled={importing}>
          <ArrowLeft className="h-5 w-5" />
          <span>Back to Home</span>
        </Button>

        <div className="text-center">
          <h2 className="text-xl font-extrabold text-slate-900">Select Documents from USB</h2>
          <p className="text-xs text-slate-500">
            Only supported formats ({config.allowed_extensions.map((e) => e.toUpperCase()).join(', ')}) are shown. Your USB files are never modified.
          </p>
        </div>

        <div className="flex items-center gap-2">
          <Button variant="outline" size="md" onClick={() => void refreshDrives()} disabled={loading}>
            <RefreshCw className={`h-4 w-4 ${loading ? 'animate-spin' : ''}`} />
            <span>Scan USB</span>
          </Button>
          {selectedDrive && (
            <Button variant="danger" size="md" onClick={() => void handleSafeEject()}>
              <Usb className="h-4 w-4" />
              <span>Safe Eject</span>
            </Button>
          )}
        </div>
      </div>

      {notice && (
        <ToastBanner
          type={notice.type}
          message={notice.msg}
          onDismiss={() => setNotice(null)}
        />
      )}

      {drives.length === 0 && !loading ? (
        <EmptyState
          icon={<Usb className="h-6 w-6 text-blue-600" />}
          title="No Removable USB Drive Detected"
          subtitle="Please insert your USB flash drive into the kiosk USB port and tap Scan USB. System drives are hidden for security."
          action={
            <Button size="touch" onClick={() => void refreshDrives()}>
              <RefreshCw className="h-5 w-5" />
              <span>Scan for USB Drive</span>
            </Button>
          }
        />
      ) : (
        <>
          {/* Drive Pills */}
          {drives.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {drives.map((d) => (
                <button
                  key={d.drive_id}
                  type="button"
                  onClick={() => {
                    setSelectedDrive(d);
                    void openFolder(d.drive_id, '');
                  }}
                  className={`inline-flex items-center gap-2.5 rounded-xl border px-4 py-2.5 text-sm font-bold transition ${
                    selectedDrive?.drive_id === d.drive_id
                      ? 'border-blue-600 bg-blue-50 text-blue-700'
                      : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                  }`}
                >
                  <HardDrive className="h-4 w-4" />
                  <span>{d.label}</span>
                </button>
              ))}
            </div>
          )}

          {/* Directory Browser Card */}
          <Card padding="none">
            <div className="flex items-center justify-between border-b border-slate-100 px-5 py-3.5">
              <div className="flex items-center gap-2 text-sm font-semibold text-slate-700">
                {currentPath && (
                  <Button variant="ghost" size="sm" onClick={goUpFolder}>
                    <ArrowLeft className="h-4 w-4" /> Up
                  </Button>
                )}
                <span className="font-mono text-xs text-slate-500">
                  /{selectedDrive?.label}{currentPath ? `/${currentPath}` : ''}
                </span>
              </div>
              <span className="text-xs font-bold text-blue-700">
                {selectedPaths.length} file(s) selected
              </span>
            </div>

            {entries.length === 0 ? (
              <div className="p-10 text-center text-sm text-slate-500">
                No supported documents found in this folder.
              </div>
            ) : (
              <div className="divide-y divide-slate-100">
                {entries.map((entry) => {
                  const isSelected = selectedPaths.includes(entry.relative_path);
                  if (entry.is_dir && selectedDrive) {
                    return (
                      <button
                        key={entry.relative_path}
                        type="button"
                        onClick={() => void openFolder(selectedDrive.drive_id, entry.relative_path)}
                        className="flex w-full items-center justify-between px-5 py-4 text-left hover:bg-slate-50 transition"
                      >
                        <div className="flex items-center gap-3.5">
                          <div className="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-50 text-amber-600">
                            <Folder className="h-5 w-5" />
                          </div>
                          <div>
                            <p className="font-bold text-slate-900">{entry.name}</p>
                            <p className="text-xs text-slate-500">Folder</p>
                          </div>
                        </div>
                        <span className="text-xs font-semibold text-blue-600">Open →</span>
                      </button>
                    );
                  }
                  return (
                    <button
                      key={entry.relative_path}
                      type="button"
                      onClick={() => toggleSelectFile(entry.relative_path)}
                      className={`flex w-full items-center justify-between px-5 py-4 text-left transition ${
                        isSelected ? 'bg-blue-50/70' : 'hover:bg-slate-50'
                      }`}
                    >
                      <div className="flex items-center gap-3.5 min-w-0">
                        <span className="text-blue-600">
                          {isSelected ? <CheckSquare className="h-6 w-6" /> : <Square className="h-6 w-6 text-slate-300" />}
                        </span>
                        <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-blue-50 text-blue-600">
                          <FileText className="h-5 w-5" />
                        </div>
                        <div className="min-w-0">
                          <p className="truncate font-bold text-slate-900">{entry.name}</p>
                          <p className="text-xs text-slate-500">
                            {entry.extension.toUpperCase()} • {formatSize(entry.size_bytes)}
                          </p>
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>
            )}
          </Card>

          {/* Touch Sticky Footer Action */}
          <div className="flex items-center justify-between rounded-2xl border border-slate-200 bg-white px-5 py-4 shadow-sm">
            <span className="text-sm font-semibold text-slate-700">
              {selectedPaths.length === 0
                ? 'Tap one or more documents above to select'
                : `${selectedPaths.length} document(s) ready`}
            </span>
            <Button
              variant="primary"
              size="touch"
              disabled={selectedPaths.length === 0 || importing}
              onClick={() => void handleImport()}
            >
              {importing ? 'Processing Documents...' : 'Continue to Preview →'}
            </Button>
          </div>
        </>
      )}

      {/* Password Modal */}
      <Modal
        open={Boolean(pwPromptFile)}
        onClose={() => {
          setPwPromptFile(null);
          setPwInput('');
        }}
        title="PDF Password Required"
      >
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (!pwPromptFile || !pwInput) return;
            const nextMap = { ...pwMap, [pwPromptFile]: pwInput };
            setPwMap(nextMap);
            setPwPromptFile(null);
            setPwInput('');
            void handleImport(nextMap);
          }}
          className="space-y-4"
        >
          <div className="flex items-center gap-2 text-sm text-slate-600">
            <Lock className="h-4 w-4 text-blue-600" />
            <span>Enter password for {pwPromptFile}. Never stored.</span>
          </div>
          <input
            type="password"
            autoFocus
            value={pwInput}
            onChange={(e) => setPwInput(e.target.value)}
            className="w-full rounded-xl border border-slate-300 px-4 py-3 text-base focus:border-blue-600 focus:outline-none"
            placeholder="PDF password"
          />
          <div className="flex justify-end gap-2">
            <Button type="button" variant="outline" onClick={() => setPwPromptFile(null)}>
              Cancel
            </Button>
            <Button type="submit">Unlock & Import</Button>
          </div>
        </form>
      </Modal>
    </div>
  );
};
