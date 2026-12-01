import React, { useCallback, useEffect, useState } from 'react';
import { History, Printer, QrCode, Smartphone } from 'lucide-react';
import {
  createKioskSession,
  exchangeQrToken,
  fetchKioskConfig,
  listSessionJobs,
  resetKioskSession,
} from '../../api';
import type { KioskConfig, KioskScreen, PriceQuote, PrintJob } from '../../types';
import { Button, Card, Modal, StatusBadge } from '../ui/Primitives';
import { UploadScreen } from '../kiosk/UploadScreen';
import { ProcessingScreen } from '../kiosk/ProcessingScreen';
import { PreviewScreen } from '../kiosk/PreviewScreen';
import { SettingsScreen } from '../kiosk/SettingsScreen';
import { CostSummaryScreen, PaymentScreen } from '../kiosk/SummaryAndPaymentScreens';
import {
  ErrorRetryScreen,
  PrintingProgressScreen,
  SuccessScreen,
} from '../kiosk/PrintingAndSuccessScreens';

const MOBILE_STEPS: Array<{ keys: KioskScreen[]; label: string }> = [
  { keys: ['upload', 'processing'], label: 'Upload' },
  { keys: ['preview'], label: 'Preview' },
  { keys: ['settings', 'summary'], label: 'Settings' },
  { keys: ['payment'], label: 'Pay' },
  { keys: ['printing', 'success'], label: 'Print' },
];

