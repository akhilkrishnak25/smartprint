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
  ScanLine,
  Sliders,
  Sparkles,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import {
  applyCvJob,
  fetchCvFinalPrintPdfBlobUrl,
  fetchCvPageImageBlobUrl,
  fetchDocResStatus,
  processCvPage,
  resetCvJob,
  resetCvPage,
  runDocResStage2,
  selectCvPreferredOutput,
} from '../../api';
import type {
  CvEnhancementMode,
  CvJobState,
  CvPageState,
  DocResCapabilities,
  DocResTask,
  PaperTargetSize,
  PrintJob,
  PrintJobPage,
} from '../../types';
import { Button, Card, StatusBadge, ToastBanner } from '../ui/Primitives';

interface CvDocumentStudioProps {
  sessionId: string;
  job: PrintJob;
  activePage: PrintJobPage | undefined;
  activeOriginalUrl?: string;
  cvState: CvJobState | null;
  activeCvPage: CvPageState | null;
  cvRevision: number;
  loading: boolean;
  onUpdated: (job: PrintJob, state: CvJobState) => void;
  onContinueToPrint: () => void;
}

const CORNER_LABELS = ['TL', 'TR', 'BR', 'BL'];

const PAPER_SIZE_OPTIONS: Array<{ id: PaperTargetSize; label: string }> = [
  { id: 'original', label: 'Original Ratio' },
  { id: 'A4', label: 'A4 (210×297 mm)' },
  { id: 'A3', label: 'A3 (297×420 mm)' },
  { id: 'A5', label: 'A5 (148×210 mm)' },
  { id: 'Letter', label: 'Letter (8.5×11 in)' },
  { id: 'Legal', label: 'Legal (8.5×14 in)' },
  { id: 'custom', label: 'Custom (mm)' },
];

const DOCRES_TASKS: Array<{ id: DocResTask; label: string; desc: string }> = [
  { id: 'deshadowing', label: 'Shadow Removal', desc: 'Lift uneven page shadows' },
  { id: 'dewarping', label: 'Doc Dewarping', desc: 'Curved / folded page model' },
  { id: 'deblurring', label: 'Text Deblurring', desc: 'Motion & defocus clarity' },
  { id: 'appearance', label: 'Appearance Boost', desc: 'Clean balanced restoration' },
  { id: 'binarization', label: 'Binarization', desc: 'High-contrast mono output' },
  { id: 'end2end', label: 'End-to-End', desc: 'Multi-step restoration' },
];

const ENHANCEMENT_PRESETS: Array<{ id: CvEnhancementMode; label: string; desc: string }> = [
  { id: 'original', label: 'Custom / Neutral', desc: 'Use only individual sliders & toggles below' },
  { id: 'color_enhanced', label: 'Color Enhanced', desc: 'White balance, shadow lift & clarity' },
  { id: 'black_white', label: 'High-Contrast B&W', desc: 'Crisp monochrome scanned text' },
];

