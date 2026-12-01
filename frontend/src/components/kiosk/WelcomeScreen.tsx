import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  FileText,
  Globe,
  HelpCircle,
  Printer,
  QrCode,
  RefreshCw,
  ShieldCheck,
  Smartphone,
  Usb,
  Wifi,
  WifiOff,
} from 'lucide-react';
import { createQrSession, fetchPublicQueueSummary } from '../../api';
import { LANGUAGES, type LanguageCode, t } from '../../i18n';
import type { KioskConfig, QrSessionInfo } from '../../types';
import { Button, Card, Modal, SkeletonBlock, StatusBadge, ToastBanner } from '../ui/Primitives';

interface WelcomeScreenProps {
  config: KioskConfig;
  lang: LanguageCode;
  onChangeLang: (lang: LanguageCode) => void;
  onStartUsbMode: () => void;
}

export const WelcomeScreen: React.FC<WelcomeScreenProps> = ({
  config,
  lang,
  onChangeLang,
  onStartUsbMode,
}) => {
  const [showHelp, setShowHelp] = useState(false);
  const [qrInfo, setQrInfo] = useState<QrSessionInfo | null>(null);
  const [qrLoading, setQrLoading] = useState(true);
  const [qrSecondsLeft, setQrSecondsLeft] = useState(0);
  const [queueCount, setQueueCount] = useState(config.queue_length);

  const loadQr = async () => {
    setQrLoading(true);
    try {
      const data = await createQrSession();
      setQrInfo(data);
      setQrSecondsLeft(data.expires_in_seconds);
    } catch {
      // handled gracefully in UI
    } finally {
      setQrLoading(false);
    }
  };

  useEffect(() => {
    void loadQr();
  }, []);

  // Auto-refresh QR countdown + live queue count
  useEffect(() => {
    const timer = window.setInterval(() => {
      setQrSecondsLeft((prev) => {
        if (prev <= 1) {
          void loadQr();
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    const qTimer = window.setInterval(async () => {
      try {
        const q = await fetchPublicQueueSummary();
        setQueueCount(q.waiting_count + (q.currently_printing_job_id ? 1 : 0));
      } catch {
        // ignore transient poll
      }
    }, 5000);
    return () => window.clearInterval(qTimer);
  }, []);

  const printerOnline = config.printer.is_available;

  return (
    <div className="mx-auto flex max-w-6xl flex-col gap-5 animate-fade-slide">
      {/* Status & Controls Strip */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex flex-wrap items-center gap-2.5">
          <div
            className={`inline-flex items-center gap-2 rounded-full border px-3.5 py-1.5 text-xs font-semibold ${
              printerOnline
                ? 'border-emerald-200 bg-emerald-50 text-emerald-800'
                : 'border-rose-200 bg-rose-50 text-rose-800'
            }`}
          >
            {printerOnline ? (
              <CheckCircle2 className="h-4 w-4 text-emerald-600" />
            ) : (
              <WifiOff className="h-4 w-4 text-rose-600" />
            )}
            <span>
              {t(lang, 'printerStatus')}:{' '}
              <strong className="uppercase">{config.printer.status.replace('_', ' ')}</strong>
            </span>
          </div>

          <div className="inline-flex items-center gap-2 rounded-full border border-slate-200 bg-white px-3.5 py-1.5 text-xs font-semibold text-slate-700">
            <Printer className="h-3.5 w-3.5 text-blue-600" />
            <span>
              Print Queue: <strong className="tabular-nums">{queueCount}</strong> active
            </span>
            {config.queue_paused && <StatusBadge status="paused" label="Paused" dot={false} />}
          </div>
        </div>

        <div className="flex items-center gap-2.5">
          <div className="flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-3 py-1.5 shadow-2xs">
            <Globe className="h-4 w-4 text-slate-400" />
            <select
              aria-label="Language"
              value={lang}
              onChange={(e) => onChangeLang(e.target.value as LanguageCode)}
              className="bg-transparent text-xs font-semibold text-slate-700 focus:outline-none"
            >
              {LANGUAGES.map((l) => (
                <option key={l.code} value={l.code}>
                  {l.label}
                </option>
              ))}
            </select>
          </div>

          <Button variant="outline" size="sm" onClick={() => setShowHelp(true)}>
            <HelpCircle className="h-4 w-4 text-blue-600" />
            <span>{t(lang, 'helpTitle')}</span>
          </Button>
        </div>
      </div>

      {config.maintenance_mode && (
        <ToastBanner
          type="warning"
          title="Kiosk Under Maintenance"
          message="Self-service printing is temporarily paused by the administrator. Please check back shortly."
        />
      )}

      {!printerOnline && (
        <ToastBanner
          type="error"
          title="Printer Attention Needed"
          message={config.printer.message}
        />
      )}

      {/* Title Banner */}
      <div className="text-center">
        <h1 className="text-2xl font-extrabold tracking-tight text-slate-900 sm:text-3xl">
          {t(lang, 'welcomeHeading')}
        </h1>
        <p className="mt-1.5 text-sm text-slate-600 sm:text-base">{t(lang, 'welcomeSub')}</p>
      </div>

      {/* Dual-Mode Main Cards */}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        {/* MODE 1: USB + Touchscreen */}
        <Card padding="lg" className="flex flex-col justify-between border-slate-200 hover:border-blue-300 transition">
          <div>
            <div className="flex items-center justify-between">
              <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-blue-600 text-white shadow-sm">
                <Usb className="h-7 w-7" />
              </div>
              <StatusBadge status="usb" label="Mode 1 • Touchscreen" dot={false} />
            </div>

            <h2 className="mt-5 text-2xl font-extrabold text-slate-900">Print from USB Drive</h2>
            <p className="mt-2 text-sm leading-relaxed text-slate-600">
              Insert your USB flash drive into the kiosk port and select documents right on this touchscreen.
            </p>

            <div className="mt-5 space-y-2.5 rounded-2xl bg-slate-50 p-4 text-sm text-slate-700">
              <div className="flex items-center gap-2.5">
                <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-blue-100 text-xs font-bold text-blue-700">1</span>
                <span>Insert USB drive into the kiosk USB slot</span>
              </div>
              <div className="flex items-center gap-2.5">
                <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-blue-100 text-xs font-bold text-blue-700">2</span>
                <span>Select PDF, photo, or Office documents</span>
              </div>
              <div className="flex items-center gap-2.5">
                <span className="flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-blue-100 text-xs font-bold text-blue-700">3</span>
                <span>Preview alignment, pay & safely eject USB</span>
              </div>
            </div>
          </div>

          <div className="mt-6">
            <Button
              variant="primary"
              size="touch"
              className="w-full"
              disabled={config.maintenance_mode}
              onClick={onStartUsbMode}
            >
              <Usb className="h-5 w-5" />
              <span>Start USB Printing</span>
            </Button>
          </div>
        </Card>

        {/* MODE 2: QR Code + Mobile Phone */}
        <Card padding="lg" className="flex flex-col justify-between border-slate-200 hover:border-indigo-300 transition">
          <div>
            <div className="flex items-center justify-between">
              <div className="flex h-14 w-14 items-center justify-center rounded-2xl bg-indigo-600 text-white shadow-sm">
                <Smartphone className="h-7 w-7" />
              </div>
              <StatusBadge status="mobile" label="Mode 2 • Smartphone" dot={false} />
            </div>

            <h2 className="mt-5 text-2xl font-extrabold text-slate-900">Scan QR to Print from Phone</h2>
            <p className="mt-2 text-sm leading-relaxed text-slate-600">
              Upload, preview, pay, and track your print job privately on your phone—no touchscreen needed.
            </p>

            <div className="mt-5 flex flex-col items-center gap-4 rounded-2xl border border-slate-200/80 bg-slate-50 p-4 sm:flex-row">
              <div className="flex h-40 w-40 shrink-0 items-center justify-center rounded-2xl border border-slate-200 bg-white p-2 shadow-2xs">
                {qrLoading || !qrInfo ? (
                  <SkeletonBlock className="h-36 w-36" />
                ) : (
                  <img
                    src={`data:image/png;base64,${qrInfo.qr_image_base64}`}
                    alt="Scan QR to open mobile print"
                    className="h-36 w-36 object-contain"
                  />
                )}
              </div>

              <div className="flex-1 space-y-2 text-left">
                <div className="inline-flex items-center gap-1.5 rounded-lg bg-indigo-50 px-2.5 py-1 text-xs font-bold text-indigo-700">
                  <Wifi className="h-3.5 w-3.5" />
                  <span>Wi-Fi: {qrInfo?.wifi_network_name || config.wifi_network_name}</span>
                </div>
                <p className="text-xs leading-relaxed text-slate-600">
                  1. Connect phone to kiosk Wi-Fi.
                  <br />
                  2. Scan QR with your phone camera (no app install).
                  <br />
                  3. Upload, pay & collect your printout.
                </p>
                <div className="flex items-center justify-between pt-1 text-[11px] text-slate-500">
                  <span className="inline-flex items-center gap-1">
                    <QrCode className="h-3.5 w-3.5" />
                    Refreshes in <strong className="tabular-nums">{qrSecondsLeft}s</strong>
                  </span>
                  <button
                    type="button"
                    onClick={() => void loadQr()}
                    className="inline-flex items-center gap-1 font-semibold text-blue-600 hover:underline"
                  >
                    <RefreshCw className="h-3 w-3" />
                    New QR
                  </button>
                </div>
              </div>
            </div>
          </div>

          {qrInfo && (
            <div className="mt-4 flex items-center justify-between rounded-xl bg-slate-100/80 px-3.5 py-2 text-[11px] text-slate-600">
              <span className="truncate font-mono">{qrInfo.mobile_url}</span>
              <span className="ml-2 shrink-0 font-semibold text-slate-500">Kiosk {config.kiosk_id}</span>
            </div>
          )}
        </Card>
      </div>

      {/* Bottom Info Cards */}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
        <Card padding="sm" className="flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-blue-50 text-blue-600">
            <FileText className="h-5 w-5" />
          </div>
          <div>
            <p className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
              {t(lang, 'supportedFormats')}
            </p>
            <p className="text-xs font-semibold text-slate-800">
              {config.allowed_extensions.map((e) => e.toUpperCase()).join(', ')} • Max {config.max_upload_size_mb} MB
            </p>
          </div>
        </Card>

        <Card padding="sm" className="flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-emerald-50 text-emerald-600">
            <Printer className="h-5 w-5" />
          </div>
          <div>
            <p className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
              {t(lang, 'startingFrom')}
            </p>
            <p className="text-base font-extrabold tabular-nums text-slate-900">
              {config.currency_symbol}
              {config.starting_price_per_page}{' '}
              <span className="text-xs font-medium text-slate-500">{t(lang, 'perPage')}</span>
            </p>
          </div>
        </Card>

        <Card padding="sm" className="flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-slate-100 text-emerald-600">
            <ShieldCheck className="h-5 w-5" />
          </div>
          <div>
            <p className="text-[11px] font-bold uppercase tracking-wider text-slate-500">
              Privacy & Content Safety
            </p>
            <p className="text-xs text-slate-600">
              Document text is never altered; temp files auto-delete after printing.
            </p>
          </div>
        </Card>
      </div>

      {/* Help Modal */}
      <Modal open={showHelp} onClose={() => setShowHelp(false)} title={t(lang, 'helpTitle')}>
        <div className="space-y-3 text-sm text-slate-700">
          <p>
            <strong>Mode 1 (USB Printing):</strong> Plug your USB drive into the kiosk, tap{' '}
            <em>Start USB Printing</em>, choose your files, preview, pay, and safely eject your USB drive.
          </p>
          <p>
            <strong>Mode 2 (QR Mobile Printing):</strong> Connect your smartphone to{' '}
            <strong>{config.wifi_network_name}</strong>, scan the QR code, and complete upload, preview,
            payment, and live queue tracking right on your phone.
          </p>
          <p>
            <strong>Document Safety:</strong> Alignment tools only straighten/rotate geometry. Customer
            names, Aadhaar/PAN numbers, QR codes, and signatures are never modified.
          </p>
          <div className="pt-2 flex justify-end">
            <Button onClick={() => setShowHelp(false)}>Got it</Button>
          </div>
        </div>
      </Modal>
    </div>
  );
};