export const MobileApp: React.FC = () => {
  const [config, setConfig] = useState<KioskConfig | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [qrError, setQrError] = useState<string | null>(null);
  const [screen, setScreen] = useState<KioskScreen>('upload');
  const [job, setJob] = useState<PrintJob | null>(null);
  const [quote, setQuote] = useState<PriceQuote | null>(null);
  const [errorMsg, setErrorMsg] = useState('');
  const [showWelcomeSheet, setShowWelcomeSheet] = useState(true);
  const [showJobsModal, setShowJobsModal] = useState(false);
  const [sessionJobs, setSessionJobs] = useState<PrintJob[]>([]);

  const bootstrapMobileSession = useCallback(async () => {
    try {
      const cfg = await fetchKioskConfig();
      setConfig(cfg);

      const params = new URLSearchParams(window.location.search);
      const qrToken = params.get('qr');
      const kioskId = params.get('kiosk') || undefined;

      if (qrToken) {
        const sess = await exchangeQrToken(qrToken, kioskId);
        setSessionId(sess.session_id);
        setQrError(null);
      } else {
        // Direct /m visit without QR token -> create isolated mobile session
        const sess = await createKioskSession('mobile');
        setSessionId(sess.session_id);
      }
    } catch (err) {
      setQrError(
        err instanceof Error
          ? err.message
          : 'This QR code has expired or is invalid. Please scan the current QR code on the kiosk screen.',
      );
    }
  }, []);

  useEffect(() => {
    void bootstrapMobileSession();
  }, [bootstrapMobileSession]);

  const openSessionJobs = async () => {
    if (!sessionId) return;
    try {
      const list = await listSessionJobs(sessionId);
      setSessionJobs(list);
      setShowJobsModal(true);
    } catch {
      // ignore
    }
  };

  const handleResetMobile = async () => {
    if (sessionId) {
      await resetKioskSession(sessionId).catch(() => null);
    }
    setJob(null);
    setQuote(null);
    setScreen('upload');
    const sess = await createKioskSession('mobile');
    setSessionId(sess.session_id);
  };

  if (qrError) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 p-5">
        <Card padding="lg" className="max-w-sm text-center space-y-4">
          <div className="mx-auto flex h-14 w-14 items-center justify-center rounded-2xl bg-rose-50 text-rose-600">
            <QrCode className="h-7 w-7" />
          </div>
          <h1 className="text-lg font-extrabold text-slate-900">QR Session Expired</h1>
          <p className="text-sm text-slate-600">{qrError}</p>
          <p className="text-xs text-slate-500">
            Point your smartphone camera at the kiosk display to scan a fresh QR code.
          </p>
        </Card>
      </div>
    );
  }

  if (!config || !sessionId) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-slate-50 text-sm text-slate-500">
        Connecting to SmartPrint Mobile...
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-slate-50 flex flex-col">
      {/* Sticky Mobile App Header */}
      <header className="sticky top-0 z-20 border-b border-slate-200/90 bg-white/95 px-4 py-3 backdrop-blur-md">
        <div className="mx-auto flex max-w-3xl items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-indigo-600 text-white">
              <Smartphone className="h-4 w-4" />
            </div>
            <div>
              <p className="text-sm font-extrabold text-slate-900 leading-tight">{config.kiosk_title}</p>
              <div className="flex items-center gap-1.5 text-[11px] text-slate-500">
                <span>{config.kiosk_id}</span>
                <span>•</span>
                <span className={config.printer.is_available ? 'text-emerald-600 font-semibold' : 'text-rose-600 font-semibold'}>
                  Printer {config.printer.status}
                </span>
              </div>
            </div>
          </div>

          <Button variant="outline" size="sm" onClick={() => void openSessionJobs()}>
            <History className="h-3.5 w-3.5" />
            <span>My Jobs</span>
          </Button>
        </div>

        {/* Compact Mobile Step Progress */}
        <div className="mx-auto mt-2.5 flex max-w-3xl items-center justify-between gap-1">
          {MOBILE_STEPS.map((st, idx) => {
            const active = st.keys.includes(screen);
            return (
              <div
                key={st.label}
                className={`flex-1 rounded-full py-1 text-center text-[10px] font-bold transition ${
                  active ? 'bg-blue-600 text-white' : 'bg-slate-100 text-slate-500'
                }`}
              >
                {idx + 1}. {st.label}
              </div>
            );
          })}
        </div>
      </header>

      <main className="mx-auto w-full max-w-3xl flex-1 px-4 py-5">
        {showWelcomeSheet && screen === 'upload' && (
          <Card padding="md" className="mb-4 border-indigo-200 bg-indigo-50/50">
            <div className="flex items-start justify-between gap-3">
              <div className="space-y-1">
                <div className="flex items-center gap-2">
                  <StatusBadge status="mobile" label="Private Mobile Session" dot={false} />
                  <span className="text-xs font-semibold text-slate-500">
                    From {config.currency_symbol}{config.starting_price_per_page}/page
                  </span>
                </div>
                <h1 className="text-base font-extrabold text-slate-900">
                  Print directly from your smartphone
                </h1>
                <p className="text-xs text-slate-600">
                  Upload your files, inspect alignment, pay on your phone, and track live queue status.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setShowWelcomeSheet(false)}
                className="text-xs font-bold text-slate-400 hover:text-slate-600"
              >
                Hide
              </button>
            </div>
          </Card>
        )}

        {screen === 'upload' && (
          <UploadScreen
            config={config}
            sessionId={sessionId}
            isMobile
            onProcessingStarted={() => setScreen('processing')}
            onJobReady={(ready) => {
              setJob(ready);
              setScreen('preview');
            }}
            onFatalError={(msg) => {
              setErrorMsg(msg);
              setScreen('error');
            }}
          />
        )}

        {screen === 'processing' && <ProcessingScreen />}

        {screen === 'preview' && job && (
          <PreviewScreen
            sessionId={sessionId}
            job={job}
            onJobUpdated={setJob}
            onBack={() => setScreen('upload')}
            onContinue={() => setScreen('settings')}
          />
        )}

        {screen === 'settings' && job && (
          <SettingsScreen
            config={config}
            sessionId={sessionId}
            job={job}
            onBack={() => setScreen('preview')}
            onQuoteReady={(updated, nextQuote) => {
              setJob(updated);
              setQuote(nextQuote);
              setScreen('summary');
            }}
          />
        )}

        {screen === 'summary' && job && quote && (
          <CostSummaryScreen
            quote={quote}
            job={job}
            onBack={() => setScreen('settings')}
            onProceedToPayment={() => setScreen('payment')}
          />
        )}

        {screen === 'payment' && job && (
          <PaymentScreen
            sessionId={sessionId}
            job={job}
            currencySymbol={config.currency_symbol}
            onBack={() => setScreen('summary')}
            onPaymentVerified={() => {
              setJob((prev) => (prev ? { ...prev, payment_status: 'paid', status: 'payment_successful' } : prev));
              setScreen('printing');
            }}
          />
        )}

        {screen === 'printing' && job && (
          <PrintingProgressScreen
            sessionId={sessionId}
            job={job}
            onJobUpdated={setJob}
            onCompleted={(doneJob) => {
              setJob(doneJob);
              setScreen('success');
            }}
            onFailed={(msg, failedJob) => {
              setJob(failedJob);
              setErrorMsg(msg);
              setScreen('error');
            }}
            onCancelled={() => void handleResetMobile()}
          />
        )}

        {screen === 'success' && job && (
          <SuccessScreen
            sessionId={sessionId}
            job={job}
            onFinishSession={() => void handleResetMobile()}
          />
        )}

        {screen === 'error' && (
          <ErrorRetryScreen
            message={errorMsg}
            canRetryPrint={Boolean(job && job.payment_status === 'paid')}
            onRetryPrint={() => setScreen('printing')}
            onResetSession={() => void handleResetMobile()}
          />
        )}
      </main>

      {/* Session Jobs History Modal */}
      <Modal open={showJobsModal} onClose={() => setShowJobsModal(false)} title="My Session Print Jobs">
        {sessionJobs.length === 0 ? (
          <p className="py-4 text-center text-sm text-slate-500">No print jobs in this mobile session yet.</p>
        ) : (
          <div className="space-y-2.5 max-h-80 overflow-y-auto">
            {sessionJobs.map((sj) => (
              <div
                key={sj.id}
                onClick={() => {
                  setJob(sj);
                  setShowJobsModal(false);
                  if (['queued', 'printing'].includes(sj.status)) setScreen('printing');
                  else if (sj.status === 'completed') setScreen('success');
                }}
                className="flex cursor-pointer items-center justify-between rounded-xl border border-slate-200 p-3 hover:bg-slate-50"
              >
                <div>
                  <p className="font-mono text-xs font-bold text-slate-900">{sj.id}</p>
                  <p className="text-xs text-slate-500">
                    {sj.selected_pages_count}p × {sj.copies} • {sj.currency} {sj.total_cost}
                  </p>
                </div>
                <StatusBadge status={sj.status} />
              </div>
            ))}
          </div>
        )}
      </Modal>
    </div>
  );
};
