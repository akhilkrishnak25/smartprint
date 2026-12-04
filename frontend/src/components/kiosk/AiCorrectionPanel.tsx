import React, { useState } from 'react';
import {
  Check,
  Crop,
  FileSearch,
  Loader2,
  RotateCcw,
  ScanLine,
  ShieldAlert,
  Sparkles,
  Wand2,
  X,
} from 'lucide-react';
import type {
  AiCorrectionState,
  AiPageResult,
  EnhancementMode,
  OcrSuggestion,
} from '../../types';
import { Button, Card, StatusBadge, ToastBanner } from '../ui/Primitives';

interface AiCorrectionPanelProps {
  aiEnabled: boolean;
  onToggleAiEnabled: (enabled: boolean) => void;
  autoDetectEdges: boolean;
  onChangeAutoDetectEdges: (v: boolean) => void;
  autoCrop: boolean;
  onChangeAutoCrop: (v: boolean) => void;
  autoStraighten: boolean;
  onChangeAutoStraighten: (v: boolean) => void;
  enhancementMode: EnhancementMode;
  onChangeEnhancementMode: (m: EnhancementMode) => void;
  showEdgeOverlay: boolean;
  onToggleEdgeOverlay: () => void;
  showCompareSideBySide: boolean;
  onToggleCompareSideBySide: () => void;
  aiState: AiCorrectionState | null;
  activePageResult?: AiPageResult | null;
  tesseractAvailable: boolean;
  busy: boolean;
  ocrBusy: boolean;
  errorMsg: string | null;
  onApplyCorrections: () => void;
  onRunOcr: () => void;
  onOcrDecision: (suggestionId: string, action: 'accept' | 'reject' | 'reset', replacement?: string) => void;
  onResetOriginal: () => void;
}

const ENHANCE_MODES: Array<{ id: EnhancementMode; label: string }> = [
  { id: 'original', label: 'Original' },
  { id: 'auto_enhance', label: 'Auto Enhance' },
  { id: 'black_white', label: 'Black & White' },
  { id: 'grayscale', label: 'Grayscale' },
  { id: 'high_clarity', label: 'High Clarity' },
];

