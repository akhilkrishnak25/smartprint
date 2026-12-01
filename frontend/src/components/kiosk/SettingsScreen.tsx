import React, { useState } from 'react';
import { ArrowLeft, Minus, Plus, Sliders } from 'lucide-react';
import { savePrintSettings } from '../../api';
import type { KioskConfig, PriceQuote, PrintJob } from '../../types';
import { Button, Card, ToastBanner } from '../ui/Primitives';

interface SettingsScreenProps {
  config: KioskConfig;
  sessionId: string;
  job: PrintJob;
  onBack: () => void;
  onQuoteReady: (job: PrintJob, quote: PriceQuote) => void;
}

export const SettingsScreen: React.FC<SettingsScreenProps> = ({
  config,
  sessionId,
  job,
  onBack,
  onQuoteReady,
}) => {
  const { printer } = config;
  const maxCopies = Math.min(config.max_copies, printer.max_copies || config.max_copies);

  const [paperSize, setPaperSize] = useState(
    printer.supported_paper_sizes.includes(job.paper_size)
      ? job.paper_size
      : printer.supported_paper_sizes[0] || 'A4',
  );
  const [colorMode, setColorMode] = useState<'bw' | 'color'>(printer.supports_color ? job.color_mode : 'bw');
  const [printSide, setPrintSide] = useState<'single' | 'double'>(printer.supports_duplex ? job.print_side : 'single');
  const [copies, setCopies] = useState<number>(job.copies || 1);
  const [pageMode, setPageMode] = useState<'selected' | 'all' | 'custom'>('selected');
  const [customRange, setCustomRange] = useState('');
  const [scaling, setScaling] = useState<'fit' | 'actual'>(job.scaling || 'fit');
  const [orientation, setOrientation] = useState<'auto' | 'portrait' | 'landscape'>(job.orientation || 'auto');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      const res = await savePrintSettings(sessionId, job.id, {
        paper_size: paperSize,
        color_mode: colorMode,
        print_side: printSide,
        copies,
        scaling,
        orientation,
        page_selection_mode: pageMode,
        custom_page_range: pageMode === 'custom' ? customRange : undefined,
      });
      onQuoteReady(res.job, res.quote);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to save print settings.');
    } finally {
      setSaving(false);
    }
  };

  return (
    <form onSubmit={handleSubmit} className="mx-auto max-w-4xl space-y-5 pb-24 sm:pb-6 animate-fade-slide">
      <div className="flex items-center justify-between gap-2">
        <Button type="button" variant="outline" size="sm" onClick={onBack}>
          <ArrowLeft className="h-4 w-4" />
          <span>Preview</span>
        </Button>
        <div className="flex items-center gap-2 text-lg font-extrabold text-slate-900 sm:text-xl">
          <Sliders className="h-5 w-5 text-blue-600" />
          <span>Print Settings</span>
        </div>
        <div className="w-16" />
      </div>

      <Card padding="md" className="grid grid-cols-1 gap-6 sm:grid-cols-2">
        <div>
          <label className="block text-xs font-bold uppercase tracking-wider text-slate-500">Paper Size</label>
          <div className="mt-2.5 grid grid-cols-2 gap-2.5">
            {printer.supported_paper_sizes.map((size) => (
              <button
                key={size}
                type="button"
                onClick={() => setPaperSize(size)}
                className={`rounded-xl border px-4 py-3 text-sm font-bold transition ${
                  paperSize === size
                    ? 'border-blue-600 bg-blue-50 text-blue-700'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                {size}
              </button>
            ))}
          </div>
        </div>

        <div>
          <label className="block text-xs font-bold uppercase tracking-wider text-slate-500">Print Color</label>
          <div className="mt-2.5 grid grid-cols-2 gap-2.5">
            <button
              type="button"
              onClick={() => setColorMode('bw')}
              className={`rounded-xl border px-4 py-3 text-sm font-bold transition ${
                colorMode === 'bw'
                  ? 'border-blue-600 bg-blue-50 text-blue-700'
                  : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
              }`}
            >
              Black & White
            </button>
            {printer.supports_color && (
              <button
                type="button"
                onClick={() => setColorMode('color')}
                className={`rounded-xl border px-4 py-3 text-sm font-bold transition ${
                  colorMode === 'color'
                    ? 'border-blue-600 bg-blue-50 text-blue-700'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                Color
              </button>
            )}
          </div>
        </div>

        <div>
          <label className="block text-xs font-bold uppercase tracking-wider text-slate-500">Print Side</label>
          <div className="mt-2.5 grid grid-cols-2 gap-2.5">
            <button
              type="button"
              onClick={() => setPrintSide('single')}
              className={`rounded-xl border px-4 py-3 text-sm font-bold transition ${
                printSide === 'single'
                  ? 'border-blue-600 bg-blue-50 text-blue-700'
                  : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
              }`}
            >
              Single-sided
            </button>
            {printer.supports_duplex && (
              <button
                type="button"
                onClick={() => setPrintSide('double')}
                className={`rounded-xl border px-4 py-3 text-sm font-bold transition ${
                  printSide === 'double'
                    ? 'border-blue-600 bg-blue-50 text-blue-700'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                Double-sided
              </button>
            )}
          </div>
          {!printer.supports_duplex && (
            <p className="mt-1.5 text-[11px] text-slate-500">
              Double-sided is hidden because the connected printer does not report duplex support.
            </p>
          )}
        </div>

        <div>
          <label className="block text-xs font-bold uppercase tracking-wider text-slate-500">
            Copies (Max {maxCopies})
          </label>
          <div className="mt-2.5 flex items-center gap-4">
            <button
              type="button"
              onClick={() => setCopies((c) => Math.max(1, c - 1))}
              className="flex h-12 w-12 items-center justify-center rounded-xl border border-slate-200 bg-slate-50 text-slate-800 hover:bg-slate-100"
            >
              <Minus className="h-5 w-5" />
            </button>
            <span className="min-w-12 text-center text-2xl font-extrabold tabular-nums text-slate-900">
              {copies}
            </span>
            <button
              type="button"
              onClick={() => setCopies((c) => Math.min(maxCopies, c + 1))}
              className="flex h-12 w-12 items-center justify-center rounded-xl border border-slate-200 bg-slate-50 text-slate-800 hover:bg-slate-100"
            >
              <Plus className="h-5 w-5" />
            </button>
          </div>
        </div>

        <div className="sm:col-span-2">
          <label className="block text-xs font-bold uppercase tracking-wider text-slate-500">Pages to Print</label>
          <div className="mt-2.5 flex flex-wrap gap-2">
            {[
              { id: 'selected', label: `Selected (${job.selected_pages_count})` },
              { id: 'all', label: `All (${job.total_pages})` },
              { id: 'custom', label: 'Custom Range' },
            ].map((opt) => (
              <button
                key={opt.id}
                type="button"
                onClick={() => setPageMode(opt.id as 'selected' | 'all' | 'custom')}
                className={`rounded-xl border px-4 py-2.5 text-sm font-bold transition ${
                  pageMode === opt.id
                    ? 'border-blue-600 bg-blue-50 text-blue-700'
                    : 'border-slate-200 bg-white text-slate-700 hover:bg-slate-50'
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
          {pageMode === 'custom' && (
            <input
              type="text"
              value={customRange}
              onChange={(e) => setCustomRange(e.target.value)}
              placeholder={`e.g. 1-3, 5 (1 to ${job.total_pages})`}
              className="mt-3 w-full max-w-sm rounded-xl border border-slate-300 px-4 py-2.5 text-sm focus:border-blue-600 focus:outline-none"
            />
          )}
        </div>

        <div>
          <label className="block text-xs font-bold uppercase tracking-wider text-slate-500">Scaling</label>
          <div className="mt-2.5 grid grid-cols-2 gap-2.5">
            {([
              { id: 'fit', label: 'Fit to Page' },
              { id: 'actual', label: 'Original Scale' },
            ] as const).map((s) => (
              <button
                key={s.id}
                type="button"
                onClick={() => setScaling(s.id)}
                className={`rounded-xl border px-4 py-3 text-sm font-bold ${
                  scaling === s.id ? 'border-blue-600 bg-blue-50 text-blue-700' : 'border-slate-200 text-slate-700'
                }`}
              >
                {s.label}
              </button>
            ))}
          </div>
        </div>

        <div>
          <label className="block text-xs font-bold uppercase tracking-wider text-slate-500">Orientation</label>
          <div className="mt-2.5 grid grid-cols-3 gap-2">
            {(['auto', 'portrait', 'landscape'] as const).map((o) => (
              <button
                key={o}
                type="button"
                onClick={() => setOrientation(o)}
                className={`rounded-xl border px-3 py-3 text-xs font-bold capitalize sm:text-sm ${
                  orientation === o ? 'border-blue-600 bg-blue-50 text-blue-700' : 'border-slate-200 text-slate-700'
                }`}
              >
                {o}
              </button>
            ))}
          </div>
        </div>
      </Card>

      {error && <ToastBanner type="error" message={error} />}

      <div className="hidden justify-end sm:flex">
        <Button type="submit" size="lg" disabled={saving}>
          {saving ? 'Calculating Price...' : 'Review Cost Summary →'}
        </Button>
      </div>

      <div className="fixed inset-x-0 bottom-0 z-30 border-t border-slate-200 bg-white/95 p-3 backdrop-blur-md sm:hidden">
        <Button type="submit" size="touch" className="w-full" disabled={saving}>
          {saving ? 'Calculating...' : 'Calculate Price →'}
        </Button>
      </div>
    </form>
  );
};