export const CvDocumentStudio: React.FC<CvDocumentStudioProps> = ({
  sessionId,
  job,
  activePage,
  activeOriginalUrl,
  cvState,
  activeCvPage,
  cvRevision,
  loading,
  onUpdated,
  onContinueToPrint,
}) => {
  const [busy, setBusy] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusNote, setStatusNote] = useState<string | null>(null);

  // User-selected mode: 'original' (Option 1 default) or 'ai' (Option 2)
  const [modeChoice, setModeChoice] = useState<'original' | 'ai'>('original');

  // Independent Option 2 toggles
  const [edgeDetectionOn, setEdgeDetectionOn] = useState(false);
  const [autoCropOn, setAutoCropOn] = useState(false);
  const [perspectiveOn, setPerspectiveOn] = useState(false);
  const [manualCropOn, setManualCropOn] = useState(false);
  const [enhancementOn, setEnhancementOn] = useState(false);

  // Target paper size
  const [paperSize, setPaperSize] = useState<PaperTargetSize>('original');
  const [customWidthMm, setCustomWidthMm] = useState<number>(210);
  const [customHeightMm, setCustomHeightMm] = useState<number>(297);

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

  // Separate Enhancement controls (all neutral by default)
  const [enhMode, setEnhMode] = useState<CvEnhancementMode>('original');
  const [brightness, setBrightness] = useState(0);
  const [contrast, setContrast] = useState(1.0);
  const [sharpness, setSharpness] = useState(0.0);
  const [denoise, setDenoise] = useState(false);
  const [grayscale, setGrayscale] = useState(false);
  const [documentClarity, setDocumentClarity] = useState(false);
  const [compareSlider, setCompareSlider] = useState(55);

  // Stage 2 DocRes (optional collapsible)
  const [showAdvancedDocRes, setShowAdvancedDocRes] = useState(false);
  const [docresCaps, setDocresCaps] = useState<DocResCapabilities | null>(null);
  const [docresTask, setDocresTask] = useState<DocResTask>('appearance');

  // Final Print PDF preview toggle
  const [showFinalPdf, setShowFinalPdf] = useState(false);
  const [finalPdfUrl, setFinalPdfUrl] = useState<string | null>(null);
  const [previewZoom, setPreviewZoom] = useState(1.0);

  // Preview blob URLs & ownership refs (never revoke active URLs before replacement arrives)
  const [fetchedRawUrl, setFetchedRawUrl] = useState<string | null>(null);
  const [edgesUrl, setEdgesUrl] = useState<string | null>(null);
  const [fetchedProcessedUrl, setFetchedProcessedUrl] = useState<string | null>(null);
  const [opencvUrl, setOpencvUrl] = useState<string | null>(null);
  const [docresUrl, setDocresUrl] = useState<string | null>(null);
  const [compareView, setCompareView] = useState<'processed' | 'split'>('processed');
  const [assetRetry, setAssetRetry] = useState(0);

  const ownedRawRef = useRef<string | null>(null);
  const ownedProcessedRef = useRef<string | null>(null);
  const ownedEdgesRef = useRef<string | null>(null);

  const rawUrl = activeOriginalUrl || fetchedRawUrl;
  const processedUrl = activeCvPage?.differs_from_original ? (fetchedProcessedUrl || rawUrl) : rawUrl;

  useEffect(() => {
    fetchDocResStatus().then(setDocresCaps).catch(() => null);
  }, []);

  // Sync local studio controls from backend CV state
  useEffect(() => {
    if (!activeCvPage) return;
    const pm = activeCvPage.processing_mode || (activeCvPage.differs_from_original ? 'ai' : 'original');
    setModeChoice(pm);

    if (activeCvPage.options) {
      setEdgeDetectionOn(Boolean(activeCvPage.options.edge_detection));
      setAutoCropOn(Boolean(activeCvPage.options.auto_crop));
      setPerspectiveOn(Boolean(activeCvPage.options.perspective_correction));
      setManualCropOn(Boolean(activeCvPage.options.manual_crop));
      setEnhancementOn(Boolean(activeCvPage.options.enhancement_enabled));
    } else {
      setEdgeDetectionOn(false);
      setAutoCropOn(false);
      setPerspectiveOn(false);
      setManualCropOn(false);
      setEnhancementOn(false);
    }

    setPaperSize(activeCvPage.paper_size || 'original');
    if (activeCvPage.custom_width_mm) setCustomWidthMm(activeCvPage.custom_width_mm);
    if (activeCvPage.custom_height_mm) setCustomHeightMm(activeCvPage.custom_height_mm);

    if (activeCvPage.corners_norm?.length === 4) {
      setDraftCorners(activeCvPage.corners_norm.map((pt) => [pt[0], pt[1]]));
    }
    if (activeCvPage.enhancement) {
      setEnhMode(activeCvPage.enhancement.mode || 'original');
      setBrightness(activeCvPage.enhancement.brightness ?? 0);
      setContrast(activeCvPage.enhancement.contrast ?? 1.0);
      setSharpness(activeCvPage.enhancement.sharpness ?? 0.0);
      setDenoise(Boolean(activeCvPage.enhancement.denoise));
      setGrayscale(Boolean(activeCvPage.enhancement.grayscale));
      setDocumentClarity(Boolean(activeCvPage.enhancement.document_clarity));
    }
  }, [activeCvPage]);

  const cvReady = Boolean(cvState);
  const activePageId = activePage?.id;
  const processAbortRef = useRef<AbortController | null>(null);
  const debounceTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      processAbortRef.current?.abort();
      if (debounceTimerRef.current !== null) window.clearTimeout(debounceTimerRef.current);
      if (ownedRawRef.current) URL.revokeObjectURL(ownedRawRef.current);
      if (ownedProcessedRef.current) URL.revokeObjectURL(ownedProcessedRef.current);
      if (ownedEdgesRef.current) URL.revokeObjectURL(ownedEdgesRef.current);
    };
  }, []);

  // Load untouched original preview ONCE per page if not already provided by PreviewScreen
  useEffect(() => {
    if (!activePageId || activeOriginalUrl) return;
    const controller = new AbortController();
    let cancelled = false;
    fetchCvPageImageBlobUrl(sessionId, job.id, activePageId, 'raw', { signal: controller.signal })
      .then((u) => {
        if (cancelled) {
          URL.revokeObjectURL(u);
          return;
        }
        if (ownedRawRef.current && ownedRawRef.current !== u) {
          URL.revokeObjectURL(ownedRawRef.current);
        }
        ownedRawRef.current = u;
        setFetchedRawUrl(u);
      })
      .catch(() => null);
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [sessionId, job.id, activePageId, activeOriginalUrl, assetRetry]);

  // Load processed preview ONLY when the page differs from original; keep previous until new arrives
  useEffect(() => {
    if (!activePageId || !cvReady) return;
    if (!activeCvPage?.differs_from_original) return;

    const controller = new AbortController();
    let cancelled = false;
    const targetKind =
      activeCvPage?.selected_output === 'docres'
        ? 'docres'
        : activeCvPage?.paper_size && activeCvPage.paper_size !== 'original' && !activeCvPage?.preview_stale
          ? 'fitted'
          : 'enhanced';

    fetchCvPageImageBlobUrl(sessionId, job.id, activePageId, targetKind, { signal: controller.signal })
      .then((pUrl) => {
        if (cancelled) {
          URL.revokeObjectURL(pUrl);
          return;
        }
        if (ownedProcessedRef.current && ownedProcessedRef.current !== pUrl) {
          URL.revokeObjectURL(ownedProcessedRef.current);
        }
        ownedProcessedRef.current = pUrl;
        setFetchedProcessedUrl(pUrl);
      })
      .catch(() => null);

    return () => {
      cancelled = true;
      controller.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [sessionId, job.id, activePageId, cvReady, cvRevision, assetRetry]);

  // Lazy load Canny edges overlay when toggled on
  useEffect(() => {
    if (!showEdgesOverlay || !activePageId || !cvReady) return;
    const controller = new AbortController();
    let cancelled = false;
    fetchCvPageImageBlobUrl(sessionId, job.id, activePageId, 'edges', { signal: controller.signal })
      .then((u) => {
        if (cancelled) {
          URL.revokeObjectURL(u);
          return;
        }
        if (ownedEdgesRef.current && ownedEdgesRef.current !== u) {
          URL.revokeObjectURL(ownedEdgesRef.current);
        }
        ownedEdgesRef.current = u;
        setEdgesUrl(u);
      })
      .catch(() => null);
    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [showEdgesOverlay, sessionId, job.id, activePageId, cvReady, cvRevision]);

  // Lazy load DocRes comparison previews only when expanded
  useEffect(() => {
    if (!showAdvancedDocRes || !activePageId || !cvReady) return;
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
      if (cvUrl) {
        urls.push(cvUrl);
        setOpencvUrl(cvUrl);
      }
      if (drUrl) urls.push(drUrl);
      setDocresUrl(drUrl);
    });
    return () => {
      cancelled = true;
      urls.forEach((u) => URL.revokeObjectURL(u));
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [showAdvancedDocRes, sessionId, job.id, activePageId, cvReady, cvRevision, Boolean(activeCvPage?.docres)]);

  // Load Final Print PDF preview when requested
  useEffect(() => {
    if (!showFinalPdf) return;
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
  }, [showFinalPdf, sessionId, job.id, cvRevision, job.selected_pages_count, job.use_adjusted_version]);

  const runProcessUpdate = async (
    payload: Parameters<typeof processCvPage>[3],
    note?: string,
  ) => {
    if (!activePage) return;
    processAbortRef.current?.abort();
    const controller = new AbortController();
    processAbortRef.current = controller;

    if (!payload.preview_only) setBusy(true);
    setErrorMsg(null);
    setStatusNote(null);
    try {
      const res = await processCvPage(sessionId, job.id, activePage.id, payload, controller.signal);
      if (processAbortRef.current === controller) {
        onUpdated(res.job, res.state);
        if (note) setStatusNote(note);
      }
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') return;
      setErrorMsg(err instanceof Error ? err.message : 'Processing failed.');
    } finally {
      if (processAbortRef.current === controller) {
        setBusy(false);
      }
    }
  };

  const schedulePreviewUpdate = (payload: Parameters<typeof processCvPage>[3], delayMs: number = 160) => {
    if (debounceTimerRef.current !== null) window.clearTimeout(debounceTimerRef.current);
    debounceTimerRef.current = window.setTimeout(() => {
      debounceTimerRef.current = null;
      void runProcessUpdate({ ...payload, preview_only: true });
    }, delayMs);
  };

  const handleProceedToPrint = async () => {
    const hasStale = Boolean(cvState?.pages?.some((p) => p.preview_stale));
    if (modeChoice === 'ai' && hasStale) {
      setBusy(true);
      setErrorMsg(null);
      try {
        const res = await applyCvJob(sessionId, job.id);
        onUpdated(res.job, res.state);
      } catch (err) {
        setErrorMsg(err instanceof Error ? err.message : 'Unable to finalize high-resolution print output.');
        setBusy(false);
        return;
      } finally {
        setBusy(false);
      }
    }
    onContinueToPrint();
  };

  const handleSelectOriginalMode = async () => {
    if (!activePage) return;
    setModeChoice('original');
    setShowEdgesOverlay(false);
    await runProcessUpdate(
      { processing_mode: 'original', apply_to_print: false },
      'Option 1 active: Original document preserved without AI changes.',
    );
  };

  const handleSelectAiMode = async () => {
    setModeChoice('ai');
    if (!activePage) return;
    // Entering Option 2 does NOT activate any AI filter automatically!
    await runProcessUpdate(
      {
        processing_mode: 'ai',
        edge_detection: edgeDetectionOn,
        auto_crop: autoCropOn,
        perspective_correction: perspectiveOn,
        manual_crop: manualCropOn,
        enhancement_enabled: enhancementOn,
        apply_to_print: false,
      },
      'Option 2 open: Enable only the specific AI tools you want below.',
    );
  };

  const handleToggleEdgeDetection = async (next: boolean) => {
    setEdgeDetectionOn(next);
    await runProcessUpdate({
      processing_mode: 'ai',
      edge_detection: next,
      auto_crop: autoCropOn,
      perspective_correction: perspectiveOn,
      manual_crop: manualCropOn,
      enhancement_enabled: enhancementOn,
    });
  };

  const handleToggleAutoCrop = async (next: boolean) => {
    setAutoCropOn(next);
    if (next) setManualCropOn(false);
    await runProcessUpdate({
      processing_mode: 'ai',
      edge_detection: next ? true : edgeDetectionOn,
      auto_crop: next,
      perspective_correction: perspectiveOn,
      manual_crop: next ? false : manualCropOn,
      enhancement_enabled: enhancementOn,
    });
  };

  const handleTogglePerspective = async (next: boolean) => {
    setPerspectiveOn(next);
    await runProcessUpdate({
      processing_mode: 'ai',
      edge_detection: edgeDetectionOn,
      auto_crop: autoCropOn,
      perspective_correction: next,
      manual_crop: manualCropOn,
      corners_norm: manualCropOn ? draftCorners : undefined,
      enhancement_enabled: enhancementOn,
    });
  };

  const handleToggleManualCrop = async (next: boolean) => {
    setManualCropOn(next);
    if (next) setAutoCropOn(false);
    if (!next) {
      await runProcessUpdate({
        processing_mode: 'ai',
        manual_crop: false,
        auto_crop: autoCropOn,
        perspective_correction: perspectiveOn,
        enhancement_enabled: enhancementOn,
      });
    }
  };

  const applyManualCrop = async () => {
    setManualCropOn(true);
    setAutoCropOn(false);
    await runProcessUpdate(
      {
        processing_mode: 'ai',
        manual_crop: true,
        auto_crop: false,
        perspective_correction: perspectiveOn,
        corners_norm: draftCorners,
        paper_size: paperSize,
        custom_width_mm: paperSize === 'custom' ? customWidthMm : undefined,
        custom_height_mm: paperSize === 'custom' ? customHeightMm : undefined,
        enhancement_enabled: enhancementOn,
      },
      'Manual 4-corner crop applied.',
    );
  };

  const resetCropOnly = async () => {
    setEdgeDetectionOn(false);
    setAutoCropOn(false);
    setPerspectiveOn(false);
    setManualCropOn(false);
    setDraftCorners([
      [0.05, 0.05],
      [0.95, 0.05],
      [0.95, 0.95],
      [0.05, 0.95],
    ]);
    await runProcessUpdate(
      {
        processing_mode: 'ai',
        edge_detection: false,
        auto_crop: false,
        perspective_correction: false,
        manual_crop: false,
        paper_size: 'original',
        rotation_deg: 0,
        enhancement_enabled: enhancementOn,
      },
      'Crop reset to full original frame.',
    );
  };

  const handleRotate = async (delta: number) => {
    if (!activePage) return;
    const curRot = activeCvPage?.rotation_deg ?? 0;
    const nextRot = ((curRot + delta) % 360 + 360) % 360;
    await runProcessUpdate({
      processing_mode: 'ai',
      rotation_deg: nextRot,
    });
  };

  const handlePaperSizeChange = async (nextSize: PaperTargetSize) => {
    setPaperSize(nextSize);
    await runProcessUpdate({
      processing_mode: 'ai',
      paper_size: nextSize,
      custom_width_mm: nextSize === 'custom' ? customWidthMm : undefined,
      custom_height_mm: nextSize === 'custom' ? customHeightMm : undefined,
    });
  };

  const handleApplyEnhancement = async (overrides?: {
    enabled?: boolean;
    mode?: CvEnhancementMode;
    brightness?: number;
    contrast?: number;
    sharpness?: number;
    denoise?: boolean;
    grayscale?: boolean;
    document_clarity?: boolean;
  }) => {
    const nextEnabled = overrides?.enabled ?? enhancementOn;
    const nextMode = overrides?.mode ?? enhMode;
    const nextB = overrides?.brightness ?? brightness;
    const nextC = overrides?.contrast ?? contrast;
    const nextS = overrides?.sharpness ?? sharpness;
    const nextD = overrides?.denoise ?? denoise;
    const nextG = overrides?.grayscale ?? grayscale;
    const nextClarity = overrides?.document_clarity ?? documentClarity;

    setEnhancementOn(nextEnabled);
    setEnhMode(nextMode);
    setBrightness(nextB);
    setContrast(nextC);
    setSharpness(nextS);
    setDenoise(nextD);
    setGrayscale(nextG);
    setDocumentClarity(nextClarity);

    await runProcessUpdate({
      processing_mode: 'ai',
      enhancement_enabled: nextEnabled,
      enhancement: {
        enabled: nextEnabled,
        mode: nextMode,
        brightness: nextB,
        contrast: nextC,
        sharpness: nextS,
        denoise: nextD,
        grayscale: nextG,
        document_clarity: nextClarity,
      },
    });
  };

  const handleResetEnhancementOnly = async () => {
    await handleApplyEnhancement({
      enabled: false,
      mode: 'original',
      brightness: 0,
      contrast: 1.0,
      sharpness: 0.0,
      denoise: false,
      grayscale: false,
      document_clarity: false,
    });
  };

  const handleApplyChangesForPrint = async () => {
    setBusy(true);
    setErrorMsg(null);
    try {
      const res = await applyCvJob(sessionId, job.id);
      onUpdated(res.job, res.state);
      setStatusNote(
        res.job.use_adjusted_version
          ? 'Processed document approved and ready for printing.'
          : 'Original document selected for printing.',
      );
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Unable to apply changes.');
    } finally {
      setBusy(false);
    }
  };

  const handleResetEntireJob = async () => {
    setBusy(true);
    setErrorMsg(null);
    setShowEdgesOverlay(false);
    try {
      const res = activePage
        ? await resetCvPage(sessionId, job.id, activePage.id)
        : await resetCvJob(sessionId, job.id);
      onUpdated(res.job, res.state);
      setModeChoice('original');
      setStatusNote('Reset complete — restored exact original uploaded document.');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Failed to reset to original.');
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

  const updateCornerFromPointer = (clientX: number, clientY: number) => {
    if (draggingIdx === null || !cornerStageRef.current) return;
    const rect = cornerStageRef.current.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) return;
    const nx = Math.max(0, Math.min(1, (clientX - rect.left) / rect.width));
    const ny = Math.max(0, Math.min(1, (clientY - rect.top) / rect.height));
    setDraftCorners((prev) => prev.map((pt, idx) => (idx === draggingIdx ? [nx, ny] : pt)));
  };

  const cls = activeCvPage?.classification;
  const isDigitalPdf = activeCvPage?.source_type === 'digital_pdf';
  const quality = activeCvPage?.quality;
  const polygonPointsAttr = draftCorners.map((pt) => `${(pt[0] * 100).toFixed(2)},${(pt[1] * 100).toFixed(2)}`).join(' ');

  const activeFeaturesList: string[] = [];
  if (modeChoice === 'original' || !activeCvPage?.differs_from_original) {
    activeFeaturesList.push('Original Document (Untouched)');
  } else {
    if (edgeDetectionOn) activeFeaturesList.push('Edge Detection');
    if (autoCropOn) activeFeaturesList.push('Auto Crop');
    if (manualCropOn) activeFeaturesList.push('Manual Crop');
    if (perspectiveOn && (autoCropOn || manualCropOn)) activeFeaturesList.push('Perspective Correction');
    if ((activeCvPage?.rotation_deg || 0) !== 0) activeFeaturesList.push(`Rotated ${activeCvPage?.rotation_deg}°`);
    if (paperSize !== 'original') activeFeaturesList.push(`Paper: ${paperSize}`);
    if (enhancementOn) activeFeaturesList.push('Image Enhancement');
  }

  return (
    <Card padding="md" className="space-y-4 border-blue-200/80 bg-white">
      {/* Intelligent Document Analysis Header */}
      <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-100 pb-3">
        <div className="space-y-1">
          <div className="flex flex-wrap items-center gap-2">
            <ScanLine className="h-4 w-4 text-blue-600" />
            <h3 className="text-sm font-extrabold text-slate-900 sm:text-base">
              Document Inspection &amp; Optional AI Scanning
            </h3>
            {loading || busy ? (
              <StatusBadge status="pending" label="Working..." />
            ) : cls ? (
              <StatusBadge
                status={cls.recommended_mode === 'ai' ? 'mobile' : 'online'}
                label={cls.label}
              />
            ) : null}
          </div>
          <p className="text-xs text-slate-600">
            {cls?.description ||
              'Your uploaded document is preserved unchanged by default. AI scanning tools are strictly optional.'}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleResetEntireJob()}>
            <RotateCcw className="h-3.5 w-3.5" />
            <span>Reset</span>
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={busy || job.selected_pages_count === 0}
            onClick={() => void handleProceedToPrint()}
          >
            <Printer className="h-3.5 w-3.5" />
            <span>Continue to Print →</span>
          </Button>
        </div>
      </div>

      {errorMsg && <ToastBanner type="error" message={errorMsg} onDismiss={() => setErrorMsg(null)} />}
      {statusNote && <ToastBanner type="info" message={statusNote} onDismiss={() => setStatusNote(null)} />}

      {/* Two Clear Primary Options: Option 1 Original (Default) vs Option 2 AI Processing */}
      <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
        <button
          type="button"
          disabled={busy}
          onClick={() => void handleSelectOriginalMode()}
          className={`flex flex-col justify-between rounded-2xl border-2 p-4 text-left transition ${
            modeChoice === 'original'
              ? 'border-blue-600 bg-blue-50/70 shadow-xs'
              : 'border-slate-200 bg-white hover:border-slate-300'
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-sm font-extrabold text-slate-900">
              Option 1: Original Document (Default)
            </span>
            <StatusBadge
              status={modeChoice === 'original' ? 'online' : 'pending'}
              label={modeChoice === 'original' ? 'Active' : 'Select'}
              dot={false}
            />
          </div>
          <p className="mt-1.5 text-xs text-slate-600">
            Keep the uploaded image or PDF exactly as it is — zero auto-cropping, zero edge detection, and zero color/contrast changes. Preserves original quality and aspect ratio.
          </p>
        </button>

        <button
          type="button"
          disabled={busy}
          onClick={() => void handleSelectAiMode()}
          className={`flex flex-col justify-between rounded-2xl border-2 p-4 text-left transition ${
            modeChoice === 'ai'
              ? 'border-indigo-600 bg-indigo-50/60 shadow-xs'
              : 'border-slate-200 bg-white hover:border-slate-300'
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-sm font-extrabold text-slate-900">
              Option 2: AI Document Processing (Optional)
            </span>
            <StatusBadge
              status={modeChoice === 'ai' ? 'mobile' : 'pending'}
              label={modeChoice === 'ai' ? 'Active' : 'Customize'}
              dot={false}
            />
          </div>
          <p className="mt-1.5 text-xs text-slate-600">
            Explicitly choose independent tools: Edge Detection, Auto-Cropping, Perspective Correction, Manual 4-Corner Crop, or separate Image Enhancement.
          </p>
        </button>
      </div>

      {/* OPTION 1 VIEW: Clean Original Confirmation */}
      {modeChoice === 'original' && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200 bg-emerald-50/70 p-4 text-xs text-emerald-950">
          <div className="flex items-start gap-2.5">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-600" />
            <div>
              <p className="font-bold">Original Document Ready for Printing</p>
              <p className="text-emerald-800">
                No AI cropping or image enhancement has been applied. Proceed directly to print or switch to Option 2 if you want to adjust a photographed document.
              </p>
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => setShowFinalPdf((v) => !v)}>
              <Eye className="h-3.5 w-3.5" />
              <span>{showFinalPdf ? 'Hide Print PDF' : 'Inspect Print PDF'}</span>
            </Button>
            <Button size="sm" variant="primary" onClick={() => void handleProceedToPrint()}>
              <Printer className="h-3.5 w-3.5" />
              <span>Proceed to Print →</span>
            </Button>
          </div>
        </div>
      )}

      {/* OPTION 2 VIEW: Independent User-Controlled AI Tools */}
      {modeChoice === 'ai' && (
        <div className="space-y-4">
          {isDigitalPdf ? (
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-200 bg-emerald-50/70 p-4 text-xs text-emerald-950">
              <div className="flex items-center gap-2.5">
                <CheckCircle2 className="h-5 w-5 shrink-0 text-emerald-600" />
                <div>
                  <p className="font-bold">Well-Defined Vector PDF — Layout &amp; Dimensions Preserved</p>
                  <p className="text-emerald-800">
                    Vector PDFs do not require raster edge detection or enhancement. You can rotate pages below if needed.
                  </p>
                </div>
              </div>
              <div className="flex gap-2">
                <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleRotate(-90)}>
                  <RotateCcw className="h-3.5 w-3.5" />
                  <span>Rotate Left</span>
                </Button>
                <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleRotate(90)}>
                  <RotateCw className="h-3.5 w-3.5" />
                  <span>Rotate Right</span>
                </Button>
              </div>
            </div>
          ) : (
            <>
              {/* Low-confidence warning asking user to adjust corners manually */}
              {activeCvPage?.needs_manual_adjustment && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-950">
                  <div className="flex items-center gap-2 font-semibold">
                    <AlertTriangle className="h-4 w-4 shrink-0 text-amber-600" />
                    <span>
                      {activeCvPage.reason ||
                        'Document boundaries had low confidence. Original image is shown — please adjust the 4 corners manually.'}
                    </span>
                  </div>
                  {!manualCropOn && (
                    <Button size="sm" variant="outline" onClick={() => void handleToggleManualCrop(true)}>
                      <Crop className="h-3.5 w-3.5" />
                      <span>Adjust Corners Manually</span>
                    </Button>
                  )}
                </div>
              )}

              {/* Independent Feature Control Bar */}
              <div className="rounded-xl border border-slate-200 bg-slate-50/80 p-3.5 space-y-3">
                <p className="text-xs font-extrabold uppercase tracking-wider text-slate-600">
                  Select AI Tools Independently (No Auto-Enhancement)
                </p>

                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-5">
                  <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-xs font-bold text-slate-800 hover:border-blue-400">
                    <input
                      type="checkbox"
                      checked={edgeDetectionOn}
                      disabled={busy}
                      onChange={(e) => void handleToggleEdgeDetection(e.target.checked)}
                      className="accent-blue-600"
                    />
                    <span>Automatic Edge Detection</span>
                  </label>

                  <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-xs font-bold text-slate-800 hover:border-blue-400">
                    <input
                      type="checkbox"
                      checked={autoCropOn}
                      disabled={busy}
                      onChange={(e) => void handleToggleAutoCrop(e.target.checked)}
                      className="accent-blue-600"
                    />
                    <span>Automatic Cropping</span>
                  </label>

                  <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-xs font-bold text-slate-800 hover:border-blue-400">
                    <input
                      type="checkbox"
                      checked={perspectiveOn}
                      disabled={busy}
                      onChange={(e) => void handleTogglePerspective(e.target.checked)}
                      className="accent-blue-600"
                    />
                    <span>Perspective Correction</span>
                  </label>

                  <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-2.5 text-xs font-bold text-slate-800 hover:border-blue-400">
                    <input
                      type="checkbox"
                      checked={manualCropOn}
                      disabled={busy}
                      onChange={(e) => void handleToggleManualCrop(e.target.checked)}
                      className="accent-blue-600"
                    />
                    <span>Manual Crop</span>
                  </label>

                  <label className="flex cursor-pointer items-center gap-2 rounded-xl border border-indigo-200 bg-white px-3 py-2.5 text-xs font-bold text-indigo-900 hover:border-indigo-400">
                    <input
                      type="checkbox"
                      checked={enhancementOn}
                      disabled={busy}
                      onChange={(e) => void handleApplyEnhancement({ enabled: e.target.checked })}
                      className="accent-indigo-600"
                    />
                    <span>Image Enhancement</span>
                  </label>
                </div>

                {/* Target Document Dimensions & Rotation */}
                <div className="flex flex-wrap items-center gap-2 border-t border-slate-200/80 pt-2.5 text-xs">
                  <span className="font-bold text-slate-700">Output Dimensions:</span>
                  <select
                    value={paperSize}
                    disabled={busy}
                    onChange={(e) => void handlePaperSizeChange(e.target.value as PaperTargetSize)}
                    className="rounded-lg border border-slate-300 bg-white px-2.5 py-1.5 text-xs font-bold text-slate-800"
                    aria-label="Target document dimensions"
                  >
                    {PAPER_SIZE_OPTIONS.map((opt) => (
                      <option key={opt.id} value={opt.id}>
                        {opt.label}
                      </option>
                    ))}
                  </select>

                  {paperSize === 'custom' && (
                    <div className="flex items-center gap-1.5">
                      <input
                        type="number"
                        min={40}
                        max={1200}
                        value={customWidthMm}
                        onChange={(e) => setCustomWidthMm(Number(e.target.value))}
                        className="w-16 rounded-lg border border-slate-300 px-2 py-1 text-xs"
                        aria-label="Custom width mm"
                      />
                      <span>×</span>
                      <input
                        type="number"
                        min={40}
                        max={1600}
                        value={customHeightMm}
                        onChange={(e) => setCustomHeightMm(Number(e.target.value))}
                        className="w-16 rounded-lg border border-slate-300 px-2 py-1 text-xs"
                        aria-label="Custom height mm"
                      />
                      <span>mm</span>
                      <Button size="sm" variant="outline" disabled={busy} onClick={() => void handlePaperSizeChange('custom')}>
                        Set
                      </Button>
                    </div>
                  )}

                  <div className="ml-auto flex flex-wrap items-center gap-1.5">
                    <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleRotate(-90)}>
                      <RotateCcw className="h-3.5 w-3.5" />
                      <span>Rotate -90°</span>
                    </Button>
                    <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleRotate(90)}>
                      <RotateCw className="h-3.5 w-3.5" />
                      <span>Rotate +90°</span>
                    </Button>
                  </div>
                </div>
              </div>

              {/* Boundary / Manual 4-Corner Workspace + Before/After Preview */}
              <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                {/* Left: Original Image + Edge Overlay / Draggable 4 Corners */}
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-xs font-bold uppercase tracking-wider text-slate-600">
                      Original Document {manualCropOn || edgeDetectionOn ? '• 4-Corner Boundaries' : ''}
                    </span>
                    <div className="flex items-center gap-1.5">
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
                      {(manualCropOn || activeCvPage?.cropped) && (
                        <button
                          type="button"
                          disabled={busy}
                          onClick={() => void resetCropOnly()}
                          className="rounded-lg border border-slate-200 bg-white px-2.5 py-1 text-[11px] font-bold text-slate-600 hover:bg-slate-50"
                        >
                          Reset Crop
                        </button>
                      )}
                    </div>
                  </div>

                  <div className="flex min-h-[260px] items-center justify-center rounded-xl border border-slate-200 bg-slate-900/95 p-3">
                    {rawUrl ? (
                      <div
                        ref={cornerStageRef}
                        onPointerMove={(e) => draggingIdx !== null && updateCornerFromPointer(e.clientX, e.clientY)}
                        onPointerUp={() => {
                          if (draggingIdx !== null) {
                            setDraggingIdx(null);
                            if (manualCropOn) {
                              schedulePreviewUpdate(
                                {
                                  processing_mode: 'ai',
                                  manual_crop: true,
                                  auto_crop: false,
                                  perspective_correction: perspectiveOn,
                                  corners_norm: draftCorners,
                                  paper_size: paperSize,
                                  enhancement_enabled: enhancementOn,
                                },
                                180,
                              );
                            }
                          }
                        }}
                        onPointerLeave={() => {
                          if (draggingIdx !== null) setDraggingIdx(null);
                        }}
                        className="relative inline-block touch-none select-none overflow-hidden rounded-lg"
                      >
                        <img
                          src={showEdgesOverlay && edgesUrl ? edgesUrl : rawUrl}
                          alt="Original document"
                          onError={() => setAssetRetry((n) => n + 1)}
                          className="max-h-[360px] w-auto max-w-full object-contain pointer-events-none"
                        />
                        {(edgeDetectionOn || manualCropOn || autoCropOn) && (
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
                        )}
                        {manualCropOn &&
                          draftCorners.map((pt, idx) => (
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
                      <p className="text-xs text-slate-300">Loading original preview...</p>
                    )}
                  </div>

                  {manualCropOn && (
                    <div className="flex flex-wrap items-center gap-2">
                      <Button size="sm" variant="primary" disabled={busy} onClick={() => void applyManualCrop()}>
                        <Crop className="h-3.5 w-3.5" />
                        <span>Apply Manual Crop</span>
                      </Button>
                      <Button size="sm" variant="outline" disabled={busy} onClick={() => void resetCropOnly()}>
                        <RotateCcw className="h-3.5 w-3.5" />
                        <span>Reset Crop</span>
                      </Button>
                    </div>
                  )}
                </div>

                {/* Right: Processed Document & Optional Before/After Comparison */}
                <div className="space-y-2">
                  <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="font-bold uppercase tracking-wider text-slate-600">
                      Processed Preview
                    </span>
                    <div className="flex items-center gap-1.5">
                      {activeCvPage?.differs_from_original && (
                        <div className="flex rounded-lg border border-slate-200 bg-slate-100 p-0.5 text-[11px] font-bold">
                          <button
                            type="button"
                            onClick={() => setCompareView('processed')}
                            className={`rounded-md px-2 py-0.5 transition ${
                              compareView === 'processed' ? 'bg-white text-blue-700 shadow-2xs' : 'text-slate-600'
                            }`}
                          >
                            Processed
                          </button>
                          <button
                            type="button"
                            onClick={() => setCompareView('split')}
                            className={`rounded-md px-2 py-0.5 transition ${
                              compareView === 'split' ? 'bg-white text-blue-700 shadow-2xs' : 'text-slate-600'
                            }`}
                          >
                            Before / After
                          </button>
                        </div>
                      )}
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => setPreviewZoom((z) => Math.max(0.5, Number((z - 0.25).toFixed(2))))}
                      >
                        <ZoomOut className="h-3.5 w-3.5" />
                      </Button>
                      <span className="text-[11px] font-bold tabular-nums">{Math.round(previewZoom * 100)}%</span>
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => setPreviewZoom((z) => Math.min(2.0, Number((z + 0.25).toFixed(2))))}
                      >
                        <ZoomIn className="h-3.5 w-3.5" />
                      </Button>
                    </div>
                  </div>

                  <div className="flex min-h-[280px] items-center justify-center overflow-auto rounded-xl border border-slate-200 bg-slate-100 p-3">
                    {rawUrl && processedUrl ? (
                      activeCvPage?.differs_from_original && compareView === 'split' ? (
                        <div className="relative flex h-[340px] w-full items-center justify-center overflow-hidden rounded-lg border border-slate-300 bg-white shadow-sm">
                          <img
                            src={rawUrl}
                            alt="Original document"
                            onError={() => setAssetRetry((n) => n + 1)}
                            className="h-full w-full object-contain"
                            style={{ transform: `scale(${previewZoom})`, transformOrigin: 'center center' }}
                          />
                          <img
                            src={processedUrl}
                            alt="Processed document"
                            onError={() => setAssetRetry((n) => n + 1)}
                            className="pointer-events-none absolute inset-0 h-full w-full object-contain bg-white"
                            style={{
                              clipPath: `inset(0 ${100 - compareSlider}% 0 0)`,
                              transform: `scale(${previewZoom})`,
                              transformOrigin: 'center center',
                            }}
                          />
                          <div className="pointer-events-none absolute inset-y-0 w-0.5 bg-blue-600 shadow" style={{ left: `${compareSlider}%` }} />
                          <span className="pointer-events-none absolute left-2 top-2 rounded bg-blue-600/90 px-2 py-0.5 text-[10px] font-bold text-white">
                            Processed
                          </span>
                          <span className="pointer-events-none absolute right-2 top-2 rounded bg-slate-900/75 px-2 py-0.5 text-[10px] font-bold text-white">
                            Original
                          </span>
                        </div>
                      ) : (
                        <div className="relative inline-flex items-center justify-center">
                          <img
                            src={processedUrl}
                            alt={activeCvPage?.differs_from_original ? 'Processed document' : 'Original document'}
                            onError={() => setAssetRetry((n) => n + 1)}
                            className="max-h-[360px] w-auto max-w-full rounded-lg border border-slate-300 bg-white shadow-xs object-contain"
                            style={{ transform: `scale(${previewZoom})`, transformOrigin: 'center center' }}
                          />
                          {activeCvPage?.differs_from_original && (
                            <span className="pointer-events-none absolute left-2 top-2 rounded bg-blue-600/90 px-2 py-0.5 text-[10px] font-bold text-white shadow-xs">
                              Processed Result
                            </span>
                          )}
                        </div>
                      )
                    ) : (
                      <p className="text-xs text-slate-500">Preparing preview...</p>
                    )}
                  </div>

                  {activeCvPage?.differs_from_original && compareView === 'split' && (
                    <div className="flex items-center justify-end gap-2 text-xs">
                      <span className="text-slate-500">Before / After Split: {compareSlider}%</span>
                      <input
                        type="range"
                        min={0}
                        max={100}
                        value={compareSlider}
                        onChange={(e) => setCompareSlider(Number(e.target.value))}
                        className="w-32 accent-blue-600"
                        aria-label="Before and after split slider"
                      />
                    </div>
                  )}
                </div>
              </div>

              {/* COMPLETELY SEPARATE IMAGE ENHANCEMENT PANEL */}
              {enhancementOn && (
                <div className="space-y-3 rounded-xl border border-indigo-200 bg-indigo-50/40 p-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Sliders className="h-4 w-4 text-indigo-600" />
                      <h4 className="text-xs font-extrabold uppercase tracking-wider text-indigo-950">
                        Optional Image Enhancement (Independent Controls)
                      </h4>
                    </div>
                    <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleResetEnhancementOnly()}>
                      <RotateCcw className="h-3.5 w-3.5" />
                      <span>Reset Enhancement</span>
                    </Button>
                  </div>

                  {/* Quick Tone Presets */}
                  <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                    {ENHANCEMENT_PRESETS.map((m) => (
                      <button
                        key={m.id}
                        type="button"
                        disabled={busy}
                        onClick={() => void handleApplyEnhancement({ enabled: true, mode: m.id })}
                        className={`rounded-xl border p-2.5 text-left transition ${
                          enhMode === m.id
                            ? 'border-indigo-600 bg-white text-indigo-950 shadow-2xs'
                            : 'border-slate-200 bg-white/70 text-slate-700 hover:border-slate-300'
                        }`}
                      >
                        <p className="text-xs font-extrabold">{m.label}</p>
                        <p className="text-[11px] text-slate-500">{m.desc}</p>
                      </button>
                    ))}
                  </div>

                  {/* Individual Controls: Brightness, Contrast, Sharpness, Noise Reduction, Grayscale, Document Clarity */}
                  <div className="grid grid-cols-1 gap-4 rounded-xl border border-slate-200 bg-white p-3.5 sm:grid-cols-3">
                    <div className="space-y-1">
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
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          setBrightness(v);
                          schedulePreviewUpdate({
                            processing_mode: 'ai',
                            enhancement_enabled: true,
                            enhancement: {
                              enabled: true,
                              mode: enhMode,
                              brightness: v,
                              contrast,
                              sharpness,
                              denoise,
                              grayscale,
                              document_clarity: documentClarity,
                            },
                          });
                        }}
                        className="w-full accent-indigo-600"
                      />
                    </div>

                    <div className="space-y-1">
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
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          setContrast(v);
                          schedulePreviewUpdate({
                            processing_mode: 'ai',
                            enhancement_enabled: true,
                            enhancement: {
                              enabled: true,
                              mode: enhMode,
                              brightness,
                              contrast: v,
                              sharpness,
                              denoise,
                              grayscale,
                              document_clarity: documentClarity,
                            },
                          });
                        }}
                        className="w-full accent-indigo-600"
                      />
                    </div>

                    <div className="space-y-1">
                      <div className="flex justify-between text-xs font-bold text-slate-700">
                        <label htmlFor="cv-sharpness">Sharpness</label>
                        <span className="tabular-nums">{sharpness.toFixed(2)}</span>
                      </div>
                      <input
                        id="cv-sharpness"
                        type="range"
                        min={0}
                        max={1.5}
                        step={0.1}
                        value={sharpness}
                        onChange={(e) => {
                          const v = Number(e.target.value);
                          setSharpness(v);
                          schedulePreviewUpdate({
                            processing_mode: 'ai',
                            enhancement_enabled: true,
                            enhancement: {
                              enabled: true,
                              mode: enhMode,
                              brightness,
                              contrast,
                              sharpness: v,
                              denoise,
                              grayscale,
                              document_clarity: documentClarity,
                            },
                          });
                        }}
                        className="w-full accent-indigo-600"
                      />
                    </div>

                    <div className="flex flex-wrap items-center gap-3 sm:col-span-3">
                      <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-bold text-slate-700">
                        <input
                          type="checkbox"
                          checked={denoise}
                          onChange={(e) => setDenoise(e.target.checked)}
                          className="accent-indigo-600"
                        />
                        <span>Noise Reduction</span>
                      </label>

                      <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-bold text-slate-700">
                        <input
                          type="checkbox"
                          checked={grayscale}
                          onChange={(e) => setGrayscale(e.target.checked)}
                          className="accent-indigo-600"
                        />
                        <span>Grayscale</span>
                      </label>

                      <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-200 bg-slate-50 px-3 py-1.5 text-xs font-bold text-slate-700">
                        <input
                          type="checkbox"
                          checked={documentClarity}
                          onChange={(e) => setDocumentClarity(e.target.checked)}
                          className="accent-indigo-600"
                        />
                        <span>Document Clarity</span>
                      </label>

                      <div className="ml-auto flex gap-2">
                        <Button size="sm" variant="primary" disabled={busy} onClick={() => void handleApplyEnhancement({ enabled: true })}>
                          <Sparkles className="h-3.5 w-3.5" />
                          <span>Apply Enhancement</span>
                        </Button>
                      </div>
                    </div>
                  </div>
                </div>
              )}

              {/* Optional Stage 2 DocRes Restoration Accordion */}
              <div className="rounded-xl border border-slate-200 bg-slate-50/70 p-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <button
                    type="button"
                    onClick={() => setShowAdvancedDocRes((v) => !v)}
                    className="flex items-center gap-2 text-xs font-bold text-slate-700 hover:text-slate-950"
                  >
                    <Sparkles className="h-3.5 w-3.5 text-indigo-600" />
                    <span>{showAdvancedDocRes ? 'Hide Advanced Stage 2 Restoration (DocRes)' : 'Show Advanced Stage 2 Restoration (DocRes)'}</span>
                  </button>
                  {docresCaps && (
                    <StatusBadge
                      status={docresCaps.available ? 'online' : 'paused'}
                      label={docresCaps.available ? `DocRes (${docresCaps.device.toUpperCase()})` : 'OpenCV Fallback'}
                    />
                  )}
                </div>

                {showAdvancedDocRes && (
                  <div className="mt-3 space-y-3 border-t border-slate-200 pt-3">
                    <div className="flex flex-wrap items-center gap-2">
                      <select
                        value={docresTask}
                        onChange={(e) => setDocresTask(e.target.value as DocResTask)}
                        className="rounded-xl border border-slate-300 bg-white px-3 py-1.5 text-xs font-bold text-slate-800"
                      >
                        {DOCRES_TASKS.map((t) => (
                          <option key={t.id} value={t.id}>
                            {t.label} — {t.desc}
                          </option>
                        ))}
                      </select>
                      <Button size="sm" variant="primary" disabled={busy} onClick={() => void handleRunDocRes()}>
                        <RefreshCw className="h-3.5 w-3.5" />
                        <span>Run Stage 2</span>
                      </Button>
                    </div>
                    <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                      {[
                        { key: 'original' as const, title: 'Original', img: rawUrl },
                        { key: 'opencv' as const, title: 'OpenCV Output', img: opencvUrl || processedUrl },
                        { key: 'docres' as const, title: 'Stage 2 DocRes', img: docresUrl },
                      ].map((card) => {
                        const sel = (activeCvPage?.selected_output || 'original') === card.key;
                        return (
                          <div key={card.key} className={`rounded-xl border p-2.5 ${sel ? 'border-blue-600 bg-blue-50/40' : 'border-slate-200 bg-white'}`}>
                            <p className="mb-1.5 text-xs font-bold text-slate-800">{card.title}</p>
                            <div className="mb-2 flex h-32 items-center justify-center rounded bg-slate-100 p-1">
                              {card.img ? (
                                <img src={card.img} alt={card.title} className="max-h-full w-auto object-contain" />
                              ) : (
                                <span className="text-[11px] text-slate-400">Not generated</span>
                              )}
                            </div>
                            <Button
                              size="sm"
                              variant={sel ? 'primary' : 'outline'}
                              disabled={busy || (card.key === 'docres' && !docresUrl)}
                              onClick={() => void handleSelectPreferred(card.key)}
                            >
                              {sel ? 'Selected' : `Use ${card.title}`}
                            </Button>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </div>
            </>
          )}
        </div>
      )}

      {/* Quality Telemetry Notice (Advisory only) */}
      {quality && quality.warnings.length > 0 && (
        <div className="rounded-xl border border-amber-200 bg-amber-50/70 p-3 text-xs text-amber-950 space-y-1">
          <div className="flex items-center gap-1.5 font-bold text-amber-800">
            <AlertTriangle className="h-4 w-4 shrink-0" />
            <span>Document Notice ({quality.width_px}×{quality.height_px}px • ~{quality.estimated_dpi} DPI)</span>
          </div>
          {quality.warnings.map((w, i) => (
            <p key={i} className="pl-5 text-amber-900">
              • {w}
            </p>
          ))}
        </div>
      )}

      {/* Summary of Selected Options & Approval Footer */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-200 bg-slate-50 p-3">
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <span className="font-bold text-slate-700">Selected Options:</span>
          {activeFeaturesList.map((feat) => (
            <span
              key={feat}
              className="rounded-full border border-slate-200 bg-white px-2.5 py-0.5 text-[11px] font-semibold text-slate-700"
            >
              {feat}
            </span>
          ))}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleSelectOriginalMode()}>
            <span>Use Original</span>
          </Button>
          {modeChoice === 'ai' && (
            <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleApplyChangesForPrint()}>
              <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600" />
              <span>Apply Changes</span>
            </Button>
          )}
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleResetEntireJob()}>
            <RotateCcw className="h-3.5 w-3.5" />
            <span>Reset</span>
          </Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => setShowFinalPdf((v) => !v)}>
            <FileText className="h-3.5 w-3.5" />
            <span>{showFinalPdf ? 'Hide Final PDF' : 'Final Preview'}</span>
          </Button>
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleDownloadPdf()}>
            <Download className="h-3.5 w-3.5" />
            <span>Download PDF</span>
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={busy || job.selected_pages_count === 0}
            onClick={() => void handleProceedToPrint()}
          >
            <Printer className="h-3.5 w-3.5" />
            <span>Continue to Print →</span>
          </Button>
        </div>
      </div>

      {showFinalPdf && (
        <div className="rounded-xl border border-slate-300 bg-white p-2">
          {finalPdfUrl ? (
            <iframe src={finalPdfUrl} title="Final Print-Ready PDF" className="h-[420px] w-full rounded-lg" />
          ) : (
            <div className="flex h-[240px] items-center justify-center text-xs text-slate-500">
              Generating final print-ready PDF preview...
            </div>
          )}
        </div>
      )}
    </Card>
  );
};
