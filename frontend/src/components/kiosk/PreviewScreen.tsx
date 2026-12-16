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
  applyOcrDecision,
  fetchEdgePreviewBlobUrl,
  fetchFinalPreviewPdfBlobUrl,
  fetchJobAiState,
  fetchProtectedImageBlobUrl,
  processJobAiCorrection,
  resetJobAiCorrection,
  rotateJobPage,
  runJobOcr,
  updateJobPages,
} from '../../api';
import type { AiCorrectionState, EnhancementMode, PrintJob } from '../../types';
import { Button, Card, Modal, StatusBadge, ToastBanner } from '../ui/Primitives';
import { AiCorrectionPanel } from './AiCorrectionPanel';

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
  const [edgeUrls, setEdgeUrls] = useState<Record<number, string>>({});
  const [previewRevision, setPreviewRevision] = useState(0);
  const [finalPdfUrl, setFinalPdfUrl] = useState<string | null>(null);
  const [confirmRemovePageId, setConfirmRemovePageId] = useState<number | null>(null);

  const [aiEnabled, setAiEnabled] = useState(true);
  const [autoDetectEdges, setAutoDetectEdges] = useState(true);
  const [autoCrop, setAutoCrop] = useState(true);
  const [autoStraighten, setAutoStraighten] = useState(true);
  const [enhancementMode, setEnhancementMode] = useState<EnhancementMode>('auto_enhance');
  const [showEdgeOverlay, setShowEdgeOverlay] = useState(false);
  const [showCompareSideBySide, setShowCompareSideBySide] = useState(false);
  const [aiState, setAiState] = useState<AiCorrectionState | null>(null);
  const [tesseractAvailable, setTesseractAvailable] = useState(false);
  const [aiBusy, setAiBusy] = useState(false);
  const [ocrBusy, setOcrBusy] = useState(false);
  const [aiError, setAiError] = useState<string | null>(null);

  const activePage = orderedPages[Math.min(activeIndex, Math.max(0, orderedPages.length - 1))];
  const version: 'adjusted' | 'original' = job.use_adjusted_version ? 'adjusted' : 'original';

  useEffect(() => {
    let cancelled = false;
    const created: string[] = [];

    async function loadImages() {
      const nextMap: Record<string, string> = {};
      const versionsToLoad: Array<'adjusted' | 'original'> = showCompareSideBySide
        ? ['original', 'adjusted']
        : [version];

      // Prioritize active page first, then fetch remaining pages concurrently in small batches
      const activeId = orderedPages[Math.min(activeIndex, Math.max(0, orderedPages.length - 1))]?.id;
      const prioritized = [
        ...orderedPages.filter((p) => p.id === activeId),
        ...orderedPages.filter((p) => p.id !== activeId),
      ];
      const tasks: Array<{ pageId: number; v: 'adjusted' | 'original' }> = [];
      for (const page of prioritized) {
        for (const v of versionsToLoad) {
          tasks.push({ pageId: page.id, v });
        }
      }

      const BATCH_SIZE = 4;
      for (let i = 0; i < tasks.length; i += BATCH_SIZE) {
        if (cancelled) return;
        const batch = tasks.slice(i, i + BATCH_SIZE);
        await Promise.all(
          batch.map(async ({ pageId, v }) => {
            try {
              const url = await fetchProtectedImageBlobUrl(sessionId, job.id, pageId, v);
              if (cancelled) {
                URL.revokeObjectURL(url);
                return;
              }
              created.push(url);
              nextMap[`${pageId}_${v}`] = url;
            } catch {
              // ignore transient failure
            }
          }),
        );
        if (!cancelled && i === 0) {
          setPreviewUrls((prev) => ({ ...prev, ...nextMap }));
        }
      }

      if (!cancelled) {
        setPreviewUrls((prev) => {
          const nextValues = new Set(Object.values(nextMap));
          Object.values(prev).forEach((u) => {
            if (!nextValues.has(u)) URL.revokeObjectURL(u);
          });
          return { ...nextMap };
        });
      }
    }

    void loadImages();
    return () => {
      cancelled = true;
      created.forEach((u) => URL.revokeObjectURL(u));
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, job.id, version, job.pages.length, previewRevision, showCompareSideBySide]);

  useEffect(() => {
    let cancelled = false;
    async function bootstrapAi() {
      try {
        const env = await fetchJobAiState(sessionId, job.id);
        if (cancelled) return;
        setTesseractAvailable(Boolean(env.engine?.tesseract_available));
        if (env.state) {
          setAiState(env.state);
          setAiEnabled(env.state.enabled);
          if (env.state.options) {
            setAutoDetectEdges(env.state.options.auto_detect_edges);
            setAutoCrop(env.state.options.auto_crop);
            setAutoStraighten(env.state.options.auto_straighten);
            setEnhancementMode(env.state.options.enhancement_mode);
          }
        } else if (env.is_raster_source) {
          // Automatically run initial edge detection, crop, straighten & enhancement for scanned/camera images
          setAiBusy(true);
          const res = await processJobAiCorrection(sessionId, job.id, {
            enabled: true,
            auto_detect_edges: true,
            auto_crop: true,
            auto_straighten: true,
            enhancement_mode: 'auto_enhance',
            run_ocr: false,
          });
          if (cancelled) return;
          onJobUpdated(res.job);
          setAiState(res.state);
          setPreviewRevision((r) => r + 1);
        }
      } catch {
        // Never block preview if AI status probe fails
      } finally {
        if (!cancelled) setAiBusy(false);
      }
    }
    void bootstrapAi();
    return () => {
      cancelled = true;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, job.id]);

  useEffect(() => {
    if (!showEdgeOverlay || !activePage) return;
    let cancelled = false;
    let createdUrl: string | null = null;
    fetchEdgePreviewBlobUrl(sessionId, job.id, activePage.id)
      .then((url) => {
        if (cancelled) {
          URL.revokeObjectURL(url);
          return;
        }
        createdUrl = url;
        setEdgeUrls((prev) => ({ ...prev, [activePage.id]: url }));
      })
      .catch(() => null);
    return () => {
      cancelled = true;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [showEdgeOverlay, activePage, sessionId, job.id, previewRevision]);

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
      const updated = await rotateJobPage(sessionId, job.id, activePage.id, 90);
      onJobUpdated(updated);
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

  const handleApplyAiCorrections = async () => {
    setAiBusy(true);
    setAiError(null);
    try {
      const res = await processJobAiCorrection(sessionId, job.id, {
        enabled: aiEnabled,
        auto_detect_edges: autoDetectEdges,
        auto_crop: autoCrop,
        auto_straighten: autoStraighten,
        enhancement_mode: enhancementMode,
        run_ocr: false,
      });
      onJobUpdated(res.job);
      setAiState(res.state);
      if (res.state.error_message) setAiError(res.state.error_message);
      setPreviewRevision((r) => r + 1);
    } catch (err) {
      setAiError(err instanceof Error ? err.message : 'AI correction failed.');
    } finally {
      setAiBusy(false);
    }
  };

  const handleToggleAiEnabled = async (nextEnabled: boolean) => {
    setAiEnabled(nextEnabled);
    if (!nextEnabled) {
      setAiBusy(true);
      try {
        const res = await resetJobAiCorrection(sessionId, job.id);
        onJobUpdated(res.job);
        setAiState(res.state);
        setShowEdgeOverlay(false);
        setPreviewRevision((r) => r + 1);
      } finally {
        setAiBusy(false);
      }
    }
  };

  const handleResetAiOriginal = async () => {
    setAiBusy(true);
    setAiError(null);
    try {
      const res = await resetJobAiCorrection(sessionId, job.id);
      onJobUpdated(res.job);
      setAiState(res.state);
      setEnhancementMode('original');
      setShowEdgeOverlay(false);
      setPreviewRevision((r) => r + 1);
    } catch (err) {
      setAiError(err instanceof Error ? err.message : 'Reset failed.');
    } finally {
      setAiBusy(false);
    }
  };

  const handleRunOcr = async () => {
    if (!activePage) return;
    setOcrBusy(true);
    setAiError(null);
    try {
      const res = await runJobOcr(sessionId, job.id, activePage.id);
      onJobUpdated(res.job);
      setAiState(res.state);
      if (res.state.error_message) setAiError(res.state.error_message);
    } catch (err) {
      setAiError(err instanceof Error ? err.message : 'OCR extraction failed.');
    } finally {
      setOcrBusy(false);
    }
  };

  const handleOcrDecision = async (
    suggestionId: string,
    action: 'accept' | 'reject' | 'reset',
    replacement?: string,
  ) => {
    if (!activePage) return;
    try {
      const res = await applyOcrDecision(sessionId, job.id, activePage.id, {
        [suggestionId]: { action, replacement },
      });
      if (res.state) setAiState(res.state);
    } catch (err) {
      setAiError(err instanceof Error ? err.message : 'Failed to update suggestion.');
    }
  };

  const activeAiPage =
    aiState?.pages?.find((p) => p.page_id === activePage?.id || p.page_number === activePage?.page_number) || null;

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

        {/* Original vs Alignment-Adjusted Toggle */}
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
            Original
          </button>
          <button
            type="button"
            disabled={busy}
            onClick={() =>
              void syncPages(
                orderedPages.filter((p) => p.is_selected).map((p) => p.id),
                { useAdjusted: true },
              )
            }
            className={`flex-1 rounded-lg px-3.5 py-2 text-xs font-bold transition sm:flex-none ${
              job.use_adjusted_version
                ? 'bg-blue-600 text-white shadow-2xs'
                : 'text-slate-600 hover:text-slate-900'
            }`}
          >
            Aligned Preview
          </button>
        </div>
      </Card>

      {job.has_alignment_changes && job.use_adjusted_version && (
        <ToastBanner
          type="warning"
          message="Geometry/orientation was adjusted for cleaner alignment. Text, names, ID numbers, QR codes, and signatures are preserved unchanged. Switch to Original anytime."
        />
      )}

      <AiCorrectionPanel
        aiEnabled={aiEnabled}
        onToggleAiEnabled={(v) => void handleToggleAiEnabled(v)}
        autoDetectEdges={autoDetectEdges}
        onChangeAutoDetectEdges={setAutoDetectEdges}
        autoCrop={autoCrop}
        onChangeAutoCrop={setAutoCrop}
        autoStraighten={autoStraighten}
        onChangeAutoStraighten={setAutoStraighten}
        enhancementMode={enhancementMode}
        onChangeEnhancementMode={setEnhancementMode}
        showEdgeOverlay={showEdgeOverlay}
        onToggleEdgeOverlay={() => setShowEdgeOverlay((v) => !v)}
        showCompareSideBySide={showCompareSideBySide}
        onToggleCompareSideBySide={() => setShowCompareSideBySide((v) => !v)}
        aiState={aiState}
        activePageResult={activeAiPage}
        tesseractAvailable={tesseractAvailable}
        busy={aiBusy || busy}
        ocrBusy={ocrBusy}
        errorMsg={aiError}
        onApplyCorrections={() => void handleApplyAiCorrections()}
        onRunOcr={() => void handleRunOcr()}
        onOcrDecision={(sid, act, repl) => void handleOcrDecision(sid, act, repl)}
        onResetOriginal={() => void handleResetAiOriginal()}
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
            {activePage && showCompareSideBySide ? (
              <div className="grid w-full grid-cols-1 gap-3 sm:grid-cols-2">
                <div className="flex flex-col items-center gap-1.5">
                  <span className="text-[11px] font-bold uppercase text-slate-500">Original</span>
                  {previewUrls[`${activePage.id}_original`] ? (
                    <img
                      src={previewUrls[`${activePage.id}_original`]}
                      alt={`Original Page ${activePage.page_number}`}
                      className="max-h-[440px] rounded-lg border border-slate-300 bg-white shadow-sm"
                    />
                  ) : (
                    <p className="text-xs text-slate-500">Loading original...</p>
                  )}
                </div>
                <div className="flex flex-col items-center gap-1.5">
                  <span className="text-[11px] font-bold uppercase text-blue-600">AI Corrected</span>
                  {previewUrls[`${activePage.id}_adjusted`] ? (
                    <img
                      src={previewUrls[`${activePage.id}_adjusted`]}
                      alt={`Corrected Page ${activePage.page_number}`}
                      className="max-h-[440px] rounded-lg border border-blue-300 bg-white shadow-sm"
                    />
                  ) : (
                    <p className="text-xs text-slate-500">Loading corrected...</p>
                  )}
                </div>
              </div>
            ) : activePage && showEdgeOverlay && edgeUrls[activePage.id] ? (
              <img
                src={edgeUrls[activePage.id]}
                alt={`Detected Edges Page ${activePage.page_number}`}
                className="max-h-[480px] rounded-lg border border-emerald-400 bg-white shadow-md transition-transform"
                style={{
                  transform: `scale(${zoom}) rotate(${activePage.user_rotation_deg}deg)`,
                  transformOrigin: 'center center',
                }}
              />
            ) : activePage && previewUrls[`${activePage.id}_${version}`] ? (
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
