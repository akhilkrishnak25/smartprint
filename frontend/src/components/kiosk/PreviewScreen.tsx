import React, { useEffect, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  CheckSquare,
  Eye,
  RotateCw,
  Square,
  Trash2,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import {
  fetchCvJobState,
  fetchFinalPreviewPdfBlobUrl,
  fetchProtectedImageBlobUrl,
  rotateCvPage,
  rotateJobPage,
  updateJobPages,
} from '../../api';
import type { CvJobState, PrintJob } from '../../types';
import { Button, Card, Modal, StatusBadge, ToastBanner } from '../ui/Primitives';
import { CvDocumentStudio } from './CvDocumentStudio';

interface PreviewScreenProps {
  sessionId: string;
  job: PrintJob;
  onJobUpdated: (job: PrintJob) => void;
  onBack: () => void;
  onContinue: () => void;
}

export const PreviewScreen: React.FC<PreviewScreenProps> = ({
  sessionId,
  job,
  onJobUpdated,
  onBack,
  onContinue,
}) => {
  const orderedPages = [...job.pages].sort((a, b) => a.display_order - b.display_order);
  const [activeIndex, setActiveIndex] = useState(0);
  const [zoom, setZoom] = useState(1);
  const [busy, setBusy] = useState(false);
  const [previewUrls, setPreviewUrls] = useState<Record<string, string>>({});
  const previewUrlsRef = React.useRef<Record<string, string>>({});
  const [finalPdfUrl, setFinalPdfUrl] = useState<string | null>(null);
  const [confirmRemovePageId, setConfirmRemovePageId] = useState<number | null>(null);
  const [cvState, setCvState] = useState<CvJobState | null>(null);
  const [cvLoading, setCvLoading] = useState(false);
  const [cvRevision, setCvRevision] = useState(0);

  const activePage = orderedPages[Math.min(activeIndex, Math.max(0, orderedPages.length - 1))];
  const version: 'adjusted' | 'original' = job.use_adjusted_version ? 'adjusted' : 'original';

  useEffect(() => {
    let cancelled = false;
    setCvLoading(true);
    fetchCvJobState(sessionId, job.id)
      .then((res) => {
        if (cancelled) return;
        onJobUpdated(res.job);
        setCvState(res.state);
        setCvRevision((r) => r + 1);
      })
      .catch(() => null)
      .finally(() => {
        if (!cancelled) setCvLoading(false);
      });
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, job.id]);

  // Revoke all remaining blob URLs ONLY on unmount or job change
  useEffect(() => {
    return () => {
      Object.values(previewUrlsRef.current).forEach((u) => URL.revokeObjectURL(u));
      previewUrlsRef.current = {};
      setPreviewUrls({});
    };
  }, [sessionId, job.id]);

  // Helper to safely set a key and revoke ONLY its replaced previous URL
  const commitPreviewMap = (updates: Record<string, string>) => {
    const next = { ...previewUrlsRef.current };
    for (const [k, url] of Object.entries(updates)) {
      const old = next[k];
      if (old && old !== url) {
        URL.revokeObjectURL(old);
      }
      next[k] = url;
    }
    previewUrlsRef.current = next;
    setPreviewUrls(next);
  };

  // Load page previews immediately; never revoke cached 'original' URLs when switching to 'adjusted'
  useEffect(() => {
    const controller = new AbortController();
    let cancelled = false;

    async function loadImages() {
      const activeId = orderedPages[Math.min(activeIndex, Math.max(0, orderedPages.length - 1))]?.id;
      const prioritized = [
        ...orderedPages.filter((p) => p.id === activeId),
        ...orderedPages.filter((p) => p.id !== activeId),
      ];
      // Skip pages already cached for 'original' (original never mutates)
      const tasks: Array<{ pageId: number; v: 'adjusted' | 'original' }> = [];
      for (const page of prioritized) {
        if (version === 'original' && previewUrlsRef.current[`${page.id}_original`]) continue;
        tasks.push({ pageId: page.id, v: version });
      }
      if (tasks.length === 0) return;

      const BATCH_SIZE = 4;
      for (let i = 0; i < tasks.length; i += BATCH_SIZE) {
        if (cancelled) return;
        const batch = tasks.slice(i, i + BATCH_SIZE);
        const batchMap: Record<string, string> = {};
        await Promise.all(
          batch.map(async ({ pageId, v }) => {
            try {
              const url = await fetchProtectedImageBlobUrl(sessionId, job.id, pageId, v, controller.signal);
              if (cancelled) {
                URL.revokeObjectURL(url);
                return;
              }
              batchMap[`${pageId}_${v}`] = url;
            } catch {
              // ignore aborted/transient failure
            }
          }),
        );
        if (!cancelled && Object.keys(batchMap).length > 0) {
          commitPreviewMap(batchMap);
        }
      }
    }

    void loadImages();
    return () => {
      cancelled = true;
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, job.id, version, job.pages.length]);

  // When AI studio edits the active page, refresh ONLY that page's adjusted preview URL
  useEffect(() => {
    if (cvRevision === 0 || version !== 'adjusted' || !activePage?.id) return;
    const pageId = activePage.id;
    const controller = new AbortController();
    let cancelled = false;

    fetchProtectedImageBlobUrl(sessionId, job.id, pageId, 'adjusted', controller.signal)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        commitPreviewMap({ [`${pageId}_adjusted`]: url });
      })
      .catch(() => null);

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [sessionId, job.id, activePage?.id, cvRevision, version]);

  const syncPages = async (
    selectedIds: number[],
    opts?: { useAdjusted?: boolean; blankConfirmed?: boolean },
  ) => {
    setBusy(true);
    try {
      const updated = await updateJobPages(sessionId, job.id, {
        selected_page_ids: selectedIds,
        use_adjusted_version: opts?.useAdjusted,
        blank_pages_confirmed: opts?.blankConfirmed,
      });
      onJobUpdated(updated);
    } finally {
      setBusy(false);
    }
  };

  const togglePageSelected = (pageId: number, requireConfirmOnRemove: boolean = false) => {
    const target = orderedPages.find((p) => p.id === pageId);
    if (target?.is_selected && requireConfirmOnRemove) {
      setConfirmRemovePageId(pageId);
      return;
    }
    const current = new Set(orderedPages.filter((p) => p.is_selected).map((p) => p.id));
    if (current.has(pageId)) current.delete(pageId);
    else current.add(pageId);
    void syncPages(Array.from(current));
  };

  const confirmRemoveSelected = () => {
    if (confirmRemovePageId === null) return;
    const current = new Set(orderedPages.filter((p) => p.is_selected).map((p) => p.id));
    current.delete(confirmRemovePageId);
    setConfirmRemovePageId(null);
    void syncPages(Array.from(current));
  };

  const selectAll = () => void syncPages(orderedPages.map((p) => p.id));
  const deselectAll = () => void syncPages([]);

  const excludeBlankPages = () => {
    const nonBlankIds = orderedPages
      .filter((p) => !p.is_blank_detected && p.is_selected)
      .map((p) => p.id);
    void syncPages(nonBlankIds, { blankConfirmed: true });
  };

  const keepBlankPages = () => {
    const selectedIds = orderedPages.filter((p) => p.is_selected).map((p) => p.id);
    void syncPages(selectedIds, { blankConfirmed: true });
  };

  const handleRotateActive = async () => {
    if (!activePage) return;
    setBusy(true);
    try {
      if (activeCvPage && activeCvPage.source_type !== 'digital_pdf') {
        const res = await rotateCvPage(sessionId, job.id, activePage.id, 90);
        onJobUpdated(res.job);
        setCvState(res.state);
        setCvRevision((r) => r + 1);
      } else {
        const updated = await rotateJobPage(sessionId, job.id, activePage.id, 90);
        onJobUpdated(updated);
      }
    } finally {
      setBusy(false);
    }
  };

  const openFinalPdfInspect = async () => {
    setBusy(true);
    try {
      const url = await fetchFinalPreviewPdfBlobUrl(sessionId, job.id);
      setFinalPdfUrl(url);
    } finally {
      setBusy(false);
    }
  };

  const activeCvPage =
    cvState?.pages?.find((p) => p.page_id === activePage?.id || p.page_number === activePage?.page_number) || null;
  const blankPages = orderedPages.filter((p) => p.is_blank_detected);
  const selectedCount = orderedPages.filter((p) => p.is_selected).length;

  return (
    <div className="mx-auto max-w-6xl space-y-4 pb-24 sm:pb-6 animate-fade-slide">
      {/* Header Bar */}
      <Card padding="sm" className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3 min-w-0">
          <Button variant="outline" size="sm" onClick={onBack}>
            <ArrowLeft className="h-4 w-4" />
            <span>Back</span>
          </Button>
          <div className="min-w-0">
            <h2 className="truncate text-base font-extrabold text-slate-900 sm:text-lg">
              {job.original_filename}
            </h2>
            <p className="text-xs text-slate-500 tabular-nums">
              {job.total_pages} page(s) • <strong>{selectedCount}</strong> selected
            </p>
          </div>
        </div>

        {/* Original vs Processed Toggle */}
        <div className="flex w-full rounded-xl bg-slate-100 p-1 sm:w-auto">
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void syncPages(
                orderedPages.filter((p) => p.is_selected).map((p) => p.id),
                { useAdjusted: false },
              )
            }
            className={`flex-1 rounded-lg px-3.5 py-2 text-xs font-bold transition sm:flex-none ${
              !job.use_adjusted_version
                ? 'bg-white text-slate-900 shadow-2xs'
                : 'text-slate-600 hover:text-slate-900'
            }`}
          >
            Original (Default)
          </button>
          <button
            type="button"
            disabled={busy || !job.has_alignment_changes}
            onClick={() =>
              void syncPages(
                orderedPages.filter((p) => p.is_selected).map((p) => p.id),
                { useAdjusted: true },
              )
            }
            className={`flex-1 rounded-lg px-3.5 py-2 text-xs font-bold transition sm:flex-none ${
              job.use_adjusted_version && job.has_alignment_changes
                ? 'bg-blue-600 text-white shadow-2xs'
                : 'text-slate-500 hover:text-slate-900 disabled:opacity-45 disabled:cursor-not-allowed'
            }`}
          >
            AI Processed
          </button>
        </div>
      </Card>

      {job.has_alignment_changes && job.use_adjusted_version && (
        <ToastBanner
          type="info"
          message="Using your approved AI-processed document for printing. Click 'Original (Default)' or 'Use Original' anytime to revert."
        />
      )}

      <CvDocumentStudio
        sessionId={sessionId}
        job={job}
        activePage={activePage}
        activeOriginalUrl={activePage ? previewUrls[`${activePage.id}_original`] : undefined}
        cvState={cvState}
        activeCvPage={activeCvPage}
        cvRevision={cvRevision}
        loading={cvLoading}
        onUpdated={(nextJob, nextCv) => {
          onJobUpdated(nextJob);
          setCvState(nextCv);
          setCvRevision((r) => r + 1);
        }}
        onContinueToPrint={onContinue}
      />

      {blankPages.length > 0 && !job.blank_pages_confirmed && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-blue-200 bg-blue-50/90 p-4 text-sm text-blue-950">
          <p className="font-medium">
            Detected {blankPages.length} potentially blank page(s) (Page{' '}
            {blankPages.map((p) => p.page_number).join(', ')}). Confirm if you want to remove them from printing:
          </p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" onClick={excludeBlankPages}>
              Remove Blank Pages
            </Button>
            <Button size="sm" variant="outline" onClick={keepBlankPages}>
              Keep All Pages
            </Button>
          </div>
        </div>
      )}

      {/* Responsive Split: Main Viewer + Thumbnail Grid */}
      <div className="grid grid-cols-1 gap-4 lg:grid-cols-12">
        {/* Main Preview Viewer (Top on mobile, Right on desktop) */}
        <Card padding="sm" className="flex flex-col lg:order-2 lg:col-span-8">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-3">
            <div className="flex items-center gap-1.5">
              <Button
                variant="outline"
                size="sm"
                disabled={activeIndex <= 0}
                onClick={() => setActiveIndex((i) => Math.max(0, i - 1))}
              >
                <ArrowLeft className="h-4 w-4" />
              </Button>
              <span className="px-2 text-xs font-bold tabular-nums text-slate-700 sm:text-sm">
                Page {activeIndex + 1} / {orderedPages.length}
              </span>
              <Button
                variant="outline"
                size="sm"
                disabled={activeIndex >= orderedPages.length - 1}
                onClick={() => setActiveIndex((i) => Math.min(orderedPages.length - 1, i + 1))}
              >
                <ArrowRight className="h-4 w-4" />
              </Button>
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
              <Button
                variant="outline"
                size="sm"
                onClick={() => setZoom((z) => Math.max(0.5, Number((z - 0.25).toFixed(2))))}
                title="Zoom out"
              >
                <ZoomOut className="h-4 w-4" />
              </Button>
              <span className="min-w-10 text-center text-xs font-bold tabular-nums text-slate-700">
                {Math.round(zoom * 100)}%
              </span>
              <Button
                variant="outline"
                size="sm"
                onClick={() => setZoom((z) => Math.min(2.25, Number((z + 0.25).toFixed(2))))}
                title="Zoom in"
              >
                <ZoomIn className="h-4 w-4" />
              </Button>
              <Button variant="outline" size="sm" disabled={busy || !activePage} onClick={() => void handleRotateActive()}>
                <RotateCw className="h-4 w-4" />
                <span className="hidden sm:inline">Rotate</span>
              </Button>
              {activePage && (
                <Button
                  variant={activePage.is_selected ? 'danger' : 'success'}
                  size="sm"
                  onClick={() => togglePageSelected(activePage.id, true)}
                >
                  <Trash2 className="h-4 w-4" />
                  <span>{activePage.is_selected ? 'Exclude' : 'Include'}</span>
                </Button>
              )}
            </div>
          </div>

          <div className="flex min-h-[340px] flex-1 items-center justify-center overflow-auto rounded-xl bg-slate-100/90 p-4 sm:min-h-[440px]">
            {activePage && previewUrls[`${activePage.id}_${version}`] ? (
              <img
                src={previewUrls[`${activePage.id}_${version}`]}
                alt={`Page ${activePage.page_number}`}
                className="max-h-[480px] rounded-lg border border-slate-300 bg-white shadow-md transition-transform"
                style={{
                  transform: `scale(${zoom}) rotate(${activePage.user_rotation_deg}deg)`,
                  transformOrigin: 'center center',
                }}
              />
            ) : (
              <p className="text-sm text-slate-500">Rendering page preview...</p>
            )}
          </div>

          {activePage?.margin_warning && (
            <p className="mt-2 text-xs font-medium text-amber-700">{activePage.margin_warning}</p>
          )}
        </Card>

        {/* Page Thumbnails Grid / Sidebar */}
        <Card padding="sm" className="lg:order-1 lg:col-span-4">
          <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
            <span className="text-xs font-bold uppercase tracking-wider text-slate-500">
              Page Selection ({selectedCount}/{orderedPages.length})
            </span>
            <div className="flex gap-1.5">
              <Button variant="outline" size="sm" onClick={selectAll}>
                Select All
              </Button>
              <Button variant="outline" size="sm" onClick={deselectAll}>
                None
              </Button>
            </div>
          </div>

          <div className="grid max-h-[460px] grid-cols-2 gap-2.5 overflow-y-auto pr-1 sm:grid-cols-3 lg:grid-cols-1">
            {orderedPages.map((page, idx) => {
              const thumbUrl = previewUrls[`${page.id}_${version}`];
              const isActive = idx === activeIndex;
              return (
                <div
                  key={page.id}
                  onClick={() => setActiveIndex(idx)}
                  className={`flex cursor-pointer flex-col gap-2 rounded-xl border p-2.5 transition lg:flex-row lg:items-center ${
                    isActive
                      ? 'border-blue-600 bg-blue-50/70'
                      : 'border-slate-200 bg-white hover:border-slate-300'
                  } ${!page.is_selected ? 'opacity-50' : ''}`}
                >
                  <div className="flex items-center justify-between lg:justify-start lg:gap-2.5">
                    <button
                      type="button"
                      onClick={(e) => {
                        e.stopPropagation();
                        togglePageSelected(page.id, true);
                      }}
                      className="text-blue-600"
                    >
                      {page.is_selected ? <CheckSquare className="h-5 w-5" /> : <Square className="h-5 w-5 text-slate-300" />}
                    </button>
                    <span className="text-xs font-bold text-slate-900 lg:hidden">P.{page.page_number}</span>
                  </div>

                  <div className="h-24 w-full shrink-0 overflow-hidden rounded-lg border border-slate-200 bg-slate-100 lg:h-16 lg:w-12">
                    {thumbUrl && (
                      <img
                        src={thumbUrl}
                        alt={`Page ${page.page_number}`}
                        className="h-full w-full object-contain"
                        style={{ transform: `rotate(${page.user_rotation_deg}deg)` }}
                      />
                    )}
                  </div>

                  <div className="hidden min-w-0 flex-1 lg:block">
                    <div className="flex items-center gap-1.5">
                      <span className="text-sm font-bold text-slate-900">Page {page.page_number}</span>
                      {page.is_blank_detected && <StatusBadge status="pending" label="Blank?" dot={false} />}
                      {page.differs_from_original && <StatusBadge status="usb" label="Aligned" dot={false} />}
                    </div>
                    <p className="truncate text-[11px] text-slate-500">{page.processing_note || 'Ready'}</p>
                  </div>
                </div>
              );
            })}
          </div>
          <p className="mt-2.5 text-[11px] text-slate-500">
            Unchecking a page excludes it from this print job only; your original document is preserved.
          </p>
        </Card>
      </div>

      {/* Desktop Footer Actions */}
      <Card padding="sm" className="hidden items-center justify-between sm:flex">
        <Button variant="outline" disabled={selectedCount === 0 || busy} onClick={() => void openFinalPdfInspect()}>
          <Eye className="h-4 w-4 text-blue-600" />
          <span>Inspect Final Print PDF</span>
        </Button>

        <Button variant="primary" size="lg" disabled={selectedCount === 0 || busy} onClick={onContinue}>
          Continue to Print Settings ({selectedCount} {selectedCount === 1 ? 'Page' : 'Pages'}) →
        </Button>
      </Card>

      {/* Mobile Sticky Bottom CTA */}
      <div className="fixed inset-x-0 bottom-0 z-30 flex items-center gap-2 border-t border-slate-200 bg-white/95 p-3 backdrop-blur-md sm:hidden">
        <Button
          variant="outline"
          size="md"
          disabled={selectedCount === 0 || busy}
          onClick={() => void openFinalPdfInspect()}
        >
          <Eye className="h-4 w-4" />
        </Button>
        <Button
          variant="primary"
          size="touch"
          className="flex-1"
          disabled={selectedCount === 0 || busy}
          onClick={onContinue}
        >
          Print Settings ({selectedCount}p) →
        </Button>
      </div>

      {/* Explicit Page Removal Confirmation Modal */}
      <Modal
        open={confirmRemovePageId !== null}
        onClose={() => setConfirmRemovePageId(null)}
        title="Exclude Page from Print Job?"
      >
        <p className="text-sm text-slate-600">
          This page will not be printed or charged. Your original uploaded document remains unchanged and
          you can re-select the page anytime before payment.
        </p>
        <div className="mt-5 flex justify-end gap-2">
          <Button variant="outline" onClick={() => setConfirmRemovePageId(null)}>
            Keep Page
          </Button>
          <Button variant="danger" onClick={confirmRemoveSelected}>
            Confirm Exclude
          </Button>
        </div>
      </Modal>

      {/* Final PDF Inspection Modal */}
      <Modal
        open={Boolean(finalPdfUrl)}
        onClose={() => {
          if (finalPdfUrl) URL.revokeObjectURL(finalPdfUrl);
          setFinalPdfUrl(null);
        }}
        title="Final Print-Ready PDF Preview"
        maxWidth="max-w-4xl"
      >
        {finalPdfUrl && (
          <iframe src={finalPdfUrl} title="Final Print PDF" className="h-[68vh] w-full rounded-xl border border-slate-200" />
        )}
      </Modal>
    </div>
  );
};
