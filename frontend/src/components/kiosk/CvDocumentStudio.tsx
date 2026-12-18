import React, { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Crop,
  Download,
  Eye,
  FileText,
  Printer,
  RefreshCw,
  RotateCcw,
  RotateCw,
  Sliders,
  Sparkles,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import {
  cropCvPage,
  enhanceCvPage,
  fetchCvFinalPrintPdfBlobUrl,
  fetchCvPageImageBlobUrl,
  fetchDocResStatus,
  resetCvPage,
  rotateCvPage,
  runDocResStage2,
  selectCvPreferredOutput,
} from '../../api';
import type {
  CvEnhancementMode,
  CvJobState,
  CvPageState,
  DocResCapabilities,
  DocResTask,
  PrintJob,
  PrintJobPage,
} from '../../types';
import { Button, Card, StatusBadge, ToastBanner } from '../ui/Primitives';

interface CvDocumentStudioProps {
  sessionId: string;
  job: PrintJob;
  activePage: PrintJobPage | undefined;
  cvState: CvJobState | null;
  activeCvPage: CvPageState | null;
  cvRevision: number;
  loading: boolean;
  onUpdated: (job: PrintJob, state: CvJobState) => void;
  onContinueToPrint: () => void;
}

type StudioTab = 'processing' | 'enhancement' | 'docres' | 'final_preview';

const CORNER_LABELS = ['TL', 'TR', 'BR', 'BL'];

const DOCRES_TASKS: Array<{ id: DocResTask; label: string; desc: string }> = [
  { id: 'deshadowing', label: 'Shadow Removal', desc: 'Lift uneven page shadows' },
  { id: 'dewarping', label: 'Doc Dewarping', desc: 'Curved / folded page model' },
  { id: 'deblurring', label: 'Text Deblurring', desc: 'Motion & defocus clarity' },
  { id: 'appearance', label: 'Appearance Boost', desc: 'Clean balanced restoration' },
  { id: 'binarization', label: 'Binarization', desc: 'High-contrast mono output' },
  { id: 'end2end', label: 'End-to-End', desc: 'Multi-step restoration' },
];

const ENHANCEMENT_MODES: Array<{ id: CvEnhancementMode; label: string; desc: string }> = [
  { id: 'original', label: 'Original Colour', desc: 'Keep natural camera tones' },
  { id: 'color_enhanced', label: 'Colour Enhanced', desc: 'White balance, shadow & contrast boost' },
  { id: 'black_white', label: 'Black & White', desc: 'Crisp monochrome scanned text' },
];

export const CvDocumentStudio: React.FC<CvDocumentStudioProps> = ({
  sessionId,
  job,
  activePage,
  cvState,
  activeCvPage,
  cvRevision,
  loading,
  onUpdated,
  onContinueToPrint,
}) => {
  const [tab, setTab] = useState<StudioTab>('processing');
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Interactive 4-corner normalized state [[x,y] * 4]
  const [draftCorners, setDraftCorners] = useState<number[][]>([
    [0.05, 0.05],
    [0.95, 0.05],
    [0.95, 0.95],
    [0.05, 0.95],
  ]);
  const [draggingIdx, setDraggingIdx] = useState<number | null>(null);
  const [showEdgesOverlay, setShowEdgesOverlay] = useState(false);
  const cornerStageRef = useRef<HTMLDivElement | null>(null);

  // Enhancement controls state
  const [mode, setMode] = useState<CvEnhancementMode>('color_enhanced');
  const [brightness, setBrightness] = useState(0);
  const [contrast, setContrast] = useState(1.0);
  const [denoise, setDenoise] = useState(false);
  const [clahe, setClahe] = useState(true);
  const [sharpen, setSharpen] = useState(true);
  const [normalizeBg, setNormalizeBg] = useState(true);
  const [compareSlider, setCompareSlider] = useState(55);

  // Stage 2 DocRes state
  const [docresCaps, setDocresCaps] = useState<DocResCapabilities | null>(null);
  const [docresTask, setDocresTask] = useState<DocResTask>('appearance');

  // Preview blob URLs for Studio panels
  const [rawUrl, setRawUrl] = useState<string | null>(null);
  const [edgesUrl, setEdgesUrl] = useState<string | null>(null);
  const [croppedUrl, setCroppedUrl] = useState<string | null>(null);
  const [enhancedUrl, setEnhancedUrl] = useState<string | null>(null);
  const [a4Url, setA4Url] = useState<string | null>(null);
  const [opencvUrl, setOpencvUrl] = useState<string | null>(null);
  const [docresUrl, setDocresUrl] = useState<string | null>(null);
  const [finalPdfUrl, setFinalPdfUrl] = useState<string | null>(null);
  const [finalZoom, setFinalZoom] = useState(1.0);

  useEffect(() => {
    fetchDocResStatus().then(setDocresCaps).catch(() => null);
  }, []);

  // Sync draft corners and enhancement controls whenever active page CV state updates
  useEffect(() => {
    if (!activeCvPage) return;
    if (activeCvPage.corners_norm?.length === 4) {
      setDraftCorners(activeCvPage.corners_norm.map((pt) => [pt[0], pt[1]]));
    }
    if (activeCvPage.enhancement) {
      setMode(activeCvPage.enhancement.mode);
      setBrightness(activeCvPage.enhancement.brightness);
      setContrast(activeCvPage.enhancement.contrast);
      setDenoise(activeCvPage.enhancement.denoise);
      setClahe(activeCvPage.enhancement.clahe);
      setSharpen(activeCvPage.enhancement.sharpen);
      setNormalizeBg(activeCvPage.enhancement.normalize_background);
    }
  }, [activeCvPage]);

  const cvReady = Boolean(cvState);
  const activePageId = activePage?.id;

  // Load core Stage 1 images ONLY when page changes or CV processing modifies them (never re-fetch on tab clicks)
  useEffect(() => {
    if (!activePageId || !cvReady) return;
    let cancelled = false;
    const urls: string[] = [];

    async function loadAssets() {
      try {
        const isCropped = Boolean(activeCvPage?.cropped || activeCvPage?.perspective_applied);
        const isEnhModified =
          (activeCvPage?.enhancement?.mode || 'original') !== 'original' ||
          Boolean(activeCvPage?.enhancement?.brightness) ||
          Math.abs((activeCvPage?.enhancement?.contrast ?? 1.0) - 1.0) >= 1e-3 ||
          Boolean(activeCvPage?.enhancement?.denoise);

        const [rUrl, cUrl, enhUrl, fittedA4Url] = await Promise.all([
          fetchCvPageImageBlobUrl(sessionId, job.id, activePageId!, 'raw'),
          isCropped ? fetchCvPageImageBlobUrl(sessionId, job.id, activePageId!, 'cropped') : Promise.resolve(null),
          isEnhModified || activeCvPage?.selected_output === 'docres'
            ? fetchCvPageImageBlobUrl(sessionId, job.id, activePageId!, 'enhanced')
            : Promise.resolve(null),
          activeCvPage?.source_type !== 'digital_pdf'
            ? fetchCvPageImageBlobUrl(sessionId, job.id, activePageId!, 'a4').catch(() => null)
            : Promise.resolve(null),
        ]);
        if (cancelled) {
          [rUrl, cUrl, enhUrl, fittedA4Url].forEach((u) => {
            if (u) URL.revokeObjectURL(u);
          });
          return;
        }
        [rUrl, cUrl, enhUrl, fittedA4Url].forEach((u) => {
          if (u) urls.push(u);
        });
        const resolvedCrop = cUrl || rUrl;
        const resolvedEnh = enhUrl || resolvedCrop;
        setRawUrl(rUrl);
        setCroppedUrl(resolvedCrop);
        setEnhancedUrl(resolvedEnh);
        setA4Url(fittedA4Url || resolvedEnh);
      } catch {
        // Ignore transient asset fetch errors
      }
    }

    void loadAssets();
    return () => {
      cancelled = true;
      urls.forEach((u) => URL.revokeObjectURL(u));
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, job.id, activePageId, cvReady, cvRevision]);

  // Lazy load Canny edge visualization ONLY when toggled on
  useEffect(() => {
    if (!showEdgesOverlay || !activePageId || !cvReady) return;
    let cancelled = false;
    let created: string | null = null;
    fetchCvPageImageBlobUrl(sessionId, job.id, activePageId, 'edges')
      .then((u) => {
        if (cancelled) {
          URL.revokeObjectURL(u);
          return;
        }
        created = u;
        setEdgesUrl(u);
      })
      .catch(() => null);
    return () => {
      cancelled = true;
      if (created) URL.revokeObjectURL(created);
    };
  }, [showEdgesOverlay, sessionId, job.id, activePageId, cvReady, cvRevision]);

  // Lazy load Stage 2 comparison previews ONLY when DocRes tab is active
  useEffect(() => {
    if (tab !== 'docres' || !activePageId || !cvReady) return;
    let cancelled = false;
    const urls: string[] = [];
    Promise.all([
      fetchCvPageImageBlobUrl(sessionId, job.id, activePageId, 'opencv').catch(() => null),
      activeCvPage?.docres
        ? fetchCvPageImageBlobUrl(sessionId, job.id, activePageId, 'docres').catch(() => null)
        : Promise.resolve(null),
    ]).then(([cvUrl, drUrl]) => {
      if (cancelled) {
        if (cvUrl) URL.revokeObjectURL(cvUrl);
        if (drUrl) URL.revokeObjectURL(drUrl);
        return;
      }
      if (cvUrl) urls.push(cvUrl);
      if (drUrl) urls.push(drUrl);
      if (cvUrl) setOpencvUrl(cvUrl);
      setDocresUrl(drUrl);
    });
    return () => {
      cancelled = true;
      urls.forEach((u) => URL.revokeObjectURL(u));
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tab, sessionId, job.id, activePageId, cvReady, cvRevision, Boolean(activeCvPage?.docres)]);

  // Load embedded final print PDF when user opens Final Preview tab
  useEffect(() => {
    if (tab !== 'final_preview') return;
    let cancelled = false;
    let created: string | null = null;
    fetchCvFinalPrintPdfBlobUrl(sessionId, job.id, false)
      .then((u) => {
        if (cancelled) {
          URL.revokeObjectURL(u);
          return;
        }
        created = u;
        setFinalPdfUrl(u);
      })
      .catch(() => null);

    return () => {
      cancelled = true;
      if (created) URL.revokeObjectURL(created);
    };
  }, [tab, sessionId, job.id, cvRevision, job.selected_pages_count]);

  // Pointer dragging for 4-corner adjustment on Page 2
  const updateCornerFromPointer = (clientX: number, clientY: number) => {
    if (draggingIdx === null || !cornerStageRef.current) return;
    const rect = cornerStageRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const nx = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const ny = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
    setDraftCorners((prev) => prev.map((pt, idx) => (idx === draggingIdx ? [nx, ny] : pt)));
  };

  const applyManualCrop = async () => {
    if (!activePage) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await cropCvPage(sessionId, job.id, activePage.id, {
        auto: false,
        corners_norm: draftCorners,
      });
      onUpdated(res.job, res.state);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Manual crop failed. Check that corners form a convex box.');
    } finally {
      setBusy(false);
    }
  };

  const autoRedetectCrop = async () => {
    if (!activePage) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await cropCvPage(sessionId, job.id, activePage.id, { auto: true });
      onUpdated(res.job, res.state);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Auto boundary detection failed.');
    } finally {
      setBusy(false);
    }
  };

  const handleApplyEnhancement = async (overrides?: {
    mode?: CvEnhancementMode;
    brightness?: number;
    contrast?: number;
    denoise?: boolean;
    clahe?: boolean;
    sharpen?: boolean;
    normalize_background?: boolean;
  }) => {
    if (!activePage) return;
    const nextMode = overrides?.mode ?? mode;
    const nextB = overrides?.brightness ?? brightness;
    const nextC = overrides?.contrast ?? contrast;
    const nextD = overrides?.denoise ?? denoise;
    const nextClahe = overrides?.clahe ?? clahe;
    const nextSharpen = overrides?.sharpen ?? sharpen;
    const nextBg = overrides?.normalize_background ?? normalizeBg;

    setMode(nextMode);
    setBrightness(nextB);
    setContrast(nextC);
    setDenoise(nextD);
    setClahe(nextClahe);
    setSharpen(nextSharpen);
    setNormalizeBg(nextBg);

    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await enhanceCvPage(sessionId, job.id, activePage.id, {
        mode: nextMode,
        brightness: nextB,
        contrast: nextC,
        denoise: nextD,
        clahe: nextClahe,
        sharpen: nextSharpen,
        normalize_background: nextBg,
      });
      onUpdated(res.job, res.state);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Enhancement failed.');
    } finally {
      setBusy(false);
    }
  };

  const handleRestoreOriginal = async () => {
    if (!activePage) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await resetCvPage(sessionId, job.id, activePage.id);
      onUpdated(res.job, res.state);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to restore original image.');
    } finally {
      setBusy(false);
    }
  };

  const handleRunDocRes = async () => {
    if (!activePage) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await runDocResStage2(sessionId, job.id, activePage.id, docresTask);
      onUpdated(res.job, res.state);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Stage 2 enhancement failed.');
    } finally {
      setBusy(false);
    }
  };

  const handleSelectPreferred = async (choice: 'original' | 'opencv' | 'docres') => {
    if (!activePage) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await selectCvPreferredOutput(sessionId, job.id, activePage.id, choice);
      onUpdated(res.job, res.state);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to update preferred output.');
    } finally {
      setBusy(false);
    }
  };

  const handleDownloadPdf = async () => {
    setBusy(true);
    setErrorMsg(null);
    try {
      const blobUrl = await fetchCvFinalPrintPdfBlobUrl(sessionId, job.id, true);
      const a = document.createElement('a');
      a.href = blobUrl;
      const stem = (job.original_filename || job.id).replace(/\.[^/.]+$/, '');
      a.download = `${stem}_print_ready.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to download print-ready PDF.');
    } finally {
      setBusy(false);
    }
  };

  const handleDownloadA4Image = async () => {
    if (!activePage) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const blobUrl = await fetchCvPageImageBlobUrl(
        sessionId,
        job.id,
        activePage.id,
        isDigitalPdf ? 'raw' : 'a4',
        { display: false, download: true },
      );
      const a = document.createElement('a');
      a.href = blobUrl;
      const stem = (job.original_filename || job.id).replace(/\.[^/.]+$/, '');
      a.download = `${stem}_p${activePage.page_number}_A4_300dpi.png`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(() => URL.revokeObjectURL(blobUrl), 5000);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to download A4 image.');
    } finally {
      setBusy(false);
    }
  };

  const handleRotateA4Page = async () => {
    if (!activePage) return;
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await rotateCvPage(sessionId, job.id, activePage.id, 90);
      onUpdated(res.job, res.state);
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to rotate document.');
    } finally {
      setBusy(false);
    }
  };

  const isDigitalPdf = activeCvPage?.source_type === 'digital_pdf';
  const quality = activeCvPage?.quality;
  const polygonPointsAttr = draftCorners.map((pt) => `${(pt[0] * 100).toFixed(2)},${(pt[1] * 100).toFixed(2)}`).join(' ');

  return (
    <Card padding="md" className="space-y-4 border-blue-200/80 bg-white">
      {/* Studio Header & Stage Switcher */}
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-100 pb-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="text-sm font-extrabold text-slate-900 sm:text-base">
              Document Processing &amp; Enhancement Workbench
            </h3>
            {loading || busy ? (
              <StatusBadge status="pending" label="Processing..." />
            ) : activeCvPage ? (
              <StatusBadge
                status={activeCvPage.edge_detected && !activeCvPage.needs_manual_adjustment ? 'online' : 'paused'}
                label={
                  isDigitalPdf
                    ? 'Digital PDF (Vector)'
                    : `${Math.round((activeCvPage.confidence || 0) * 100)}% Boundary`
                }
              />
            ) : null}
            {cvState && (
              <span className="text-[11px] font-semibold text-slate-400 tabular-nums">
                {cvState.processing_time_ms} ms
              </span>
            )}
          </div>
          <p className="mt-0.5 text-xs text-slate-500">
            Stage 1 OpenCV Engine • Edge detection, 4-corner perspective crop, quality inspection &amp; enhancement
          </p>
        </div>

        <div className="flex w-full flex-wrap rounded-xl bg-slate-100 p-1 sm:w-auto">
          {(
            [
              { id: 'processing', label: '1. Edge & Crop', icon: Crop },
              { id: 'enhancement', label: '2. Enhance & Quality', icon: Sliders },
              { id: 'docres', label: '3. Stage 2: DocRes', icon: Sparkles },
              { id: 'final_preview', label: '4. Final Print PDF', icon: FileText },
            ] as const
          ).map(({ id, label, icon: Icon }) => (
            <button
              key={id}
              type="button"
              onClick={() => setTab(id)}
              className={`flex flex-1 items-center justify-center gap-1.5 rounded-lg px-3 py-2 text-xs font-bold transition sm:flex-none ${
                tab === id ? 'bg-blue-600 text-white shadow-xs' : 'text-slate-600 hover:text-slate-900'
              }`}
            >
              <Icon className="h-3.5 w-3.5" />
              <span>{label}</span>
            </button>
          ))}
        </div>
      </div>

      {errorMsg && <ToastBanner type="error" message={errorMsg} onDismiss={() => setErrorMsg(null)} />}

      {/* Quality & Boundary Warnings Banner (Never auto-rejects) */}
      {quality && quality.warnings.length > 0 && (
        <div className="rounded-xl border border-amber-200 bg-amber-50/90 p-3 text-xs text-amber-950 space-y-1">
          <div className="flex items-center gap-1.5 font-bold text-amber-800">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>Document Quality Notices ({quality.width_px}×{quality.height_px}px • ~{quality.estimated_dpi} DPI)</span>
          </div>
          {quality.warnings.map((w, i) => (
            <p key={i} className="pl-5 text-amber-900">
              • {w}
            </p>
          ))}
        </div>
      )}

      {/* TAB 1 (Page 2): Processing, 4-Corner Visualization & Manual Crop Correction */}
      {tab === 'processing' && (
        <div className="space-y-4">
          {isDigitalPdf ? (
            <div className="flex items-center gap-3 rounded-xl border border-emerald-200 bg-emerald-50/70 p-4 text-sm text-emerald-950">
              <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600" />
              <div>
                <p className="font-bold">Digital PDF Detected — Lossless Layout Preserved</p>
                <p className="text-xs text-emerald-800">
                  Native PDF text and graphics do not need edge cropping or perspective warping.
                </p>
              </div>
            </div>
          ) : (
            <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
              {/* Left: Original + Interactive 4-Corner Overlay */}
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="text-xs font-bold uppercase tracking-wider text-slate-600">
                    Detected 4 Corners (Drag handles to adjust)
                  </span>
                  <button
                    type="button"
                    onClick={() => setShowEdgesOverlay((v) => !v)}
                    className={`rounded-lg border px-2.5 py-1 text-[11px] font-bold transition ${
                      showEdgesOverlay
                        ? 'border-emerald-600 bg-emerald-50 text-emerald-700'
                        : 'border-slate-200 bg-white text-slate-600'
                    }`}
                  >
                    {showEdgesOverlay ? 'Showing Edge Map' : 'Show Canny Edges'}
                  </button>
                </div>

                <div className="flex min-h-[260px] items-center justify-center rounded-xl border border-slate-200 bg-slate-900/95 p-3">
                  {rawUrl ? (
                    <div
                      ref={cornerStageRef}
                      onPointerMove={(e) => draggingIdx !== null && updateCornerFromPointer(e.clientX, e.clientY)}
                      onPointerUp={() => setDraggingIdx(null)}
                      onPointerLeave={() => setDraggingIdx(null)}
                      className="relative inline-block touch-none select-none overflow-hidden rounded-lg"
                    >
                      <img
                        src={showEdgesOverlay && edgesUrl ? edgesUrl : rawUrl}
                        alt="Original with corner handles"
                        className="max-h-[340px] w-auto object-contain pointer-events-none"
                      />
                      <svg
                        viewBox="0 0 100 100"
                        preserveAspectRatio="none"
                        className="pointer-events-none absolute inset-0 h-full w-full"
                      >
                        <polygon
                          points={polygonPointsAttr}
                          fill="rgba(37, 99, 235, 0.14)"
                          stroke={activeCvPage?.needs_manual_adjustment ? '#f59e0b' : '#22c55e'}
                          strokeWidth="0.9"
                        />
                      </svg>
                      {draftCorners.map((pt, idx) => (
                        <button
                          key={CORNER_LABELS[idx]}
                          type="button"
                          onPointerDown={(e) => {
                            e.preventDefault();
                            setDraggingIdx(idx);
                          }}
                          title={`Drag ${CORNER_LABELS[idx]} corner`}
                          style={{
                            left: `${pt[0] * 100}%`,
                            top: `${pt[1] * 100}%`,
                          }}
                          className="absolute -translate-x-1/2 -translate-y-1/2 flex h-6 w-6 cursor-grab items-center justify-center rounded-full border-2 border-white bg-blue-600 text-[9px] font-extrabold text-white shadow-md active:cursor-grabbing"
                        >
                          {CORNER_LABELS[idx]}
                        </button>
                      ))}
                    </div>
                  ) : (
                    <p className="text-xs text-slate-300">Analyzing document boundaries...</p>
                  )}
                </div>
              </div>

              {/* Right: Perspective Cropped Output & Controls */}
              <div className="space-y-2">
                <div className="flex items-center justify-between">
                  <span className="text-xs font-bold uppercase tracking-wider text-slate-600">
                    Perspective Corrected Output
                  </span>
                  {activeCvPage && (
                    <span className="text-[11px] font-semibold text-slate-500">
                      Method: {activeCvPage.method}
                    </span>
                  )}
                </div>

                <div className="flex min-h-[260px] items-center justify-center rounded-xl border border-slate-200 bg-slate-100 p-3">
                  {enhancedUrl || croppedUrl ? (
                    <img
                      src={enhancedUrl || croppedUrl || ''}
                      alt="Perspective corrected document output"
                      className="max-h-[340px] w-auto rounded-lg border border-slate-300 bg-white shadow-xs object-contain"
                    />
                  ) : (
                    <p className="text-xs text-slate-500">Preparing crop preview...</p>
                  )}
                </div>
              </div>
            </div>
          )}

          {!isDigitalPdf && (
            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <div className="flex flex-wrap gap-2">
                <Button size="sm" variant="primary" disabled={busy} onClick={() => void applyManualCrop()}>
                  <Crop className="h-4 w-4" />
                  <span>Apply Corner Crop</span>
                </Button>
                <Button size="sm" variant="outline" disabled={busy} onClick={() => void autoRedetectCrop()}>
                  <RefreshCw className="h-4 w-4" />
                  <span>Auto Re-Detect</span>
                </Button>
                <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleRestoreOriginal()}>
                  <RotateCcw className="h-4 w-4" />
                  <span>Restore Original</span>
                </Button>
              </div>
              <Button size="sm" variant="outline" onClick={() => setTab('enhancement')}>
                <Sparkles className="h-4 w-4 text-blue-600" />
                <span>Next: Enhance &amp; Quality →</span>
              </Button>
            </div>
          )}
        </div>
      )}

      {/* TAB 2 (Page 3): Image Enhancement & Document Quality Metrics */}
      {tab === 'enhancement' && (
        <div className="space-y-4">
          {!isDigitalPdf && (
            <>
              {/* Processing Modes */}
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                {ENHANCEMENT_MODES.map((m) => (
                  <button
                    key={m.id}
                    type="button"
                    disabled={busy}
                    onClick={() => void handleApplyEnhancement({ mode: m.id })}
                    className={`rounded-xl border p-2.5 text-left transition ${
                      mode === m.id
                        ? 'border-blue-600 bg-blue-50 text-blue-950 shadow-2xs'
                        : 'border-slate-200 bg-white text-slate-700 hover:border-slate-300'
                    }`}
                  >
                    <p className="text-xs font-extrabold">{m.label}</p>
                    <p className="text-[11px] text-slate-500">{m.desc}</p>
                  </button>
                ))}
              </div>

              {/* Sliders & Toggles */}
              <div className="grid grid-cols-1 gap-4 rounded-xl border border-slate-200 bg-slate-50/70 p-3.5 sm:grid-cols-2">
                <div className="space-y-1.5">
                  <div className="flex justify-between text-xs font-bold text-slate-700">
                    <label htmlFor="cv-brightness">Brightness</label>
                    <span className="tabular-nums">{brightness > 0 ? `+${brightness}` : brightness}</span>
                  </div>
                  <input
                    id="cv-brightness"
                    type="range"
                    min={-60}
                    max={60}
                    step={5}
                    value={brightness}
                    onChange={(e) => setBrightness(Number(e.target.value))}
                    className="w-full accent-blue-600"
                  />
                </div>

                <div className="space-y-1.5">
                  <div className="flex justify-between text-xs font-bold text-slate-700">
                    <label htmlFor="cv-contrast">Contrast</label>
                    <span className="tabular-nums">{contrast.toFixed(2)}×</span>
                  </div>
                  <input
                    id="cv-contrast"
                    type="range"
                    min={0.6}
                    max={1.8}
                    step={0.05}
                    value={contrast}
                    onChange={(e) => setContrast(Number(e.target.value))}
                    className="w-full accent-blue-600"
                  />
                </div>

                <div className="flex flex-wrap items-center gap-3 sm:col-span-2">
                  <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-bold text-slate-700">
                    <input
                      type="checkbox"
                      checked={denoise}
                      onChange={(e) => setDenoise(e.target.checked)}
                      className="accent-blue-600"
                    />
                    <span>Noise Reduction</span>
                  </label>
                  <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-bold text-slate-700">
                    <input
                      type="checkbox"
                      checked={clahe}
                      onChange={(e) => setClahe(e.target.checked)}
                      className="accent-blue-600"
                    />
                    <span>CLAHE Contrast</span>
                  </label>
                  <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-bold text-slate-700">
                    <input
                      type="checkbox"
                      checked={sharpen}
                      onChange={(e) => setSharpen(e.target.checked)}
                      className="accent-blue-600"
                    />
                    <span>Sharpen Text</span>
                  </label>
                  <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-xs font-bold text-slate-700">
                    <input
                      type="checkbox"
                      checked={normalizeBg}
                      onChange={(e) => setNormalizeBg(e.target.checked)}
                      className="accent-blue-600"
                    />
                    <span>Even Lighting</span>
                  </label>

                  <div className="ml-auto flex gap-2">
                    <Button size="sm" variant="primary" disabled={busy} onClick={() => void handleApplyEnhancement()}>
                      <Sparkles className="h-3.5 w-3.5" />
                      <span>Apply Sliders</span>
                    </Button>
                    <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleRestoreOriginal()}>
                      <RotateCcw className="h-3.5 w-3.5" />
                      <span>Restore Original</span>
                    </Button>
                  </div>
                </div>
              </div>

              {/* Interactive Original vs Processed Comparison Slider */}
              <div className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="font-bold uppercase tracking-wider text-slate-600">
                    Before / After Comparison
                  </span>
                  <div className="flex items-center gap-2">
                    <span className="text-slate-500">Split: {compareSlider}%</span>
                    <input
                      type="range"
                      min={0}
                      max={100}
                      value={compareSlider}
                      onChange={(e) => setCompareSlider(Number(e.target.value))}
                      className="w-28 accent-blue-600"
                      aria-label="Before and after split slider"
                    />
                  </div>
                </div>

                <div className="flex min-h-[280px] items-center justify-center rounded-xl border border-slate-200 bg-slate-100 p-3">
                  {croppedUrl && enhancedUrl ? (
                    <div className="relative inline-block overflow-hidden rounded-lg border border-slate-300 bg-white shadow-sm">
                      <img src={croppedUrl} alt="Uncorrected base" className="max-h-[380px] w-auto object-contain" />
                      <div
                        className="absolute inset-y-0 left-0 overflow-hidden"
                        style={{ width: `${compareSlider}%` }}
                      >
                        <img
                          src={enhancedUrl}
                          alt="Enhanced result"
                          className="h-full max-h-[380px] max-w-none object-contain"
                        />
                      </div>
                      <div
                        className="pointer-events-none absolute inset-y-0 w-0.5 bg-blue-600 shadow"
                        style={{ left: `${compareSlider}%` }}
                      />
                      <span className="pointer-events-none absolute left-2 top-2 rounded bg-blue-600/90 px-2 py-0.5 text-[10px] font-bold text-white">
                        Processed
                      </span>
                      <span className="pointer-events-none absolute right-2 top-2 rounded bg-slate-900/75 px-2 py-0.5 text-[10px] font-bold text-white">
                        Before
                      </span>
                    </div>
                  ) : (
                    <p className="text-xs text-slate-500">Loading comparison preview...</p>
                  )}
                </div>
              </div>
            </>
          )}

          {/* Quality Telemetry Readout */}
          {quality && (
            <div className="grid grid-cols-2 gap-2.5 sm:grid-cols-4">
              {[
                ['Sharpness (Laplacian)', `${quality.blur_variance}`, quality.is_blurry ? 'Blurry' : 'Crisp'],
                ['Resolution', `${quality.width_px}×${quality.height_px}`, `~${quality.estimated_dpi} DPI`],
                ['Brightness Mean', `${quality.brightness_mean}`, quality.is_too_dark ? 'Dark' : 'Balanced'],
                ['Contrast Range', `${quality.contrast_range}`, quality.is_low_contrast ? 'Low' : 'Clear'],
              ].map(([title, val, sub]) => (
                <div key={title} className="rounded-xl border border-slate-200 bg-white p-2.5">
                  <p className="text-[10px] font-bold uppercase tracking-wider text-slate-400">{title}</p>
                  <p className="mt-0.5 text-sm font-extrabold tabular-nums text-slate-900">{val}</p>
                  <p className="text-[11px] font-semibold text-slate-500">{sub}</p>
                </div>
              ))}
            </div>
          )}

          <div className="flex justify-end">
            <Button size="sm" variant="primary" onClick={() => setTab('docres')}>
              <Sparkles className="h-4 w-4" />
              <span>Next: Stage 2 DocRes Comparison →</span>
            </Button>
          </div>
        </div>
      )}

      {/* TAB 3: Stage 2 DocRes Restoration & OpenCV vs DocRes Comparison */}
      {tab === 'docres' && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50/80 p-3.5">
            <div className="space-y-1">
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs font-extrabold text-slate-900">
                  Stage 2 — DocRes Pretrained Restoration (Restormer + MBD)
                </span>
                {docresCaps && (
                  <StatusBadge
                    status={docresCaps.available ? 'online' : 'paused'}
                    label={
                      docresCaps.available
                        ? `DocRes Active (${docresCaps.device.toUpperCase()})`
                        : 'OpenCV Fallback Mode'
                    }
                  />
                )}
              </div>
              <p className="text-[11px] text-slate-600">
                {docresCaps?.available
                  ? `Running local DocRes weights on ${docresCaps.device.toUpperCase()} (${docresCaps.available_ram_gb} GB RAM).`
                  : docresCaps?.reason ||
                    'DocRes PyTorch weights are not installed on this runtime; retaining local OpenCV fallbacks.'}
              </p>
            </div>

            {!isDigitalPdf && (
              <div className="flex flex-wrap items-center gap-2">
                <select
                  value={docresTask}
                  onChange={(e) => setDocresTask(e.target.value as DocResTask)}
                  className="rounded-xl border border-slate-300 bg-white px-3 py-2 text-xs font-bold text-slate-800"
                  aria-label="DocRes restoration task"
                >
                  {DOCRES_TASKS.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.label} — {t.desc}
                    </option>
                  ))}
                </select>
                <Button size="sm" variant="primary" disabled={busy} onClick={() => void handleRunDocRes()}>
                  <Sparkles className="h-3.5 w-3.5" />
                  <span>Run Stage 2</span>
                </Button>
              </div>
            )}
          </div>

          {!isDigitalPdf && (
            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
              {[
                {
                  key: 'original' as const,
                  title: '1. Original Document',
                  subtitle: 'Untouched camera / PDF upload',
                  imgUrl: rawUrl,
                },
                {
                  key: 'opencv' as const,
                  title: '2. Stage 1 OpenCV Enhanced',
                  subtitle: `Mode: ${activeCvPage?.enhancement.mode || 'original'}`,
                  imgUrl: opencvUrl || croppedUrl,
                },
                {
                  key: 'docres' as const,
                  title:
                    activeCvPage?.docres?.executed_engine === 'docres'
                      ? '3. Stage 2 DocRes Enhanced'
                      : '3. Stage 2 Result (OpenCV Fallback)',
                  subtitle: activeCvPage?.docres
                    ? `Task: ${activeCvPage.docres.task} • ${activeCvPage.docres.executed_engine}`
                    : 'Click "Run Stage 2" to generate',
                  imgUrl: docresUrl,
                },
              ].map((card) => {
                const isSelected = (activeCvPage?.selected_output || 'opencv') === card.key;
                const canSelect = card.key !== 'docres' || Boolean(docresUrl);
                return (
                  <div
                    key={card.key}
                    className={`flex flex-col justify-between rounded-xl border p-3 transition ${
                      isSelected ? 'border-blue-600 bg-blue-50/40 shadow-2xs' : 'border-slate-200 bg-white'
                    }`}
                  >
                    <div className="mb-2">
                      <div className="flex items-center justify-between gap-1">
                        <p className="text-xs font-extrabold text-slate-900">{card.title}</p>
                        {isSelected && <StatusBadge status="online" label="Active" dot={false} />}
                      </div>
                      <p className="text-[11px] text-slate-500">{card.subtitle}</p>
                    </div>

                    <div className="mb-3 flex h-48 items-center justify-center rounded-lg border border-slate-200 bg-slate-100 p-2">
                      {card.imgUrl ? (
                        <img
                          src={card.imgUrl}
                          alt={card.title}
                          className="max-h-full w-auto rounded object-contain bg-white"
                        />
                      ) : (
                        <span className="text-xs text-slate-400">Not generated yet</span>
                      )}
                    </div>

                    <Button
                      size="sm"
                      variant={isSelected ? 'primary' : 'outline'}
                      disabled={busy || !canSelect}
                      onClick={() => void handleSelectPreferred(card.key)}
                    >
                      {isSelected ? 'Selected for Printing' : `Use ${card.key === 'original' ? 'Original' : card.key === 'opencv' ? 'OpenCV' : 'Stage 2 Output'}`}
                    </Button>
                  </div>
                );
              })}
            </div>
          )}

          {activeCvPage?.docres?.notes?.length ? (
            <p className="text-xs text-slate-600">{activeCvPage.docres.notes.join(' ')}</p>
          ) : null}

          <div className="flex justify-end">
            <Button size="sm" variant="primary" onClick={() => setTab('final_preview')}>
              <Eye className="h-4 w-4" />
              <span>Next: Final Print-Ready PDF →</span>
            </Button>
          </div>
        </div>
      )}

      {/* TAB 4 (Page 4): Final A4 Print-Ready Preview, Zoom, Rotate, Crop, Reprocess, Download & Print */}
      {tab === 'final_preview' && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50 p-3">
            <div className="text-xs text-slate-600">
              <strong className="text-slate-900">Final A4 Print-Ready Sheet</strong> •{' '}
              {activeCvPage?.a4_output
                ? `${activeCvPage.a4_output.width_mm}×${activeCvPage.a4_output.height_mm} mm (${activeCvPage.a4_output.width_px}×${activeCvPage.a4_output.height_px} px @ ${activeCvPage.a4_output.dpi} DPI)`
                : '210×297 mm (2480×3508 px @ 300 DPI)'}{' '}
              • {job.selected_pages_count} of {job.total_pages} page(s)
            </div>
            <div className="flex flex-wrap gap-2">
              <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleRotateA4Page()}>
                <RotateCw className="h-4 w-4" />
                <span>Rotate 90°</span>
              </Button>
              {!isDigitalPdf && (
                <>
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => setTab('processing')}>
                    <Crop className="h-4 w-4" />
                    <span>Adjust Crop</span>
                  </Button>
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => void autoRedetectCrop()}>
                    <RefreshCw className="h-4 w-4" />
                    <span>Reprocess</span>
                  </Button>
                  <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleDownloadA4Image()}>
                    <Download className="h-4 w-4" />
                    <span>Download A4 PNG</span>
                  </Button>
                </>
              )}
              <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleDownloadPdf()}>
                <Download className="h-4 w-4" />
                <span>Download PDF</span>
              </Button>
              <Button size="sm" variant="primary" disabled={busy || job.selected_pages_count === 0} onClick={onContinueToPrint}>
                <Printer className="h-4 w-4" />
                <span>Print Final Result →</span>
              </Button>
            </div>
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <div className="flex flex-col rounded-xl border border-slate-200 bg-slate-100 p-3">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <p className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
                  Final A4 Sheet Preview (Page {activePage?.page_number || 1})
                </p>
                <div className="flex items-center gap-1">
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => setFinalZoom((z) => Math.max(0.5, Number((z - 0.25).toFixed(2))))}
                    title="Zoom out"
                  >
                    <ZoomOut className="h-3.5 w-3.5" />
                  </Button>
                  <button
                    type="button"
                    onClick={() => setFinalZoom(1.0)}
                    className="min-w-11 rounded px-1.5 py-0.5 text-center text-[11px] font-bold tabular-nums text-slate-700 hover:bg-white"
                    title="Reset zoom"
                  >
                    {Math.round(finalZoom * 100)}%
                  </button>
                  <Button
                    size="sm"
                    variant="outline"
                    onClick={() => setFinalZoom((z) => Math.min(2.5, Number((z + 0.25).toFixed(2))))}
                    title="Zoom in"
                  >
                    <ZoomIn className="h-3.5 w-3.5" />
                  </Button>
                </div>
              </div>
              <div className="flex h-[420px] items-center justify-center overflow-auto rounded-lg border border-slate-200 bg-slate-200/70 p-3">
                {a4Url || enhancedUrl || croppedUrl ? (
                  <img
                    src={a4Url || enhancedUrl || croppedUrl || ''}
                    alt="Final A4 fitted document preview"
                    className="max-h-[390px] w-auto border border-slate-300 bg-white shadow-md object-contain transition-transform"
                    style={{
                      transform: `scale(${finalZoom})`,
                      transformOrigin: 'center center',
                    }}
                  />
                ) : (
                  <p className="py-12 text-xs text-slate-500">Preparing A4 preview...</p>
                )}
              </div>
            </div>

            <div className="flex flex-col">
              <p className="mb-2 text-center text-[11px] font-bold uppercase tracking-wider text-slate-500">
                Print-Ready A4 PDF (Exact Print Output)
              </p>
              {finalPdfUrl ? (
                <iframe
                  src={finalPdfUrl}
                  title="Final Print-Ready PDF"
                  className="h-[445px] w-full rounded-xl border border-slate-300 bg-white"
                />
              ) : (
                <div className="flex h-[445px] items-center justify-center rounded-xl border border-slate-200 bg-slate-100 text-xs text-slate-500">
                  Building print-ready A4 PDF preview...
                </div>
              )}
            </div>
          </div>
        </div>
      )}
    </Card>
  );
};