export const AiCorrectionPanel: React.FC<AiCorrectionPanelProps> = ({
  aiEnabled,
  onToggleAiEnabled,
  autoDetectEdges,
  onChangeAutoDetectEdges,
  autoCrop,
  onChangeAutoCrop,
  autoStraighten,
  onChangeAutoStraighten,
  enhancementMode,
  onChangeEnhancementMode,
  showEdgeOverlay,
  onToggleEdgeOverlay,
  showCompareSideBySide,
  onToggleCompareSideBySide,
  aiState,
  activePageResult,
  tesseractAvailable,
  busy,
  ocrBusy,
  errorMsg,
  onApplyCorrections,
  onRunOcr,
  onOcrDecision,
  onResetOriginal,
}) => {
  const [expandedOcr, setExpandedOcr] = useState(false);

  const ocr = activePageResult?.ocr || null;
  const suggestions: OcrSuggestion[] = ocr?.suggestions || [];

  return (
    <Card padding="sm" className="border-indigo-200/80 bg-gradient-to-br from-white to-indigo-50/30 space-y-3">
      {/* Header + Enable/Disable Toggle */}
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <div className="flex h-8 w-8 items-center justify-center rounded-xl bg-indigo-600 text-white shadow-2xs">
            <Sparkles className="h-4 w-4" />
          </div>
          <div>
            <div className="flex items-center gap-2">
              <h3 className="text-sm font-extrabold text-slate-900">AI Document Correction</h3>
              {aiState?.status === 'completed' && (
                <StatusBadge status="completed" label={`Ready (${aiState.processing_time_ms}ms)`} dot={false} />
              )}
              {aiState?.fallback_to_original && (
                <StatusBadge status="pending" label="Original Fallback" dot={false} />
              )}
            </div>
            <p className="text-[11px] text-slate-500">
              Edge detection, perspective crop, deskew, enhancement &amp; optional OCR review (original always preserved)
            </p>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            disabled={busy}
            onClick={() => onToggleAiEnabled(!aiEnabled)}
            className={`inline-flex items-center gap-1.5 rounded-xl border px-3 py-1.5 text-xs font-bold transition ${
              aiEnabled
                ? 'border-indigo-600 bg-indigo-600 text-white'
                : 'border-slate-300 bg-white text-slate-700 hover:bg-slate-50'
            }`}
          >
            <span>{aiEnabled ? 'AI Correction: ON' : 'AI Correction: OFF'}</span>
          </button>

          <Button variant="outline" size="sm" disabled={busy} onClick={onResetOriginal}>
            <RotateCcw className="h-3.5 w-3.5" />
            <span>Reset to Original</span>
          </Button>
        </div>
      </div>

      {errorMsg && (
        <ToastBanner
          type="warning"
          message={`${errorMsg} You can safely continue printing your original document.`}
        />
      )}

      {aiEnabled && (
        <div className="space-y-3 pt-1">
          {/* Geometric & View Controls */}
          <div className="flex flex-wrap items-center gap-2 text-xs">
            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-700">
              <input
                type="checkbox"
                checked={autoDetectEdges}
                onChange={(e) => onChangeAutoDetectEdges(e.target.checked)}
                disabled={busy}
              />
              <ScanLine className="h-3.5 w-3.5 text-indigo-600" />
              <span>Auto Detect Edges</span>
            </label>

            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-700">
              <input
                type="checkbox"
                checked={autoCrop}
                onChange={(e) => onChangeAutoCrop(e.target.checked)}
                disabled={busy}
              />
              <Crop className="h-3.5 w-3.5 text-indigo-600" />
              <span>Auto Crop</span>
            </label>

            <label className="inline-flex cursor-pointer items-center gap-1.5 rounded-xl border border-slate-200 bg-white px-3 py-1.5 font-semibold text-slate-700">
              <input
                type="checkbox"
                checked={autoStraighten}
                onChange={(e) => onChangeAutoStraighten(e.target.checked)}
                disabled={busy}
              />
              <span>Auto Straighten</span>
            </label>

            <button
              type="button"
              onClick={onToggleCompareSideBySide}
              className={`rounded-xl border px-3 py-1.5 font-semibold transition ${
                showCompareSideBySide
                  ? 'border-blue-600 bg-blue-50 text-blue-700'
                  : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
              }`}
            >
              {showCompareSideBySide ? 'Single View' : 'Side-by-Side Compare'}
            </button>

            {activePageResult?.edge_detected && (
              <button
                type="button"
                onClick={onToggleEdgeOverlay}
                className={`rounded-xl border px-3 py-1.5 font-semibold transition ${
                  showEdgeOverlay
                    ? 'border-emerald-600 bg-emerald-50 text-emerald-700'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                {showEdgeOverlay ? 'Hide Edge Overlay' : 'Show Detected Edges'}
              </button>
            )}
          </div>

          {/* Enhancement Modes + Apply + OCR */}
          <div className="flex flex-wrap items-center justify-between gap-2.5">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="mr-1 inline-flex items-center gap-1 text-[11px] font-bold uppercase tracking-wider text-slate-500">
                <Wand2 className="h-3.5 w-3.5 text-indigo-600" /> Enhance:
              </span>
              {ENHANCE_MODES.map((m) => (
                <button
                  key={m.id}
                  type="button"
                  disabled={busy}
                  onClick={() => onChangeEnhancementMode(m.id)}
                  className={`rounded-lg px-2.5 py-1.5 text-xs font-bold transition ${
                    enhancementMode === m.id
                      ? 'bg-indigo-600 text-white shadow-2xs'
                      : 'border border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                  }`}
                >
                  {m.label}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={busy || ocrBusy}
                onClick={() => {
                  setExpandedOcr(true);
                  onRunOcr();
                }}
              >
                {ocrBusy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FileSearch className="h-3.5 w-3.5 text-indigo-600" />}
                <span>{ocrBusy ? 'Running OCR...' : 'OCR Text Extraction'}</span>
              </Button>

              <Button variant="primary" size="sm" disabled={busy} onClick={onApplyCorrections}>
                {busy ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Check className="h-3.5 w-3.5" />}
                <span>{busy ? 'Processing...' : 'Apply Corrections'}</span>
              </Button>
            </div>
          </div>

          {/* Per-Page AI Diagnostic Line */}
          {activePageResult && (
            <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-600">
              <span>
                <strong>Edges:</strong>{' '}
                {activePageResult.edge_detected
                  ? `Detected (${Math.round(activePageResult.edge_confidence * 100)}% confidence)`
                  : activePageResult.fallback_reason || activePageResult.edge_method}
              </span>
              <span>•</span>
              <span>
                <strong>Tilt:</strong> {activePageResult.deskew_angle_deg.toFixed(1)}°
              </span>
              <span>•</span>
              <span>
                <strong>Mode:</strong> {activePageResult.enhancement_mode.replace('_', ' ')}
              </span>
            </div>
          )}

          {/* OCR Text & Spellcheck Review Drawer */}
          {(ocr || expandedOcr) && (
            <div className="rounded-xl border border-slate-200 bg-white p-3 space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 pb-2">
                <div className="flex items-center gap-2">
                  <span className="text-xs font-extrabold text-slate-900">OCR &amp; Text Review</span>
                  {ocr && (
                    <StatusBadge
                      status={ocr.status === 'completed' ? 'completed' : 'pending'}
                      label={`${ocr.word_count} words • ${ocr.source.replace(/_/g, ' ')}`}
                      dot={false}
                    />
                  )}
                  {!tesseractAvailable && (
                    <span className="text-[11px] text-amber-700">
                      (Tesseract binary unavailable locally — PDF text still supported)
                    </span>
                  )}
                </div>
                <button
                  type="button"
                  onClick={() => setExpandedOcr((v) => !v)}
                  className="text-xs font-bold text-slate-500 hover:text-slate-800"
                >
                  {expandedOcr ? 'Hide OCR' : 'Show OCR'}
                </button>
              </div>

              {expandedOcr && ocr && (
                <div className="space-y-3">
                  {ocr.error_message && (
                    <p className="text-xs text-amber-700">{ocr.error_message}</p>
                  )}

                  <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                    <div>
                      <p className="mb-1 text-[11px] font-bold uppercase text-slate-500">
                        Original Extracted Text (Preserved)
                      </p>
                      <textarea
                        readOnly
                        value={ocr.original_text || '(No readable text extracted)'}
                        rows={5}
                        className="w-full rounded-xl border border-slate-200 bg-slate-50 p-2.5 font-mono text-xs text-slate-800"
                      />
                    </div>
                    <div>
                      <p className="mb-1 text-[11px] font-bold uppercase text-indigo-600">
                        Reviewed / Suggested Text Preview
                      </p>
                      <textarea
                        readOnly
                        value={ocr.suggested_text || '(No readable text extracted)'}
                        rows={5}
                        className="w-full rounded-xl border border-indigo-200 bg-indigo-50/40 p-2.5 font-mono text-xs text-slate-900"
                      />
                    </div>
                  </div>

                  {/* Suggestions List */}
                  <div className="space-y-1.5">
                    <div className="flex items-center gap-1.5 text-[11px] text-slate-600">
                      <ShieldAlert className="h-3.5 w-3.5 text-amber-600" />
                      <span>
                        Names, numbers, dates, IDs, addresses, and signatures are protected and never auto-modified.
                      </span>
                    </div>

                    {suggestions.length === 0 ? (
                      <p className="text-xs text-emerald-700 font-medium">
                        No spelling issues flagged in extracted text.
                      </p>
                    ) : (
                      <div className="max-h-44 space-y-1.5 overflow-y-auto pr-1">
                        {suggestions.map((sug) => (
                          <div
                            key={sug.id}
                            className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-200 bg-slate-50/70 px-3 py-2 text-xs"
                          >
                            <div className="flex flex-wrap items-center gap-2">
                              <span className="text-[10px] font-mono text-slate-400">L{sug.line_number}</span>
                              <span className="font-bold text-slate-900">"{sug.original_word}"</span>
                              {sug.protected ? (
                                <StatusBadge
                                  status="pending"
                                  label={`Protected: ${sug.protected_reason || 'Manual review'}`}
                                  dot={false}
                                />
                              ) : sug.selected_correction ? (
                                <span className="text-indigo-700 font-semibold">
                                  → "{sug.selected_correction}"
                                </span>
                              ) : (
                                <span className="text-amber-700">Flagged for manual review</span>
                              )}
                              {sug.confidence !== null && sug.confidence !== undefined && (
                                <span className="text-[10px] text-slate-500">({Math.round(sug.confidence)}% conf)</span>
                              )}
                            </div>

                            {!sug.protected && sug.selected_correction && (
                              <div className="flex items-center gap-1.5">
                                {sug.status === 'accepted' ? (
                                  <StatusBadge status="completed" label="Accepted" dot={false} />
                                ) : sug.status === 'rejected' ? (
                                  <StatusBadge status="failed" label="Rejected" dot={false} />
                                ) : null}
                                <Button
                                  size="sm"
                                  variant={sug.status === 'accepted' ? 'success' : 'outline'}
                                  onClick={() => onOcrDecision(sug.id, 'accept', sug.selected_correction || undefined)}
                                >
                                  <Check className="h-3 w-3" /> Accept
                                </Button>
                                <Button
                                  size="sm"
                                  variant={sug.status === 'rejected' ? 'danger' : 'outline'}
                                  onClick={() => onOcrDecision(sug.id, 'reject')}
                                >
                                  <X className="h-3 w-3" /> Reject
                                </Button>
                              </div>
                            )}
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}
    </Card>
  );
};
